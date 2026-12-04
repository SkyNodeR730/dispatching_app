from collections import OrderedDict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html, flt, fmt_money, getdate, today

from dispatching_app.api import (
	get_bin_stock_qty_map,
	get_saved_sales_invoices,
	resolve_barcode,
	validate_saved_sales_invoices,
)


class SalesInvoicePickList(Document):
	def onload(self):
		if self.docstatus == 0:
			self.refresh_stock_qty()
		self.set_onload("item_summary_html", self.get_item_summary_html())

	def on_update(self):
		self.set_onload("item_summary_html", self.get_item_summary_html())

	def validate(self):
		self.validate_source_invoices()
		self.validate_items()
		self.set_status()

	def before_submit(self):
		self.validate_source_invoices()
		self.validate_items()
		if not self.items:
			frappe.throw(
				_("Cannot submit an empty Pick List. Add saved Sales Invoices and click Build Items Summary."),
				frappe.ValidationError,
			)
		if self.prompt_user_for_warehouse:
			missing_wh = [row.idx for row in self.items if not row.warehouse]
			if missing_wh:
				frappe.throw(
					_("Warehouse is required for item row(s): {0}").format(
						", ".join(str(idx) for idx in missing_wh)
					),
					frappe.ValidationError,
				)

	def on_submit(self):
		self.set_status(update=True)

	def on_cancel(self):
		self.set_status(update=True)

	def set_status(self, update=False, status=None):
		if status:
			target_status = status
		elif self.docstatus == 2:
			target_status = "Cancelled"
		elif self.docstatus == 1:
			if self.items and all(
				flt(row.qty) > 0 and flt(row.picked_qty) >= flt(row.qty) for row in self.items
			):
				target_status = "Completed"
			else:
				target_status = "Open"
		else:
			target_status = "Draft"

		self.status = target_status
		if update:
			self.db_set("status", target_status, update_modified=False)

	def validate_source_invoices(self):
		seen = set()
		source_names = []
		for row in self.source_invoices or []:
			if not row.sales_invoice:
				frappe.throw(
					_("Row #{0}: Sales Invoice is required.").format(row.idx),
					frappe.ValidationError,
				)
			if row.sales_invoice in seen:
				frappe.throw(
					_("Sales Invoice {0} is listed more than once in Source Invoices.").format(
						frappe.bold(row.sales_invoice)
					),
					frappe.ValidationError,
				)
			seen.add(row.sales_invoice)
			source_names.append(row.sales_invoice)

		item_invoice_names = [
			row.sales_invoice for row in (self.items or []) if row.sales_invoice
		]
		all_names = list(dict.fromkeys(source_names + item_invoice_names))
		verified = validate_saved_sales_invoices(all_names, company=self.company)

		for row in self.source_invoices or []:
			inv = verified.get(row.sales_invoice)
			if inv:
				row.customer = inv.customer
				row.customer_name = inv.customer_name
				row.posting_date = inv.posting_date
				row.grand_total = inv.grand_total
				row.status = inv.status

		for item in self.items or []:
			if item.sales_invoice and not item.customer_name:
				inv = verified.get(item.sales_invoice)
				if inv:
					item.customer_name = inv.customer_name
			if item.item_code and not item.item_name:
				item.item_name = frappe.get_cached_value("Item", item.item_code, "item_name") or ""

		return verified

	def refresh_stock_qty(self):
		"""Populate stock_qty on every item row from Bin.actual_qty."""
		items = self.items or []
		if not items:
			return
		stock_map = get_bin_stock_qty_map(
			[row.item_code for row in items if row.item_code],
			company=self.company,
		)
		by_wh = stock_map["by_item_warehouse"]
		by_company = stock_map["by_item_company"]
		for row in items:
			if not row.item_code:
				row.stock_qty = 0.0
			elif row.warehouse:
				row.stock_qty = flt(by_wh.get((row.item_code, row.warehouse), 0.0))
			else:
				row.stock_qty = flt(by_company.get(row.item_code, 0.0))

	def validate_items(self):
		for row in self.items or []:
			if flt(row.qty) <= 0:
				frappe.throw(
					_("Row #{0}: Qty for item {1} must be greater than 0.").format(
						row.idx, frappe.bold(row.item_code)
					),
					frappe.ValidationError,
				)
			if row.picked_qty is None or row.picked_qty == "":
				row.picked_qty = flt(row.qty)
			if flt(row.picked_qty) < 0:
				frappe.throw(
					_("Row #{0}: Picked Qty for item {1} cannot be negative.").format(
						row.idx, frappe.bold(row.item_code)
					),
					frappe.ValidationError,
				)
			cf = flt(row.conversion_factor) or 1.0
			row.conversion_factor = cf
			row.picked = 1 if (flt(row.qty) > 0 and flt(row.picked_qty) >= flt(row.qty)) else 0
		self.refresh_stock_qty()

	def _resolve_fallback_warehouse(self, default_warehouse=None):
		if default_warehouse:
			return default_warehouse
		if self.parent_warehouse:
			is_group = frappe.db.get_value("Warehouse", self.parent_warehouse, "is_group")
			if not is_group:
				return self.parent_warehouse
		return ""

	@frappe.whitelist()
	def build_items_summary(self, default_warehouse=None):
		"""Aggregate items from selected saved (docstatus = 0) Sales Invoices."""
		source_names = [row.sales_invoice for row in (self.source_invoices or []) if row.sales_invoice]
		if not source_names:
			self.set("items", [])
			html = self.get_item_summary_html()
			self.set_onload("item_summary_html", html)
			return {"items": [], "item_summary_html": html}

		self.validate_source_invoices()
		fallback_wh = self._resolve_fallback_warehouse(default_warehouse)
		group_same = cint(self.group_same_items)
		consider_project = cint(self.consider_project_for_item_picker)

		existing_state = {}
		for row in self.items or []:
			if group_same:
				key = (row.item_code, row.warehouse or "", row.uom or "")
			else:
				key = row.sales_invoice_item or (row.sales_invoice or "", row.item_code, row.warehouse or "", row.uom or "")
			existing_state[key] = {
				"qty": flt(row.qty),
				"picked_qty": flt(row.picked_qty),
				"batch_no": row.batch_no,
				"serial_no": row.serial_no,
				"serial_and_batch_bundle": row.serial_and_batch_bundle,
			}

		invoice_items = frappe.db.sql(
			"""
			SELECT
				sii.name AS sales_invoice_item,
				sii.parent AS sales_invoice,
				si.customer_name,
				sii.item_code,
				sii.item_name,
				sii.description,
				sii.warehouse,
				sii.uom,
				sii.stock_uom,
				sii.conversion_factor,
				sii.qty,
				sii.stock_qty,
				sii.batch_no,
				sii.serial_no,
				sii.serial_and_batch_bundle,
				si.project
			FROM `tabSales Invoice Item` sii
			INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
			WHERE si.name IN %(invoice_names)s
				AND si.docstatus = 0
			ORDER BY sii.item_code ASC, sii.item_name ASC, sii.parent ASC, si.customer_name ASC, sii.idx ASC
			""",
			{"invoice_names": tuple(source_names)},
			as_dict=True,
		)

		stock_map = get_bin_stock_qty_map(
			[item.item_code for item in invoice_items if item.item_code],
			company=self.company,
		)
		by_wh = stock_map["by_item_warehouse"]
		by_company = stock_map["by_item_company"]

		grouped = OrderedDict()
		for item in invoice_items:
			warehouse = item.warehouse or fallback_wh
			uom = item.uom or item.stock_uom
			cf = flt(item.conversion_factor) or 1.0
			qty = flt(item.qty)
			bin_stock_qty = (
				flt(by_wh.get((item.item_code, warehouse), 0.0))
				if warehouse
				else flt(by_company.get(item.item_code, 0.0))
			)
			item_name = (
				item.item_name
				or frappe.get_cached_value("Item", item.item_code, "item_name")
				or ""
			)

			if group_same:
				key = (
					item.item_code,
					warehouse,
					uom,
					item.project if consider_project else None,
				)
				if key not in grouped:
					grouped[key] = {
						"item_code": item.item_code,
						"item_name": item_name,
						"description": item.description,
						"warehouse": warehouse,
						"uom": uom,
						"stock_uom": item.stock_uom,
						"conversion_factor": cf,
						"qty": 0.0,
						"stock_qty": bin_stock_qty,
						"picked_qty": 0.0,
						"picked": 0,
						"batch_no": item.batch_no,
						"serial_no": item.serial_no,
						"serial_and_batch_bundle": item.serial_and_batch_bundle,
						"sales_invoice": item.sales_invoice,
						"customer_name": item.customer_name or "",
						"sales_invoice_item": item.sales_invoice_item,
						"_invoices": [],
						"_customers": [],
					}
				entry = grouped[key]
				entry["qty"] += qty
				if item.sales_invoice not in entry["_invoices"]:
					entry["_invoices"].append(item.sales_invoice)
				if item.customer_name and item.customer_name not in entry["_customers"]:
					entry["_customers"].append(item.customer_name)
			else:
				row_key = item.sales_invoice_item
				grouped[row_key] = {
					"item_code": item.item_code,
					"item_name": item_name,
					"description": item.description,
					"warehouse": warehouse,
					"uom": uom,
					"stock_uom": item.stock_uom,
					"conversion_factor": cf,
					"qty": qty,
					"stock_qty": bin_stock_qty,
					"picked_qty": 0.0,
					"picked": 0,
					"batch_no": item.batch_no,
					"serial_no": item.serial_no,
					"serial_and_batch_bundle": item.serial_and_batch_bundle,
					"sales_invoice": item.sales_invoice,
					"customer_name": item.customer_name or "",
					"sales_invoice_item": item.sales_invoice_item,
					"_invoices": [item.sales_invoice],
					"_customers": [item.customer_name] if item.customer_name else [],
				}

		sorted_entries = sorted(
			grouped.values(),
			key=lambda e: (
				(e.get("item_code") or "").lower(),
				(e.get("item_name") or "").lower(),
				(e.get("sales_invoice") or "").lower(),
				(e.get("customer_name") or "").lower(),
			),
		)

		self.set("items", [])
		serialized_items = []
		for entry in sorted_entries:
			inv_refs = entry.pop("_invoices")
			cust_refs = entry.pop("_customers")
			entry["source_invoice_refs"] = ", ".join(inv_refs)
			if cust_refs:
				entry["customer_name"] = ", ".join(cust_refs)
			if len(inv_refs) > 1:
				entry["sales_invoice"] = inv_refs[0]
				entry["sales_invoice_item"] = ""

			state_key = (
				(entry["item_code"], entry["warehouse"] or "", entry["uom"] or "")
				if group_same
				else entry["sales_invoice_item"]
			)
			# Default Picked Qty to Qty ("same qty is OK")
			entry["picked_qty"] = flt(entry["qty"])
			prev = existing_state.get(state_key)
			if prev:
				if flt(prev["picked_qty"]) != flt(prev["qty"]):
					entry["picked_qty"] = (
						flt(prev["picked_qty"])
						if flt(entry["qty"]) == flt(prev["qty"])
						else min(flt(prev["picked_qty"]), flt(entry["qty"]))
					)
				if prev.get("batch_no") and not entry.get("batch_no"):
					entry["batch_no"] = prev["batch_no"]
				if prev.get("serial_no") and not entry.get("serial_no"):
					entry["serial_no"] = prev["serial_no"]
				if prev.get("serial_and_batch_bundle") and not entry.get("serial_and_batch_bundle"):
					entry["serial_and_batch_bundle"] = prev["serial_and_batch_bundle"]

			entry["picked"] = (
				1 if (flt(entry["picked_qty"]) >= flt(entry["qty"]) and flt(entry["qty"]) > 0) else 0
			)

			self.append("items", entry)
			serialized_items.append(dict(entry))

		html = self.get_item_summary_html()
		self.set_onload("item_summary_html", html)
		return {"items": serialized_items, "item_summary_html": html}

	@frappe.whitelist()
	def scan_barcode_item(self, barcode):
		"""Resolve a scanned barcode and increment picked_qty on the matching pick list row."""
		if self.docstatus == 2:
			frappe.throw(_("Cannot scan items on a cancelled Pick List."), frappe.ValidationError)

		resolved = resolve_barcode(barcode)
		if not resolved:
			frappe.throw(
				_("Barcode {0} did not match any Item, Batch, or Serial No.").format(
					frappe.bold(barcode)
				),
				frappe.ValidationError,
			)

		item_code = resolved["item_code"]
		matching_rows = [row for row in (self.items or []) if row.item_code == item_code]
		if not matching_rows:
			frappe.throw(
				_("Item {0} from barcode {1} is not in this Pick List.").format(
					frappe.bold(item_code), frappe.bold(barcode)
				),
				frappe.ValidationError,
			)

		# Prefer rows matching UOM / batch and still needing picking
		def _score(row):
			incomplete = 0 if flt(row.picked_qty) < flt(row.qty) else 1
			uom_mismatch = 0 if (not resolved.get("uom") or row.uom == resolved["uom"]) else 1
			batch_mismatch = 0 if (not resolved.get("batch_no") or row.batch_no == resolved["batch_no"]) else 1
			return (incomplete, uom_mismatch, batch_mismatch, row.idx)

		target_row = min(matching_rows, key=_score)
		target_row.picked_qty = flt(target_row.picked_qty) + 1.0
		target_row.picked = (
			1 if (flt(target_row.qty) > 0 and flt(target_row.picked_qty) >= flt(target_row.qty)) else 0
		)

		if resolved.get("batch_no") and not target_row.batch_no:
			target_row.batch_no = resolved["batch_no"]

		if resolved.get("serial_no"):
			existing_serials = [
				s.strip() for s in (target_row.serial_no or "").splitlines() if s.strip()
			]
			if resolved["serial_no"] not in existing_serials:
				existing_serials.append(resolved["serial_no"])
				target_row.serial_no = "\n".join(existing_serials)

		html = self.get_item_summary_html()
		self.set_onload("item_summary_html", html)

		return {
			"row_name": target_row.name,
			"idx": target_row.idx,
			"item_code": target_row.item_code,
			"item_name": target_row.item_name,
			"qty": flt(target_row.qty),
			"picked_qty": flt(target_row.picked_qty),
			"picked": cint(target_row.picked),
			"batch_no": target_row.batch_no,
			"serial_no": target_row.serial_no,
			"item_summary_html": html,
		}

	def get_item_summary_rows(self):
		"""Aggregate items by item_code strictly across saved (docstatus = 0) Sales Invoices."""
		source_rows = self.source_invoices or []
		items = self.items or []

		inv_names = list(
			{
				r.sales_invoice
				for r in items
				if r.sales_invoice
			}
			| {
				r.sales_invoice
				for r in source_rows
				if r.sales_invoice
			}
		)
		draft_invoices = set()
		if inv_names:
			draft_rows = frappe.get_all(
				"Sales Invoice",
				filters={"name": ["in", inv_names], "docstatus": 0},
				pluck="name",
			)
			draft_invoices = set(draft_rows)

		summary_map = {}
		item_codes = []
		for item in items:
			if not item.item_code:
				continue
			if item.sales_invoice and inv_names and item.sales_invoice not in draft_invoices:
				continue

			code = item.item_code
			if code not in summary_map:
				item_codes.append(code)
				item_name = (
					item.item_name
					or frappe.get_cached_value("Item", code, "item_name")
					or ""
				)
				summary_map[code] = {
					"item_code": code,
					"item_name": item_name,
					"stock_qty": 0.0,
					"qty": 0.0,
					"picked_qty": 0.0,
					"_warehouses": set(),
				}
			bucket = summary_map[code]
			bucket["qty"] += flt(item.qty)
			bucket["picked_qty"] += flt(item.picked_qty)
			if item.warehouse:
				bucket["_warehouses"].add(item.warehouse)

		stock_map = get_bin_stock_qty_map(item_codes, company=self.company)
		by_wh = stock_map["by_item_warehouse"]
		by_company = stock_map["by_item_company"]

		for code, bucket in summary_map.items():
			whs = bucket.pop("_warehouses")
			if whs:
				bucket["stock_qty"] = sum(flt(by_wh.get((code, wh), 0.0)) for wh in whs)
			else:
				bucket["stock_qty"] = flt(by_company.get(code, 0.0))

		sorted_rows = sorted(
			summary_map.values(),
			key=lambda r: (
				(r["item_code"] or "").lower(),
				(r["item_name"] or "").lower(),
			),
		)

		total_stock_qty = sum(flt(r["stock_qty"]) for r in sorted_rows)
		total_qty = sum(flt(r["qty"]) for r in sorted_rows)
		total_picked_qty = sum(flt(r["picked_qty"]) for r in sorted_rows)
		total_invoices = len(draft_invoices) if inv_names else 0
		total_invoice_value = sum(
			flt(r.grand_total) for r in source_rows if not inv_names or r.sales_invoice in draft_invoices
		)

		return {
			"rows": sorted_rows,
			"total_stock_qty": total_stock_qty,
			"total_qty": total_qty,
			"total_picked_qty": total_picked_qty,
			"total_invoices": total_invoices,
			"total_invoice_value": total_invoice_value,
			"draft_invoices": sorted(draft_invoices),
		}

	@frappe.whitelist()
	def get_item_summary_html(self):
		"""Render an HTML summary card and item-wise 5-column breakdown across saved Sales Invoices."""
		summary = self.get_item_summary_rows()
		rows = summary["rows"]
		total_invoices = summary["total_invoices"]
		total_stock_qty = summary["total_stock_qty"]
		total_qty = summary["total_qty"]
		total_picked = summary["total_picked_qty"]

		if not rows and not (self.source_invoices or []):
			return (
				'<div class="sipick-empty-state">'
				+ escape_html(_("Click Actions -> Get Saved Sales Invoices to load Draft Sales Invoices."))
				+ "</div>"
			)

		unique_items = len(rows)
		completion_pct = min(100.0, (total_picked / total_qty) * 100.0) if total_qty > 0 else 0.0

		rows_html = []
		for r in rows:
			stock_qty = flt(r["stock_qty"])
			qty = flt(r["qty"])
			picked = flt(r["picked_qty"])
			is_shortage = qty > stock_qty or picked > stock_qty
			is_diff = picked != qty

			row_classes = []
			if is_shortage:
				row_classes.append("sipick-summary-row-shortage")
			elif is_diff:
				row_classes.append("sipick-summary-row-diff")
			row_cls = f' class="{" ".join(row_classes)}"' if row_classes else ""

			stock_cls = "text-right sipick-stock-shortage" if is_shortage else "text-right"
			picked_cls = "text-right sipick-qty-diff" if is_diff else "text-right"
			rows_html.append(
				f"""
				<tr{row_cls}>
					<td><strong>{escape_html(r['item_code'])}</strong></td>
					<td>{escape_html(r['item_name'])}</td>
					<td class="{stock_cls}">{frappe.format_value(stock_qty, {'fieldtype': 'Float'})}</td>
					<td class="text-right">{frappe.format_value(qty, {'fieldtype': 'Float'})}</td>
					<td class="{picked_cls}">{frappe.format_value(picked, {'fieldtype': 'Float'})}</td>
				</tr>
				"""
			)

		table_body = (
			"".join(rows_html)
			if rows_html
			else f'<tr><td colspan="5" class="text-center text-muted">{escape_html(_("No items built yet."))}</td></tr>'
		)
		progress_cls = "sipick-progress-bar is-complete" if completion_pct >= 100.0 else "sipick-progress-bar"

		return f"""
		<div class="sipick-summary-wrapper">
			<div class="sipick-kpi-grid">
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">{escape_html(_("Saved Invoices"))}</div>
					<div class="sipick-kpi-value">{total_invoices}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">{escape_html(_("Unique Items"))}</div>
					<div class="sipick-kpi-value">{unique_items}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">{escape_html(_("Total Stock Qty"))}</div>
					<div class="sipick-kpi-value">{frappe.format_value(total_stock_qty, {'fieldtype': 'Float'})}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">{escape_html(_("Total Qty"))}</div>
					<div class="sipick-kpi-value">{frappe.format_value(total_qty, {'fieldtype': 'Float'})}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">{escape_html(_("Total Picked Qty"))}</div>
					<div class="sipick-kpi-value">{frappe.format_value(total_picked, {'fieldtype': 'Float'})}</div>
				</div>
			</div>
			<div class="sipick-progress-wrap">
				<div class="sipick-progress-header">
					<span>{escape_html(_("Picking Completion"))}</span>
					<span><strong>{completion_pct:.1f}%</strong></span>
				</div>
				<div class="sipick-progress-track">
					<div class="{progress_cls}" style="width: {completion_pct:.1f}%;"></div>
				</div>
			</div>
			<div class="sipick-table-scroll">
				<table class="sipick-summary-table">
					<thead>
						<tr>
							<th>{escape_html(_("Item Code"))}</th>
							<th>{escape_html(_("Item Name"))}</th>
							<th class="text-right">{escape_html(_("Stock Qty"))}</th>
							<th class="text-right">{escape_html(_("Qty"))}</th>
							<th class="text-right">{escape_html(_("Picked Qty"))}</th>
						</tr>
					</thead>
					<tbody>
						{table_body}
					</tbody>
					<tfoot>
						<tr>
							<td><strong>{escape_html(_("Total"))}</strong></td>
							<td class="text-muted">{escape_html(_("{0} item(s)").format(unique_items))}</td>
							<td class="text-right"><strong>{frappe.format_value(total_stock_qty, {'fieldtype': 'Float'})}</strong></td>
							<td class="text-right"><strong>{frappe.format_value(total_qty, {'fieldtype': 'Float'})}</strong></td>
							<td class="text-right"><strong>{frappe.format_value(total_picked, {'fieldtype': 'Float'})}</strong></td>
						</tr>
					</tfoot>
				</table>
			</div>
		</div>
		"""


@frappe.whitelist()
def create_qty_editor(pick_list):
	"""Create and pre-populate a Saved Invoice Qty Editor linked to a Sales Invoice Pick List."""
	if not pick_list:
		frappe.throw(_("Sales Invoice Pick List is required."), frappe.ValidationError)

	pick_doc = frappe.get_doc("Sales Invoice Pick List", pick_list)
	pick_doc.check_permission("read")

	if pick_doc.docstatus == 2:
		frappe.throw(
			_("Cannot edit quantities from a cancelled Sales Invoice Pick List."),
			frappe.ValidationError,
		)

	source_names = [row.sales_invoice for row in (pick_doc.source_invoices or []) if row.sales_invoice]
	if not source_names:
		frappe.throw(
			_("Please add at least one saved (draft) Sales Invoice before opening the Qty Editor."),
			frappe.ValidationError,
		)

	validate_saved_sales_invoices(source_names, company=pick_doc.company)

	editor = frappe.new_doc("Saved Invoice Qty Editor")
	editor.pick_list = pick_doc.name
	if pick_doc.customer_filter:
		editor.customer = pick_doc.customer_filter
	editor.load_invoice_items(customer=editor.customer)
	editor.insert()
	return editor.name


@frappe.whitelist()
def get_draft_sales_invoices(
	company,
	customer=None,
	invoice_name=None,
	from_date=None,
	to_date=None,
	exclude_invoices=None,
	dynamic_filters=None,
):
	"""Return saved/draft Sales Invoices (docstatus = 0) for the selector modal."""
	if from_date and to_date and getdate(from_date) > getdate(to_date):
		return []

	return get_saved_sales_invoices(
		company=company,
		customer=customer,
		invoice_name=invoice_name,
		from_date=from_date,
		to_date=to_date,
		exclude_invoices=exclude_invoices,
		dynamic_filters=dynamic_filters,
	)


@frappe.whitelist()
def get_draft_pick_lists(company):
	"""Return draft (docstatus = 0) Sales Invoice Pick Lists for the given company."""
	if not company:
		return []
	return frappe.get_list(
		"Sales Invoice Pick List",
		filters={"company": company, "docstatus": 0},
		fields=["name", "posting_date", "purpose", "status"],
		order_by="modified desc",
		limit_page_length=50,
	)


@frappe.whitelist()
def make_sales_invoice_pick_list(sales_invoice):
	"""Create an unsaved Sales Invoice Pick List pre-populated from a saved (docstatus = 0) Sales Invoice."""
	if not sales_invoice:
		frappe.throw(_("Sales Invoice is required."), frappe.ValidationError)

	frappe.has_permission("Sales Invoice Pick List", "create", throw=True)
	verified = validate_saved_sales_invoices([sales_invoice])
	inv = verified[sales_invoice]

	pick = frappe.new_doc("Sales Invoice Pick List")
	pick.company = inv.company
	pick.posting_date = today()
	pick.purpose = "Delivery"
	pick.customer_filter = inv.customer
	pick.append(
		"source_invoices",
		{
			"sales_invoice": inv.name,
			"customer": inv.customer,
			"customer_name": inv.customer_name,
			"posting_date": inv.posting_date,
			"grand_total": inv.grand_total,
			"status": inv.status or "Draft",
		},
	)
	pick.build_items_summary()
	return pick.as_dict()


@frappe.whitelist()
def append_invoice_to_pick_list(sales_invoice, pick_list):
	"""Verify a saved (docstatus = 0) Sales Invoice and append it to an existing draft Pick List."""
	if not sales_invoice or not pick_list:
		frappe.throw(
			_("Sales Invoice and Sales Invoice Pick List are required."),
			frappe.ValidationError,
		)

	pick_doc = frappe.get_doc("Sales Invoice Pick List", pick_list)
	pick_doc.check_permission("write")
	if pick_doc.docstatus != 0:
		frappe.throw(
			_("Pick List {0} is not in Draft status and cannot be modified.").format(
				frappe.bold(pick_list)
			),
			frappe.ValidationError,
		)

	verified = validate_saved_sales_invoices([sales_invoice], company=pick_doc.company)
	inv = verified[sales_invoice]

	existing = {row.sales_invoice for row in (pick_doc.source_invoices or []) if row.sales_invoice}
	if inv.name in existing:
		return {"pick_list": pick_doc.name, "already_present": True}

	pick_doc.append(
		"source_invoices",
		{
			"sales_invoice": inv.name,
			"customer": inv.customer,
			"customer_name": inv.customer_name,
			"posting_date": inv.posting_date,
			"grand_total": inv.grand_total,
			"status": inv.status or "Draft",
		},
	)
	pick_doc.build_items_summary()
	pick_doc.save()
	return {"pick_list": pick_doc.name, "already_present": False}


@frappe.whitelist()
def add_selected_invoices_to_pick_list(
	company,
	selected_invoices,
	existing_invoices=None,
	pick_list=None,
):
	"""Strictly verify selected Sales Invoices are draft (docstatus = 0) for the given company
	and return deduplicated source rows for adding to the Pick List.
	"""
	if not company:
		frappe.throw(_("Company is required."), frappe.ValidationError)

	frappe.has_permission("Sales Invoice", "read", throw=True)

	if pick_list:
		pick_doc = frappe.get_doc("Sales Invoice Pick List", pick_list)
		pick_doc.check_permission("write")
		if pick_doc.docstatus != 0:
			frappe.throw(
				_("Cannot add Sales Invoices to a non-draft Pick List."),
				frappe.ValidationError,
			)

	if isinstance(selected_invoices, str):
		selected_invoices = frappe.parse_json(selected_invoices)
	selected_names = list(dict.fromkeys([name for name in (selected_invoices or []) if name]))
	if not selected_names:
		frappe.throw(
			_("Please select at least one saved (draft) Sales Invoice."),
			frappe.ValidationError,
		)

	if isinstance(existing_invoices, str):
		existing_invoices = frappe.parse_json(existing_invoices)
	existing_set = {name for name in (existing_invoices or []) if name}

	# Strict verification: throws frappe.ValidationError if any invoice is submitted/cancelled
	verified = validate_saved_sales_invoices(selected_names, company=company)

	invoices_to_add = []
	skipped_duplicates = []
	for name in selected_names:
		if name in existing_set:
			skipped_duplicates.append(name)
			continue
		inv = verified[name]
		invoices_to_add.append(
			{
				"sales_invoice": inv.name,
				"customer": inv.customer,
				"customer_name": inv.customer_name,
				"posting_date": inv.posting_date,
				"grand_total": inv.grand_total,
				"currency": inv.currency,
				"status": inv.status or "Draft",
			}
		)

	return {
		"invoices": invoices_to_add,
		"skipped_duplicates": skipped_duplicates,
	}

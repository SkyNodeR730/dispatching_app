from collections import defaultdict
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	cint,
	escape_html,
	flt,
	fmt_money,
	format_datetime,
	getdate,
	now_datetime,
	today,
)

from dispatching_app.api import (
	get_bin_stock_qty_map,
	get_saved_sales_invoices,
	validate_saved_sales_invoices,
)


class SalesInvoicePickList(Document):
	def onload(self):
		if self.docstatus == 0:
			self.refresh_stock_qty()
		self.set_onload("item_summary_html", self.get_item_summary_html())

	def on_update(self):
		if self.docstatus == 0:
			self._sync_picked_qty_to_draft_sales_invoices()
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

	def on_submit(self):
		self._sync_and_submit_related_sales_invoices()
		self.set_status(update=True)
		self.set_onload("item_summary_html", self.get_item_summary_html())

	def on_cancel(self):
		# Keep cancellation safe when related Sales Invoices were already submitted
		self.set_status(update=True)

	def _collect_related_invoice_names(self):
		names = []
		seen = set()
		for row in self.source_invoices or []:
			if row.sales_invoice and row.sales_invoice not in seen:
				seen.add(row.sales_invoice)
				names.append(row.sales_invoice)
		for row in self.items or []:
			if row.sales_invoice and row.sales_invoice not in seen:
				seen.add(row.sales_invoice)
				names.append(row.sales_invoice)
		return names

	def _collect_edits_by_invoice(self):
		edits_by_invoice = defaultdict(list)
		for row in self.items or []:
			refs = [
				r.strip()
				for r in (row.source_invoice_refs or row.sales_invoice or "").split(",")
				if r.strip()
			]
			if len(refs) > 1 and not row.sales_invoice_item:
				# Multi-invoice grouped row without a single invoice item reference
				continue
			inv_name = row.sales_invoice or (refs[0] if refs else None)
			if not inv_name:
				continue
			edits_by_invoice[inv_name].append(row)
		return edits_by_invoice

	@staticmethod
	def _find_target_invoice_item(inv, inv_items_by_name, pick_row):
		if pick_row.sales_invoice_item:
			found = inv_items_by_name.get(pick_row.sales_invoice_item)
			if found:
				return found
		if not pick_row.item_code:
			return None

		wh = pick_row.warehouse or ""
		uom = pick_row.uom or ""
		candidates = [
			d
			for d in (inv.items or [])
			if d.item_code == pick_row.item_code
			and (not wh or (d.warehouse or "") == wh)
			and (not uom or (d.uom or "") == uom)
		]
		if not candidates and wh:
			candidates = [
				d
				for d in (inv.items or [])
				if d.item_code == pick_row.item_code and (not uom or (d.uom or "") == uom)
			]
		return candidates[0] if len(candidates) == 1 else None

	def _apply_pick_rows_to_invoice(self, inv, pick_rows):
		if inv.docstatus != 0:
			frappe.throw(
				_("Only saved/draft Sales Invoices can be updated. {0} has docstatus = {1}.").format(
					frappe.bold(inv.name), inv.docstatus
				),
				frappe.ValidationError,
			)

		inv_items_by_name = {d.name: d for d in (inv.items or [])}
		items_to_remove = set()
		synced_rows = []
		removed_rows = []
		modified = False

		for pick_row in pick_rows or []:
			target_item = self._find_target_invoice_item(inv, inv_items_by_name, pick_row)
			if not target_item:
				continue

			picked_qty = flt(pick_row.picked_qty)
			if picked_qty == 0:
				items_to_remove.add(target_item.name)
				removed_rows.append(pick_row)
				modified = True
			else:
				if picked_qty != flt(target_item.qty):
					cf = flt(target_item.conversion_factor) or 1.0
					target_item.qty = picked_qty
					target_item.stock_qty = picked_qty * cf
					target_item.amount = picked_qty * flt(target_item.rate)
					modified = True
				synced_rows.append((pick_row, picked_qty, target_item.name))

		if items_to_remove:
			remaining = [d for d in (inv.items or []) if d.name not in items_to_remove]
			if not remaining:
				frappe.throw(
					_("Cannot remove all items from Sales Invoice {0}.").format(
						frappe.bold(inv.name)
					),
					frappe.ValidationError,
				)
			inv.set("items", remaining)
			for idx, d in enumerate(inv.items, start=1):
				d.idx = idx

		if modified:
			inv.check_permission("write")
			inv.run_method("calculate_taxes_and_totals")
			inv.save(ignore_permissions=False)

		return {
			"modified": modified,
			"synced_rows": synced_rows,
			"removed_rows": removed_rows,
		}

	def _apply_synced_pick_rows_to_self(self, synced_rows, removed_pick_row_names):
		for pick_row, synced_qty, sii_name in synced_rows or []:
			updates = {}
			if flt(pick_row.qty) != synced_qty:
				pick_row.qty = synced_qty
				updates["qty"] = synced_qty
			if cint(pick_row.picked) != 1:
				pick_row.picked = 1
				updates["picked"] = 1
			if not pick_row.sales_invoice_item and sii_name:
				pick_row.sales_invoice_item = sii_name
				updates["sales_invoice_item"] = sii_name
			if updates and pick_row.name:
				pick_row.db_set(updates, update_modified=False)

		if removed_pick_row_names:
			removed_set = set(removed_pick_row_names)
			frappe.db.delete(
				"Sales Invoice Pick List Item",
				{"name": ["in", list(removed_set)]},
			)
			remaining = [row for row in (self.items or []) if row.name not in removed_set]
			self.set("items", remaining)
			for idx, row in enumerate(self.items or [], start=1):
				if cint(row.idx) != idx:
					row.idx = idx
					if row.name:
						row.db_set("idx", idx, update_modified=False)

	def _sync_picked_qty_to_draft_sales_invoices(self):
		"""Immediately synchronize Picked Qty changes on Save to related Draft (docstatus = 0) Sales Invoices."""
		if self.docstatus != 0:
			return []

		edits_by_invoice = self._collect_edits_by_invoice()
		if not edits_by_invoice:
			return []

		invoice_names = list(edits_by_invoice.keys())
		validate_saved_sales_invoices(invoice_names, company=self.company)

		updated_invoices = []
		all_synced_rows = []
		removed_pick_row_names = []
		source_rows_by_inv = {
			r.sales_invoice: r for r in (self.source_invoices or []) if r.sales_invoice
		}

		savepoint = "sync_pick_list_draft_invoices"
		frappe.db.savepoint(savepoint)
		try:
			for inv_name in invoice_names:
				inv = frappe.get_doc("Sales Invoice", inv_name)
				result = self._apply_pick_rows_to_invoice(inv, edits_by_invoice[inv_name])
				all_synced_rows.extend(result["synced_rows"])
				removed_pick_row_names.extend(
					row.name for row in result["removed_rows"] if getattr(row, "name", None)
				)
				if result["modified"]:
					updated_invoices.append(inv.name)
					src_row = source_rows_by_inv.get(inv.name)
					if src_row:
						src_row.grand_total = inv.grand_total
						src_row.status = inv.status
						if src_row.name:
							src_row.db_set(
								{"grand_total": inv.grand_total, "status": inv.status},
								update_modified=False,
							)

			self._apply_synced_pick_rows_to_self(all_synced_rows, removed_pick_row_names)
			if updated_invoices or removed_pick_row_names or all_synced_rows:
				self.refresh_stock_qty()
			if updated_invoices:
				self.set_onload("synced_draft_invoices", updated_invoices)
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			raise

		return updated_invoices

	def _sync_and_submit_related_sales_invoices(self):
		"""Verify every related Sales Invoice is still Draft (docstatus = 0),
		run a final quantity sync safety check, and submit each invoice in a savepoint.
		"""
		invoice_names = self._collect_related_invoice_names()
		if not invoice_names:
			return []

		# Strictly enforce docstatus == 0 right before submission
		validate_saved_sales_invoices(invoice_names, company=self.company)
		edits_by_invoice = self._collect_edits_by_invoice()

		submitted = []
		all_synced_rows = []
		removed_pick_row_names = []
		savepoint = "submit_pick_list_sales_invoices"
		frappe.db.savepoint(savepoint)
		try:
			source_rows_by_inv = {
				r.sales_invoice: r for r in (self.source_invoices or []) if r.sales_invoice
			}
			for inv_name in invoice_names:
				inv = frappe.get_doc("Sales Invoice", inv_name)
				if inv.docstatus != 0:
					frappe.throw(
						_("Sales Invoice {0} is no longer in Draft status (docstatus = {1}).").format(
							frappe.bold(inv_name), inv.docstatus
						),
						frappe.ValidationError,
					)
				inv.check_permission("submit")

				result = self._apply_pick_rows_to_invoice(inv, edits_by_invoice.get(inv_name, []))
				all_synced_rows.extend(result["synced_rows"])
				removed_pick_row_names.extend(
					row.name for row in result["removed_rows"] if getattr(row, "name", None)
				)

				inv.submit()
				submitted.append(inv.name)

				src_row = source_rows_by_inv.get(inv.name)
				if src_row:
					src_row.grand_total = inv.grand_total
					src_row.status = inv.status
					if src_row.name:
						src_row.db_set(
							{"grand_total": inv.grand_total, "status": inv.status},
							update_modified=False,
						)

			self._apply_synced_pick_rows_to_self(all_synced_rows, removed_pick_row_names)
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			raise

		if submitted:
			self.add_comment(
				"Info",
				_("Auto-submitted Sales Invoice(s): {0}").format(", ".join(submitted)),
			)
		return submitted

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
		"""Build item rows from selected saved (docstatus = 0) Sales Invoices, ordered item-first."""
		source_names = [row.sales_invoice for row in (self.source_invoices or []) if row.sales_invoice]
		if not source_names:
			self.set("items", [])
			html = self.get_item_summary_html()
			self.set_onload("item_summary_html", html)
			return {"items": [], "item_summary_html": html}

		self.validate_source_invoices()
		fallback_wh = self._resolve_fallback_warehouse(default_warehouse)

		existing_state = {}
		for row in self.items or []:
			key = row.sales_invoice_item or (
				row.sales_invoice or "",
				row.item_code,
				row.warehouse or "",
				row.uom or "",
			)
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
				sii.serial_and_batch_bundle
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

		entries = []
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

			entries.append(
				{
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
					"source_invoice_refs": item.sales_invoice,
				}
			)

		sorted_entries = sorted(
			entries,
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
			state_key = entry["sales_invoice_item"] or (
				entry["sales_invoice"] or "",
				entry["item_code"],
				entry["warehouse"] or "",
				entry["uom"] or "",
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

	def auto_adjust_picked_qty_to_stock(self):
		"""Cap each row's picked_qty to max(0, stock_qty) while keeping docstatus = 0."""
		if self.docstatus != 0:
			frappe.throw(
				_("Only draft Pick Lists can auto-adjust Picked Qty."),
				frappe.ValidationError,
			)

		self.refresh_stock_qty()
		adjusted = 0
		for row in self.items or []:
			avail = max(0.0, flt(row.stock_qty))
			req = flt(row.qty)
			target_qty = min(req, avail)
			if flt(row.picked_qty) != target_qty:
				row.picked_qty = target_qty
				adjusted += 1
			row.picked = 1 if (req > 0 and flt(row.picked_qty) >= req) else 0

		html = self.get_item_summary_html()
		self.set_onload("item_summary_html", html)
		return {"adjusted": adjusted, "total": len(self.items or [])}

	def _get_related_invoice_driver_info(self, invoice_names):
		"""Safely fetch deduplicated Driver Name(s) and Mobile Number(s) from related
		non-cancelled Sales Invoices (and linked Delivery Notes / Drivers if present).
		"""
		empty = {
			"driver_names": [],
			"driver_mobiles": [],
			"driver_name": "",
			"driver_mobile": "",
		}
		if not invoice_names:
			return empty

		driver_name_candidates = ("driver_name", "custom_driver_name")
		driver_link_candidates = ("driver", "custom_driver")
		mobile_candidates = (
			"driver_mobile",
			"custom_driver_mobile",
			"mobile_no",
			"custom_mobile_no",
			"contact_mobile",
		)

		def _existing_fields(meta, candidates):
			return [f for f in candidates if meta.has_field(f)]

		def _first_val(row, fields):
			for f in fields:
				val = (row.get(f) or "").strip() if isinstance(row.get(f), str) else row.get(f)
				if val:
					return str(val).strip()
			return ""

		si_meta = frappe.get_meta("Sales Invoice")
		si_name_fields = _existing_fields(si_meta, driver_name_candidates)
		si_link_fields = _existing_fields(si_meta, driver_link_candidates)
		si_mobile_fields = _existing_fields(si_meta, mobile_candidates)
		si_fields = list(dict.fromkeys(["name", "docstatus"] + si_name_fields + si_link_fields + si_mobile_fields))

		allowed_docstatuses = [0, 1]
		si_rows = frappe.get_all(
			"Sales Invoice",
			filters={
				"name": ["in", invoice_names],
				"docstatus": ["in", allowed_docstatuses],
			},
			fields=si_fields,
		)
		si_by_name = {r.name: r for r in si_rows}

		# Fallback to linked non-cancelled Delivery Notes when SI lacks direct driver/mobile
		dn_by_invoice = defaultdict(list)
		dn_rows_by_name = {}
		dn_meta = frappe.get_meta("Delivery Note") if frappe.db.exists("DocType", "Delivery Note") else None
		dn_name_fields = _existing_fields(dn_meta, driver_name_candidates) if dn_meta else []
		dn_link_fields = _existing_fields(dn_meta, driver_link_candidates) if dn_meta else []
		dn_mobile_fields = _existing_fields(dn_meta, mobile_candidates) if dn_meta else []

		missing_on_si = [
			name
			for name in invoice_names
			if name in si_by_name
			and (
				not _first_val(si_by_name[name], si_name_fields)
				or not _first_val(si_by_name[name], si_mobile_fields)
			)
		]
		if missing_on_si and (dn_name_fields or dn_link_fields or dn_mobile_fields):
			sii_rows = frappe.get_all(
				"Sales Invoice Item",
				filters={
					"parent": ["in", missing_on_si],
					"parenttype": "Sales Invoice",
					"delivery_note": ["is", "set"],
				},
				fields=["parent", "delivery_note"],
				order_by="idx asc",
			)
			dn_names = []
			seen_dn = set()
			for r in sii_rows:
				if r.delivery_note:
					if r.delivery_note not in dn_by_invoice[r.parent]:
						dn_by_invoice[r.parent].append(r.delivery_note)
					if r.delivery_note not in seen_dn:
						seen_dn.add(r.delivery_note)
						dn_names.append(r.delivery_note)
			if dn_names:
				dn_fields = list(dict.fromkeys(["name", "docstatus"] + dn_name_fields + dn_link_fields + dn_mobile_fields))
				for dn in frappe.get_all(
					"Delivery Note",
					filters={
						"name": ["in", dn_names],
						"docstatus": ["in", allowed_docstatuses],
					},
					fields=dn_fields,
				):
					dn_rows_by_name[dn.name] = dn

		# Collect any Driver Link IDs to batch resolve full_name / cell_number / mobile_no
		driver_ids = []
		seen_drv = set()
		for inv_name in invoice_names:
			si_row = si_by_name.get(inv_name)
			if not si_row:
				continue
			drv = _first_val(si_row, si_link_fields)
			if drv and drv not in seen_drv:
				seen_drv.add(drv)
				driver_ids.append(drv)
			for dn_name in dn_by_invoice.get(inv_name, []):
				dn_row = dn_rows_by_name.get(dn_name)
				if dn_row:
					dn_drv = _first_val(dn_row, dn_link_fields)
					if dn_drv and dn_drv not in seen_drv:
						seen_drv.add(dn_drv)
						driver_ids.append(dn_drv)

		drivers_by_name = {}
		drv_name_fields = []
		drv_mobile_fields = []
		if driver_ids and frappe.db.exists("DocType", "Driver"):
			drv_meta = frappe.get_meta("Driver")
			drv_name_fields = _existing_fields(drv_meta, ("full_name", "driver_name"))
			drv_mobile_fields = _existing_fields(drv_meta, ("cell_number", "mobile_no", "phone"))
			drv_fields = list(dict.fromkeys(["name"] + drv_name_fields + drv_mobile_fields))
			for drv_row in frappe.get_all(
				"Driver",
				filters={"name": ["in", driver_ids]},
				fields=drv_fields,
			):
				drivers_by_name[drv_row.name] = drv_row

		driver_names = []
		driver_mobiles = []
		seen_names_ci = set()
		seen_mobiles_ci = set()

		def _add_unique(target_list, seen_ci, val):
			cleaned = (val or "").strip()
			if not cleaned:
				return
			key = cleaned.lower()
			if key not in seen_ci:
				seen_ci.add(key)
				target_list.append(cleaned)

		for inv_name in invoice_names:
			si_row = si_by_name.get(inv_name)
			if not si_row:
				continue

			d_name = _first_val(si_row, si_name_fields)
			d_mobile = _first_val(si_row, si_mobile_fields)
			d_link = _first_val(si_row, si_link_fields)

			if (not d_name or not d_mobile) and d_link and d_link in drivers_by_name:
				drv_doc = drivers_by_name[d_link]
				if not d_name:
					d_name = _first_val(drv_doc, drv_name_fields) or d_link
				if not d_mobile:
					d_mobile = _first_val(drv_doc, drv_mobile_fields)

			for dn_name in dn_by_invoice.get(inv_name, []):
				if d_name and d_mobile:
					break
				dn_row = dn_rows_by_name.get(dn_name)
				if not dn_row:
					continue
				if not d_name:
					d_name = _first_val(dn_row, dn_name_fields)
				if not d_mobile:
					d_mobile = _first_val(dn_row, dn_mobile_fields)
				dn_link = _first_val(dn_row, dn_link_fields)
				if (not d_name or not d_mobile) and dn_link and dn_link in drivers_by_name:
					drv_doc = drivers_by_name[dn_link]
					if not d_name:
						d_name = _first_val(drv_doc, drv_name_fields) or dn_link
					if not d_mobile:
						d_mobile = _first_val(drv_doc, drv_mobile_fields)

			if not d_name and d_link:
				d_name = d_link

			_add_unique(driver_names, seen_names_ci, d_name)
			_add_unique(driver_mobiles, seen_mobiles_ci, d_mobile)

		return {
			"driver_names": driver_names,
			"driver_mobiles": driver_mobiles,
			"driver_name": ", ".join(driver_names),
			"driver_mobile": ", ".join(driver_mobiles),
		}

	def get_bill_summary_rows(self, related_invoices=None, driver_info=None, generated_on=None):
		"""Return Bill Summary rows & totals for non-cancelled related Sales Invoices
		(strictly draft docstatus = 0 on draft Pick Lists, or [0, 1] when submitted).
		"""
		printed_on = generated_on or format_datetime(now_datetime(), "dd-MM-yyyy HH:mm:ss")
		allowed_docstatuses = [0, 1] if self.docstatus == 1 else [0]

		if related_invoices is None:
			ordered_inv_names = []
			seen_inv = set()
			for r in list(self.source_invoices or []) + list(self.items or []):
				if r.sales_invoice and r.sales_invoice not in seen_inv:
					seen_inv.add(r.sales_invoice)
					ordered_inv_names.append(r.sales_invoice)
			valid_set = set()
			if ordered_inv_names:
				for row in frappe.get_all(
					"Sales Invoice",
					filters={
						"name": ["in", ordered_inv_names],
						"docstatus": ["in", allowed_docstatuses],
					},
					fields=["name"],
				):
					valid_set.add(row.name)
			related_invoices = [name for name in ordered_inv_names if name in valid_set]

		if driver_info is None:
			driver_info = self._get_related_invoice_driver_info(related_invoices)

		company_currency = (
			frappe.get_cached_value("Company", self.company, "default_currency")
			if self.company
			else None
		) or frappe.defaults.get_global_default("currency")

		if not related_invoices:
			return {
				"rows": [],
				"total_invoices": 0,
				"total_invoice_stock_qty": 0.0,
				"total_bill_amount": 0.0,
				"currency": company_currency,
				"driver_name": driver_info.get("driver_name") or "",
				"driver_mobile": driver_info.get("driver_mobile") or "",
				"posting_date": self.posting_date,
				"printed_on": printed_on,
			}

		si_meta = frappe.get_meta("Sales Invoice")
		si_fields = ["name", "customer", "customer_name", "posting_date", "currency", "grand_total", "net_total"]
		if si_meta.has_field("rounded_total"):
			si_fields.append("rounded_total")
		if si_meta.has_field("disable_rounded_total"):
			si_fields.append("disable_rounded_total")

		inv_rows = frappe.get_all(
			"Sales Invoice",
			filters={
				"name": ["in", related_invoices],
				"docstatus": ["in", allowed_docstatuses],
			},
			fields=si_fields,
		)
		inv_by_name = {r.name: r for r in inv_rows}

		stock_qty_rows = frappe.db.sql(
			"""
			SELECT
				sii.parent AS sales_invoice,
				SUM(COALESCE(sii.stock_qty, sii.qty * COALESCE(NULLIF(sii.conversion_factor, 0), 1), sii.qty, 0)) AS invoice_stock_qty
			FROM `tabSales Invoice Item` sii
			INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
			WHERE si.name IN %(invoice_names)s
				AND si.docstatus IN %(allowed_docstatuses)s
			GROUP BY sii.parent
			""",
			{
				"invoice_names": tuple(related_invoices),
				"allowed_docstatuses": tuple(allowed_docstatuses),
			},
			as_dict=True,
		)
		stock_qty_by_inv = {r.sales_invoice: flt(r.invoice_stock_qty) for r in stock_qty_rows}

		rows = []
		currencies = []
		for inv_name in related_invoices:
			inv = inv_by_name.get(inv_name)
			if not inv:
				continue
			use_rounded = (
				not cint(inv.get("disable_rounded_total"))
				and flt(inv.get("rounded_total")) != 0
			)
			invoice_bill = flt(inv.get("rounded_total")) if use_rounded else flt(inv.get("grand_total"))
			inv_currency = inv.get("currency") or company_currency
			if inv_currency and inv_currency not in currencies:
				currencies.append(inv_currency)

			rows.append(
				{
					"sales_invoice": inv.name,
					"customer": inv.customer or "",
					"customer_name": inv.customer_name or inv.customer or "",
					"posting_date": inv.posting_date,
					"currency": inv_currency,
					"invoice_stock_qty": flt(stock_qty_by_inv.get(inv.name, 0.0)),
					"invoice_bill": invoice_bill,
				}
			)

		total_invoices = len(rows)
		total_invoice_stock_qty = sum(flt(r["invoice_stock_qty"]) for r in rows)
		total_bill_amount = sum(flt(r["invoice_bill"]) for r in rows)
		summary_currency = currencies[0] if len(currencies) == 1 else company_currency

		return {
			"rows": rows,
			"total_invoices": total_invoices,
			"total_invoice_stock_qty": total_invoice_stock_qty,
			"total_bill_amount": total_bill_amount,
			"currency": summary_currency,
			"driver_name": driver_info.get("driver_name") or "",
			"driver_mobile": driver_info.get("driver_mobile") or "",
			"posting_date": self.posting_date,
			"printed_on": printed_on,
		}

	def get_item_summary_rows(self):
		"""Aggregate items by item_code across loaded saved (docstatus = 0) Sales Invoices
		(or submitted invoices when this Pick List itself is already submitted).
		"""
		source_rows = self.source_invoices or []
		items = self.items or []
		generated_on = format_datetime(now_datetime(), "dd-MM-yyyy HH:mm:ss")

		ordered_inv_names = []
		seen_inv = set()
		for r in list(source_rows) + list(items):
			if r.sales_invoice and r.sales_invoice not in seen_inv:
				seen_inv.add(r.sales_invoice)
				ordered_inv_names.append(r.sales_invoice)

		allowed_docstatuses = [0, 1] if self.docstatus == 1 else [0]
		valid_invoices = set()
		draft_invoices = set()
		if ordered_inv_names:
			inv_rows = frappe.get_all(
				"Sales Invoice",
				filters={
					"name": ["in", ordered_inv_names],
					"docstatus": ["in", allowed_docstatuses],
				},
				fields=["name", "docstatus"],
			)
			for r in inv_rows:
				valid_invoices.add(r.name)
				if r.docstatus == 0:
					draft_invoices.add(r.name)

		related_invoices = [name for name in ordered_inv_names if name in valid_invoices]

		summary_map = {}
		item_codes = []
		for item in items:
			if not item.item_code:
				continue
			if item.sales_invoice and ordered_inv_names and item.sales_invoice not in valid_invoices:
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
		total_invoices = len(related_invoices) if ordered_inv_names else 0
		total_invoice_value = sum(
			flt(r.grand_total) for r in source_rows if not ordered_inv_names or r.sales_invoice in valid_invoices
		)
		driver_info = self._get_related_invoice_driver_info(related_invoices)
		bill_summary = self.get_bill_summary_rows(
			related_invoices=related_invoices,
			driver_info=driver_info,
			generated_on=generated_on,
		)

		return {
			"rows": sorted_rows,
			"total_stock_qty": total_stock_qty,
			"total_qty": total_qty,
			"total_picked_qty": total_picked_qty,
			"total_invoices": total_invoices,
			"total_invoice_value": total_invoice_value,
			"draft_invoices": sorted(draft_invoices),
			"related_invoices": related_invoices,
			"driver_names": driver_info["driver_names"],
			"driver_mobiles": driver_info["driver_mobiles"],
			"driver_name": driver_info["driver_name"],
			"driver_mobile": driver_info["driver_mobile"],
			"bill_summary": bill_summary,
			"generated_on": generated_on,
		}

	@frappe.whitelist()
	def get_item_summary_html(self):
		"""Render an HTML summary card and item-wise 6-column breakdown (with Sr# and Generated On)."""
		summary = self.get_item_summary_rows()
		rows = summary["rows"]
		total_invoices = summary["total_invoices"]
		total_stock_qty = summary["total_stock_qty"]
		total_qty = summary["total_qty"]
		total_picked = summary["total_picked_qty"]
		generated_on = summary["generated_on"]

		if not rows and not (self.source_invoices or []):
			return (
				'<div class="sipick-empty-state">'
				+ escape_html(_("Click Actions -> Get Saved Sales Invoices to load Draft Sales Invoices."))
				+ "</div>"
			)

		unique_items = len(rows)
		completion_pct = min(100.0, (total_picked / total_qty) * 100.0) if total_qty > 0 else 0.0

		rows_html = []
		for idx, r in enumerate(rows, start=1):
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
					<td class="text-muted">{idx}</td>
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
			else f'<tr><td colspan="6" class="text-center text-muted">{escape_html(_("No items built yet."))}</td></tr>'
		)
		progress_cls = "sipick-progress-bar is-complete" if completion_pct >= 100.0 else "sipick-progress-bar"

		return f"""
		<div class="sipick-summary-wrapper">
			<div class="sipick-summary-meta">
				<span><strong>{escape_html(_("Item Summary"))}</strong></span>
				<span class="text-muted">{escape_html(_("Generated On"))}: <strong>{escape_html(generated_on)}</strong></span>
			</div>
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
							<th style="width: 48px;">{escape_html(_("Sr#"))}</th>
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
							<td></td>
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


def _extract_print_head_and_body(full_html):
	"""Extract CSS/style tags from <head> and inner <body> contents of a Frappe print HTML."""
	head_match = re.search(r"<head[^>]*>(.*?)</head>", full_html, re.IGNORECASE | re.DOTALL)
	head_assets = ""
	if head_match:
		assets = re.findall(
			r"<(?:style|link)[^>]*>(?:.*?</style>)?",
			head_match.group(1),
			re.IGNORECASE | re.DOTALL,
		)
		head_assets = "\n".join(assets)

	body_match = re.search(r"<body[^>]*>(.*?)</body>", full_html, re.IGNORECASE | re.DOTALL)
	body = body_match.group(1) if body_match else full_html
	return head_assets, body


def build_combined_picklist_html(pick_list, invoice_print_format=None):
	"""Build combined print HTML: Item Summary of the Pick List first,
	followed by each related Sales Invoice starting on a new page.
	"""
	if not pick_list:
		frappe.throw(_("Sales Invoice Pick List is required."), frappe.ValidationError)

	pick_doc = frappe.get_doc("Sales Invoice Pick List", pick_list)
	pick_doc.check_permission("print")

	if pick_doc.docstatus == 2:
		frappe.throw(
			_("Cannot print a cancelled Sales Invoice Pick List."),
			frappe.ValidationError,
		)

	summary = pick_doc.get_item_summary_rows()
	related_invoices = summary["related_invoices"]
	if not related_invoices:
		frappe.throw(
			_("No valid related Sales Invoices found on Pick List {0}.").format(
				frappe.bold(pick_doc.name)
			),
			frappe.ValidationError,
		)

	pick_html = frappe.get_print(
		"Sales Invoice Pick List",
		pick_doc.name,
		print_format="Sales Invoice Pick List Standard",
		no_letterhead=0,
	)
	head_assets, pick_body = _extract_print_head_and_body(pick_html)

	invoice_sections = []
	for inv_name in related_invoices:
		frappe.has_permission("Sales Invoice", "print", doc=inv_name, throw=True)
		inv_docstatus = frappe.db.get_value("Sales Invoice", inv_name, "docstatus")
		if inv_docstatus == 2:
			frappe.throw(
				_("Cancelled Sales Invoice {0} cannot be printed.").format(frappe.bold(inv_name)),
				frappe.ValidationError,
			)
		if pick_doc.docstatus == 0 and inv_docstatus != 0:
			frappe.throw(
				_("Sales Invoice {0} is submitted. Draft Pick Lists can only include saved Draft Sales Invoices.").format(
					frappe.bold(inv_name)
				),
				frappe.ValidationError,
			)

		inv_html = frappe.get_print(
			"Sales Invoice",
			inv_name,
			print_format=invoice_print_format or None,
			no_letterhead=0,
		)
		inv_head, inv_body = _extract_print_head_and_body(inv_html)
		if not head_assets and inv_head:
			head_assets = inv_head
		invoice_sections.append(f'<div class="sipick-page-break">{inv_body}</div>')

	return f"""<!DOCTYPE html>
<html>
<head>
	<meta charset="utf-8" />
	<title>{escape_html(pick_doc.name)} - {escape_html(_("Summary & Sales Invoices"))}</title>
	{head_assets}
	<style>
		.sipick-page-break {{
			page-break-before: always;
			break-before: page;
			margin-top: 0;
			padding-top: 0;
		}}
		@media print {{
			.sipick-page-break {{
				page-break-before: always;
				break-before: page;
			}}
		}}
	</style>
</head>
<body>
	<div class="sipick-combined-summary">{pick_body}</div>
	{"".join(invoice_sections)}
</body>
</html>"""


@frappe.whitelist()
def get_combined_picklist_html(pick_list, invoice_print_format=None):
	"""Return combined print HTML: Final Item Summary first, then all related Sales Invoices."""
	return build_combined_picklist_html(pick_list, invoice_print_format=invoice_print_format)


@frappe.whitelist()
def get_combined_picklist_pdf(pick_list, invoice_print_format=None):
	"""Download combined PDF: Final Item Summary first, then all related Sales Invoices."""
	from frappe.utils.pdf import get_pdf

	html = build_combined_picklist_html(pick_list, invoice_print_format=invoice_print_format)
	pdf_bytes = get_pdf(html)
	frappe.local.response.filename = f"{pick_list}-dispatch-pack.pdf"
	frappe.local.response.filecontent = pdf_bytes
	frappe.local.response.type = "pdf"

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now_datetime

from dispatching_app.api import validate_saved_sales_invoices


class SavedInvoiceQtyEditor(Document):
	def validate(self):
		if not self.pick_list:
			frappe.throw(_("Pick List is required."), frappe.ValidationError)

		pick_doc = frappe.get_doc("Sales Invoice Pick List", self.pick_list)
		if pick_doc.docstatus == 2:
			frappe.throw(
				_("Linked Sales Invoice Pick List {0} is cancelled.").format(
					frappe.bold(self.pick_list)
				),
				frappe.ValidationError,
			)

		source_names = [r.sales_invoice for r in (pick_doc.source_invoices or []) if r.sales_invoice]
		row_invoices = [r.sales_invoice for r in (self.editor_rows or []) if r.sales_invoice]
		selected = [self.selected_invoice] if self.selected_invoice else []
		validate_saved_sales_invoices(
			source_names + row_invoices + selected,
			company=pick_doc.company,
		)

		if self.selected_invoice and source_names and self.selected_invoice not in source_names:
			frappe.throw(
				_("Sales Invoice {0} is not linked to Pick List {1}.").format(
					frappe.bold(self.selected_invoice), frappe.bold(self.pick_list)
				),
				frappe.ValidationError,
			)

		for row in self.editor_rows or []:
			if flt(row.new_qty) < 0:
				frappe.throw(
					_("Row #{0}: New Qty for item {1} cannot be negative.").format(
						row.idx, frappe.bold(row.item_code)
					),
					frappe.ValidationError,
				)
			row.qty_diff = flt(row.new_qty) - flt(row.current_qty)
			row.amount = flt(row.new_qty) * flt(row.rate)

	@frappe.whitelist()
	def load_invoice_items(self, customer=None, selected_invoice=None, search_item=None):
		"""Load item rows strictly from saved (docstatus = 0) Sales Invoices linked to pick_list."""
		if not self.pick_list:
			frappe.throw(_("Pick List is required."), frappe.ValidationError)

		pick_doc = frappe.get_doc("Sales Invoice Pick List", self.pick_list)
		if pick_doc.docstatus == 2:
			frappe.throw(
				_("Linked Sales Invoice Pick List {0} is cancelled.").format(
					frappe.bold(self.pick_list)
				),
				frappe.ValidationError,
			)

		source_names = [r.sales_invoice for r in (pick_doc.source_invoices or []) if r.sales_invoice]
		if not source_names:
			self.set("editor_rows", [])
			return []

		validate_saved_sales_invoices(source_names, company=pick_doc.company)

		eff_customer = customer if customer is not None else self.customer
		eff_invoice = selected_invoice if selected_invoice is not None else self.selected_invoice
		eff_search = search_item if search_item is not None else self.search_item

		if eff_invoice:
			validate_saved_sales_invoices([eff_invoice], company=pick_doc.company)
			if eff_invoice not in source_names:
				frappe.throw(
					_("Sales Invoice {0} is not part of Pick List {1}.").format(
						frappe.bold(eff_invoice), frappe.bold(self.pick_list)
					),
					frappe.ValidationError,
				)
			target_invoices = [eff_invoice]
		else:
			target_invoices = source_names

		conditions = [
			"si.name IN %(invoice_names)s",
			"si.docstatus = 0",
		]
		params = {"invoice_names": tuple(target_invoices)}

		if eff_customer:
			conditions.append("si.customer = %(customer)s")
			params["customer"] = eff_customer

		if eff_search and eff_search.strip():
			conditions.append(
				"(LOWER(sii.item_code) LIKE %(search)s OR LOWER(sii.item_name) LIKE %(search)s)"
			)
			params["search"] = f"%{eff_search.strip().lower()}%"

		where_clause = " AND ".join(conditions)
		rows = frappe.db.sql(
			f"""
			SELECT
				si.name AS sales_invoice,
				si.customer,
				si.customer_name,
				sii.name AS sales_invoice_item,
				sii.item_code,
				sii.item_name,
				sii.uom,
				sii.qty AS current_qty,
				sii.rate
			FROM `tabSales Invoice Item` sii
			INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
			WHERE {where_clause}
			ORDER BY si.name ASC, sii.idx ASC
			""",
			params,
			as_dict=True,
		)

		self.set("editor_rows", [])
		result = []
		for r in rows:
			qty = flt(r.current_qty)
			rate = flt(r.rate)
			child = self.append(
				"editor_rows",
				{
					"sales_invoice": r.sales_invoice,
					"customer": r.customer,
					"customer_name": r.customer_name,
					"sales_invoice_item": r.sales_invoice_item,
					"item_code": r.item_code,
					"item_name": r.item_name,
					"uom": r.uom,
					"current_qty": qty,
					"new_qty": qty,
					"qty_diff": 0.0,
					"rate": rate,
					"amount": qty * rate,
				},
			)
			result.append(child.as_dict())

		return result


@frappe.whitelist()
def apply_qty_changes(docname):
	"""Apply quantity edits to saved (docstatus = 0) Sales Invoices in a DB transaction
	and refresh the linked Sales Invoice Pick List items & HTML summary.
	"""
	if not docname:
		frappe.throw(_("Saved Invoice Qty Editor document name is required."), frappe.ValidationError)

	editor = frappe.get_doc("Saved Invoice Qty Editor", docname)
	editor.check_permission("write")

	if not editor.pick_list:
		frappe.throw(_("Pick List is required."), frappe.ValidationError)

	pick_list = frappe.get_doc("Sales Invoice Pick List", editor.pick_list)
	if pick_list.docstatus == 2:
		frappe.throw(
			_("Linked Sales Invoice Pick List {0} is cancelled and cannot be updated.").format(
				frappe.bold(pick_list.name)
			),
			frappe.ValidationError,
		)

	source_names = [r.sales_invoice for r in (pick_list.source_invoices or []) if r.sales_invoice]
	editor_invoices = [r.sales_invoice for r in (editor.editor_rows or []) if r.sales_invoice]
	selected = [editor.selected_invoice] if editor.selected_invoice else []

	# Strict re-verification: every referenced Sales Invoice must still be draft (docstatus = 0)
	validate_saved_sales_invoices(
		source_names + editor_invoices + selected,
		company=pick_list.company,
	)

	changes_by_invoice = defaultdict(list)
	for row in editor.editor_rows or []:
		if flt(row.new_qty) < 0:
			frappe.throw(
				_("Row #{0}: New Qty for item {1} cannot be negative.").format(
					row.idx, frappe.bold(row.item_code)
				),
				frappe.ValidationError,
			)
		if flt(row.new_qty) != flt(row.current_qty):
			changes_by_invoice[row.sales_invoice].append(row)

	if not changes_by_invoice:
		return {
			"updated_invoices": [],
			"changes": [],
			"pick_list": pick_list.name,
			"item_summary_html": pick_list.get_item_summary_html(),
			"message": _("No quantity changes to apply."),
		}

	change_records = []
	savepoint = "apply_saved_invoice_qty_changes"
	frappe.db.savepoint(savepoint)

	try:
		for inv_name, edited_rows in changes_by_invoice.items():
			invoice = frappe.get_doc("Sales Invoice", inv_name)
			if invoice.docstatus == 1:
				frappe.throw(
					_("Sales Invoice {0} is submitted. Submitted Sales Invoices cannot be edited or included.").format(
						frappe.bold(inv_name)
					),
					frappe.ValidationError,
				)
			if invoice.docstatus != 0:
				frappe.throw(
					_("Sales Invoice {0} is not in Draft status (docstatus = {1}) and cannot be edited.").format(
						frappe.bold(inv_name), invoice.docstatus
					),
					frappe.ValidationError,
				)
			invoice.check_permission("write")

			items_by_name = {item.name: item for item in (invoice.items or [])}
			items_to_remove = set()
			inv_log_lines = []

			for edit_row in edited_rows:
				target_item = items_by_name.get(edit_row.sales_invoice_item)
				if not target_item:
					# Fallback match if row name changed
					for candidate in invoice.items or []:
						if candidate.item_code == edit_row.item_code and (
							not edit_row.uom or candidate.uom == edit_row.uom
						):
							target_item = candidate
							break

				if not target_item:
					frappe.throw(
						_("Item {0} (row {1}) was not found on Sales Invoice {2}.").format(
							frappe.bold(edit_row.item_code),
							edit_row.sales_invoice_item or "-",
							frappe.bold(inv_name),
						),
						frappe.ValidationError,
					)

				old_qty = flt(target_item.qty)
				new_qty = flt(edit_row.new_qty)

				if new_qty == 0:
					items_to_remove.add(target_item.name)
					action = "removed"
				else:
					cf = flt(target_item.conversion_factor) or 1.0
					target_item.qty = new_qty
					target_item.stock_qty = new_qty * cf
					action = "updated"

				change_records.append(
					{
						"sales_invoice": inv_name,
						"customer": invoice.customer,
						"item_code": target_item.item_code,
						"item_name": target_item.item_name,
						"old_qty": old_qty,
						"new_qty": new_qty,
						"action": action,
					}
				)
				inv_log_lines.append(
					f"{target_item.item_code}: {old_qty:g} -> {new_qty:g} ({action})"
				)

			if items_to_remove:
				remaining_items = [
					item for item in invoice.items if item.name not in items_to_remove
				]
				if not remaining_items:
					frappe.throw(
						_("Cannot remove all items from Sales Invoice {0}. Cancel or delete the invoice instead.").format(
							frappe.bold(inv_name)
						),
						frappe.ValidationError,
					)
				invoice.set("items", remaining_items)
				for idx, item in enumerate(invoice.items, start=1):
					item.idx = idx

			invoice.run_method("calculate_taxes_and_totals")
			invoice.save()
			invoice.add_comment(
				"Info",
				_("Quantities updated from Saved Invoice Qty Editor {0}: {1}").format(
					frappe.bold(editor.name), "; ".join(inv_log_lines)
				),
			)

		# Refresh items and item_summary_html on the linked Sales Invoice Pick List
		pick_list.reload()
		pick_list.build_items_summary()
		if pick_list.docstatus == 1:
			pick_list.flags.ignore_validate_update_after_submit = True
			pick_list.save()
			pick_list.set_status(update=True)
		else:
			pick_list.save()

		# Refresh editor rows and audit fields
		editor.load_invoice_items()
		editor.last_applied_on = now_datetime()
		log_entries = [
			f"[{c['sales_invoice']}] {c['item_code']}: {c['old_qty']:g} -> {c['new_qty']:g} ({c['action']})"
			for c in change_records
		]
		editor.change_log = "\n".join(log_entries)
		editor.save()
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise

	return {
		"updated_invoices": list(changes_by_invoice.keys()),
		"changes": change_records,
		"pick_list": pick_list.name,
		"item_summary_html": pick_list.get_item_summary_html(),
		"message": _("Updated {0} saved Sales Invoice(s) and refreshed Pick List {1}.").format(
			len(changes_by_invoice), pick_list.name
		),
	}

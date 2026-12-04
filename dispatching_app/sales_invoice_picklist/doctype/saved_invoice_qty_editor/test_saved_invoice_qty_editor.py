import frappe
from frappe.tests.utils import FrappeTestCase

from dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list import (
	create_qty_editor,
)
from dispatching_app.sales_invoice_picklist.doctype.saved_invoice_qty_editor.saved_invoice_qty_editor import (
	apply_qty_changes,
)


class TestSavedInvoiceQtyEditor(FrappeTestCase):
	def _make_draft_sales_invoice(self, qty1=5, qty2=2):
		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": "_Test Customer",
				"company": "_Test Company",
				"currency": "INR",
				"conversion_rate": 1,
				"selling_price_list": "_Test Price List",
				"price_list_currency": "INR",
				"plc_conversion_rate": 1,
				"items": [
					{
						"item_code": "_Test Item",
						"qty": qty1,
						"rate": 100,
						"warehouse": "_Test Warehouse - _TC",
					},
					{
						"item_code": "_Test Item 2",
						"qty": qty2,
						"rate": 50,
						"warehouse": "_Test Warehouse - _TC",
					},
				],
			}
		)
		si.insert()
		return si

	def test_apply_qty_changes_updates_draft_invoice_and_refreshes_pick_list(self):
		si = self._make_draft_sales_invoice(qty1=5, qty2=2)
		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [{"sales_invoice": si.name}],
			}
		)
		pick.build_items_summary()
		pick.insert()

		editor_name = create_qty_editor(pick.name)
		editor = frappe.get_doc("Saved Invoice Qty Editor", editor_name)
		self.assertEqual(len(editor.editor_rows), 2)

		editor.editor_rows[0].new_qty = 8
		editor.editor_rows[1].new_qty = 0
		editor.save()

		res = apply_qty_changes(editor.name)
		self.assertIn(si.name, res["updated_invoices"])

		si.reload()
		self.assertEqual(len(si.items), 1)
		self.assertEqual(si.items[0].qty, 8)
		self.assertEqual(si.grand_total, 800)

		pick.reload()
		self.assertEqual(len(pick.items), 1)
		self.assertEqual(pick.items[0].qty, 8)

	def test_apply_qty_changes_rejects_submitted_invoice(self):
		si = self._make_draft_sales_invoice(qty1=5, qty2=2)
		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [{"sales_invoice": si.name}],
			}
		)
		pick.build_items_summary()
		pick.insert()

		editor_name = create_qty_editor(pick.name)
		editor = frappe.get_doc("Saved Invoice Qty Editor", editor_name)
		editor.editor_rows[0].new_qty = 3
		editor.save()

		# Simulate invoice getting submitted before apply_qty_changes runs
		si.submit()

		with self.assertRaises(frappe.ValidationError):
			apply_qty_changes(editor.name)

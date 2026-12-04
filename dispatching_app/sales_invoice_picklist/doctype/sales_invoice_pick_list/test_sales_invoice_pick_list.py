import frappe
from frappe.tests.utils import FrappeTestCase


class TestSalesInvoicePickList(FrappeTestCase):
	def _make_draft_sales_invoice(self, customer="_Test Customer", qty=5):
		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": customer,
				"company": "_Test Company",
				"currency": "INR",
				"conversion_rate": 1,
				"selling_price_list": "_Test Price List",
				"price_list_currency": "INR",
				"plc_conversion_rate": 1,
				"items": [
					{
						"item_code": "_Test Item",
						"qty": qty,
						"rate": 100,
						"warehouse": "_Test Warehouse - _TC",
					}
				],
			}
		)
		si.insert()
		return si

	def test_build_items_summary_groups_draft_invoices(self):
		si1 = self._make_draft_sales_invoice(qty=3)
		si2 = self._make_draft_sales_invoice(qty=4)

		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"group_same_items": 1,
				"source_invoices": [
					{"sales_invoice": si1.name},
					{"sales_invoice": si2.name},
				],
			}
		)
		result = pick.build_items_summary()
		self.assertEqual(len(pick.items), 1)
		self.assertEqual(pick.items[0].qty, 7)
		self.assertIn("_Test Item", result["item_summary_html"])
		pick.insert()
		self.assertEqual(pick.status, "Draft")

	def test_rejects_submitted_sales_invoice(self):
		si = self._make_draft_sales_invoice(qty=2)
		si.submit()

		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [{"sales_invoice": si.name}],
			}
		)
		with self.assertRaises(frappe.ValidationError):
			pick.insert()

	def test_scan_barcode_and_submit_status_transitions(self):
		si = self._make_draft_sales_invoice(qty=2)
		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [{"sales_invoice": si.name}],
			}
		)
		pick.build_items_summary()
		pick.insert()

		pick.scan_barcode_item("_Test Item")
		self.assertEqual(pick.items[0].picked_qty, 1)
		self.assertEqual(pick.items[0].picked, 1)
		pick.save()
		pick.submit()
		self.assertEqual(pick.status, "Open")

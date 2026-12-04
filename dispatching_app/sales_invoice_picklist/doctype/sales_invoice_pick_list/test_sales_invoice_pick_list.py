import frappe
from frappe.tests.utils import FrappeTestCase

from dispatching_app.api import (
	get_draft_invoice_field_suggestions,
	get_sales_invoice_filter_fields,
)
from dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list import (
	add_selected_invoices_to_pick_list,
	append_invoice_to_pick_list,
	get_combined_picklist_html,
	get_draft_sales_invoices,
	make_sales_invoice_pick_list,
)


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

	def test_build_items_summary_loads_draft_invoices_item_first(self):
		si1 = self._make_draft_sales_invoice(qty=3)
		si2 = self._make_draft_sales_invoice(qty=4)

		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [
					{"sales_invoice": si1.name},
					{"sales_invoice": si2.name},
				],
			}
		)
		result = pick.build_items_summary()
		self.assertEqual(len(pick.items), 2)
		self.assertEqual([r.sales_invoice for r in pick.items], [si1.name, si2.name])
		self.assertEqual(sum(r.qty for r in pick.items), 7)
		self.assertEqual(sum(r.picked_qty for r in pick.items), 7)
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

	def test_auto_adjust_picked_qty_to_stock_and_submit(self):
		from unittest.mock import patch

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
						"qty": 5,
						"rate": 100,
						"warehouse": "_Test Warehouse - _TC",
					},
					{
						"item_code": "_Test Item 2",
						"qty": 4,
						"rate": 50,
						"warehouse": "_Test Warehouse - _TC",
					},
				],
			}
		)
		si.insert()

		si_extra = self._make_draft_sales_invoice(qty=2)
		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [
					{"sales_invoice": si.name},
					{"sales_invoice": si_extra.name},
				],
			}
		)
		pick.build_items_summary()
		pick.insert()

		# Simulate avail < req (3 < 5), avail <= 0 (-2 -> 0), and avail >= req (10 >= 2)
		stock_overrides = {
			(si.name, "_Test Item"): 3,
			(si.name, "_Test Item 2"): -2,
			(si_extra.name, "_Test Item"): 10,
		}
		for row in pick.items:
			row.stock_qty = stock_overrides[(row.sales_invoice, row.item_code)]

		with patch.object(pick, "refresh_stock_qty"):
			res = pick.auto_adjust_picked_qty_to_stock()

		self.assertEqual(res["adjusted"], 2)
		by_pair = {(r.sales_invoice, r.item_code): r for r in pick.items}
		self.assertEqual(by_pair[(si.name, "_Test Item")].picked_qty, 3)
		self.assertEqual(by_pair[(si.name, "_Test Item 2")].picked_qty, 0)
		self.assertEqual(by_pair[(si_extra.name, "_Test Item")].picked_qty, 2)

		# Save immediately syncs updated qty & zero-removal to Draft Sales Invoices, Submit completes
		pick.save()
		si.reload()
		si_extra.reload()
		self.assertEqual(si.docstatus, 0)
		self.assertEqual([(d.item_code, d.qty) for d in si.items], [("_Test Item", 3)])
		self.assertEqual(si_extra.items[0].qty, 2)

		pick.submit()
		self.assertEqual(pick.status, "Completed")
		si.reload()
		si_extra.reload()
		self.assertEqual(si.docstatus, 1)
		self.assertEqual(si_extra.docstatus, 1)

	def test_dialog_draft_invoice_helpers(self):
		si_draft = self._make_draft_sales_invoice(qty=2)
		si_submitted = self._make_draft_sales_invoice(qty=3)
		si_submitted.submit()

		rows = get_draft_sales_invoices(company="_Test Company")
		names = [r["name"] for r in rows]
		self.assertIn(si_draft.name, names)
		self.assertNotIn(si_submitted.name, names)

		res = add_selected_invoices_to_pick_list(
			company="_Test Company",
			selected_invoices=[si_draft.name],
			existing_invoices=[],
		)
		self.assertEqual(len(res["invoices"]), 1)
		self.assertEqual(res["invoices"][0]["sales_invoice"], si_draft.name)

		with self.assertRaises(frappe.ValidationError):
			add_selected_invoices_to_pick_list(
				company="_Test Company",
				selected_invoices=[si_submitted.name],
			)

	def test_dynamic_filters_and_sales_invoice_create_button_apis(self):
		filter_fields = get_sales_invoice_filter_fields()
		fieldnames = [f["fieldname"] for f in filter_fields]
		for expected_fn in (
			"name",
			"customer",
			"customer_name",
			"posting_date",
			"due_date",
			"company",
			"territory",
			"sales_partner",
			"set_warehouse",
			"grand_total",
			"total_qty",
			"po_no",
			"currency",
			"selling_price_list",
			"update_stock",
			"remarks",
		):
			self.assertIn(expected_fn, fieldnames)
		self.assertNotIn("docstatus", fieldnames)
		self.assertNotIn("status", fieldnames)
		self.assertNotIn("items", fieldnames)
		self.assertNotIn("taxes", fieldnames)

		si_small = self._make_draft_sales_invoice(qty=1)
		si_large = self._make_draft_sales_invoice(qty=10)
		si_sub = self._make_draft_sales_invoice(qty=10)
		si_sub.submit()

		filtered = get_draft_sales_invoices(
			company="_Test Company",
			dynamic_filters=[
				{"fieldname": "total_qty", "operator": "between", "value": ["5", "15"]},
				{"fieldname": "grand_total", "operator": ">=", "value": "500"},
				{"fieldname": "update_stock", "operator": "=", "value": "0"},
				{"fieldname": "name", "operator": "like", "value": si_large.name[:6]},
			],
		)
		names = [r["name"] for r in filtered]
		self.assertIn(si_large.name, names)
		self.assertNotIn(si_small.name, names)
		self.assertNotIn(si_sub.name, names)

		with self.assertRaises(frappe.ValidationError):
			get_draft_sales_invoices(
				company="_Test Company",
				dynamic_filters=[{"fieldname": "docstatus", "operator": "=", "value": "1"}],
			)

		with self.assertRaises(frappe.ValidationError):
			get_draft_sales_invoices(
				company="_Test Company",
				dynamic_filters=[{"fieldname": "status", "operator": "=", "value": "Submitted"}],
			)

		name_suggestions = get_draft_invoice_field_suggestions(
			"name",
			txt=si_large.name[:6],
			company="_Test Company",
		)
		suggested_names = [s["value"] for s in name_suggestions]
		self.assertIn(si_large.name, suggested_names)
		self.assertNotIn(si_sub.name, suggested_names)

		cust_suggestions = get_draft_invoice_field_suggestions(
			"customer_name",
			txt="",
			company="_Test Company",
		)
		self.assertTrue(len(cust_suggestions) >= 1)
		self.assertEqual(len(cust_suggestions), len({s["value"].lower() for s in cust_suggestions}))

		with self.assertRaises(frappe.ValidationError):
			get_draft_invoice_field_suggestions("docstatus", company="_Test Company")

		pick_dict = make_sales_invoice_pick_list(si_small.name)
		self.assertEqual(pick_dict["source_invoices"][0]["sales_invoice"], si_small.name)
		pick_doc = frappe.get_doc(pick_dict)
		pick_doc.insert()

		res = append_invoice_to_pick_list(si_large.name, pick_doc.name)
		self.assertFalse(res["already_present"])
		pick_doc.reload()
		self.assertEqual(len(pick_doc.source_invoices), 2)

		with self.assertRaises(frappe.ValidationError):
			make_sales_invoice_pick_list(si_sub.name)

		with self.assertRaises(frappe.ValidationError):
			append_invoice_to_pick_list(si_sub.name, pick_doc.name)

	def test_ungrouped_items_include_invoice_and_customer_and_preserve_picked_qty(self):
		si1 = self._make_draft_sales_invoice(qty=4)
		si2 = self._make_draft_sales_invoice(qty=6)

		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [
					{"sales_invoice": si1.name},
					{"sales_invoice": si2.name},
				],
			}
		)
		res = pick.build_items_summary()
		self.assertEqual(len(pick.items), 2)
		self.assertEqual(pick.items[0].sales_invoice, si1.name)
		self.assertEqual(pick.items[1].sales_invoice, si2.name)
		self.assertTrue(pick.items[0].customer_name)
		self.assertNotIn("name", res["items"][0])
		self.assertNotIn("doctype", res["items"][0])

		pick.items[0].picked_qty = 2
		pick.insert()
		pick.reload()
		si1.reload()
		self.assertEqual(si1.docstatus, 0)
		self.assertEqual(si1.items[0].qty, 2)
		self.assertEqual(pick.items[0].qty, 2)
		self.assertEqual(pick.items[0].picked_qty, 2)
		self.assertEqual(pick.items[1].picked_qty, 6)

	def test_item_first_sorting_groups_same_item_across_draft_invoices(self):
		def _make_multi_item_si(qty1, qty2):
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
							"item_code": "_Test Item 2",
							"qty": qty2,
							"rate": 50,
							"warehouse": "_Test Warehouse - _TC",
						},
						{
							"item_code": "_Test Item",
							"qty": qty1,
							"rate": 100,
							"warehouse": "_Test Warehouse - _TC",
						},
					],
				}
			)
			si.insert()
			return si

		si1 = _make_multi_item_si(2, 3)
		si2 = _make_multi_item_si(4, 5)

		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [
					{"sales_invoice": si1.name},
					{"sales_invoice": si2.name},
				],
			}
		)
		pick.build_items_summary()
		self.assertEqual(
			[row.item_code for row in pick.items],
			["_Test Item", "_Test Item", "_Test Item 2", "_Test Item 2"],
		)
		self.assertEqual([row.sales_invoice for row in pick.items[:2]], [si1.name, si2.name])
		self.assertTrue(all(row.item_name for row in pick.items))
		self.assertTrue(all(row.customer_name for row in pick.items))

		# Verify item-wise summary aggregation, stock_qty, and highlighting
		pick.items[0].picked_qty = 1  # _Test Item: total qty=6, total picked=5
		summary = pick.get_item_summary_rows()
		self.assertEqual(len(summary["rows"]), 2)
		self.assertEqual(summary["rows"][0]["item_code"], "_Test Item")
		self.assertIn("stock_qty", summary["rows"][0])
		self.assertIn("total_stock_qty", summary)
		self.assertEqual(summary["rows"][0]["qty"], 6)
		self.assertEqual(summary["rows"][0]["picked_qty"], 5)
		self.assertEqual(summary["total_qty"], 14)
		self.assertEqual(summary["total_picked_qty"], 13)
		self.assertEqual(summary["draft_invoices"], sorted([si1.name, si2.name]))
		self.assertEqual(summary["related_invoices"], [si1.name, si2.name])
		self.assertIn("driver_name", summary)
		self.assertIn("driver_mobile", summary)
		self.assertIsInstance(summary["driver_names"], list)
		self.assertIsInstance(summary["driver_mobiles"], list)

		bill = summary["bill_summary"]
		self.assertEqual(bill["total_invoices"], 2)
		self.assertEqual([r["sales_invoice"] for r in bill["rows"]], [si1.name, si2.name])
		self.assertEqual(bill["total_invoice_stock_qty"], 14)
		self.assertEqual(bill["total_bill_amount"], si1.grand_total + si2.grand_total)
		self.assertIn("driver_name", bill)
		self.assertIn("driver_mobile", bill)
		self.assertIn("posting_date", bill)
		self.assertTrue(bill["printed_on"])

		html = pick.get_item_summary_html()
		for expected_header in (
			"Sr#",
			"Generated On",
			"Item Code",
			"Item Name",
			"Stock Qty",
			"Qty",
			"Picked Qty",
			"Total",
			"sipick-summary-row-",
		):
			self.assertIn(expected_header, html)

	def test_on_submit_syncs_picked_qty_auto_submits_and_combined_print(self):
		si = self._make_draft_sales_invoice(qty=5)
		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [{"sales_invoice": si.name}],
			}
		)
		pick.build_items_summary()
		pick.items[0].picked_qty = 3
		pick.insert()

		si.reload()
		self.assertEqual(si.docstatus, 0)
		self.assertEqual(si.items[0].qty, 3)
		self.assertEqual(pick.items[0].qty, 3)

		pick.submit()

		si.reload()
		self.assertEqual(si.docstatus, 1)
		self.assertEqual(si.items[0].qty, 3)
		self.assertEqual(si.grand_total, 300)

		combined_html = get_combined_picklist_html(pick.name)
		for expected_text in (
			"Sr#",
			"Generated On",
			"Bill Summary",
			"Driver Mobile Number",
			"Print Date & Time",
			"Invoice Stock Qty",
			"Invoice Bill",
			"Total Invoices",
			"Total Stock in Invoices",
			"Total Amount",
			"sipick-page-break",
			si.name,
		):
			self.assertIn(expected_text, combined_html)

		# Cancelling pick list stays safe even after invoice is submitted
		pick.cancel()
		self.assertEqual(pick.status, "Cancelled")

	def test_on_update_syncs_picked_qty_and_zero_removal_to_draft_invoices(self):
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
						"qty": 5,
						"rate": 100,
						"warehouse": "_Test Warehouse - _TC",
					},
					{
						"item_code": "_Test Item 2",
						"qty": 4,
						"rate": 50,
						"warehouse": "_Test Warehouse - _TC",
					},
				],
			}
		)
		si.insert()

		pick = frappe.get_doc(
			{
				"doctype": "Sales Invoice Pick List",
				"company": "_Test Company",
				"source_invoices": [{"sales_invoice": si.name}],
			}
		)
		pick.build_items_summary()
		pick.insert()

		# 1. Updating picked_qty > 0 and saving immediately updates draft Sales Invoice and Pick List qty
		for row in pick.items:
			if row.item_code == "_Test Item":
				row.picked_qty = 2
		pick.save()

		si.reload()
		pick.reload()
		self.assertEqual(si.docstatus, 0)
		item1 = next(d for d in si.items if d.item_code == "_Test Item")
		self.assertEqual(item1.qty, 2)
		self.assertEqual(item1.amount, 200)
		self.assertEqual(si.grand_total, 400)
		pick_row1 = next(r for r in pick.items if r.item_code == "_Test Item")
		self.assertEqual(pick_row1.qty, 2)
		self.assertEqual(pick.source_invoices[0].grand_total, 400)

		# 2. Setting picked_qty = 0 on one of multiple items removes it from draft Sales Invoice and Pick List
		for row in pick.items:
			if row.item_code == "_Test Item 2":
				row.picked_qty = 0
		pick.save()

		si.reload()
		pick.reload()
		self.assertEqual([d.item_code for d in si.items], ["_Test Item"])
		self.assertEqual([r.item_code for r in pick.items], ["_Test Item"])
		self.assertEqual(si.grand_total, 200)

		# 3. Setting picked_qty = 0 on the last remaining item raises ValidationError
		pick.items[0].picked_qty = 0
		with self.assertRaises(frappe.ValidationError):
			pick.save()

		# 4. Submitting the Sales Invoice externally prevents saving updates against it
		pick.reload()
		si.reload()
		si.submit()
		pick.items[0].picked_qty = 1
		with self.assertRaises(frappe.ValidationError):
			pick.save()

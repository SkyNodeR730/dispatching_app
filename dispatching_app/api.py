import frappe
from frappe import _


def validate_saved_sales_invoices(invoice_names, company=None):
	"""Verify that every Sales Invoice exists, is strictly in draft (docstatus = 0),
	and optionally belongs to the specified company.

	Raises frappe.ValidationError if any invoice is submitted (docstatus = 1),
	cancelled (docstatus = 2), missing, or from another company.
	"""
	names = list(dict.fromkeys([name for name in (invoice_names or []) if name]))
	if not names:
		return {}

	rows = frappe.get_all(
		"Sales Invoice",
		filters={"name": ["in", names]},
		fields=[
			"name",
			"docstatus",
			"company",
			"customer",
			"customer_name",
			"posting_date",
			"grand_total",
			"currency",
			"status",
		],
	)
	by_name = {row.name: row for row in rows}

	for name in names:
		inv = by_name.get(name)
		if not inv:
			frappe.throw(
				_("Sales Invoice {0} does not exist.").format(frappe.bold(name)),
				frappe.ValidationError,
			)
		if inv.docstatus == 1:
			frappe.throw(
				_("Sales Invoice {0} is submitted. Submitted Sales Invoices cannot be edited or included.").format(
					frappe.bold(name)
				),
				frappe.ValidationError,
			)
		if inv.docstatus == 2:
			frappe.throw(
				_("Sales Invoice {0} is cancelled. Cancelled Sales Invoices cannot be edited or included.").format(
					frappe.bold(name)
				),
				frappe.ValidationError,
			)
		if inv.docstatus != 0:
			frappe.throw(
				_("Sales Invoice {0} is not a saved draft invoice (docstatus = {1}).").format(
					frappe.bold(name), inv.docstatus
				),
				frappe.ValidationError,
			)
		if company and inv.company != company:
			frappe.throw(
				_("Sales Invoice {0} belongs to company {1}, expected {2}.").format(
					frappe.bold(name), frappe.bold(inv.company), frappe.bold(company)
				),
				frappe.ValidationError,
			)

	return by_name


def _parse_list_filter(value):
	if value is None:
		return None
	if isinstance(value, str):
		parsed = frappe.parse_json(value)
		return list(parsed) if isinstance(parsed, (list, tuple)) else [parsed]
	if isinstance(value, (list, tuple, set)):
		return list(value)
	return [value]


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def saved_sales_invoice_query(doctype, txt, searchfield, start, page_len, filters):
	"""Link field search query strictly restricted to saved/draft Sales Invoices (docstatus = 0)."""
	filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})

	conditions = ["si.docstatus = 0"]
	params = {
		"txt": f"%{txt or ''}%",
		"start": int(start or 0),
		"page_len": int(page_len or 20),
	}

	if filters.get("company"):
		conditions.append("si.company = %(company)s")
		params["company"] = filters["company"]

	if filters.get("customer"):
		conditions.append("si.customer = %(customer)s")
		params["customer"] = filters["customer"]

	if "allowed_invoices" in filters and filters["allowed_invoices"] is not None:
		allowed = [x for x in _parse_list_filter(filters["allowed_invoices"]) if x]
		if not allowed:
			return []
		conditions.append("si.name IN %(allowed_invoices)s")
		params["allowed_invoices"] = tuple(allowed)

	if filters.get("exclude_invoices"):
		excluded = [x for x in _parse_list_filter(filters["exclude_invoices"]) if x]
		if excluded:
			conditions.append("si.name NOT IN %(exclude_invoices)s")
			params["exclude_invoices"] = tuple(excluded)

	conditions.append(
		"(si.name LIKE %(txt)s OR si.customer LIKE %(txt)s OR si.customer_name LIKE %(txt)s)"
	)

	where_clause = " AND ".join(conditions)
	return frappe.db.sql(
		f"""
		SELECT
			si.name,
			si.customer_name,
			si.posting_date,
			si.grand_total
		FROM `tabSales Invoice` si
		WHERE {where_clause}
		ORDER BY si.modified DESC
		LIMIT %(page_len)s OFFSET %(start)s
		""",
		params,
	)


@frappe.whitelist()
def get_saved_sales_invoices(
	company,
	customer=None,
	from_date=None,
	to_date=None,
	exclude_invoices=None,
):
	"""Fetch saved/draft Sales Invoices (docstatus = 0) matching the given filters."""
	if not company:
		frappe.throw(_("Company is required to fetch saved Sales Invoices."), frappe.ValidationError)

	frappe.has_permission("Sales Invoice", "read", throw=True)

	filters = {
		"docstatus": 0,
		"company": company,
	}
	if customer:
		filters["customer"] = customer

	if from_date and to_date:
		filters["posting_date"] = ["between", [from_date, to_date]]
	elif from_date:
		filters["posting_date"] = [">=", from_date]
	elif to_date:
		filters["posting_date"] = ["<=", to_date]

	excluded = _parse_list_filter(exclude_invoices)
	if excluded:
		excluded_clean = [x for x in excluded if x]
		if excluded_clean:
			filters["name"] = ["not in", excluded_clean]

	return frappe.get_list(
		"Sales Invoice",
		filters=filters,
		fields=[
			"name",
			"customer",
			"customer_name",
			"posting_date",
			"grand_total",
			"currency",
			"status",
		],
		order_by="posting_date desc, modified desc",
		limit_page_length=200,
	)


def resolve_barcode(barcode):
	"""Resolve a scanned barcode via Item Barcode, Serial No, Batch, or Item Code."""
	code = (barcode or "").strip()
	if not code:
		return None

	item_barcode = frappe.db.get_value(
		"Item Barcode",
		{"barcode": code},
		["parent as item_code", "uom"],
		as_dict=True,
	)
	if item_barcode and item_barcode.get("item_code"):
		return {
			"item_code": item_barcode.item_code,
			"uom": item_barcode.uom,
			"batch_no": None,
			"serial_no": None,
			"warehouse": None,
		}

	serial_info = frappe.db.get_value(
		"Serial No",
		code,
		["name", "item_code", "warehouse", "batch_no"],
		as_dict=True,
	)
	if serial_info and serial_info.get("item_code"):
		return {
			"item_code": serial_info.item_code,
			"uom": None,
			"batch_no": serial_info.batch_no,
			"serial_no": serial_info.name,
			"warehouse": serial_info.warehouse,
		}

	batch_info = frappe.db.get_value(
		"Batch",
		code,
		["name", "item as item_code"],
		as_dict=True,
	)
	if batch_info and batch_info.get("item_code"):
		return {
			"item_code": batch_info.item_code,
			"uom": None,
			"batch_no": batch_info.name,
			"serial_no": None,
			"warehouse": None,
		}

	if frappe.db.exists("Item", code):
		return {
			"item_code": code,
			"uom": None,
			"batch_no": None,
			"serial_no": None,
			"warehouse": None,
		}

	return None

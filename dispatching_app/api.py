import frappe
from frappe import _
from frappe.utils import cint, flt, getdate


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


CURATED_SI_FILTER_FIELDS = [
	{"fieldname": "name", "label": "Sales Invoice", "fieldtype": "Data", "type": "text"},
	{"fieldname": "customer", "label": "Customer", "fieldtype": "Link", "type": "link", "options": "Customer"},
	{"fieldname": "customer_name", "label": "Customer Name", "fieldtype": "Data", "type": "text"},
	{"fieldname": "posting_date", "label": "Posting Date", "fieldtype": "Date", "type": "date"},
	{"fieldname": "due_date", "label": "Due Date", "fieldtype": "Date", "type": "date"},
	{"fieldname": "company", "label": "Company", "fieldtype": "Link", "type": "link", "options": "Company"},
	{"fieldname": "territory", "label": "Territory", "fieldtype": "Link", "type": "link", "options": "Territory"},
	{"fieldname": "sales_partner", "label": "Sales Partner", "fieldtype": "Link", "type": "link", "options": "Sales Partner"},
	{"fieldname": "set_warehouse", "label": "Set Warehouse", "fieldtype": "Link", "type": "link", "options": "Warehouse"},
	{"fieldname": "grand_total", "label": "Grand Total", "fieldtype": "Currency", "type": "number"},
	{"fieldname": "total_qty", "label": "Total Qty", "fieldtype": "Float", "type": "number"},
	{"fieldname": "po_no", "label": "Customer PO Number", "fieldtype": "Data", "type": "text"},
]

EXCLUDED_SI_FILTER_FIELDS = {
	"docstatus",
	"status",
	"amended_from",
	"is_return",
	"return_against",
	"outstanding_amount",
	"paid_amount",
	"base_grand_total",
	"base_total",
	"base_net_total",
	"base_rounded_total",
	"rounded_total",
	"naming_series",
	"title",
	"idx",
	"owner",
	"modified_by",
	"creation",
	"modified",
	"is_pos",
	"is_consolidated",
	"is_debit_note",
	"update_billed_amount_in_sales_order",
	"update_billed_amount_in_delivery_note",
	"represents_company",
	"inter_company_invoice_reference",
}

SUPPORTED_SI_FILTER_FIELDTYPES = ("Data", "Link", "Select", "Date", "Datetime", "Int", "Float", "Currency")

ALLOWED_OPERATORS = {
	"equals": "=",
	"=": "=",
	"not equals": "!=",
	"!=": "!=",
	"like": "like",
	"in": "in",
	"between": "between",
	">": ">",
	"<": "<",
	">=": ">=",
	"<=": "<=",
}


def _map_si_ui_type(fieldtype):
	if fieldtype in ("Date", "Datetime"):
		return "date"
	if fieldtype in ("Int", "Float", "Currency"):
		return "number"
	if fieldtype == "Select":
		return "select"
	if fieldtype == "Link":
		return "link"
	return "text"


def _build_sales_invoice_filter_fields():
	"""Return relevant Sales Invoice list-view/standard-filter fields (excluding Draft-incompatible/clutter fields)."""
	meta = frappe.get_meta("Sales Invoice")
	fields = []
	seen = set()

	for spec in CURATED_SI_FILTER_FIELDS:
		fn = spec["fieldname"]
		if fn == "name":
			fields.append(
				{
					"fieldname": "name",
					"label": _(spec["label"]),
					"fieldtype": "Data",
					"type": "text",
					"options": "",
				}
			)
			seen.add(fn)
			continue

		if not meta.has_field(fn):
			continue
		df = meta.get_field(fn)
		ft = (df.fieldtype if df else None) or spec["fieldtype"]
		label = (df.label if df and df.label else None) or spec["label"]
		options = (df.options if df and df.options else None) or spec.get("options") or ""
		fields.append(
			{
				"fieldname": fn,
				"label": _(label),
				"fieldtype": ft,
				"type": _map_si_ui_type(ft),
				"options": options,
			}
		)
		seen.add(fn)

	for df in meta.fields or []:
		fn = df.fieldname
		if (
			not fn
			or fn in seen
			or fn in EXCLUDED_SI_FILTER_FIELDS
			or df.hidden
			or not (df.in_list_view or df.in_standard_filter)
			or df.fieldtype not in SUPPORTED_SI_FILTER_FIELDTYPES
		):
			continue
		fields.append(
			{
				"fieldname": fn,
				"label": _(df.label or fn),
				"fieldtype": df.fieldtype,
				"type": _map_si_ui_type(df.fieldtype),
				"options": df.options or "",
			}
		)
		seen.add(fn)

	return fields


def _get_allowed_dynamic_fields():
	allowed = {"sales_person": "sales_person"}
	for entry in _build_sales_invoice_filter_fields():
		ft = entry.get("fieldtype")
		if ft in ("Date", "Datetime"):
			allowed[entry["fieldname"]] = "date"
		elif ft == "Int":
			allowed[entry["fieldname"]] = "int"
		elif ft in ("Float", "Currency"):
			allowed[entry["fieldname"]] = "float"
		else:
			allowed[entry["fieldname"]] = "string"
	return allowed


@frappe.whitelist()
def get_sales_invoice_filter_fields():
	"""Return Sales Invoice list-view/standard-filter field metadata for the Draft Invoice selector."""
	frappe.has_permission("Sales Invoice", "read", throw=True)
	return _build_sales_invoice_filter_fields()


@frappe.whitelist()
def get_draft_invoice_field_suggestions(fieldname, txt="", company=None, limit=20):
	"""Return distinct matching suggestions from Draft (docstatus = 0) Sales Invoices for a filter field."""
	frappe.has_permission("Sales Invoice", "read", throw=True)

	fieldname = (fieldname or "").strip()
	allowed = _get_allowed_dynamic_fields()
	if not fieldname or fieldname not in allowed:
		frappe.throw(
			_("Field {0} cannot be filtered here.").format(frappe.bold(fieldname or "")),
			frappe.ValidationError,
		)

	limit = max(1, min(cint(limit) or 20, 25))
	query_txt = (txt or "").strip()
	like_txt = query_txt if "%" in query_txt else f"%{query_txt}%"

	filters = [["Sales Invoice", "docstatus", "=", 0]]
	if company:
		filters.append(["Sales Invoice", "company", "=", company])

	if fieldname == "name":
		if query_txt:
			filters.append(["Sales Invoice", "name", "like", like_txt])
		rows = frappe.get_list(
			"Sales Invoice",
			filters=filters,
			fields=["name", "customer_name", "posting_date"],
			order_by="posting_date desc, modified desc",
			limit_page_length=limit,
		)
		out = []
		for r in rows:
			parts = [p for p in (r.get("customer_name"), str(r.get("posting_date") or "")) if p]
			out.append(
				{
					"value": r.get("name"),
					"label": r.get("name"),
					"description": " \u2022 ".join(parts),
				}
			)
		return out

	if fieldname == "sales_person":
		draft_names = frappe.get_list(
			"Sales Invoice",
			filters=filters,
			pluck="name",
			limit_page_length=200,
		)
		if not draft_names:
			return []
		sp_filters = {
			"parenttype": "Sales Invoice",
			"parent": ["in", draft_names],
			"sales_person": ["is", "set"],
		}
		if query_txt:
			sp_filters["sales_person"] = ["like", like_txt]
		sp_rows = frappe.get_all(
			"Sales Team",
			filters=sp_filters,
			fields=["sales_person"],
			limit_page_length=limit * 3,
		)
		seen_ci = set()
		out = []
		for r in sp_rows:
			val = (r.get("sales_person") or "").strip()
			if not val or val.lower() in seen_ci:
				continue
			seen_ci.add(val.lower())
			out.append({"value": val, "label": val, "description": ""})
			if len(out) >= limit:
				break
		return out

	filters.append(["Sales Invoice", fieldname, "is", "set"])
	if query_txt:
		filters.append(["Sales Invoice", fieldname, "like", like_txt])

	rows = frappe.get_list(
		"Sales Invoice",
		filters=filters,
		fields=[fieldname],
		order_by="posting_date desc, modified desc",
		limit_page_length=limit * 4,
	)

	seen_ci = set()
	out = []
	for r in rows:
		raw_val = r.get(fieldname)
		val = str(raw_val).strip() if raw_val is not None else ""
		if not val or val.lower() in seen_ci:
			continue
		seen_ci.add(val.lower())
		out.append({"value": val, "label": val, "description": ""})
		if len(out) >= limit:
			break
	return out


def _normalize_dynamic_operator(operator):
	key = (operator or "").strip().lower()
	if key not in ALLOWED_OPERATORS:
		frappe.throw(
			_("Filter operator {0} is not allowed.").format(frappe.bold(operator or "")),
			frappe.ValidationError,
		)
	return ALLOWED_OPERATORS[key]


def _coerce_filter_value(fieldtype, op, value):
	if op == "in":
		if isinstance(value, str):
			items = [v.strip() for v in value.split(",") if v.strip()]
		elif isinstance(value, (list, tuple, set)):
			items = [str(v).strip() for v in value if str(v).strip()]
		else:
			items = [str(value).strip()] if value is not None else []
		if fieldtype == "int":
			return [cint(v) for v in items]
		if fieldtype == "float":
			return [flt(v) for v in items]
		return items

	if op == "between":
		if isinstance(value, str):
			parts = [v.strip() for v in value.split(",")]
		elif isinstance(value, (list, tuple)):
			parts = list(value)
		else:
			return None
		if len(parts) < 2 or parts[0] in (None, "") or parts[1] in (None, ""):
			return None
		if fieldtype == "int":
			return [cint(parts[0]), cint(parts[1])]
		if fieldtype == "float":
			return [flt(parts[0]), flt(parts[1])]
		return [str(parts[0]).strip(), str(parts[1]).strip()]

	if value is None:
		return None
	text = str(value).strip()
	if not text:
		return None

	if op == "like":
		return text if "%" in text else f"%{text}%"
	if fieldtype == "int":
		return cint(text)
	if fieldtype == "float":
		return flt(text)
	return text


def _apply_sales_person_filter(op, value):
	"""Resolve matching Sales Invoice names via Sales Team child table."""
	if op == "!=":
		excluded = frappe.get_all(
			"Sales Team",
			filters={"parenttype": "Sales Invoice", "sales_person": value},
			pluck="parent",
		)
		return ("not in", excluded) if excluded else None

	matching = frappe.get_all(
		"Sales Team",
		filters={"parenttype": "Sales Invoice", "sales_person": [op, value]},
		pluck="parent",
	)
	return ("in", list(dict.fromkeys(matching)))


@frappe.whitelist()
def get_saved_sales_invoices(
	company,
	customer=None,
	invoice_name=None,
	from_date=None,
	to_date=None,
	exclude_invoices=None,
	dynamic_filters=None,
):
	"""Fetch saved/draft Sales Invoices (docstatus = 0) matching quick and dynamic filters."""
	if not company:
		frappe.throw(_("Company is required to fetch saved Sales Invoices."), frappe.ValidationError)

	frappe.has_permission("Sales Invoice", "read", throw=True)

	if from_date and to_date and getdate(from_date) > getdate(to_date):
		return []

	# Strictly enforce draft-only (docstatus = 0) and company
	list_filters = [
		["Sales Invoice", "docstatus", "=", 0],
		["Sales Invoice", "company", "=", company],
	]

	if customer:
		list_filters.append(["Sales Invoice", "customer", "=", customer])

	if invoice_name and str(invoice_name).strip():
		inv_txt = str(invoice_name).strip()
		list_filters.append(
			["Sales Invoice", "name", "like", inv_txt if "%" in inv_txt else f"%{inv_txt}%"]
		)

	if from_date and to_date:
		list_filters.append(["Sales Invoice", "posting_date", "between", [from_date, to_date]])
	elif from_date:
		list_filters.append(["Sales Invoice", "posting_date", ">=", from_date])
	elif to_date:
		list_filters.append(["Sales Invoice", "posting_date", "<=", to_date])

	excluded = _parse_list_filter(exclude_invoices)
	if excluded:
		excluded_clean = [x for x in excluded if x]
		if excluded_clean:
			list_filters.append(["Sales Invoice", "name", "not in", excluded_clean])

	if dynamic_filters:
		allowed_fields = _get_allowed_dynamic_fields()
		parsed_dynamic = (
			frappe.parse_json(dynamic_filters)
			if isinstance(dynamic_filters, str)
			else dynamic_filters
		)
		if isinstance(parsed_dynamic, list):
			for row in parsed_dynamic:
				if not isinstance(row, dict):
					continue
				fieldname = (row.get("fieldname") or "").strip()
				if not fieldname:
					continue
				if fieldname not in allowed_fields:
					frappe.throw(
						_("Field {0} cannot be filtered here.").format(frappe.bold(fieldname)),
						frappe.ValidationError,
					)
				op = _normalize_dynamic_operator(row.get("operator"))
				fieldtype = allowed_fields[fieldname]
				val = _coerce_filter_value(fieldtype, op, row.get("value"))
				if val is None or val == []:
					continue

				if fieldname == "sales_person":
					sp_filter = _apply_sales_person_filter(op, val)
					if sp_filter:
						sp_op, sp_names = sp_filter
						if sp_op == "in" and not sp_names:
							return []
						list_filters.append(["Sales Invoice", "name", sp_op, sp_names])
				else:
					list_filters.append(["Sales Invoice", fieldname, op, val])

	return frappe.get_list(
		"Sales Invoice",
		filters=list_filters,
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


def get_bin_stock_qty_map(item_codes, company=None):
	"""Return available Bin.actual_qty mapped by (item_code, warehouse) and summed by item_code."""
	codes = list(dict.fromkeys([c for c in (item_codes or []) if c]))
	if not codes:
		return {"by_item_warehouse": {}, "by_item_company": {}}

	conditions = ["b.item_code IN %(item_codes)s"]
	params = {"item_codes": tuple(codes)}
	if company:
		conditions.append("w.company = %(company)s")
		params["company"] = company

	where_clause = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT
			b.item_code,
			b.warehouse,
			COALESCE(b.actual_qty, 0) AS actual_qty
		FROM `tabBin` b
		INNER JOIN `tabWarehouse` w ON w.name = b.warehouse
		WHERE {where_clause}
		""",
		params,
		as_dict=True,
	)

	by_item_warehouse = {}
	by_item_company = {}
	for row in rows:
		qty = flt(row.actual_qty)
		by_item_warehouse[(row.item_code, row.warehouse)] = qty
		by_item_company[row.item_code] = by_item_company.get(row.item_code, 0.0) + qty

	return {
		"by_item_warehouse": by_item_warehouse,
		"by_item_company": by_item_company,
	}


@frappe.whitelist()
def get_item_stock_qty(item_code, warehouse=None, company=None):
	"""Return current Bin.actual_qty for an item/warehouse (or across company warehouses)."""
	if not item_code:
		return 0.0

	stock_map = get_bin_stock_qty_map([item_code], company=company)
	if warehouse:
		return flt(stock_map["by_item_warehouse"].get((item_code, warehouse), 0.0))
	return flt(stock_map["by_item_company"].get(item_code, 0.0))

# dispatching_app

An ERPNext v15 custom app for creating pick lists and editing item quantities strictly on **saved (draft, `docstatus = 0`)** Sales Invoices.

## Key Features
- **Strict Draft-Only Enforcement (`docstatus = 0`)**: Submitted (`docstatus = 1`) and cancelled (`docstatus = 2`) Sales Invoices are never loaded, picked, or modified, and any attempt to reference them raises `frappe.ValidationError`.
- **Sales Invoice Pick List**: Replicates standard ERPNext Pick List workflows (barcode scanning, item grouping by item/warehouse/UOM, status transitions, and Print Format) tailored for saved Sales Invoices.
- **Item Summary View**: Live KPI summary cards, completion progress bar, and item-wise breakdown across selected saved Sales Invoices.
- **Saved Invoice Qty Editor**: Dedicated editor to filter by customer, invoice, or item search, adjust or zero-out quantities on draft Sales Invoices inside a database transaction, recalculate taxes/totals, and automatically refresh the linked Pick List.

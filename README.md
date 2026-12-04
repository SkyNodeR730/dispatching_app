# dispatching_app

An ERPNext v15 custom app for creating pick lists and editing item quantities strictly on **saved (draft, `docstatus = 0`)** Sales Invoices.

## Key Features
- **Strict Draft-Only Enforcement (`docstatus = 0`)**: Submitted (`docstatus = 1`) and cancelled (`docstatus = 2`) Sales Invoices are never loaded, picked, or modified, and any attempt to reference them raises `frappe.ValidationError`.
- **Sales Invoice Pick List**: Pick List workflow tailored strictly for saved (`docstatus = 0`) Sales Invoices with item-first sorting, live `Bin` stock visibility, auto-adjust Picked Qty to available Stock Qty, and standard/combined Print Formats.
- **Item Summary View**: Live KPI summary cards, completion progress bar, and item-wise breakdown across selected saved Sales Invoices.
- **Picked Qty Adjustment & Immediate Draft Sync**: Adjust `Picked Qty` directly inside `Sales Invoice Pick List` (keeping `Stock Qty` and `Qty` read-only) and automatically sync quantity updates or item removals back to saved (`docstatus = 0`) Sales Invoices on Save, with auto-submission on Pick List Submit.

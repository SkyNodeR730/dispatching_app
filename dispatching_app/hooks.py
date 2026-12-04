app_name = "dispatching_app"
app_title = "Dispatching App"
app_publisher = "Sky Node Services"
app_description = "Pick List and quantity editor strictly for saved (draft) ERPNext Sales Invoices"
app_email = "support@skynodeservices.com"
app_license = "mit"

required_apps = ["frappe", "erpnext"]

app_include_css = "/assets/dispatching_app/css/dispatching_app.css"

doctype_js = {
	"Sales Invoice": "public/js/sales_invoice.js",
}

after_migrate = ["dispatching_app.setup.after_migrate"]

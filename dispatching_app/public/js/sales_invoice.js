frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		// Strict rule: ONLY show on saved/draft Sales Invoices (docstatus === 0)
		if (frm.is_new() || frm.doc.docstatus !== 0) {
			return;
		}

		frm.add_custom_button(
			__("Sales Invoice Pick List"),
			() => sipick_handle_sales_invoice_button(frm),
			__("Create")
		);
	},
});

function sipick_handle_sales_invoice_button(frm) {
	if (frm.doc.docstatus !== 0) {
		frappe.throw(__("Submitted or cancelled Sales Invoices cannot be added to a Pick List."));
		return;
	}

	const proceed = () => {
		frappe.call({
			method: "dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.get_draft_pick_lists",
			args: { company: frm.doc.company },
			callback(r) {
				const draft_lists = r.message || [];
				if (!draft_lists.length) {
					sipick_create_new_pick_list(frm.doc.name);
					return;
				}
				sipick_prompt_create_or_append(frm, draft_lists);
			},
		});
	};

	if (frm.is_dirty()) {
		frm.save().then(() => proceed());
	} else {
		proceed();
	}
}

function sipick_create_new_pick_list(sales_invoice) {
	frappe.call({
		method: "dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.make_sales_invoice_pick_list",
		args: { sales_invoice },
		freeze: true,
		freeze_message: __("Creating Sales Invoice Pick List..."),
		callback(r) {
			if (r.message) {
				const docs = frappe.model.sync(r.message);
				if (docs && docs.length) {
					frappe.set_route("Form", docs[0].doctype, docs[0].name);
				}
			}
		},
	});
}

function sipick_prompt_create_or_append(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Sales Invoice Pick List"),
		fields: [
			{
				fieldname: "action_mode",
				fieldtype: "Select",
				label: __("Action"),
				options: "Create New Pick List\nAppend to Existing Draft Pick List",
				default: "Create New Pick List",
				reqd: 1,
			},
			{
				fieldname: "pick_list",
				fieldtype: "Link",
				label: __("Draft Sales Invoice Pick List"),
				options: "Sales Invoice Pick List",
				depends_on: "eval:doc.action_mode=='Append to Existing Draft Pick List'",
				mandatory_depends_on: "eval:doc.action_mode=='Append to Existing Draft Pick List'",
				get_query: () => ({
					filters: {
						docstatus: 0,
						company: frm.doc.company,
					},
				}),
			},
		],
		primary_action_label: __("Proceed"),
		primary_action(values) {
			if (values.action_mode === "Create New Pick List") {
				dialog.hide();
				sipick_create_new_pick_list(frm.doc.name);
				return;
			}

			frappe.call({
				method: "dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.append_invoice_to_pick_list",
				args: {
					sales_invoice: frm.doc.name,
					pick_list: values.pick_list,
				},
				freeze: true,
				freeze_message: __("Adding draft Sales Invoice to Pick List..."),
				callback(r) {
					dialog.hide();
					if (r.message && r.message.pick_list) {
						frappe.show_alert({
							message: r.message.already_present
								? __("Sales Invoice {0} is already in {1}.", [
										frm.doc.name,
										r.message.pick_list,
								  ])
								: __("Added {0} to Pick List {1}.", [
										frm.doc.name,
										r.message.pick_list,
								  ]),
							indicator: r.message.already_present ? "orange" : "green",
						});
						frappe.set_route("Form", "Sales Invoice Pick List", r.message.pick_list);
					}
				},
			});
		},
	});
	dialog.show();
}

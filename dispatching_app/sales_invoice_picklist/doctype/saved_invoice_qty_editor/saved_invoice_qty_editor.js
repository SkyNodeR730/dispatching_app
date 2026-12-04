frappe.ui.form.on("Saved Invoice Qty Editor", {
	setup(frm) {
		frm._pick_list_invoices = [];

		frm.set_query("pick_list", () => ({
			filters: {
				docstatus: ["!=", 2],
			},
		}));

		frm.set_query("selected_invoice", () => ({
			query: "dispatching_app.api.saved_sales_invoice_query",
			filters: {
				allowed_invoices: frm._pick_list_invoices || [],
				customer: frm.doc.customer || undefined,
			},
		}));
	},

	refresh(frm) {
		siqe_fetch_pick_list_invoices(frm);
		siqe_bind_live_search(frm);
		siqe_apply_search_filter(frm);

		if (!frm.is_new()) {
			frm.page.set_primary_action(__("Apply Qty Changes"), () => siqe_apply_changes(frm));
		} else {
			frm.add_custom_button(__("Apply Qty Changes"), () => siqe_apply_changes(frm)).addClass(
				"btn-primary"
			);
		}

		frm.add_custom_button(__("Reload Items"), () => siqe_load_items(frm), __("Actions"));

		if (frm.doc.pick_list) {
			frm.add_custom_button(
				__("Back to Pick List"),
				() => frappe.set_route("Form", "Sales Invoice Pick List", frm.doc.pick_list),
				__("Actions")
			);
		}
	},

	pick_list(frm) {
		frm.set_value("selected_invoice", "");
		siqe_fetch_pick_list_invoices(frm, () => {
			if (frm.doc.pick_list) {
				siqe_load_items(frm);
			}
		});
	},

	customer(frm) {
		if (frm.doc.pick_list) {
			siqe_confirm_and_reload(frm);
		}
	},

	selected_invoice(frm) {
		if (frm.doc.pick_list) {
			siqe_confirm_and_reload(frm);
		}
	},

	search_item(frm) {
		siqe_apply_search_filter(frm);
	},
});

frappe.ui.form.on("Saved Invoice Qty Row", {
	new_qty(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		let new_qty = flt(row.new_qty);
		if (new_qty < 0) {
			frappe.show_alert({
				message: __("New Qty cannot be negative. Resetting to 0."),
				indicator: "red",
			});
			new_qty = 0;
			frappe.model.set_value(cdt, cdn, "new_qty", 0);
		}

		const diff = new_qty - flt(row.current_qty);
		const amount = new_qty * flt(row.rate);
		frappe.model.set_value(cdt, cdn, "qty_diff", diff);
		frappe.model.set_value(cdt, cdn, "amount", amount);
	},
});

function siqe_fetch_pick_list_invoices(frm, callback) {
	if (!frm.doc.pick_list) {
		frm._pick_list_invoices = [];
		if (callback) callback();
		return;
	}

	frappe.db.get_doc("Sales Invoice Pick List", frm.doc.pick_list).then((pick_doc) => {
		frm._pick_list_invoices = (pick_doc.source_invoices || [])
			.map((r) => r.sales_invoice)
			.filter(Boolean);
		if (callback) callback();
	});
}

function siqe_confirm_and_reload(frm) {
	const has_pending_edits = (frm.doc.editor_rows || []).some(
		(r) => flt(r.new_qty) !== flt(r.current_qty)
	);
	if (has_pending_edits) {
		frappe.confirm(
			__("You have unapplied quantity edits. Reloading items will discard them. Continue?"),
			() => siqe_load_items(frm)
		);
	} else {
		siqe_load_items(frm);
	}
}

function siqe_load_items(frm) {
	if (!frm.doc.pick_list) {
		frappe.msgprint(__("Please select a Sales Invoice Pick List first."));
		return;
	}

	frm.call({
		method: "load_invoice_items",
		doc: frm.doc,
		args: {
			customer: frm.doc.customer || null,
			selected_invoice: frm.doc.selected_invoice || null,
			search_item: null,
		},
		freeze: true,
		freeze_message: __("Loading items from saved Sales Invoices..."),
		callback(r) {
			frm.clear_table("editor_rows");
			(r.message || []).forEach((row) => {
				if (!row || !row.item_code) {
					return;
				}
				frm.add_child("editor_rows", {
					sales_invoice: row.sales_invoice,
					customer: row.customer,
					customer_name: row.customer_name,
					sales_invoice_item: row.sales_invoice_item,
					item_code: row.item_code,
					item_name: row.item_name,
					uom: row.uom,
					current_qty: flt(row.current_qty),
					new_qty: flt(row.new_qty),
					qty_diff: flt(row.qty_diff),
					rate: flt(row.rate),
					amount: flt(row.amount),
				});
			});
			frm.refresh_field("editor_rows");
			frm.dirty();
			siqe_apply_search_filter(frm);
		},
	});
}

function siqe_bind_live_search(frm) {
	const field = frm.fields_dict.search_item;
	if (!field || !field.$input || field.$input.data("sipick-bound")) {
		return;
	}
	field.$input.data("sipick-bound", true);
	field.$input.on("input", () => {
		frm.doc.search_item = field.$input.val();
		siqe_apply_search_filter(frm);
	});
}

function siqe_apply_search_filter(frm) {
	const term = (frm.doc.search_item || "").trim().toLowerCase();
	const grid = frm.fields_dict.editor_rows && frm.fields_dict.editor_rows.grid;
	if (!grid || !grid.grid_rows) {
		return;
	}

	let visible_count = 0;
	const total_count = grid.grid_rows.length;

	grid.grid_rows.forEach((grid_row) => {
		const d = grid_row.doc || {};
		const haystack = `${d.item_code || ""} ${d.item_name || ""}`.toLowerCase();
		const matches = !term || haystack.includes(term);
		$(grid_row.row).toggle(matches);
		if (matches) {
			visible_count += 1;
		}
	});

	const wrapper = frm.fields_dict.editor_rows.$wrapper;
	let badge = wrapper.find(".sipick-search-status");
	if (!badge.length) {
		badge = $('<div class="sipick-search-status"></div>');
		wrapper.prepend(badge);
	}
	if (term) {
		badge.text(__("Showing {0} of {1} item rows matching \"{2}\"", [visible_count, total_count, term]));
		badge.show();
	} else {
		badge.hide();
	}
}

function siqe_apply_changes(frm) {
	const changed = (frm.doc.editor_rows || []).filter(
		(r) => flt(r.new_qty) !== flt(r.current_qty)
	);
	if (!changed.length) {
		frappe.msgprint(__("No quantity changes detected. Adjust New Qty on one or more rows first."));
		return;
	}

	const removals = changed.filter((r) => flt(r.new_qty) === 0);
	const summary_lines = changed
		.slice(0, 10)
		.map(
			(r) =>
				`<li><strong>${frappe.utils.escape_html(r.sales_invoice)}</strong> — ${frappe.utils.escape_html(
					r.item_code
				)}: ${flt(r.current_qty)} &rarr; <strong>${flt(r.new_qty)}</strong>${
					flt(r.new_qty) === 0 ? ` <span class="text-danger">(${__("Remove")})</span>` : ""
				}</li>`
		)
		.join("");
	const more_note =
		changed.length > 10
			? `<p class="text-muted">${__("...and {0} more row(s).", [changed.length - 10])}</p>`
			: "";

	frappe.confirm(
		`<p>${__("Apply {0} quantity change(s) to saved (draft) Sales Invoices?", [changed.length])}</p>
		${
			removals.length
				? `<p class="text-danger"><strong>${__(
						"{0} row(s) have New Qty = 0 and will be removed from the draft Sales Invoice.",
						[removals.length]
				  )}</strong></p>`
				: ""
		}
		<ul>${summary_lines}</ul>${more_note}`,
		() => {
			const save_promise = frm.is_new() || frm.is_dirty() ? frm.save() : Promise.resolve();
			save_promise.then(() => {
				frappe.call({
					method: "dispatching_app.sales_invoice_picklist.doctype.saved_invoice_qty_editor.saved_invoice_qty_editor.apply_qty_changes",
					args: { docname: frm.doc.name },
					freeze: true,
					freeze_message: __("Updating saved Sales Invoices and refreshing Pick List..."),
					callback(r) {
						if (r.message) {
							frm.reload_doc();
							const msg = r.message;
							frappe.msgprint({
								title: __("Saved Sales Invoices Updated"),
								indicator: "green",
								message: `
									<p>${frappe.utils.escape_html(msg.message || "")}</p>
									<p><strong>${__("Updated Invoices:")}</strong> ${frappe.utils.escape_html(
										(msg.updated_invoices || []).join(", ")
									)}</p>
								`,
								primary_action: {
									label: __("Open Pick List"),
									action() {
										frappe.set_route("Form", "Sales Invoice Pick List", msg.pick_list);
									},
								},
							});
						}
					},
				});
			});
		}
	);
}

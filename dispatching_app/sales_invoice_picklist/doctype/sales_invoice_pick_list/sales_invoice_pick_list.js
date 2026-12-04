frappe.ui.form.on("Sales Invoice Pick List", {
	setup(frm) {
		frm.set_query("sales_invoice", "source_invoices", () => {
			const selected = (frm.doc.source_invoices || [])
				.map((r) => r.sales_invoice)
				.filter(Boolean);
			const filters = {
				company: frm.doc.company || undefined,
				customer: frm.doc.customer_filter || undefined,
				exclude_invoices: selected,
			};
			return {
				query: "dispatching_app.api.saved_sales_invoice_query",
				filters,
			};
		});

		frm.set_query("parent_warehouse", () => ({
			filters: {
				company: frm.doc.company,
			},
		}));

		frm.set_query("warehouse", "items", () => ({
			filters: {
				company: frm.doc.company,
				is_group: 0,
			},
		}));

		sipick_configure_items_grid(frm);
	},

	onload(frm) {
		sipick_configure_items_grid(frm);
	},

	refresh(frm) {
		sipick_configure_items_grid(frm);
		sipick_setup_column_filters(frm);
		sipick_setup_auto_adjust_grid_button(frm);
		sipick_apply_column_filters(frm);
		sipick_render_summary(frm);

		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(
				__("Get Saved Sales Invoices"),
				() => sipick_open_invoice_selector(frm),
				__("Actions")
			);

			frm.add_custom_button(
				__("Build Items Summary"),
				() => sipick_build_items_summary(frm),
				__("Actions")
			);

			frm.add_custom_button(
				__("Auto Adjust Picked Qty to Stock"),
				() => sipick_auto_adjust_picked_qty_to_stock(frm),
				__("Actions")
			);
		}

		if (!frm.is_new() && frm.doc.docstatus !== 2) {
			frm.add_custom_button(
				__("Print Summary & Invoices"),
				() => sipick_open_combined_print(frm),
				__("Print / PDF")
			);

			frm.add_custom_button(
				__("Download Dispatch PDF"),
				() => sipick_download_combined_pdf(frm),
				__("Print / PDF")
			);
		}
	},

	items_on_form_rendered(frm) {
		sipick_configure_items_grid(frm);
		sipick_lock_open_row_qty_fields(frm);
	},

	after_save(frm) {
		frm.refresh_field("source_invoices");
		frm.refresh_field("items");
		sipick_configure_items_grid(frm);
		sipick_apply_column_filters(frm);
		sipick_render_summary(frm);

		const synced =
			frm.doc.__onload && Array.isArray(frm.doc.__onload.synced_draft_invoices)
				? frm.doc.__onload.synced_draft_invoices
				: [];
		if (synced.length) {
			frappe.show_alert({
				message: __("Updated Draft Sales Invoice(s): {0}", [synced.join(", ")]),
				indicator: "green",
			});
			frm.doc.__onload.synced_draft_invoices = [];
		}
	},

	company(frm) {
		if (frm.doc.source_invoices && frm.doc.source_invoices.length) {
			frappe.show_alert({
				message: __("Company changed. Ensure all source Sales Invoices belong to {0}.", [frm.doc.company]),
				indicator: "orange",
			});
		}
	},
});

frappe.ui.form.on("Sales Invoice Pick List Source", {
	sales_invoice(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.sales_invoice) {
			return;
		}
		const duplicates = (frm.doc.source_invoices || []).filter(
			(r) => r.name !== row.name && r.sales_invoice === row.sales_invoice
		);
		if (duplicates.length) {
			frappe.msgprint(__("Sales Invoice {0} is already added.", [row.sales_invoice]));
			frappe.model.set_value(cdt, cdn, "sales_invoice", "");
		}
	},
});

frappe.ui.form.on("Sales Invoice Pick List Item", {
	form_render(frm) {
		sipick_lock_open_row_qty_fields(frm);
	},

	items_add(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (
			flt(row.qty) > 0 &&
			(row.picked_qty === undefined || row.picked_qty === null || row.picked_qty === "")
		) {
			frappe.model.set_value(cdt, cdn, "picked_qty", flt(row.qty));
		}
	},

	item_code(frm, cdt, cdn) {
		sipick_fetch_row_stock_qty(frm, cdt, cdn);
	},

	warehouse(frm, cdt, cdn) {
		sipick_fetch_row_stock_qty(frm, cdt, cdn);
	},

	qty(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, "picked_qty", flt(row.qty));
		sipick_render_summary(frm);
	},

	conversion_factor(frm, cdt, cdn) {
		// Stock Qty displays Bin.actual_qty; conversion_factor does not overwrite it
	},

	picked_qty(frm, cdt, cdn) {
		const row = locals[cdt] && locals[cdt][cdn];
		if (!row) {
			return;
		}
		let val = flt(row.picked_qty);
		if (val < 0) {
			frappe.show_alert({
				message: __("Picked Qty cannot be negative. Resetting to 0."),
				indicator: "red",
			});
			val = 0;
		}
		if (row.picked_qty !== val) {
			frappe.model.set_value(cdt, cdn, "picked_qty", val);
		}
		const is_ok = flt(row.qty) > 0 && val >= flt(row.qty) ? 1 : 0;
		if (cint(row.picked) !== is_ok) {
			row.picked = is_ok;
		}
		frm.dirty();
		sipick_render_summary(frm);
	},

	items_remove(frm) {
		sipick_apply_column_filters(frm);
		sipick_render_summary(frm);
	},
});

function sipick_fetch_row_stock_qty(frm, cdt, cdn) {
	const row = locals[cdt] && locals[cdt][cdn];
	if (!row || !row.item_code) {
		if (row) {
			frappe.model.set_value(cdt, cdn, "stock_qty", 0);
			sipick_render_summary(frm);
		}
		return;
	}
	frappe.call({
		method: "dispatching_app.api.get_item_stock_qty",
		args: {
			item_code: row.item_code,
			warehouse: row.warehouse || null,
			company: frm.doc.company || null,
		},
		callback(r) {
			const current = locals[cdt] && locals[cdt][cdn];
			if (!current) return;
			frappe.model.set_value(cdt, cdn, "stock_qty", flt(r.message));
			sipick_render_summary(frm);
		},
	});
}

function sipick_configure_items_grid(frm) {
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (!grid) {
		return;
	}

	const is_draft = cint(frm.doc.docstatus) === 0;
	const field_rules = [
		{ fieldname: "picked", props: { in_list_view: 0, hidden: 1, read_only: 1 } },
		{ fieldname: "stock_qty", props: { in_list_view: 1, read_only: 1 } },
		{ fieldname: "qty", props: { in_list_view: 1, read_only: 1 } },
		{
			fieldname: "picked_qty",
			props: is_draft ? { in_list_view: 1, read_only: 0 } : { in_list_view: 1 },
		},
	];

	field_rules.forEach(({ fieldname, props }) => {
		const meta_df = frappe.meta.get_docfield("Sales Invoice Pick List Item", fieldname, frm.doc.name);
		if (meta_df) {
			Object.keys(props).forEach((prop) => {
				meta_df[prop] = props[prop];
			});
		}
		const col = grid.get_docfield && grid.get_docfield(fieldname);
		if (col) {
			Object.keys(props).forEach((prop) => {
				if (cint(col[prop]) !== cint(props[prop])) {
					grid.update_docfield_property(fieldname, prop, props[prop]);
				}
			});
		}
	});
}

function sipick_lock_open_row_qty_fields(frm) {
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	const fields_dict =
		grid &&
		grid.open_grid_row &&
		grid.open_grid_row.grid_form &&
		grid.open_grid_row.grid_form.fields_dict;
	if (!fields_dict) {
		return;
	}

	["stock_qty", "qty"].forEach((fieldname) => {
		const field = fields_dict[fieldname];
		if (field && field.df) {
			field.df.read_only = 1;
			if (typeof field.refresh === "function") {
				field.refresh();
			}
		}
	});

	if (cint(frm.doc.docstatus) === 0) {
		const picked_field = fields_dict.picked_qty;
		if (picked_field && picked_field.df && cint(picked_field.df.read_only) !== 0) {
			picked_field.df.read_only = 0;
			if (typeof picked_field.refresh === "function") {
				picked_field.refresh();
			}
		}
	}
}

function sipick_open_invoice_selector(frm) {
	if (!frm.doc.company) {
		frappe.msgprint(__("Please select a Company first."));
		return;
	}

	const existing = Array.from(
		new Set(
			[
				...(frm.doc.source_invoices || []).map((r) => r.sales_invoice),
				...(frm.doc.items || []).map((r) => r.sales_invoice),
			].filter(Boolean)
		)
	);

	const PRIORITY_FIELDNAMES = [
		"name",
		"customer",
		"customer_name",
		"posting_date",
		"due_date",
		"company",
		"driver",
		"driver_name",
		"custom_driver",
		"custom_driver_name",
		"territory",
		"sales_partner",
		"set_warehouse",
		"grand_total",
		"total_qty",
		"po_no",
	];
	const PRIORITY_INDEX = Object.fromEntries(
		PRIORITY_FIELDNAMES.map((fn, idx) => [fn, idx])
	);
	const FILTERABLE_FIELDTYPES = [
		"Data",
		"Link",
		"Select",
		"Date",
		"Datetime",
		"Int",
		"Float",
		"Currency",
		"Check",
		"Small Text",
	];
	const DISALLOWED_FIELDNAMES = new Set(["docstatus", "status"]);

	const map_si_ui_type = (fieldtype) => {
		if (fieldtype === "Date" || fieldtype === "Datetime") return "date";
		if (fieldtype === "Int" || fieldtype === "Float" || fieldtype === "Currency") return "number";
		if (fieldtype === "Select") return "select";
		if (fieldtype === "Link") return "link";
		if (fieldtype === "Check") return "check";
		return "text";
	};

	const build_fields_from_meta = () => {
		const meta = frappe.get_meta("Sales Invoice");
		if (!meta || !Array.isArray(meta.fields) || !meta.fields.length) {
			return [];
		}

		const collected = new Map();
		collected.set("name", {
			fieldname: "name",
			label: __("Sales Invoice"),
			fieldtype: "Data",
			type: "text",
			options: "",
		});

		meta.fields.forEach((df) => {
			const fn = df && df.fieldname;
			if (
				!fn ||
				collected.has(fn) ||
				DISALLOWED_FIELDNAMES.has(fn) ||
				cint(df.hidden) ||
				cint(df.istable) ||
				!FILTERABLE_FIELDTYPES.includes(df.fieldtype)
			) {
				return;
			}
			collected.set(fn, {
				fieldname: fn,
				label: __(df.label || fn),
				fieldtype: df.fieldtype,
				type: map_si_ui_type(df.fieldtype),
				options: df.options || "",
			});
		});

		return Array.from(collected.values()).sort((a, b) => {
			const a_has = Object.prototype.hasOwnProperty.call(PRIORITY_INDEX, a.fieldname);
			const b_has = Object.prototype.hasOwnProperty.call(PRIORITY_INDEX, b.fieldname);
			if (a_has && b_has) return PRIORITY_INDEX[a.fieldname] - PRIORITY_INDEX[b.fieldname];
			if (a_has) return -1;
			if (b_has) return 1;
			return (a.label || a.fieldname).localeCompare(b.label || b.fieldname, undefined, {
				sensitivity: "base",
			});
		});
	};

	const DEFAULT_FILTER_FIELDS = [
		{ fieldname: "name", label: __("Sales Invoice"), fieldtype: "Data", type: "text", options: "" },
		{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", type: "link", options: "Customer" },
		{ fieldname: "customer_name", label: __("Customer Name"), fieldtype: "Data", type: "text", options: "" },
		{ fieldname: "posting_date", label: __("Posting Date"), fieldtype: "Date", type: "date", options: "" },
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", type: "link", options: "Company" },
		{ fieldname: "grand_total", label: __("Grand Total"), fieldtype: "Currency", type: "number", options: "" },
	];

	const initial_meta_fields = build_fields_from_meta();
	let FILTER_FIELDS =
		initial_meta_fields.length
			? initial_meta_fields
			: Array.isArray(frappe._sipick_si_filter_fields) && frappe._sipick_si_filter_fields.length
				? frappe._sipick_si_filter_fields
				: DEFAULT_FILTER_FIELDS;

	const OPERATORS_BY_TYPE = {
		date: [
			{ value: "=", label: __("Equals") },
			{ value: "!=", label: __("Not Equals") },
			{ value: "between", label: __("Between") },
			{ value: ">=", label: ">=" },
			{ value: "<=", label: "<=" },
			{ value: ">", label: ">" },
			{ value: "<", label: "<" },
		],
		number: [
			{ value: "=", label: __("Equals") },
			{ value: "!=", label: __("Not Equals") },
			{ value: ">", label: ">" },
			{ value: "<", label: "<" },
			{ value: ">=", label: ">=" },
			{ value: "<=", label: "<=" },
			{ value: "between", label: __("Between") },
		],
		select: [
			{ value: "=", label: __("Equals") },
			{ value: "!=", label: __("Not Equals") },
			{ value: "in", label: __("In") },
		],
		check: [
			{ value: "=", label: __("Equals") },
			{ value: "!=", label: __("Not Equals") },
		],
		link: [
			{ value: "like", label: __("Like") },
			{ value: "=", label: __("Equals") },
			{ value: "!=", label: __("Not Equals") },
			{ value: "in", label: __("In") },
		],
		text: [
			{ value: "like", label: __("Like") },
			{ value: "=", label: __("Equals") },
			{ value: "!=", label: __("Not Equals") },
			{ value: "in", label: __("In") },
		],
	};

	const DEFAULT_OPERATOR_BY_TYPE = {
		date: "=",
		number: "=",
		select: "=",
		check: "=",
		link: "like",
		text: "like",
	};

	const get_operators_for_type = (type) =>
		OPERATORS_BY_TYPE[type] || OPERATORS_BY_TYPE.text;

	const get_default_operator_for_type = (type) =>
		DEFAULT_OPERATOR_BY_TYPE[type] || "like";

	const dynamic_rows = [];
	let row_seq = 0;
	let debounce_timer = null;
	let request_seq = 0;

	const schedule_load = () => {
		clearTimeout(debounce_timer);
		debounce_timer = setTimeout(() => load_invoices(), 250);
	};

	const dialog = new frappe.ui.Dialog({
		title: __("Get Saved Sales Invoices (Draft Only)"),
		size: "large",
		fields: [
			{
				fieldname: "invoice_name",
				fieldtype: "Data",
				label: __("Sales Invoice"),
				onchange: () => schedule_load(),
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldname: "company",
				fieldtype: "Link",
				label: __("Company"),
				options: "Company",
				default: frm.doc.company,
				read_only: 1,
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldname: "customer",
				fieldtype: "Link",
				label: __("Customer"),
				options: "Customer",
				default: frm.doc.customer_filter || "",
				onchange: () => schedule_load(),
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldname: "dynamic_filters_html",
				fieldtype: "HTML",
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldname: "invoice_list_html",
				fieldtype: "HTML",
			},
		],
		primary_action_label: __("Add Selected Invoices"),
		primary_action() {
			const checked = dialog.$wrapper
				.find("input.sipick-inv-check:checked")
				.map((_, el) => $(el).attr("data-name"))
				.get();

			if (!checked.length) {
				frappe.msgprint(__("Please select at least one saved Sales Invoice."));
				return;
			}

			frappe.call({
				method: "dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.add_selected_invoices_to_pick_list",
				args: {
					company: frm.doc.company,
					selected_invoices: checked,
					existing_invoices: existing,
					pick_list: frm.is_new() ? null : frm.doc.name,
				},
				freeze: true,
				freeze_message: __("Verifying draft Sales Invoices..."),
				callback(r) {
					const verified = (r.message && r.message.invoices) || [];
					if (!verified.length) {
						dialog.hide();
						return;
					}

					verified.forEach((inv) => {
						if (!existing.includes(inv.sales_invoice)) {
							const child = frm.add_child("source_invoices");
							child.sales_invoice = inv.sales_invoice;
							child.customer = inv.customer;
							child.customer_name = inv.customer_name;
							child.posting_date = inv.posting_date;
							child.grand_total = inv.grand_total;
							child.status = inv.status || "Draft";
							existing.push(inv.sales_invoice);
						}
					});

					frm.refresh_field("source_invoices");
					frm.dirty();
					dialog.hide();
					sipick_build_items_summary(frm);
				},
			});
		},
	});

	const get_field_meta = (fieldname) =>
		FILTER_FIELDS.find((f) => f.fieldname === fieldname) || FILTER_FIELDS[0];

	const ac_ns = `sipick_ac_${Date.now()}_${Math.floor(Math.random() * 10000)}`;
	const $ac_menu = $(
		'<div class="sipick-ac-menu" style="display:none; position:fixed; z-index:10050; background:var(--card-bg, #ffffff); border:1px solid var(--border-color, #d1d8dd); border-radius:6px; box-shadow:0 6px 18px rgba(0, 0, 0, 0.16); max-height:240px; overflow-y:auto; padding:4px 0; font-size:12.5px;"></div>'
	).appendTo(document.body);
	let ac_timer = null;
	let ac_request_seq = 0;
	let ac_items = [];
	let ac_active_idx = -1;
	let ac_target = null;
	let ac_last_open = { row_id: null, token: null, ts: 0 };

	const close_ac_menu = () => {
		clearTimeout(ac_timer);
		ac_items = [];
		ac_active_idx = -1;
		ac_target = null;
		ac_last_open = { row_id: null, token: null, ts: 0 };
		$ac_menu.hide().empty();
	};

	const position_ac_menu = ($input) => {
		if (!$input || !$input.length || !$input[0].getBoundingClientRect) {
			return;
		}
		const rect = $input[0].getBoundingClientRect();
		const width = Math.max(220, rect.width || 220);
		const space_below = window.innerHeight - rect.bottom - 12;
		const top = space_below >= 120 ? rect.bottom + 2 : Math.max(8, rect.top - 244);
		const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
		$ac_menu.css({
			position: "fixed",
			zIndex: 10050,
			top: `${top}px`,
			left: `${left}px`,
			width: `${width}px`,
		});
	};

	const get_query_token = (raw_val, operator) => {
		const text = String(raw_val || "");
		if (operator === "in") {
			const parts = text.split(",");
			return (parts[parts.length - 1] || "").trim();
		}
		return text.trim();
	};

	const normalize_ac_entries = (raw) => {
		if (!Array.isArray(raw)) {
			return [];
		}
		const out = [];
		const seen = new Set();
		raw.forEach((entry) => {
			let value = "";
			let label = "";
			let description = "";
			if (entry == null) {
				return;
			} else if (typeof entry === "string" || typeof entry === "number") {
				value = String(entry).trim();
				label = value;
			} else if (Array.isArray(entry)) {
				value = entry[0] != null ? String(entry[0]).trim() : "";
				label = value;
				description = entry[1] != null ? String(entry[1]).trim() : "";
			} else if (typeof entry === "object") {
				value =
					entry.value != null
						? String(entry.value).trim()
						: entry.name != null
							? String(entry.name).trim()
							: entry.label != null
								? String(entry.label).trim()
								: "";
				label =
					entry.label != null && String(entry.label).trim()
						? String(entry.label).trim()
						: value;
				description = entry.description ? String(entry.description).trim() : "";
			}
			if (!value || seen.has(value)) {
				return;
			}
			seen.add(value);
			out.push({ value, label: label || value, description });
		});
		return out;
	};

	const update_ac_active = () => {
		const $rows = $ac_menu.find(".sipick-ac-item");
		$rows.removeClass("is-active").css("background", "");
		if (ac_active_idx >= 0 && ac_active_idx < $rows.length) {
			const $active = $rows
				.eq(ac_active_idx)
				.addClass("is-active")
				.css("background", "var(--subtle-fg, #f4f5f7)");
			const el = $active[0];
			if (el && typeof el.scrollIntoView === "function") {
				el.scrollIntoView({ block: "nearest" });
			}
		}
	};

	const apply_ac_selection = (item) => {
		if (!ac_target || !item) {
			return;
		}
		const { $input, state } = ac_target;
		const chosen = item.value != null ? String(item.value) : "";
		if (state.operator === "in") {
			const parts = String(state.value1 || "").split(",");
			parts.pop();
			const prefix = parts.map((p) => p.trim()).filter(Boolean);
			prefix.push(chosen);
			state.value1 = prefix.join(", ");
		} else {
			state.value1 = chosen;
		}
		$input.val(state.value1);
		close_ac_menu();
		clearTimeout(debounce_timer);
		load_invoices();
	};

	const render_ac_items = (items, empty_msg) => {
		if (!ac_target) {
			return;
		}
		ac_items = items || [];
		ac_active_idx = ac_items.length ? 0 : -1;
		if (!ac_items.length) {
			$ac_menu
				.html(
					`<div class="sipick-ac-status" style="padding:8px 10px; font-size:12px; color:var(--text-muted, #6c7680);">${frappe.utils.escape_html(
						empty_msg || __("No matching values")
					)}</div>`
				)
				.show();
			position_ac_menu(ac_target.$input);
			return;
		}

		const html = ac_items
			.map((it, idx) => {
				const primary = frappe.utils.escape_html(it.label || it.value || "");
				const desc_html = it.description
					? `<div class="sipick-ac-desc" style="font-size:11px; color:var(--text-muted, #6c7680); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${frappe.utils.escape_html(
							it.description
					  )}</div>`
					: "";
				const bg_style = idx === ac_active_idx ? "background:var(--subtle-fg, #f4f5f7);" : "";
				return `
				<div class="sipick-ac-item${idx === ac_active_idx ? " is-active" : ""}" data-ac-idx="${idx}" style="padding:6px 10px; cursor:pointer; line-height:1.35; ${bg_style}">
					<div class="sipick-ac-primary" style="font-weight:600; color:var(--heading-color, #1f272e); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${primary}</div>
					${desc_html}
				</div>`;
			})
			.join("");

		$ac_menu.html(html).show();
		position_ac_menu(ac_target.$input);

		$ac_menu
			.find(".sipick-ac-item")
			.on("mouseenter", function () {
				const idx = cint($(this).attr("data-ac-idx"));
				if (idx !== ac_active_idx) {
					ac_active_idx = idx;
					update_ac_active();
				}
			})
			.on("mousedown", function (e) {
				e.preventDefault();
				const idx = cint($(this).attr("data-ac-idx"));
				if (ac_items[idx]) {
					apply_ac_selection(ac_items[idx]);
				}
			});
	};

	const fetch_draft_text_suggestions = (req_id, state, meta, query_txt) => {
		frappe.call({
			method: "dispatching_app.api.get_draft_invoice_field_suggestions",
			args: {
				fieldname: meta.fieldname,
				txt: query_txt,
				company: frm.doc.company || "",
				limit: 20,
			},
			callback(r) {
				if (req_id !== ac_request_seq || !ac_target || ac_target.state !== state) {
					return;
				}
				const normalized = normalize_ac_entries((r && r.message) || []);
				render_ac_items(normalized, __("No matching draft invoice values"));
			},
			error() {
				if (req_id !== ac_request_seq || !ac_target || ac_target.state !== state) {
					return;
				}
				render_ac_items([], __("Unable to load suggestions"));
			},
		});
	};

	const fallback_link_suggestions = (req_id, state, meta, query_txt, wh_filters) => {
		const list_filters = [];
		if (query_txt) {
			list_filters.push([meta.options, "name", "like", `%${query_txt}%`]);
		}
		if (wh_filters && wh_filters.company) {
			list_filters.push([meta.options, "company", "=", wh_filters.company]);
			list_filters.push([meta.options, "is_group", "=", 0]);
		}

		if (frappe.db && typeof frappe.db.get_list === "function") {
			frappe.db
				.get_list(meta.options, {
					fields: ["name"],
					filters: list_filters,
					limit: 20,
					order_by: "modified desc",
				})
				.then((rows) => {
					if (req_id !== ac_request_seq || !ac_target || ac_target.state !== state) {
						return;
					}
					const normalized = normalize_ac_entries(rows || []);
					if (normalized.length) {
						render_ac_items(normalized);
					} else {
						fetch_draft_text_suggestions(req_id, state, meta, query_txt);
					}
				})
				.catch(() => {
					if (req_id !== ac_request_seq || !ac_target || ac_target.state !== state) {
						return;
					}
					fetch_draft_text_suggestions(req_id, state, meta, query_txt);
				});
		} else {
			fetch_draft_text_suggestions(req_id, state, meta, query_txt);
		}
	};

	const fetch_suggestions = ($input, state, meta, options) => {
		const field_type = meta.type || "text";
		if (field_type === "date" || field_type === "number" || state.operator === "between") {
			close_ac_menu();
			return;
		}

		const query_txt = get_query_token($input.val(), state.operator);
		const now = Date.now();
		if (
			options &&
			options.dedupe &&
			ac_last_open.row_id === state.id &&
			ac_last_open.token === query_txt &&
			now - ac_last_open.ts < 300
		) {
			return;
		}
		ac_last_open = { row_id: state.id, token: query_txt, ts: now };
		ac_target = { $input, state, meta };

		if (field_type === "check") {
			const q_lower = query_txt.toLowerCase();
			const check_opts = [
				{ value: "1", label: __("Yes"), description: "1" },
				{ value: "0", label: __("No"), description: "0" },
			].filter(
				(o) =>
					!q_lower ||
					o.label.toLowerCase().includes(q_lower) ||
					o.value.includes(q_lower)
			);
			render_ac_items(check_opts, __("No matching options"));
			return;
		}

		if (field_type === "select") {
			const select_vals = String(meta.options || "")
				.split("\n")
				.map((v) => v.trim())
				.filter(Boolean);
			const q_lower = query_txt.toLowerCase();
			const matched = select_vals
				.filter((v) => !q_lower || v.toLowerCase().includes(q_lower))
				.map((v) => ({ value: v, label: __(v), description: "" }));
			render_ac_items(matched, __("No matching options"));
			return;
		}

		const req_id = ++ac_request_seq;
		$ac_menu
			.html(
				`<div class="sipick-ac-status" style="padding:8px 10px; font-size:12px; color:var(--text-muted, #6c7680);">${__(
					"Searching..."
				)}</div>`
			)
			.show();
		position_ac_menu($input);

		if (field_type === "link" && meta.options) {
			const wh_filters =
				meta.options === "Warehouse" && frm.doc.company
					? { company: frm.doc.company, is_group: 0 }
					: null;
			const search_args = {
				doctype: meta.options,
				txt: query_txt,
				page_length: 20,
				reference_doctype: "Sales Invoice",
			};
			if (wh_filters) {
				search_args.filters = wh_filters;
			}
			frappe.call({
				method: "frappe.desk.search.search_link",
				args: search_args,
				callback(r) {
					if (req_id !== ac_request_seq || !ac_target || ac_target.state !== state) {
						return;
					}
					const normalized = normalize_ac_entries(
						(r && (r.message || r.results)) || []
					);
					if (normalized.length) {
						render_ac_items(normalized);
					} else {
						fallback_link_suggestions(req_id, state, meta, query_txt, wh_filters);
					}
				},
				error() {
					if (req_id !== ac_request_seq || !ac_target || ac_target.state !== state) {
						return;
					}
					fallback_link_suggestions(req_id, state, meta, query_txt, wh_filters);
				},
			});
			return;
		}

		fetch_draft_text_suggestions(req_id, state, meta, query_txt);
	};

	const schedule_suggestions = ($input, state, meta) => {
		clearTimeout(ac_timer);
		ac_timer = setTimeout(() => fetch_suggestions($input, state, meta), 150);
	};

	$(document).on(`mousedown.${ac_ns}`, (e) => {
		if (!$(e.target).closest(".sipick-ac-menu, .sipick-filter-val1").length) {
			close_ac_menu();
		}
	});

	$(window).on(`resize.${ac_ns}`, () => {
		if (ac_target && $ac_menu.is(":visible")) {
			position_ac_menu(ac_target.$input);
		}
	});

	dialog.$wrapper.on(`scroll.${ac_ns}`, () => {
		if (ac_target && $ac_menu.is(":visible")) {
			position_ac_menu(ac_target.$input);
		}
	});

	dialog.$wrapper.on(`hidden.bs.modal.${ac_ns}`, () => {
		close_ac_menu();
		$ac_menu.remove();
		$(document).off(`.${ac_ns}`);
		$(window).off(`.${ac_ns}`);
	});

	const get_active_dynamic_filters = () => {
		const active = [];
		dynamic_rows.forEach((row) => {
			if (!row.fieldname || !row.operator) {
				return;
			}
			if (row.operator === "between") {
				if (row.value1 !== "" && row.value2 !== "") {
					active.push({
						fieldname: row.fieldname,
						operator: row.operator,
						value: [row.value1, row.value2],
					});
				}
			} else if (row.value1 !== "" && row.value1 !== null && row.value1 !== undefined) {
				active.push({
					fieldname: row.fieldname,
					operator: row.operator,
					value: row.value1,
				});
			}
		});
		return active;
	};

	const render_filter_builder = () => {
		close_ac_menu();
		const fb_wrapper = dialog.fields_dict.dynamic_filters_html.$wrapper;
		const rows_html = dynamic_rows
			.map((row) => {
				const meta = get_field_meta(row.fieldname);
				const field_type = meta.type || "text";
				const valid_ops = get_operators_for_type(field_type);
				if (!valid_ops.some((op) => op.value === row.operator)) {
					row.operator = get_default_operator_for_type(field_type);
				}

				const input_type =
					field_type === "date" || field_type === "number" ? field_type : "text";
				const step_attr = input_type === "number" ? 'step="any"' : "";

				const field_opts = FILTER_FIELDS.map(
					(f) =>
						`<option value="${frappe.utils.escape_html(f.fieldname)}" ${
							f.fieldname === row.fieldname ? "selected" : ""
						}>${frappe.utils.escape_html(f.label)}</option>`
				).join("");

				const op_opts = valid_ops
					.map(
						(op) =>
							`<option value="${frappe.utils.escape_html(op.value)}" ${
								op.value === row.operator ? "selected" : ""
							}>${frappe.utils.escape_html(op.label)}</option>`
					)
					.join("");

				let value_html = "";
				if (row.operator === "between") {
					value_html = `<div class="sipick-filter-between" style="display:flex; flex-wrap:nowrap; align-items:center; gap:6px; width:100%;">
								<input type="${input_type}" ${step_attr} class="form-control sipick-filter-val1" style="flex:1 1 50%; width:50%; min-width:0; height:32px; margin:0;" value="${frappe.utils.escape_html(
						row.value1 || ""
					)}" placeholder="${__("From")}" />
								<input type="${input_type}" ${step_attr} class="form-control sipick-filter-val2" style="flex:1 1 50%; width:50%; min-width:0; height:32px; margin:0;" value="${frappe.utils.escape_html(
						row.value2 || ""
					)}" placeholder="${__("To")}" />
							</div>`;
				} else {
					const placeholder =
						row.operator === "in"
							? __("Comma-separated values")
							: field_type === "check"
								? __("Yes (1) or No (0)")
								: meta.options && field_type === "link"
									? __("Search {0}...", [__(meta.label)])
									: field_type === "select"
										? __("Select {0}...", [__(meta.label)])
										: __("Value");
					value_html = `<input type="${input_type}" ${step_attr} autocomplete="off" class="form-control sipick-filter-val1" style="width:100%; height:32px; margin:0;" value="${frappe.utils.escape_html(
						row.value1 || ""
					)}" placeholder="${frappe.utils.escape_html(placeholder)}" />`;
				}

				return `
				<div class="sipick-filter-row" data-row-id="${row.id}" style="display:flex; flex-wrap:nowrap; align-items:center; gap:8px; margin-bottom:8px; width:100%;">
					<select class="form-control sipick-filter-field" style="flex:0 0 26%; width:26%; min-width:0; height:32px; margin:0;">${field_opts}</select>
					<select class="form-control sipick-filter-op" style="flex:0 0 24%; width:24%; min-width:0; height:32px; margin:0;">${op_opts}</select>
					<div class="sipick-filter-value-wrap" style="flex:1 1 auto; min-width:0; margin:0;">${value_html}</div>
					<button type="button" class="btn btn-xs btn-default sipick-filter-remove" style="flex:0 0 28px; width:28px; height:32px; padding:0; display:inline-flex; align-items:center; justify-content:center; margin:0; white-space:nowrap;" title="${__(
						"Remove Filter"
					)}">&times;</button>
				</div>`;
			})
			.join("");

		fb_wrapper.html(`
			<div class="sipick-filter-builder">
				${rows_html ? `<div class="sipick-filter-rows">${rows_html}</div>` : ""}
				<div class="sipick-filter-actions" style="display:flex; justify-content:space-between; align-items:center; margin-top:6px; gap:8px;">
					<button type="button" class="btn btn-xs btn-default sipick-add-filter-btn">
						+ ${__("Add a Filter")}
					</button>
					<button type="button" class="btn btn-xs btn-default sipick-clear-filters-btn">
						${__("Clear Filters")}
					</button>
				</div>
			</div>
		`);

		fb_wrapper.find(".sipick-add-filter-btn").on("click", () => {
			const default_meta = FILTER_FIELDS[0] || DEFAULT_FILTER_FIELDS[0];
			dynamic_rows.push({
				id: ++row_seq,
				fieldname: default_meta.fieldname,
				operator: get_default_operator_for_type(default_meta.type),
				value1: "",
				value2: "",
			});
			render_filter_builder();
		});

		fb_wrapper.find(".sipick-clear-filters-btn").on("click", () => {
			dynamic_rows.length = 0;
			dialog.set_value("invoice_name", "");
			dialog.set_value("customer", "");
			render_filter_builder();
			load_invoices();
		});

		fb_wrapper.find(".sipick-filter-row").each(function () {
			const $row = $(this);
			const id = cint($row.attr("data-row-id"));
			const state = dynamic_rows.find((r) => r.id === id);
			if (!state) return;

			$row.find(".sipick-filter-field").on("change", function () {
				state.fieldname = $(this).val();
				const next_meta = get_field_meta(state.fieldname);
				const valid_ops = get_operators_for_type(next_meta.type);
				if (!valid_ops.some((op) => op.value === state.operator)) {
					state.operator = get_default_operator_for_type(next_meta.type);
				}
				state.value1 = "";
				state.value2 = "";
				render_filter_builder();
				schedule_load();
			});

			$row.find(".sipick-filter-op").on("change", function () {
				state.operator = $(this).val();
				if (state.operator !== "between") {
					state.value2 = "";
				}
				render_filter_builder();
				schedule_load();
			});

			const $val1 = $row.find(".sipick-filter-val1");
			const row_meta = get_field_meta(state.fieldname);
			const row_type = row_meta.type || "text";
			const supports_ac =
				state.operator !== "between" &&
				row_type !== "date" &&
				row_type !== "number";

			if (supports_ac) {
				$val1.on("focus", function () {
					fetch_suggestions($(this), state, row_meta, { dedupe: true });
				});

				$val1.on("click", function () {
					fetch_suggestions($(this), state, row_meta, { dedupe: true });
				});

				$val1.on("keydown", function (e) {
					if (e.key === "ArrowDown") {
						e.preventDefault();
						if ($ac_menu.is(":visible") && ac_items.length) {
							ac_active_idx = (ac_active_idx + 1) % ac_items.length;
							update_ac_active();
						} else {
							fetch_suggestions($(this), state, row_meta);
						}
					} else if (e.key === "ArrowUp") {
						if ($ac_menu.is(":visible") && ac_items.length) {
							e.preventDefault();
							ac_active_idx = (ac_active_idx - 1 + ac_items.length) % ac_items.length;
							update_ac_active();
						}
					} else if (e.key === "Enter") {
						if ($ac_menu.is(":visible") && ac_active_idx >= 0 && ac_items[ac_active_idx]) {
							e.preventDefault();
							e.stopPropagation();
							apply_ac_selection(ac_items[ac_active_idx]);
						}
					} else if (e.key === "Escape") {
						if ($ac_menu.is(":visible")) {
							e.preventDefault();
							e.stopPropagation();
							close_ac_menu();
						}
					}
				});
			}

			$val1.on("input change", function () {
				state.value1 = $(this).val();
				schedule_load();
				if (supports_ac && $(this).is(":focus")) {
					schedule_suggestions($(this), state, row_meta);
				}
			});

			$row.find(".sipick-filter-val2").on("input change", function () {
				state.value2 = $(this).val();
				schedule_load();
			});

			$row.find(".sipick-filter-remove").on("click", () => {
				const idx = dynamic_rows.findIndex((r) => r.id === id);
				if (idx !== -1) {
					dynamic_rows.splice(idx, 1);
				}
				render_filter_builder();
				load_invoices();
			});
		});
	};

	const update_selection_meta = () => {
		const wrapper = dialog.fields_dict.invoice_list_html.$wrapper;
		const $checks = wrapper.find("input.sipick-inv-check");
		const $checked = $checks.filter(":checked");
		const total = $checks.length;
		const selected = $checked.length;
		const $master = wrapper.find(".sipick-inv-check-all");

		if ($master.length) {
			$master.prop("checked", total > 0 && selected === total);
			$master.prop("indeterminate", selected > 0 && selected < total);
		}
		wrapper
			.find(".sipick-modal-footer-meta")
			.text(
				__("{0} draft invoice(s) found \u2022 {1} selected", [total, selected])
			);
	};

	const load_invoices = () => {
		const seq = ++request_seq;
		const values = dialog.get_values() || {};
		const wrapper = dialog.fields_dict.invoice_list_html.$wrapper;

		wrapper.html(
			`<div class="sipick-modal-empty">${__("Loading draft Sales Invoices...")}</div>`
		);

		frappe.call({
			method: "dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.get_draft_sales_invoices",
			args: {
				company: frm.doc.company,
				customer: values.customer || null,
				invoice_name: values.invoice_name || null,
				exclude_invoices: existing,
				dynamic_filters: get_active_dynamic_filters(),
			},
			callback(r) {
				if (seq !== request_seq) {
					return;
				}
				const list = r.message || [];
				if (!list.length) {
					wrapper.html(
						`<div class="sipick-modal-empty">${__(
							"No draft Sales Invoices found for the selected filters."
						)}</div>`
					);
					return;
				}

				const rows = list
					.map((inv) => {
						const safe_name = frappe.utils.escape_html(inv.name);
						const safe_customer = frappe.utils.escape_html(
							inv.customer_name || inv.customer || ""
						);
						const posting_date = inv.posting_date
							? frappe.datetime.str_to_user(inv.posting_date)
							: "";
						const grand_total = format_currency(inv.grand_total, inv.currency);
						const status_label = frappe.utils.escape_html(inv.status || "Draft");
						const inv_href = frappe.utils.get_form_link(
							"Sales Invoice",
							inv.name,
							true,
							`<strong>${safe_name}</strong>`
						);

						return `
						<tr class="sipick-modal-row">
							<td class="text-center">
								<input type="checkbox" class="sipick-inv-check" data-name="${safe_name}" />
							</td>
							<td>${inv_href}</td>
							<td>${safe_customer}</td>
							<td>${frappe.utils.escape_html(posting_date)}</td>
							<td class="text-right">${grand_total}</td>
							<td><span class="indicator-pill gray"><span>${status_label}</span></span></td>
						</tr>`;
					})
					.join("");

				wrapper.html(`
					<div class="sipick-modal-table-wrap">
						<table class="table table-bordered table-hover sipick-modal-table">
							<thead>
								<tr>
									<th class="text-center" style="width: 38px;">
										<input type="checkbox" class="sipick-inv-check-all" />
									</th>
									<th>${__("Sales Invoice")}</th>
									<th>${__("Customer")}</th>
									<th>${__("Posting Date")}</th>
									<th class="text-right">${__("Grand Total")}</th>
									<th>${__("Status")}</th>
								</tr>
							</thead>
							<tbody>${rows}</tbody>
						</table>
					</div>
					<div class="sipick-modal-footer-meta"></div>
				`);

				wrapper.find(".sipick-inv-check-all").on("change", function () {
					wrapper.find("input.sipick-inv-check").prop("checked", this.checked);
					update_selection_meta();
				});

				wrapper.find("input.sipick-inv-check").on("change", () => {
					update_selection_meta();
				});

				wrapper.find("tr.sipick-modal-row").on("click", function (e) {
					if ($(e.target).is("input, a") || $(e.target).closest("a").length) {
						return;
					}
					const $cb = $(this).find("input.sipick-inv-check");
					$cb.prop("checked", !$cb.prop("checked")).trigger("change");
				});

				update_selection_meta();
			},
		});
	};

	const refresh_field_selects_in_place = () => {
		const fb_wrapper = dialog.fields_dict.dynamic_filters_html.$wrapper;
		const $selects = fb_wrapper.find("select.sipick-filter-field");
		if (!$selects.length) {
			render_filter_builder();
			return;
		}
		$selects.each(function () {
			const $sel = $(this);
			const current = $sel.val();
			const opts_html = FILTER_FIELDS.map(
				(f) =>
					`<option value="${frappe.utils.escape_html(f.fieldname)}" ${
						f.fieldname === current ? "selected" : ""
					}>${frappe.utils.escape_html(f.label)}</option>`
			).join("");
			$sel.html(opts_html);
		});
	};

	dialog.fields_dict.invoice_name.$input.on("input", () => schedule_load());
	dialog.show();
	render_filter_builder();
	load_invoices();

	frappe.model.with_doctype("Sales Invoice", () => {
		const meta_fields = build_fields_from_meta();
		if (meta_fields.length) {
			frappe._sipick_si_filter_fields = meta_fields;
			FILTER_FIELDS = meta_fields;
			if (dialog.$wrapper && dialog.$wrapper.is(":visible")) {
				refresh_field_selects_in_place();
			}
			return;
		}
		if (!Array.isArray(frappe._sipick_si_filter_fields) || !frappe._sipick_si_filter_fields.length) {
			frappe.call({
				method: "dispatching_app.api.get_sales_invoice_filter_fields",
				callback(r) {
					if (Array.isArray(r.message) && r.message.length) {
						frappe._sipick_si_filter_fields = r.message;
						FILTER_FIELDS = r.message;
						if (dialog.$wrapper && dialog.$wrapper.is(":visible")) {
							refresh_field_selects_in_place();
						}
					}
				},
			});
		}
	});
}

function sipick_build_items_summary(frm) {
	if (!frm.doc.source_invoices || !frm.doc.source_invoices.length) {
		frappe.msgprint(__("Please add at least one saved Sales Invoice in Source Invoices."));
		return;
	}

	const run_build = (default_warehouse) => {
		frm.call({
			method: "build_items_summary",
			doc: frm.doc,
			args: { default_warehouse: default_warehouse || null },
			freeze: true,
			freeze_message: __("Building items summary from saved Sales Invoices..."),
			callback(r) {
				if (r.message) {
					frm.clear_table("items");
					(r.message.items || []).forEach((row) => {
						if (!row || !row.item_code) {
							return;
						}
						const qty = flt(row.qty);
						const picked_qty =
							row.picked_qty !== undefined && row.picked_qty !== null && row.picked_qty !== ""
								? flt(row.picked_qty)
								: qty;
						frm.add_child("items", {
							item_code: row.item_code,
							sales_invoice: row.sales_invoice || "",
							customer_name: row.customer_name || "",
							qty: qty,
							picked_qty: picked_qty,
							item_name: row.item_name || "",
							description: row.description || "",
							warehouse: row.warehouse || "",
							uom: row.uom || "",
							stock_uom: row.stock_uom || "",
							conversion_factor: flt(row.conversion_factor) || 1.0,
							stock_qty: flt(row.stock_qty),
							picked: qty > 0 && picked_qty >= qty ? 1 : 0,
							batch_no: row.batch_no || "",
							serial_no: row.serial_no || "",
							serial_and_batch_bundle: row.serial_and_batch_bundle || "",
							sales_invoice_item: row.sales_invoice_item || "",
							source_invoice_refs: row.source_invoice_refs || "",
						});
					});
					frm.refresh_field("items");
					sipick_decorate_column_headers(frm);
					sipick_apply_column_filters(frm);
					frm.dirty();
					if (r.message.item_summary_html) {
						frm.fields_dict.item_summary_html.$wrapper.html(r.message.item_summary_html);
					} else {
						sipick_render_summary(frm);
					}
					frappe.show_alert({
						message: __("Built {0} item row(s) from saved Sales Invoices.", [
							(r.message.items || []).length,
						]),
						indicator: "green",
					});
				}
			},
		});
	};

	run_build(null);
}

function sipick_setup_auto_adjust_grid_button(frm) {
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (!grid || !grid.wrapper) {
		return;
	}
	grid.wrapper.find(".sipick-auto-adjust-btn").remove();

	if (cint(frm.doc.docstatus) !== 0) {
		return;
	}

	if (typeof grid.add_custom_button === "function") {
		const $btn = grid.add_custom_button(__("Auto Adjust Picked Qty to Stock"), () => {
			sipick_auto_adjust_picked_qty_to_stock(frm);
		});
		if ($btn) {
			$btn.addClass("sipick-auto-adjust-btn btn-default");
		}
	} else if (grid.grid_buttons && grid.grid_buttons.length) {
		$(
			`<button type="button" class="btn btn-xs btn-default sipick-auto-adjust-btn" style="margin-left: 6px;">${__(
				"Auto Adjust Picked Qty to Stock"
			)}</button>`
		)
			.on("click", () => sipick_auto_adjust_picked_qty_to_stock(frm))
			.appendTo(grid.grid_buttons);
	}
}

function sipick_auto_adjust_picked_qty_to_stock(frm) {
	if (cint(frm.doc.docstatus) !== 0) {
		frappe.msgprint(__("Only draft Pick Lists can auto-adjust Picked Qty."));
		return;
	}

	const items = frm.doc.items || [];
	if (!items.length) {
		frappe.msgprint(__("Please build items before auto-adjusting Picked Qty."));
		return;
	}

	const updates = [];
	let adjusted_count = 0;
	let zeroed_count = 0;

	items.forEach((row) => {
		const avail = Math.max(0, flt(row.stock_qty));
		const req = flt(row.qty);
		const adjusted_qty = Math.min(req, avail);
		if (flt(row.picked_qty) !== adjusted_qty) {
			adjusted_count += 1;
			if (adjusted_qty === 0) {
				zeroed_count += 1;
			}
			updates.push(frappe.model.set_value(row.doctype, row.name, "picked_qty", adjusted_qty));
		} else {
			const expected_picked = req > 0 && flt(row.picked_qty) >= req ? 1 : 0;
			if (cint(row.picked) !== expected_picked) {
				row.picked = expected_picked;
			}
		}
	});

	Promise.all(updates).then(() => {
		if (adjusted_count > 0) {
			frm.dirty();
		}
		sipick_render_summary(frm);
		if (adjusted_count > 0) {
			const msg =
				zeroed_count > 0
					? __(
							"Adjusted Picked Qty on {0} of {1} row(s) based on available Stock Qty ({2} set to 0 due to no stock).",
							[adjusted_count, items.length, zeroed_count]
					  )
					: __("Adjusted Picked Qty on {0} of {1} row(s) based on available Stock Qty.", [
							adjusted_count,
							items.length,
					  ]);
			frappe.show_alert({ message: msg, indicator: "blue" });
		} else {
			frappe.show_alert({
				message: __("All {0} row(s) already match available Stock Qty.", [items.length]),
				indicator: "green",
			});
		}
	});
}

function sipick_format_qty(val) {
	const num = flt(val);
	if (typeof frappe.format === "function") {
		return frappe.format(num, { fieldtype: "Float" });
	}
	return String(flt(num, 3));
}

function sipick_format_generated_on() {
	if (typeof moment === "function") {
		return moment().format("DD-MM-YYYY HH:mm:ss");
	}
	const d = new Date();
	const pad = (n) => String(n).padStart(2, "0");
	return `${pad(d.getDate())}-${pad(d.getMonth() + 1)}-${d.getFullYear()} ${pad(
		d.getHours()
	)}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function sipick_open_combined_print(frm) {
	if (!frm.doc.items || !frm.doc.items.length) {
		frappe.msgprint(__("Please build items before printing Summary & Invoices."));
		return;
	}
	const run = () => {
		frappe.call({
			method: "dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.get_combined_picklist_html",
			args: { pick_list: frm.doc.name },
			freeze: true,
			freeze_message: __("Preparing Item Summary & Sales Invoices print view..."),
			callback(r) {
				if (!r.message) return;
				const win = window.open("", "_blank");
				if (!win) {
					frappe.msgprint(__("Please allow popups to preview the combined print view."));
					return;
				}
				win.document.open();
				win.document.write(r.message);
				win.document.close();
				win.focus();
				setTimeout(() => {
					win.print();
				}, 350);
			},
		});
	};

	if (frm.doc.docstatus === 0 && frm.is_dirty()) {
		frm.save().then(() => run());
	} else {
		run();
	}
}

function sipick_download_combined_pdf(frm) {
	if (!frm.doc.items || !frm.doc.items.length) {
		frappe.msgprint(__("Please build items before downloading Dispatch PDF."));
		return;
	}
	const run = () => {
		const url =
			"/api/method/dispatching_app.sales_invoice_picklist.doctype.sales_invoice_pick_list.sales_invoice_pick_list.get_combined_picklist_pdf" +
			`?pick_list=${encodeURIComponent(frm.doc.name)}`;
		window.open(url, "_blank");
	};

	if (frm.doc.docstatus === 0 && frm.is_dirty()) {
		frm.save().then(() => run());
	} else {
		run();
	}
}

function sipick_render_summary(frm) {
	const wrapper = frm.fields_dict.item_summary_html && frm.fields_dict.item_summary_html.$wrapper;
	if (!wrapper) {
		return;
	}

	const sources = (frm.doc.source_invoices || []).filter((r) => r.sales_invoice);
	const items = frm.doc.items || [];

	if (!sources.length && !items.length) {
		wrapper.html(
			`<div class="sipick-empty-state">${__(
				"Click Actions \u2192 Get Saved Sales Invoices to load Draft Sales Invoices."
			)}</div>`
		);
		return;
	}

	const invoice_set = new Set([
		...sources.map((r) => r.sales_invoice),
		...items.map((r) => r.sales_invoice).filter(Boolean),
	]);
	const invoice_count = invoice_set.size;

	// Group strictly by item_code across all loaded saved Sales Invoices
	const summary_map = new Map();
	items.forEach((item) => {
		const code = item.item_code || "";
		if (!code) {
			return;
		}
		if (!summary_map.has(code)) {
			summary_map.set(code, {
				item_code: code,
				item_name: item.item_name || "",
				stock_qty: 0,
				qty: 0,
				picked_qty: 0,
				_seen_warehouses: new Set(),
			});
		}
		const bucket = summary_map.get(code);
		if (!bucket.item_name && item.item_name) {
			bucket.item_name = item.item_name;
		}
		const wh_key = item.warehouse || "__ALL__";
		if (!bucket._seen_warehouses.has(wh_key)) {
			bucket._seen_warehouses.add(wh_key);
			bucket.stock_qty += flt(item.stock_qty);
		}
		bucket.qty += flt(item.qty);
		bucket.picked_qty += flt(item.picked_qty);
	});

	const summary_rows = Array.from(summary_map.values()).sort((a, b) => {
		const code_cmp = (a.item_code || "").localeCompare(b.item_code || "", undefined, {
			sensitivity: "base",
		});
		if (code_cmp !== 0) return code_cmp;
		return (a.item_name || "").localeCompare(b.item_name || "", undefined, {
			sensitivity: "base",
		});
	});

	const unique_items = summary_rows.length;
	const total_stock_qty = summary_rows.reduce((acc, r) => acc + flt(r.stock_qty), 0);
	const total_qty = summary_rows.reduce((acc, r) => acc + flt(r.qty), 0);
	const total_picked = summary_rows.reduce((acc, r) => acc + flt(r.picked_qty), 0);
	const pct = total_qty > 0 ? Math.min(100, (total_picked / total_qty) * 100) : 0;
	const generated_on = sipick_format_generated_on();

	const rows_html = summary_rows
		.map((bucket, idx) => {
			const stock_qty = flt(bucket.stock_qty);
			const qty = flt(bucket.qty);
			const picked = flt(bucket.picked_qty);
			const is_shortage = qty > stock_qty || picked > stock_qty;
			const is_diff = picked !== qty;

			const row_classes = [];
			if (is_shortage) {
				row_classes.push("sipick-summary-row-shortage");
			} else if (is_diff) {
				row_classes.push("sipick-summary-row-diff");
			}
			const row_cls = row_classes.length ? ` class="${row_classes.join(" ")}"` : "";
			const stock_cls = is_shortage ? "text-right sipick-stock-shortage" : "text-right";
			const picked_cls = is_diff ? "text-right sipick-qty-diff" : "text-right";
			return `
				<tr${row_cls}>
					<td class="text-muted">${idx + 1}</td>
					<td><strong>${frappe.utils.escape_html(bucket.item_code)}</strong></td>
					<td>${frappe.utils.escape_html(bucket.item_name)}</td>
					<td class="${stock_cls}">${sipick_format_qty(stock_qty)}</td>
					<td class="text-right">${sipick_format_qty(qty)}</td>
					<td class="${picked_cls}">${sipick_format_qty(picked)}</td>
				</tr>
			`;
		})
		.join("");

	const body =
		rows_html ||
		`<tr><td colspan="6" class="text-center text-muted">${__(
			"No items built yet."
		)}</td></tr>`;

	wrapper.html(`
		<div class="sipick-summary-wrapper">
			<div class="sipick-summary-meta">
				<span><strong>${__("Item Summary")}</strong></span>
				<span class="text-muted">${__("Generated On")}: <strong>${frappe.utils.escape_html(generated_on)}</strong></span>
			</div>
			<div class="sipick-kpi-grid">
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">${__("Saved Invoices")}</div>
					<div class="sipick-kpi-value">${invoice_count}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">${__("Unique Items")}</div>
					<div class="sipick-kpi-value">${unique_items}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">${__("Total Stock Qty")}</div>
					<div class="sipick-kpi-value">${sipick_format_qty(total_stock_qty)}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">${__("Total Qty")}</div>
					<div class="sipick-kpi-value">${sipick_format_qty(total_qty)}</div>
				</div>
				<div class="sipick-kpi-card">
					<div class="sipick-kpi-label">${__("Total Picked Qty")}</div>
					<div class="sipick-kpi-value">${sipick_format_qty(total_picked)}</div>
				</div>
			</div>
			<div class="sipick-progress-wrap">
				<div class="sipick-progress-header">
					<span>${__("Picking Completion")}</span>
					<span><strong>${pct.toFixed(1)}%</strong></span>
				</div>
				<div class="sipick-progress-track">
					<div class="sipick-progress-bar ${pct >= 100 ? "is-complete" : ""}" style="width: ${pct.toFixed(1)}%;"></div>
				</div>
			</div>
			<div class="sipick-table-scroll">
				<table class="sipick-summary-table">
					<thead>
						<tr>
							<th style="width: 48px;">${__("Sr#")}</th>
							<th>${__("Item Code")}</th>
							<th>${__("Item Name")}</th>
							<th class="text-right">${__("Stock Qty")}</th>
							<th class="text-right">${__("Qty")}</th>
							<th class="text-right">${__("Picked Qty")}</th>
						</tr>
					</thead>
					<tbody>${body}</tbody>
					<tfoot>
						<tr>
							<td></td>
							<td><strong>${__("Total")}</strong></td>
							<td class="text-muted">${__("{0} item(s)", [unique_items])}</td>
							<td class="text-right"><strong>${sipick_format_qty(total_stock_qty)}</strong></td>
							<td class="text-right"><strong>${sipick_format_qty(total_qty)}</strong></td>
							<td class="text-right"><strong>${sipick_format_qty(total_picked)}</strong></td>
						</tr>
					</tfoot>
				</table>
			</div>
		</div>
	`);
}

const SIPICK_FILTERABLE_COLUMNS = [
	{ fieldname: "item_code", label: __("Item"), numeric: false },
	{ fieldname: "item_name", label: __("Item Name"), numeric: false },
	{ fieldname: "sales_invoice", label: __("Sales Invoice"), numeric: false },
	{ fieldname: "customer_name", label: __("Customer Name"), numeric: false },
	{ fieldname: "stock_qty", label: __("Stock Qty"), numeric: true },
	{ fieldname: "qty", label: __("Qty"), numeric: true },
	{ fieldname: "picked_qty", label: __("Picked Qty"), numeric: true },
];

function sipick_get_col_value_str(doc, fieldname, numeric) {
	if (!doc) return "";
	if (numeric) {
		return String(flt(doc[fieldname]));
	}
	return String(doc[fieldname] || "").trim();
}

function sipick_close_col_popover() {
	$(".sipick-col-popover").remove();
	$(document).off(".sipickColPopover");
}

function sipick_setup_column_filters(frm) {
	frm._item_col_filters = frm._item_col_filters || {};
	const field_wrapper = frm.fields_dict.items && frm.fields_dict.items.$wrapper;
	if (!field_wrapper) {
		return;
	}

	const allowed = new Set(SIPICK_FILTERABLE_COLUMNS.map((c) => c.fieldname));

	field_wrapper
		.off("click.sipickColFilter")
		.on("click.sipickColFilter", ".grid-heading-row .grid-static-col[data-fieldname]", function (e) {
			if (
				$(e.target).is(".ui-resizable-handle") ||
				$(e.target).closest(".grid-row-check").length
			) {
				return;
			}
			const fieldname = $(this).attr("data-fieldname");
			if (!allowed.has(fieldname)) {
				return;
			}
			e.preventDefault();
			e.stopPropagation();
			sipick_open_col_popover(frm, fieldname, $(this));
		});

	sipick_decorate_column_headers(frm);
}

function sipick_decorate_column_headers(frm) {
	const field_wrapper = frm.fields_dict.items && frm.fields_dict.items.$wrapper;
	if (!field_wrapper) {
		return;
	}
	const filters = frm._item_col_filters || {};
	const allowed = new Set(SIPICK_FILTERABLE_COLUMNS.map((c) => c.fieldname));

	field_wrapper.find(".grid-heading-row .grid-static-col[data-fieldname]").each(function () {
		const $col = $(this);
		const fieldname = $col.attr("data-fieldname");
		if (!allowed.has(fieldname)) {
			return;
		}
		$col.addClass("sipick-col-header-clickable");
		const state = filters[fieldname];
		const is_active = Boolean(
			state && ((state.selected && state.selected.size > 0) || (state.search && state.search.trim()))
		);
		$col.toggleClass("sipick-col-filtered", is_active);

		let $icon = $col.find(".sipick-col-filter-icon");
		if (!$icon.length) {
			const $target = $col.find(".static-area").length ? $col.find(".static-area") : $col;
			$icon = $(
				'<span class="sipick-col-filter-icon" title="' +
					frappe.utils.escape_html(__("Click to filter")) +
					'">&#9662;</span>'
			);
			$target.append($icon);
		}
	});
}

function sipick_open_col_popover(frm, fieldname, $header_el) {
	const existing_for = $(".sipick-col-popover").attr("data-fieldname");
	sipick_close_col_popover();
	if (existing_for === fieldname) {
		return;
	}

	const col_meta = SIPICK_FILTERABLE_COLUMNS.find((c) => c.fieldname === fieldname);
	if (!col_meta) return;

	frm._item_col_filters = frm._item_col_filters || {};
	if (!frm._item_col_filters[fieldname]) {
		frm._item_col_filters[fieldname] = { search: "", selected: new Set() };
	}
	const state = frm._item_col_filters[fieldname];

	// Collect distinct values across frm.doc.items
	const counts = new Map();
	(frm.doc.items || []).forEach((doc) => {
		const val = sipick_get_col_value_str(doc, fieldname, col_meta.numeric);
		counts.set(val, (counts.get(val) || 0) + 1);
	});

	const distinct_vals = Array.from(counts.keys()).sort((a, b) => {
		if (col_meta.numeric) {
			return flt(a) - flt(b);
		}
		return a.localeCompare(b, undefined, { sensitivity: "base" });
	});

	const $popover = $(`
		<div class="sipick-col-popover" data-fieldname="${frappe.utils.escape_html(fieldname)}">
			<div class="sipick-col-popover-head">
				<span><strong>${frappe.utils.escape_html(col_meta.label)}</strong></span>
				<button type="button" class="btn btn-xs btn-link sipick-col-clear-btn">${__(
					"Clear"
				)}</button>
			</div>
			<div class="sipick-col-popover-search">
				<input type="text" class="form-control input-xs sipick-col-search-input"
					value="${frappe.utils.escape_html(state.search || "")}"
					placeholder="${frappe.utils.escape_html(__("Search {0}...", [col_meta.label]))}" />
			</div>
			<div class="sipick-col-popover-list"></div>
			<div class="sipick-col-popover-foot">
				<button type="button" class="btn btn-xs btn-default sipick-col-select-matching">${__(
					"Select Matching"
				)}</button>
				<button type="button" class="btn btn-xs btn-primary sipick-col-done-btn">${__(
					"Done"
				)}</button>
			</div>
		</div>
	`);

	const render_list = () => {
		const term = (state.search || "").trim().toLowerCase();
		const matching = distinct_vals.filter((v) =>
			!term ? true : (v || "(empty)").toLowerCase().includes(term)
		);
		const $list = $popover.find(".sipick-col-popover-list");

		if (!matching.length) {
			$list.html(
				`<div class="sipick-col-popover-empty">${__("No matching values")}</div>`
			);
			return;
		}

		const items_html = matching
			.map((val) => {
				const checked = state.selected.has(val) ? "checked" : "";
				const display = val !== "" ? frappe.utils.escape_html(val) : `<em>${__("(Empty)")}</em>`;
				const count = counts.get(val) || 0;
				return `
				<label class="sipick-col-popover-item">
					<input type="checkbox" class="sipick-col-val-check" data-val="${frappe.utils.escape_html(
						val
					)}" ${checked} />
					<span class="sipick-col-val-text">${display}</span>
					<span class="sipick-col-val-count">${count}</span>
				</label>`;
			})
			.join("");

		$list.html(items_html);

		$list.find(".sipick-col-val-check").on("change", function () {
			const val = $(this).attr("data-val");
			if (this.checked) {
				state.selected.add(val);
			} else {
				state.selected.delete(val);
			}
			sipick_apply_column_filters(frm);
		});
	};

	$("body").append($popover);
	const rect = $header_el[0].getBoundingClientRect();
	const pop_width = 250;
	const left = Math.max(
		8,
		Math.min(rect.left + window.scrollX, window.innerWidth + window.scrollX - pop_width - 12)
	);
	const top = rect.bottom + window.scrollY + 4;
	$popover.css({ top: `${top}px`, left: `${left}px`, width: `${pop_width}px` });

	render_list();

	const $input = $popover.find(".sipick-col-search-input");
	$input.focus();

	$input.on("input", function () {
		state.search = $(this).val() || "";
		render_list();
		sipick_apply_column_filters(frm);
	});

	$input.on("keydown", function (e) {
		if (e.key === "Enter") {
			e.preventDefault();
			const term = (state.search || "").trim().toLowerCase();
			if (term) {
				const matching = distinct_vals.filter((v) =>
					(v || "").toLowerCase().includes(term)
				);
				state.selected = new Set(matching);
				sipick_apply_column_filters(frm);
			}
			sipick_close_col_popover();
		} else if (e.key === "Escape") {
			sipick_close_col_popover();
		}
	});

	$popover.find(".sipick-col-select-matching").on("click", () => {
		const term = (state.search || "").trim().toLowerCase();
		const matching = distinct_vals.filter((v) =>
			!term ? true : (v || "").toLowerCase().includes(term)
		);
		matching.forEach((v) => state.selected.add(v));
		render_list();
		sipick_apply_column_filters(frm);
	});

	$popover.find(".sipick-col-clear-btn").on("click", () => {
		state.search = "";
		state.selected.clear();
		$input.val("");
		render_list();
		sipick_apply_column_filters(frm);
	});

	$popover.find(".sipick-col-done-btn").on("click", () => {
		sipick_close_col_popover();
	});

	setTimeout(() => {
		$(document).on("mousedown.sipickColPopover", (e) => {
			if (
				!$(e.target).closest(".sipick-col-popover").length &&
				!$(e.target).closest($header_el).length
			) {
				sipick_close_col_popover();
			}
		});
		$(document).on("keydown.sipickColPopover", (e) => {
			if (e.key === "Escape") {
				sipick_close_col_popover();
			}
		});
	}, 0);
}

function sipick_apply_column_filters(frm) {
	const field_wrapper = frm.fields_dict.items && frm.fields_dict.items.$wrapper;
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (!field_wrapper || !grid || !grid.grid_rows) {
		return;
	}

	const filters = frm._item_col_filters || {};
	const active_entries = [];
	SIPICK_FILTERABLE_COLUMNS.forEach((col) => {
		const state = filters[col.fieldname];
		if (!state) return;
		const has_sel = state.selected && state.selected.size > 0;
		const has_search = state.search && state.search.trim().length > 0;
		if (has_sel || has_search) {
			active_entries.push({ col, state, has_sel, has_search });
		}
	});

	let visible_count = 0;
	const total_count = grid.grid_rows.length;

	grid.grid_rows.forEach((grid_row) => {
		const doc = grid_row.doc || {};
		let visible = true;
		for (const entry of active_entries) {
			const val = sipick_get_col_value_str(doc, entry.col.fieldname, entry.col.numeric);
			if (entry.has_sel) {
				if (!entry.state.selected.has(val)) {
					visible = false;
					break;
				}
			} else if (entry.has_search) {
				const term = entry.state.search.trim().toLowerCase();
				if (!val.toLowerCase().includes(term)) {
					visible = false;
					break;
				}
			}
		}
		$(grid_row.row).toggle(visible);
		if (visible) {
			visible_count += 1;
		}
	});

	sipick_decorate_column_headers(frm);
	sipick_render_filter_bar(frm, active_entries, visible_count, total_count);
}

function sipick_render_filter_bar(frm, active_entries, visible_count, total_count) {
	const field_wrapper = frm.fields_dict.items && frm.fields_dict.items.$wrapper;
	if (!field_wrapper) {
		return;
	}
	let $bar = field_wrapper.find(".sipick-col-filter-bar");
	if (!active_entries.length) {
		$bar.remove();
		return;
	}

	if (!$bar.length) {
		$bar = $('<div class="sipick-col-filter-bar"></div>');
		field_wrapper.prepend($bar);
	}

	const chips = active_entries
		.map(({ col, state, has_sel }) => {
			const summary = has_sel
				? Array.from(state.selected).slice(0, 3).join(", ") +
				  (state.selected.size > 3 ? ` (+${state.selected.size - 3})` : "")
				: `"${state.search.trim()}"`;
			return `
			<span class="sipick-col-filter-chip" data-fieldname="${frappe.utils.escape_html(
				col.fieldname
			)}">
				<strong>${frappe.utils.escape_html(col.label)}:</strong> ${frappe.utils.escape_html(
				summary
			)}
				<button type="button" class="sipick-col-chip-remove" title="${__(
					"Clear filter"
				)}">&times;</button>
			</span>`;
		})
		.join("");

	$bar.html(`
		<div class="sipick-col-filter-chips">
			<span class="sipick-col-filter-count">${__(
				"Showing {0} of {1} rows",
				[visible_count, total_count]
			)}</span>
			${chips}
		</div>
		<button type="button" class="btn btn-xs btn-default sipick-col-clear-all">${__(
			"Clear All Filters"
		)}</button>
	`);

	$bar.find(".sipick-col-chip-remove").on("click", function () {
		const fname = $(this).closest(".sipick-col-filter-chip").attr("data-fieldname");
		if (frm._item_col_filters && frm._item_col_filters[fname]) {
			frm._item_col_filters[fname] = { search: "", selected: new Set() };
		}
		sipick_apply_column_filters(frm);
	});

	$bar.find(".sipick-col-clear-all").on("click", () => {
		frm._item_col_filters = {};
		sipick_close_col_popover();
		sipick_apply_column_filters(frm);
	});
}

import frappe


def after_migrate():
	"""Ensure Sales Invoice Pick List appears under Selling with a stock icon."""
	_configure_picklist_workspace()
	_ensure_selling_workspace_link()


def _configure_picklist_workspace():
	ws_name = "Sales Invoice Picklist"
	if not frappe.db.exists("Workspace", ws_name):
		return

	ws = frappe.get_doc("Workspace", ws_name)
	changed = False
	if ws.parent_page != "Selling" and frappe.db.exists("Workspace", "Selling"):
		ws.parent_page = "Selling"
		changed = True
	if ws.icon != "stock":
		ws.icon = "stock"
		changed = True
	if ws.label != "Sales Invoice Pick List":
		ws.label = "Sales Invoice Pick List"
		changed = True
	if ws.title != "Sales Invoice Pick List":
		ws.title = "Sales Invoice Pick List"
		changed = True

	if changed:
		ws.save(ignore_permissions=True)


def _ensure_selling_workspace_link():
	if not frappe.db.exists("Workspace", "Selling"):
		return

	selling = frappe.get_doc("Workspace", "Selling")
	already_linked = any(
		link.type == "Link" and link.link_to == "Sales Invoice Pick List"
		for link in (selling.links or [])
	)
	if already_linked:
		return

	links = list(selling.links or [])
	first_card_idx = next(
		(idx for idx, link in enumerate(links) if link.type == "Card Break"),
		None,
	)

	new_link = frappe.new_doc("Workspace Link")
	new_link.update(
		{
			"type": "Link",
			"label": "Sales Invoice Pick List",
			"link_type": "DocType",
			"link_to": "Sales Invoice Pick List",
			"hidden": 0,
			"is_query_report": 0,
			"onboard": 0,
		}
	)

	if first_card_idx is not None:
		card = links[first_card_idx]
		card.link_count = (card.link_count or 0) + 1
		insert_at = first_card_idx + 1
		while insert_at < len(links) and links[insert_at].type == "Link":
			insert_at += 1
		links.insert(insert_at, new_link)
	else:
		card = frappe.new_doc("Workspace Link")
		card.update(
			{
				"type": "Card Break",
				"label": "Sales Invoice Pick List",
				"link_count": 1,
				"hidden": 0,
				"is_query_report": 0,
				"onboard": 0,
			}
		)
		links.extend([card, new_link])

	selling.set("links", [])
	for idx, item in enumerate(links, start=1):
		item.idx = idx
		selling.append("links", item.as_dict())

	selling.save(ignore_permissions=True)

"""UTM Source lookup for the "Sumber" dropdown.

`UTM Source` DocPerm only grants read/write to System Manager and Marketing
Manager (`Desk User` only gets `select`), so a CRM user cannot call
`frappe.client.get_list` on it. This whitelisted read-only search exposes the
minimal picker fields (name, description) for the `utm_source` link on Lead and
Customer.

Caller must be able to read Lead or Customer (a CRM user). No writes.
"""

import frappe
from frappe import _
from frappe.utils import cint

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


@frappe.whitelist()
def search_utm_sources(txt=None, limit=DEFAULT_LIMIT):
    """Search UTM Source records for the Sumber dropdown.

    :param txt: optional search text (matches name and description).
    :param limit: max rows (default 50, clamped to 1..200).

    Returns ``{"sources": [{name, description}], "count": n}``.
    """
    if not (
        frappe.has_permission("Lead", "read") or frappe.has_permission("Customer", "read")
    ):
        frappe.throw(
            _("You do not have permission to search UTM Sources."),
            frappe.PermissionError,
        )

    size = cint(limit) or DEFAULT_LIMIT
    size = max(1, min(size, MAX_LIMIT))

    or_filters = None
    text = (txt or "").strip()
    if text:
        like = f"%{text}%"
        or_filters = [
            ["name", "like", like],
            ["description", "like", like],
        ]

    # frappe.get_all skips UTM Source DocPerm on purpose: permission was
    # guarded above against the Lead/Customer read permission.
    sources = frappe.get_all(
        "UTM Source",
        or_filters=or_filters,
        fields=["name", "description"],
        order_by="name asc",
        limit_page_length=size,
    )

    return {"sources": sources, "count": len(sources)}

"""Item favorite endpoint.

``Item.is_favorite`` is a **baseapp custom field** (see
``baseapp.utils.ensure_item_favorite_custom_fields``). It is a **global** star:
one value per Item, the same for every user — not per user, not per device.

Writes go through this endpoint instead of saving the Item document so that:

* only ``is_favorite`` changes — no Item validate / naming / price hooks run;
* ``modified`` / ``modified_by`` stay untouched: marking a favorite is not
  editing the product, so lists sorted by "last modified" do not jump;
* the UI can toggle several Items in one request (daftar Produk / POS).

Permission: the caller needs **write** on every Item being changed (checked
before anything is written, so a request never half-applies).
"""

import frappe
from frappe import _

MAX_ITEMS = 200

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


@frappe.whitelist(methods=["POST"])
def set_item_favorite(item_codes, is_favorite):
    """Set ``is_favorite`` for one or many Items.

    :param item_codes: item code(s) — a JSON list (``'["2610000048"]'``),
        a repeated form value (``item_codes=...&item_codes=...``), a
        comma-separated string, or a single code.
    :param is_favorite: ``1``/``true`` to mark, ``0``/``false`` to unmark.

    Returns the codes that were updated and the value that was applied.
    """
    codes = _normalize_item_codes(item_codes)
    value = _to_check(is_favorite)

    if not codes:
        frappe.throw(_("item_codes is required (at least one Item)."))
    if len(codes) > MAX_ITEMS:
        frappe.throw(
            _("At most {0} Items per request, got {1}.").format(
                MAX_ITEMS, len(codes)
            )
        )

    _check_items_exist(codes)
    _check_can_write(codes)

    # One UPDATE for the whole batch; frappe.db.set_value clears the Item
    # document cache once (filters form), so no stale copies are left behind.
    frappe.db.set_value(
        "Item",
        {"name": ("in", codes)},
        "is_favorite",
        value,
        update_modified=False,
    )

    return {
        "is_favorite": value,
        "count": len(codes),
        "updated": codes,
    }


def _normalize_item_codes(raw):
    """Turn any accepted shape into a de-duplicated, stripped list of codes."""
    if raw is None:
        return []

    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                raw = frappe.parse_json(text)
            except ValueError:
                raw = text
        if isinstance(raw, str):
            raw = text.split(",")

    if not isinstance(raw, (list, tuple, set)):
        raw = [raw]

    codes = []
    seen = set()
    for code in raw:
        code = str(code).strip()
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _to_check(value):
    """Strictly parse a Check value; refuse anything that is not clearly 1/0."""
    if isinstance(value, bool):
        return 1 if value else 0

    text = str(value).strip().lower()
    if text in TRUE_VALUES:
        return 1
    if text in FALSE_VALUES:
        return 0

    frappe.throw(
        _("is_favorite must be true/false (1/0), got {0}.").format(
            frappe.bold(value)
        ),
        frappe.ValidationError,
    )


def _check_items_exist(codes):
    existing = set(
        frappe.get_all(
            "Item",
            filters={"name": ("in", codes)},
            pluck="name",
        )
    )
    missing = [code for code in codes if code not in existing]
    if missing:
        frappe.throw(
            _("Item not found: {0}").format(
                frappe.bold(", ".join(missing))
            ),
            frappe.DoesNotExistError,
        )


def _check_can_write(codes):
    """Fail fast (before the UPDATE) if the user may not edit any of the Items."""
    if not frappe.has_permission("Item", "write"):
        frappe.throw(
            _("You do not have permission to edit Items."),
            frappe.PermissionError,
        )

    denied = [
        code
        for code in codes
        if not frappe.has_permission("Item", "write", doc=code)
    ]
    if denied:
        frappe.throw(
            _("No permission to edit Item: {0}").format(
                frappe.bold(", ".join(denied))
            ),
            frappe.PermissionError,
        )

"""Keep party mirror fields in sync with the primary Contact.

``Customer.email_id`` / ``mobile_no`` and ``Supplier.email_id`` / ``mobile_no``
are Read Only ``fetch_from <party>_primary_contact.*`` fields. ERPNext only
fills them when it creates the Contact itself (auto-contact). baseapp creates
and updates Contacts explicitly from the UI/import, so the mirror would stay
stale after the primary Contact changes.

These hooks copy the primary Contact's email/mobile after either side changes,
without touching the primary pointer itself.
"""

import frappe


PARTY_CONTACT_FIELDS = (
    ("Customer", "customer_primary_contact"),
    ("Supplier", "supplier_primary_contact"),
)


def _contact_mirror_values(contact):
    """Return ``(email, mobile)`` from a Contact document/row."""
    email = str(contact.get("email_id") or "").strip()
    mobile = str(contact.get("mobile_no") or "").strip()

    if not email:
        rows = contact.get("email_ids") or []
        primary = next((row for row in rows if row.get("is_primary")), rows[0] if rows else None)
        if primary:
            email = str(primary.get("email_id") or "").strip()

    if not mobile:
        rows = contact.get("phone_nos") or []
        primary = next(
            (row for row in rows if row.get("is_primary_mobile_no")),
            rows[0] if rows else None,
        )
        if primary:
            mobile = str(primary.get("phone") or "").strip()

    return email, mobile


def _contact_mirror_by_name(contact_name):
    """Read Contact mirror values from DB (with a doc fallback for empty mirrors)."""
    row = frappe.db.get_value(
        "Contact",
        contact_name,
        ["email_id", "mobile_no"],
        as_dict=True,
    )
    if not row:
        return "", ""

    email = str(row.get("email_id") or "").strip()
    mobile = str(row.get("mobile_no") or "").strip()
    if not email or not mobile:
        doc = frappe.get_doc("Contact", contact_name)
        return _contact_mirror_values(doc)
    return email, mobile


def _set_if_changed(doctype, name, values):
    """Persist only changed mirror fields; skip modified timestamp/notifications."""
    meta = frappe.get_meta(doctype)
    applicable = {field: value for field, value in values.items() if meta.has_field(field)}
    if not applicable:
        return

    current = frappe.db.get_value(
        doctype,
        name,
        list(applicable),
        as_dict=True,
    )
    if not current:
        return

    changes = {
        field: value
        for field, value in applicable.items()
        if str(current.get(field) or "").strip() != value
    }
    if changes:
        frappe.db.set_value(doctype, name, changes, update_modified=False)


def sync_party_primary_contact_mirrors(doc, method=None):
    """``doc_events['Customer'|'Supplier']['on_update']``.

    Refresh ``email_id`` / ``mobile_no`` from the selected primary Contact.
    When the pointer is empty the existing values are left untouched (e.g. a
    Customer created with email/mobile before ERPNext creates its Contact).
    """
    if doc.doctype == "Customer":
        pointer_field = "customer_primary_contact"
    elif doc.doctype == "Supplier":
        pointer_field = "supplier_primary_contact"
    else:
        return

    contact_name = str(doc.get(pointer_field) or "").strip()
    if not contact_name:
        return

    email, mobile = _contact_mirror_by_name(contact_name)
    _set_if_changed(doc.doctype, doc.name, {"email_id": email, "mobile_no": mobile})

    # Keep the in-memory doc aligned with the saved mirrors (API save response).
    if doc.meta.has_field("email_id"):
        doc.email_id = email
    if doc.meta.has_field("mobile_no"):
        doc.mobile_no = mobile


def sync_mirrors_from_contact(doc, method=None):
    """``doc_events['Contact']['on_update']``.

    When the primary Contact of a Customer/Supplier changes email or phone,
    copy the new mirror values to every party that points to it as primary.
    """
    if not doc.get("name"):
        return

    email, mobile = _contact_mirror_values(doc)
    for party_doctype, pointer_field in PARTY_CONTACT_FIELDS:
        names = frappe.get_all(
            party_doctype,
            filters={pointer_field: doc.name},
            pluck="name",
        )
        for name in names:
            _set_if_changed(
                party_doctype,
                name,
                {"email_id": email, "mobile_no": mobile},
            )

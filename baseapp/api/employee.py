"""Employee lookup for the Penanggung Jawab (responsible employee) picker.

Sales/CRM users cannot read `Employee` (DocPerm: Employee, HR User, HR Manager,
System Manager only), so the Lead/Customer form cannot call
`frappe.client.get_list` on Employee. This whitelisted search exposes only the
minimal picker fields of ACTIVE employees; it never writes.

The caller must be able to read Lead or Customer (i.e. a CRM user or someone
who may view the form). An Employee does not need a linked User (`user_id` may
be empty) — decided 2026-12-21.
"""

import frappe
from frappe import _
from frappe.utils import cint

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


@frappe.whitelist()
def search_employees(txt=None, company=None, limit=DEFAULT_LIMIT):
    """Search active Employees for the Penanggung Jawab dropdown.

    :param txt: optional search text (matches name, employee_name, user_id).
    :param company: optional Company filter.
    :param limit: max rows (default 20, clamped to 1..100).

    Returns ``{"employees": [{name, employee_name, user_id, company, status}], "count": n}``.
    """
    if not (
        frappe.has_permission("Lead", "read") or frappe.has_permission("Customer", "read")
    ):
        frappe.throw(
            _("You do not have permission to search Employees."),
            frappe.PermissionError,
        )

    size = cint(limit) or DEFAULT_LIMIT
    size = max(1, min(size, MAX_LIMIT))

    # Default to the caller's/Global Defaults company when not given.
    company = company or frappe.defaults.get_user_default("company")

    filters = {"status": "Active"}
    if company:
        filters["company"] = company

    or_filters = None
    text = (txt or "").strip()
    if text:
        like = f"%{text}%"
        or_filters = [
            ["name", "like", like],
            ["employee_name", "like", like],
            ["user_id", "like", like],
        ]

    # frappe.get_all skips Employee DocPerm on purpose: permission was guarded
    # above against the Lead/Customer read permission.
    employees = frappe.get_all(
        "Employee",
        filters=filters,
        or_filters=or_filters,
        fields=["name", "employee_name", "user_id", "company", "status"],
        order_by="employee_name asc",
        limit_page_length=size,
    )

    return {"employees": employees, "count": len(employees)}

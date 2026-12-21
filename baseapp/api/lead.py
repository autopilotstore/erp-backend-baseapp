"""Manual Lead -> Customer conversion endpoint.

One request creates AND saves the Customer (option A: the whole request is one
transaction, so a failure leaves neither a half-converted Customer nor a Lead
marked Converted without a Customer). The Lead status becomes ``Converted``
through ERPNext's ``Customer.update_lead_status``.

Idempotent: calling it again for a Lead that already has a Customer returns
the existing Customer (``already_converted: true``).
"""

import frappe
from frappe import _

from baseapp.lead import convert_lead_to_customer


@frappe.whitelist(methods=["POST"])
def convert_lead(source_name):
    """Convert a Lead into a Customer in one request.

    :param source_name: Lead name (e.g. ``CRM-LEAD-00001``).

    Returns ``{"lead": ..., "customer": ..., "already_converted": bool}``.
    Requires write permission on the Lead and create permission on Customer.
    """
    lead_name = (source_name or "").strip()
    if not lead_name:
        frappe.throw(_("source_name is required."), frappe.ValidationError)

    lead = frappe.get_doc("Lead", lead_name)
    lead.check_permission("write")

    if not frappe.has_permission("Customer", "create"):
        frappe.throw(
            _("You do not have permission to create Customers."),
            frappe.PermissionError,
        )

    customer_name, already_converted = convert_lead_to_customer(lead_name)

    return {
        "lead": lead_name,
        "customer": customer_name,
        "already_converted": already_converted,
    }

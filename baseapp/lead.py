"""Lead -> Customer conversion helpers owned by baseapp.

ERPNext (v16.62) already does part of the job in ``make_customer`` /
``_make_customer`` and the ``Customer`` controller:

* maps ``name -> lead_name``, ``company_name -> customer_name``,
  ``contact_no -> phone_1`` and ``fax -> fax_1``;
* sets ``customer_type`` (Company when the Lead has a company_name, otherwise
  Individual) and the default Customer Group;
* refuses a second Customer for the same Lead
  (``Customer.validate_lead_not_converted``);
* sets ``Lead.status = "Converted"`` after the Customer is inserted
  (``Customer.update_lead_status`` -> ``lead.db_set``, so it bypasses hooks),
  and re-links the Lead's Quotation/Opportunity rows to the Customer;
* shares Contact/Address records through Dynamic Link instead of copying them
  (``Customer.link_address_and_contact``).

What ERPNext leaves out, and baseapp adds here:

1. ``territory`` and ``industry`` are copied from the Lead (only when the
   Customer does not already have them).
2. A primary Contact is always available. When the Lead has no Contact yet, one
   is created from the Lead (name / email / mobile / phone) and linked to the
   Lead, so ``Customer.email_id`` and ``Customer.mobile_no`` (both
   ``fetch_from customer_primary_contact``) are populated.
3. A linked Address of the Lead is still used as ``customer_primary_address``
   even when the Lead's Address was not flagged as primary.
4. Status ``Converted`` can never exist without a Customer: saving a Lead with
   status ``Converted`` and no linked Customer creates the Customer in the same
   transaction (hook on ``Lead.on_update``). Any failure rolls the whole request
   back, including the Lead change.
5. ``baseapp.api.convert_lead`` does the manual conversion in one request:
   creates AND saves the Customer, then returns the Customer name.

Status values stay the ERPNext built-ins (Lead/Open/.../Converted). The UI
translates those values to the user's language; baseapp does not remap them.

Deferred (decisions pending): copying ``Lead.lead_owner`` and the Lead's
"source" (``utm_source``) to custom fields on Customer.
"""

import frappe
from frappe import _
from erpnext.exceptions import PartyDisabled


def get_customer_for_lead(lead_name):
    """Return the Customer created from this Lead, if any."""
    return frappe.db.get_value("Customer", {"lead_name": lead_name}, "name")


def enrich_customer_from_lead(doc, method=None):
    """``doc_events['Customer']['before_insert']``.

    Copy the Lead master data ERPNext does not map and make sure the Customer
    has a primary Contact/Address. Runs for both manual conversion
    (``baseapp.api.convert_lead``) and ERPNext's automatic conversion
    (Quotation -> Sales Order / Sales Invoice), because both call
    ``Customer.insert()`` with ``lead_name`` set.
    """
    if not doc.get("lead_name"):
        return

    lead = frappe.get_doc("Lead", doc.lead_name)

    if not doc.territory:
        doc.territory = lead.territory
    if not doc.industry:
        doc.industry = lead.industry
    if lead.get("responsible_employee") and not doc.get("responsible_employee"):
        doc.responsible_employee = lead.responsible_employee
    if lead.get("responsible_customer") and not doc.get("responsible_customer"):
        doc.responsible_customer = lead.responsible_customer
    if lead.get("utm_source") and not doc.get("utm_source"):
        doc.utm_source = lead.utm_source
    if lead.get("customer_type"):
        # Lead's Badan Usaha wins over _make_customer's company_name heuristic.
        doc.customer_type = lead.customer_type
    if lead.get("customer_group"):
        # Lead's Kategori wins over the default Customer Group from Selling Settings.
        doc.customer_group = lead.customer_group

    if not doc.customer_primary_contact:
        doc.customer_primary_contact = _get_lead_contact(lead.name) or _create_lead_contact(lead)

    if not doc.customer_primary_address:
        address = _get_lead_address(lead.name)
        if address:
            doc.customer_primary_address = address


def convert_lead_to_customer(source_name, ignore_permissions=False):
    """Create + save the Customer for a Lead (idempotent).

    Returns ``(customer_name, already_converted)``. Existing conversion returns
    the existing Customer and makes sure the Lead status is ``Converted``.
    """
    lead = frappe.get_doc("Lead", source_name)
    existing = get_customer_for_lead(source_name)
    if existing:
        if lead.status != "Converted":
            lead.db_set("status", "Converted")
        if not lead.disabled:
            frappe.db.set_value("Lead", source_name, "disabled", 1, update_modified=False)
        return existing, True

    if lead.disabled:
        frappe.throw(
            _("Lead {0} is disabled. Enable it to create a new Customer.").format(
                frappe.bold(source_name)
            ),
            PartyDisabled,
        )

    # Reuse ERPNext's own mapping (lead_name, customer_type, customer_name,
    # customer_group, primary contact/address). The extra fields and the
    # Contact fallback are handled by enrich_customer_from_lead().
    from erpnext.crm.doctype.lead.lead import _make_customer

    customer = _make_customer(source_name, ignore_permissions=ignore_permissions)
    customer.flags.ignore_permissions = ignore_permissions
    customer.insert()
    return customer.name, False


def create_customer_for_converted_lead(doc, method=None):
    """``doc_events['Lead']['on_update']``.

    Enforce: Lead.status = "Converted" requires a Customer. ERPNext's own
    automatic conversion sets the status with ``lead.db_set`` (which skips
    hooks), so this only fires when a user/API changes the status directly.
    """
    if doc.status != "Converted":
        return

    if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
        return

    if get_customer_for_lead(doc.name):
        if not doc.disabled:
            doc.disabled = 1
            frappe.db.set_value("Lead", doc.name, "disabled", 1, update_modified=False)
        return

    convert_lead_to_customer(doc.name)
    doc.disabled = 1


def archive_lead_after_conversion(doc, method=None):
    """``doc_events['Customer']['after_insert']``.

    Archive the source Lead (disabled=1) for every conversion path, including
    ERPNext's automatic Quotation -> Sales Order / Sales Invoice conversion
    (which sets Lead.status with db_set and never runs Lead hooks).
    """
    if not doc.get("lead_name"):
        return
    frappe.db.set_value("Lead", doc.lead_name, "disabled", 1, update_modified=False)


def _get_lead_contact(lead_name):
    """First Contact linked to the Lead (primary/billing contact preferred)."""
    contacts = frappe.get_all(
        "Contact",
        filters=[
            ["Dynamic Link", "link_doctype", "=", "Lead"],
            ["Dynamic Link", "link_name", "=", lead_name],
        ],
        pluck="name",
        limit=1,
        order_by="is_primary_contact DESC, is_billing_contact DESC, creation asc",
    )
    return contacts[0] if contacts else None


def _create_lead_contact(lead):
    """Create a Contact from the Lead and link it to the Lead.

    The Contact becomes the Customer's primary Contact on insert
    (``Customer.on_update`` -> ``link_address_and_contact`` adds the Customer
    Dynamic Link, which also fills Customer.email_id / mobile_no through
    ``fetch_from customer_primary_contact``).
    """
    contact = frappe.new_doc("Contact")
    contact.first_name = lead.first_name or lead.lead_name
    contact.last_name = lead.last_name
    contact.salutation = lead.salutation
    contact.gender = lead.gender
    contact.designation = lead.job_title
    contact.company_name = lead.company_name

    if lead.email_id:
        contact.append("email_ids", {"email_id": lead.email_id, "is_primary": 1})
    if lead.mobile_no:
        contact.append("phone_nos", {"phone": lead.mobile_no, "is_primary_mobile_no": 1})
    if lead.phone and lead.phone != lead.mobile_no:
        contact.append("phone_nos", {"phone": lead.phone, "is_primary_phone": 1})

    contact.append(
        "links",
        {
            "link_doctype": "Lead",
            "link_name": lead.name,
            "link_title": lead.lead_name,
        },
    )
    contact.insert(ignore_permissions=True)
    return contact.name


def _get_lead_address(lead_name):
    """First Address linked to the Lead (primary address preferred)."""
    addresses = frappe.get_all(
        "Address",
        filters=[
            ["Dynamic Link", "link_doctype", "=", "Lead"],
            ["Dynamic Link", "link_name", "=", lead_name],
        ],
        pluck="name",
        limit=1,
        order_by="is_primary_address DESC, creation asc",
    )
    return addresses[0] if addresses else None

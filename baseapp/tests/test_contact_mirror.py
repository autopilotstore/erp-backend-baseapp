import frappe
from frappe.tests.utils import FrappeTestCase


class TestContactMirrorSync(FrappeTestCase):
    def test_party_mirrors_follow_primary_contact(self):
        tag = frappe.generate_hash(length=8)
        customer = frappe.get_doc(
            {
                "doctype": "Customer",
                "customer_name": f"Mirror Customer {tag}",
                "customer_type": "Individual",
                "customer_group": frappe.db.get_value(
                    "Customer Group", {"is_group": 0}, "name"
                ),
            }
        ).insert(ignore_permissions=True)
        supplier = frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": f"Mirror Supplier {tag}",
                "supplier_type": "Company",
                "supplier_group": frappe.db.get_value(
                    "Supplier Group", {"is_group": 0}, "name"
                ),
            }
        ).insert(ignore_permissions=True)

        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": "Mirror",
                "last_name": f"Test {tag}",
                "email_ids": [
                    {"email_id": f"mirror-{tag}@example.com", "is_primary": 1}
                ],
                "phone_nos": [
                    {"phone": "081234567890", "is_primary_mobile_no": 1}
                ],
                "links": [
                    {"link_doctype": "Customer", "link_name": customer.name},
                    {"link_doctype": "Supplier", "link_name": supplier.name},
                ],
            }
        ).insert(ignore_permissions=True)

        for party, pointer in (
            (customer, "customer_primary_contact"),
            (supplier, "supplier_primary_contact"),
        ):
            party.reload()
            party[pointer] = contact.name
            party.save(ignore_permissions=True)
            self.assertEqual(
                frappe.db.get_value(
                    party.doctype, party.name, ["email_id", "mobile_no"], as_dict=True
                ),
                {
                    "email_id": f"mirror-{tag}@example.com",
                    "mobile_no": "081234567890",
                },
            )

        contact.reload()
        contact.email_ids[0].email_id = f"mirror-updated-{tag}@example.com"
        contact.phone_nos[0].phone = "081299998888"
        contact.save(ignore_permissions=True)

        for party in (customer, supplier):
            self.assertEqual(
                frappe.db.get_value(
                    party.doctype, party.name, ["email_id", "mobile_no"], as_dict=True
                ),
                {
                    "email_id": f"mirror-updated-{tag}@example.com",
                    "mobile_no": "081299998888",
                },
            )

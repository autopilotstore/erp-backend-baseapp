import frappe
from frappe.tests.utils import FrappeTestCase

from baseapp.lead import convert_lead_to_customer


class TestResponsibleCustomer(FrappeTestCase):
    def _customer(self, name):
        return frappe.get_doc(
            {
                "doctype": "Customer",
                "customer_name": name,
                "customer_type": "Individual",
                "customer_group": frappe.db.get_value(
                    "Customer Group", {"is_group": 0}, "name"
                ),
            }
        ).insert(ignore_permissions=True)

    def test_self_referrer_rejected(self):
        tag = frappe.generate_hash(length=6)
        a = self._customer(f"Dokter A {tag}")
        a.responsible_customer = a.name
        self.assertRaises(frappe.ValidationError, a.save, ignore_permissions=True)

    def test_lead_value_copied_to_customer(self):
        tag = frappe.generate_hash(length=6)
        a = self._customer(f"Dokter A {tag}")
        lead = frappe.get_doc(
            {
                "doctype": "Lead",
                "first_name": f"Dokter B {tag}",
                "status": "Open",
                "responsible_customer": a.name,
            }
        ).insert(ignore_permissions=True)
        self.assertEqual(lead.responsible_customer_name, a.customer_name)

        customer, _already = convert_lead_to_customer(lead.name)
        self.assertEqual(frappe.db.get_value("Customer", customer, "responsible_customer"), a.name)

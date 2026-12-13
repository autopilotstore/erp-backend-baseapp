"""Sales Invoice override for Dynamic Product Bundle stock.

ERPNext only posts component stock through `packed_items` when the row item has
a Product Bundle record (`SellingController.has_product_bundle`). A dynamic
bundle is not a Product Bundle, so without this override its selections would
never move stock: the bundle row is non-stock and the packed rows would be
ignored by `get_item_list()`.

baseapp.dpb mirrors the cashier selections into `packed_items` (qty already x
bundle qty), so reporting the row as "packed" is all that is needed here.
"""

import frappe
from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice


class CustomSalesInvoice(SalesInvoice):
    def has_product_bundle(self, item_code):
        if super().has_product_bundle(item_code):
            return True

        flags = getattr(self, "_dpb_flags", None)
        if flags is None:
            self._dpb_flags = flags = {}

        if item_code not in flags:
            flags[item_code] = bool(
                item_code
                and frappe.db.get_value("Item", item_code, "is_dynamic_product_bundle")
            )
        return flags[item_code]

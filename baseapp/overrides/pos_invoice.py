"""POS Invoice override: same dynamic bundle stock handling as Sales Invoice.

POS Invoice is a separate doctype with its own controller, so the Sales Invoice
extension does not apply to it; the behaviour is shared from
baseapp.overrides.sales_invoice.CustomSalesInvoice.
"""

from erpnext.accounts.doctype.pos_invoice.pos_invoice import POSInvoice

from baseapp.overrides.sales_invoice import CustomSalesInvoice


class CustomPOSInvoice(POSInvoice):
    # same dynamic bundle stock handling as Sales Invoice
    has_product_bundle = CustomSalesInvoice.has_product_bundle

from frappe.model.document import Document


class DynamicBundleSelection(Document):
    """One component chosen on a dynamic bundle sales line.

    Validation and pricing live in baseapp.dpb (Sales Invoice validate hook),
    because they need the bundle row and its master (options / allowed items).
    """

    pass

"""Whitelisted REST endpoints owned by baseapp.

Re-exported here so the public path stays short
(``/api/method/baseapp.api.<name>``) instead of leaking the module layout.

``@frappe.whitelist()`` marks the **function object** itself
(``frappe.whitelist.add(fn)``, frappe/__init__.py:471) and ``is_whitelisted()``
tests membership of that set — so a re-exported name is recognised just fine.
"""

from baseapp.api.customer_transfer import (
    download_customer_import_template,
    export_customers,
    import_customers,
)
from baseapp.api.supplier_transfer import (
    download_supplier_import_template,
    export_suppliers,
    import_suppliers,
)
from baseapp.api.employee import search_employees
from baseapp.api.employee_transfer import (
    download_employee_import_template,
    export_employees,
    import_employees,
)
from baseapp.api.item_favorite import set_item_favorite
from baseapp.api.item_name import check_item_name
from baseapp.api.lead import convert_lead
from baseapp.api.lead_transfer import (
    download_lead_import_template,
    export_leads,
    import_leads,
)
from baseapp.api.user_access import (
    get_pos_profile_access,
    get_user_access,
    get_warehouse_access,
    set_user_access,
)
from baseapp.api.header import get_header_options
from baseapp.api.utm_source import search_utm_sources

__all__ = [
    "check_item_name",
    "convert_lead",
    "download_customer_import_template",
    "export_customers",
    "import_customers",
    "download_supplier_import_template",
    "export_suppliers",
    "import_suppliers",
    "download_lead_import_template",
    "export_leads",
    "import_leads",
    "download_employee_import_template",
    "export_employees",
    "import_employees",
    "search_employees",
    "search_utm_sources",
    "set_item_favorite",
    "get_user_access",
    "get_warehouse_access",
    "get_pos_profile_access",
    "get_header_options",
    "set_user_access",
]

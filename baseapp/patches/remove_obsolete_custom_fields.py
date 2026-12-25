"""Drop the outlet custom fields the web app used to create on its own.

Replaced by baseapp/native fields: Warehouse.warehouse_photo,
Warehouse.show_address_in_einvoice, Address.latitude/longitude,
Warehouse.parent_warehouse (outlet relation) and POS Profile.tc_name ->
Terms and Conditions (printout notes).
"""

from baseapp.utils import remove_obsolete_custom_fields


def execute():
    remove_obsolete_custom_fields()

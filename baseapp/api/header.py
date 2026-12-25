"""Header location selector options (outlet / gudang / meja kasir) per user.

The app header needs (a) the outlets the caller may see, (b) the warehouses of
each outlet and (c) the active cashier counters of each warehouse. Instead of
letting the browser rebuild that from Warehouse + POS Profile lists, this endpoint
derives it once on the server:

* ``frappe.get_list`` applies DocPerm + User Permission, exactly like the list
  pages (so restricted users only see what they may open).
* A leaf warehouse belongs to its innermost outlet group (``is_group=1``,
  ``parent_warehouse`` or the tightest lft/rgt range containing it).
* A POS Profile is skipped when the caller is not listed in its
  ``applicable_for_users`` (an empty table = every active user may use it).
"""

import frappe

WAREHOUSE_ROOT = "All Warehouses"


@frappe.whitelist(methods=["GET"])
def get_header_options():
    """Outlets, warehouses and cashier counters visible to the caller."""
    warehouses = frappe.get_list(
        "Warehouse",
        fields=["name", "warehouse_name", "is_group", "parent_warehouse", "lft", "rgt", "disabled"],
        limit_page_length=0,
        order_by="warehouse_name asc",
    )
    outlet_rows = [
        row
        for row in warehouses
        if int(row.is_group or 0) == 1
        and row.name != WAREHOUSE_ROOT
        and row.warehouse_name != WAREHOUSE_ROOT
    ]

    def owner_outlet(leaf):
        candidates = [
            outlet
            for outlet in outlet_rows
            if outlet.name == leaf.parent_warehouse
            or (outlet.lft < leaf.lft and leaf.rgt < outlet.rgt)
        ]
        if not candidates:
            return []
        candidates.sort(key=lambda outlet: (outlet.rgt - outlet.lft))
        return [candidates[0].name]

    result_warehouses = []
    for row in warehouses:
        is_group = int(row.is_group or 0) == 1
        result_warehouses.append(
            {
                "name": row.name,
                "warehouse_name": row.warehouse_name or row.name,
                "is_group": 1 if is_group else 0,
                "parent_warehouse": row.parent_warehouse or "",
                "lft": int(row.lft or 0),
                "rgt": int(row.rgt or 0),
                "disabled": int(row.disabled or 0),
                "outlets": [] if is_group else owner_outlet(row),
            }
        )

    profiles = frappe.get_list(
        "POS Profile",
        fields=["name", "warehouse", "disabled"],
        filters=[["disabled", "=", 0]],
        limit_page_length=0,
        order_by="name asc",
    )
    profile_names = [row.name for row in profiles]
    profile_users = {}
    if profile_names:
        for child in frappe.get_all(
            "POS Profile User",
            filters={"parent": ("in", profile_names), "parenttype": "POS Profile"},
            fields=["parent", "user"],
        ):
            if child.user:
                profile_users.setdefault(child.parent, []).append(child.user)

    session_user = frappe.session.user
    cashiers = []
    for row in profiles:
        users = profile_users.get(row.name, [])
        if users and session_user not in users:
            continue
        cashiers.append({"name": row.name, "warehouse": row.warehouse, "users": users})

    return {
        "warehouses": result_warehouses,
        "outlets": [
            {"name": outlet.name, "warehouse_name": outlet.warehouse_name or outlet.name}
            for outlet in outlet_rows
        ],
        "cashiers": cashiers,
    }

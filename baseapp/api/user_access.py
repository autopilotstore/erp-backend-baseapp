"""Warehouse access endpoints (User <-> Warehouse).

Access to warehouses is stored as standard ``User Permission`` rows
(``allow = "Warehouse"``, ``apply_to_all_doctypes = 1``, ``hide_descendants = 0``).
``User Permission`` only grants DocPerm to ``System Manager`` and client roles
never get that role (D-025), so these endpoints are the only write/read path for
the tenant UI:

* ``get_user_access(user)``     — the warehouse list of one user (User page).
* ``set_user_access(user, ...)`` — replace that list (User page).
* ``get_warehouse_access(warehouse)`` — read-only viewer for the Warehouse /
  Outlet page: who has explicit access and who is denied.

Semantics follow Frappe's own User Permission rules:

* **Empty list = all warehouses.** No ``allow = "Warehouse"`` row means the
  user is unrestricted; a row restricts the user to the listed values.
* A row on a parent (group) warehouse also covers its children because
  ``hide_descendants = 0`` (selecting an outlet grants every warehouse below).
* Restrictions are per user: other users without rows are not affected.

Every write is a replace-all for ``allow = "Warehouse"`` of that user, done with
``ignore_permissions`` after checking the caller is Owner / Manager (or System
Manager / has User write). No custom DocType is used.
"""

import frappe
from frappe import _

# Roles allowed to manage warehouse access. "APS · ..." are the D-025 role names;
# plain Owner/Manager are accepted for early/dev setups.
ACCESS_MANAGER_ROLES = frozenset(
    {"Owner", "Manager", "APS · Owner", "APS · Manager"}
)


@frappe.whitelist(methods=["GET", "POST"])
def get_user_access(user):
    """Return one user's warehouse access (direct ``User Permission`` rows)."""
    _require_access_manager()
    _check_user_exists(user)
    return _user_access_payload(user)


@frappe.whitelist(methods=["POST"])
def set_user_access(user, warehouses=None):
    """Replace a user's warehouse access list.

    ``warehouses`` must be sent: a list of Warehouse names (JSON list,
    comma-separated string or repeated form value); ``[]`` clears the
    restriction (= all warehouses). Omitting the key is refused so an
    accidental save cannot wipe the list.
    """
    _require_access_manager()

    if warehouses is None:
        frappe.throw(
            _("warehouses wajib dikirim (boleh [] untuk mengosongkan = semua gudang)."),
            frappe.ValidationError,
        )

    _check_user_exists(user)
    names = _normalize_warehouses(warehouses)
    _check_warehouses_exist(names)

    existing = frappe.get_all(
        "User Permission",
        filters={"user": user, "allow": "Warehouse"},
        pluck="name",
    )
    for name in existing:
        frappe.delete_doc("User Permission", name, ignore_permissions=True, force=True)

    for warehouse in names:
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": user,
                "allow": "Warehouse",
                "for_value": warehouse,
                "apply_to_all_doctypes": 1,
                "hide_descendants": 0,
                "is_default": 0,
            }
        ).insert(ignore_permissions=True)

    # on_trash/on_update already drop the cache entry; clear again to be safe
    # when the list did not change (no doc hooks fired).
    frappe.cache.hdel("user_permissions", user)

    return _user_access_payload(user)


@frappe.whitelist(methods=["GET", "POST"])
def get_warehouse_access(warehouse):
    """Read-only viewer: which users have explicit access to a warehouse."""
    if not frappe.db.exists("Warehouse", warehouse):
        frappe.throw(
            _("Warehouse not found: {0}").format(frappe.bold(warehouse)),
            frappe.DoesNotExistError,
        )
    frappe.has_permission("Warehouse", "read", doc=warehouse, throw=True)

    wh = frappe.db.get_value(
        "Warehouse",
        warehouse,
        ["name", "warehouse_name", "lft", "rgt"],
        as_dict=True,
    )

    ancestors = set(
        frappe.get_all(
            "Warehouse",
            filters={"lft": ("<=", wh.lft), "rgt": (">=", wh.rgt)},
            pluck="name",
        )
    )

    rows = frappe.get_all(
        "User Permission",
        filters={"allow": "Warehouse"},
        fields=[
            "name",
            "user",
            "for_value",
            "is_default",
            "applicable_for",
            "hide_descendants",
        ],
    )
    # Rows scoped to another doctype (applicable_for) do not restrict Warehouse.
    rows = [
        row
        for row in rows
        if not row.applicable_for or row.applicable_for == "Warehouse"
    ]

    grants = {}
    restricted_users = set()
    for row in rows:
        restricted_users.add(row.user)
        covers = row.for_value == warehouse or (
            row.for_value in ancestors and not row.hide_descendants
        )
        if not covers:
            continue

        entry = grants.setdefault(
            row.user,
            {"source": "group", "via": row.for_value, "is_default": 0},
        )
        if row.for_value == warehouse:
            entry["source"] = "direct"
            entry["via"] = None
            entry["is_default"] = int(row.is_default or 0)

    denied_users = restricted_users - set(grants)

    user_info = _user_info_map(set(grants) | denied_users)

    users = []
    for user_name in sorted(grants):
        entry = grants[user_name]
        info = user_info.get(user_name, {})
        users.append(
            {
                "user": user_name,
                "full_name": info.get("full_name") or user_name,
                "enabled": int(info.get("enabled") or 0),
                "source": entry["source"],
                "via": entry["via"],
                "is_default": entry["is_default"],
            }
        )

    denied = []
    for user_name in sorted(denied_users):
        info = user_info.get(user_name, {})
        denied.append(
            {
                "user": user_name,
                "full_name": info.get("full_name") or user_name,
                "enabled": int(info.get("enabled") or 0),
            }
        )

    excluded = restricted_users | {"Administrator", "Guest"}
    unrestricted_count = len(
        frappe.get_all(
            "User",
            filters={
                "enabled": 1,
                "user_type": "System User",
                "name": ("not in", sorted(excluded)),
            },
            pluck="name",
        )
    )

    return {
        "warehouse": warehouse,
        "warehouse_name": wh.warehouse_name,
        "users": users,
        "denied_users": denied,
        "unrestricted_count": unrestricted_count,
    }


def _user_access_payload(user):
    """Direct ``User Permission`` rows of ``user`` for Warehouse + labels."""
    rows = frappe.get_all(
        "User Permission",
        filters={"user": user, "allow": "Warehouse"},
        fields=[
            "name",
            "for_value",
            "is_default",
            "applicable_for",
            "apply_to_all_doctypes",
            "hide_descendants",
        ],
        order_by="for_value asc",
    )

    warehouse_map = {}
    if rows:
        warehouse_map = {
            w.name: w
            for w in frappe.get_all(
                "Warehouse",
                filters={"name": ("in", [row.for_value for row in rows])},
                fields=["name", "warehouse_name", "is_group", "parent_warehouse"],
            )
        }

    warehouses = []
    for row in rows:
        wh = warehouse_map.get(row.for_value)
        warehouses.append(
            {
                "permission": row.name,
                "warehouse": row.for_value,
                "warehouse_name": wh.warehouse_name if wh else row.for_value,
                "is_group": int(wh.is_group) if wh else 0,
                "parent_warehouse": wh.parent_warehouse if wh else None,
                "is_default": int(row.is_default or 0),
                "applicable_for": row.applicable_for or None,
                "apply_to_all_doctypes": int(row.apply_to_all_doctypes or 0),
                "hide_descendants": int(row.hide_descendants or 0),
            }
        )

    return {"user": user, "restricted": bool(rows), "warehouses": warehouses}


def _require_access_manager():
    session_user = frappe.session.user
    if session_user == "Administrator":
        return
    if not session_user or session_user == "Guest":
        frappe.throw(_("Not permitted"), frappe.PermissionError)

    roles = set(frappe.get_roles(session_user))
    if "System Manager" in roles or roles & ACCESS_MANAGER_ROLES:
        return

    frappe.throw(
        _("Hanya Owner/Manager yang boleh mengelola akses gudang."),
        frappe.PermissionError,
    )


def _check_user_exists(user):
    if not user or not frappe.db.exists("User", user):
        frappe.throw(
            _("User not found: {0}").format(frappe.bold(user or "")),
            frappe.DoesNotExistError,
        )


def _normalize_warehouses(raw):
    """Accept a JSON list, comma-separated string, repeated form value or list."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raw = []
        elif text.startswith("["):
            raw = frappe.parse_json(text)
        else:
            raw = text.split(",")

    if not isinstance(raw, (list, tuple, set)):
        raw = [raw]

    names = []
    seen = set()
    for item in raw:
        if isinstance(item, dict):
            item = item.get("warehouse") or item.get("name")
        name = str(item).strip() if item is not None else ""
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _check_warehouses_exist(names):
    if not names:
        return
    existing = set(
        frappe.get_all(
            "Warehouse",
            filters={"name": ("in", names)},
            pluck="name",
        )
    )
    missing = [name for name in names if name not in existing]
    if missing:
        frappe.throw(
            _("Warehouse not found: {0}").format(frappe.bold(", ".join(missing))),
            frappe.DoesNotExistError,
        )


def _user_info_map(user_names):
    if not user_names:
        return {}
    return {
        u.name: u
        for u in frappe.get_all(
            "User",
            filters={"name": ("in", sorted(user_names))},
            fields=["name", "full_name", "enabled"],
        )
    }

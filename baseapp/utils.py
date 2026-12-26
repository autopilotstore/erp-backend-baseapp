import json
import pathlib
import re

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.model.naming import make_autoname
from frappe.utils import flt, getdate, nowdate


def set_contact_status_open(doc, method):
    if not doc.status:
        doc.status = "Open"


def enforce_baseapp_settings():
    """Re-enforce settings on install & every migrate (idempotent, multi-site safe)."""
    if frappe.db.get_single_value("CRM Settings", "auto_creation_of_contact"):
        frappe.db.set_single_value("CRM Settings", "auto_creation_of_contact", 0)

    # Ensure Contact.status default is "Open" (make_property_setter replaces existing)
    make_property_setter("Contact", "status", "default", "Open", "Text")

    # Country: phone code & flag emoji
    ensure_country_custom_fields()
    sync_country_phone_flags()

    # Sales Taxes and Charges: custom_rates (JSON array of rates)
    ensure_sales_taxes_custom_fields()

    # Item: is_dynamic_product_bundle flag
    ensure_dynamic_product_bundle_custom_fields()

    # Dynamic Product Bundle transaction: pricing mode + cashier selections
    ensure_dynamic_bundle_transaction_custom_fields()

    # Item: is_product_bundle flag (manual, like the other product-type flags)
    ensure_product_bundle_custom_fields()

    # Item: is_manufactured_item flag (manual marker, not derived from BOM)
    ensure_manufactured_item_custom_fields()

    # Item: is_favorite flag (favorite star, one value for all users)
    ensure_item_favorite_custom_fields()

    # Item: sales quantity limits and multiples
    ensure_item_sales_quantity_custom_fields()

    # Item: hashtags (child table, one row per hashtag)
    ensure_item_hashtag_custom_fields()

    # Address: map pin (latitude, longitude, place_id, pin_note)
    ensure_address_location_custom_fields()

    # Warehouse (outlet): outlet photo + "Show Address in E-Invoice" flag
    ensure_warehouse_custom_fields()

    # POS Profile: cashier permission "allow warehouse change" (no native field in v16)
    ensure_pos_profile_custom_fields()

    # Contact Phone: free-form label per phone row (Personal/Kantor/WhatsApp/dst.)
    ensure_contact_phone_label_custom_fields()

    # Gender master: keep only Male / Female / Prefer not to say
    sync_genders()

    # Customer: optional identity fields (NIK, date of birth)
    ensure_customer_identity_custom_fields()

    # Employee: optional identity fields (NIK, NPWP) — no native columns in v16
    ensure_employee_identity_custom_fields()

    # Lead & Customer: Penanggung Jawab = Employee (optional, independent of lead_owner)
    ensure_responsible_employee_custom_fields()

    # Lead & Customer: "dibawa oleh customer siapa" (referrer = existing Customer)
    ensure_responsible_customer_custom_fields()

    # Customer: "Sumber" mirrors Lead.utm_source (Lead keeps the native UTM Source link)
    ensure_customer_utm_source_custom_fields()

    # Lead: Badan Usaha (Individual/Company), copied to Customer.customer_type
    ensure_lead_customer_type_custom_fields()

    # Lead: Kategori (Link Customer Group, default Non Category), copied to Customer
    ensure_lead_customer_group_custom_fields()

    # Customer & Supplier: narrow the "Badan Usaha" options (drop Partnership)
    ensure_party_type_options()

    # Role "All": hide from role lists (safe — "All" is added to perms programmatically)
    disable_all_role()

    # Warehouse Type "Store": seed on every site
    sync_warehouse_type()

    # Bank: optional country field + common Indonesian banks
    ensure_bank_custom_fields()
    sync_banks()

    # Main Bank Account "Rekening Bank Utama" (under "1120.000 - Bank"): seed on every site
    sync_main_bank_account()

    # Piutang Payment Gateway (under "1132.000 - Piutang Lain lain"): seed on every site
    sync_payment_gateway_account()

    # POS payment methods on the standard Mode of Payment masters (+ QRIS/Piutang)
    sync_mode_of_payments()

    # Company.write_off_account: fill from the existing COA when empty
    sync_company_write_off_accounts()

    # Item Reorder: max stock threshold per (item, warehouse) — informational only
    ensure_item_reorder_custom_fields()

    # Item Attribute Value: the Desk grid only exposes attribute_value; abbr is derived
    # and mirrored by sync_attribute_value_and_abbr(). Clearing `reqd` is what lets the
    # form save at all (the client-side check runs before the server hook), and `hidden`
    # keeps the derived column out of the way.
    make_property_setter("Item Attribute Value", "abbr", "reqd", 0, "Check")
    make_property_setter("Item Attribute Value", "abbr", "hidden", 1, "Check")


def ensure_country_custom_fields():
    """Add phone_code & flag_emoji custom fields to Country (idempotent)."""
    create_custom_fields(
        {
            "Country": [
                {"fieldname": "phone_code", "label": "Phone Code", "fieldtype": "Data"},
                {"fieldname": "flag_emoji", "label": "Flag Emoji", "fieldtype": "Data"},
            ]
        }
    )


def ensure_contact_phone_label_custom_fields():
    """Add the free-form label field to Contact Phone (idempotent).

    Contact Phone already supports multiple numbers and primary flags
    (is_primary_phone, is_primary_mobile_no); this adds an optional label such as
    Personal, Finance, Kantor, or WhatsApp. Existing rows stay empty until filled.
    """
    create_custom_fields(
        {
            "Contact Phone": [
                {
                    "fieldname": "label",
                    "label": "Label",
                    "fieldtype": "Data",
                    "insert_after": "phone",
                    "in_list_view": 1,
                    "description": (
                        "Label telepon (bebas), mis. Personal, Finance, Kantor, WhatsApp."
                    ),
                }
            ]
        }
    )


def ensure_address_location_custom_fields():
    """Add the map pin fields to Address (idempotent).

    Field names carry no `custom_` prefix so callers read them like native fields.
    `latitude`/`longitude` are decimal degrees (7 decimal places); `place_id` keeps
    the map provider's place string (e.g. Google Place ID) when the pin is picked
    from autocomplete; `pin_note` is the courier landmark note. Both coordinates
    must be filled together — enforced by validate_address_location().
    """
    create_custom_fields(
        {
            "Address": [
                {
                    "fieldname": "latitude",
                    "label": "Latitude",
                    "fieldtype": "Float",
                    "precision": "7",
                    "insert_after": "pincode",
                    "description": (
                        "Titik peta - lintang (derajat desimal, -90 s.d. 90). "
                        "Isi berpasangan dengan longitude."
                    ),
                },
                {
                    "fieldname": "longitude",
                    "label": "Longitude",
                    "fieldtype": "Float",
                    "precision": "7",
                    "insert_after": "latitude",
                    "description": (
                        "Titik peta - bujur (derajat desimal, -180 s.d. 180). "
                        "Isi berpasangan dengan latitude."
                    ),
                },
                {
                    "fieldname": "place_id",
                    "label": "Place ID",
                    "fieldtype": "Data",
                    "insert_after": "longitude",
                    "description": "Place ID Google Maps (opsional) dari pemilihan titik di peta.",
                },
                {
                    "fieldname": "pin_note",
                    "label": "Pin Note",
                    "fieldtype": "Data",
                    "insert_after": "place_id",
                    "description": "Patokan untuk kurir, mis. 'Pagar hijau sebelah warung'.",
                },
            ]
        }
    )


def validate_address_location(doc, method=None):
    """Latitude/longitude on Address: both or neither, and within range.

    A Float column is NOT NULL with default 0 in the database, so an empty pin is
    read back as 0.0 / 0.0. Zero is therefore treated as "not set" here; a half
    pair (only one of the two non-zero) is rejected.
    """
    latitude = doc.get("latitude")
    longitude = doc.get("longitude")

    lat_set = latitude not in (None, "") and flt(latitude) != 0
    lng_set = longitude not in (None, "") and flt(longitude) != 0

    if not lat_set and not lng_set:
        return

    if lat_set != lng_set:
        frappe.throw("Latitude dan Longitude harus diisi berdua atau dikosongkan berdua.")

    if not -90 <= flt(latitude) <= 90:
        frappe.throw("Latitude harus di antara -90 dan 90 derajat.")

    if not -180 <= flt(longitude) <= 180:
        frappe.throw("Longitude harus di antara -180 dan 180 derajat.")


def validate_outlet_disable(doc, method=None):
    """Reject disabling an outlet (group warehouse) while a child holds stock.

    ERPNext already refuses ``disabled=1`` on a ledger warehouse with stock
    (``Bin.actual_qty != 0``); a group normally has no Bin rows of its own, so
    without this hook an outlet could be disabled while its warehouses still
    carry stock. Leaves (``is_group=0``) stay with ERPNext's own check.
    """
    if not doc.get("disabled") or doc.is_new() or not doc.has_value_changed("disabled"):
        return
    if not doc.get("is_group"):
        return

    children = frappe.get_all(
        "Warehouse",
        filters={"lft": (">", doc.lft), "rgt": ("<", doc.rgt), "is_group": 0},
        pluck="name",
    )
    if not children:
        return

    stock = frappe.db.get_value(
        "Bin",
        {"warehouse": ("in", children), "actual_qty": ("!=", 0)},
        ["warehouse", "item_code"],
        as_dict=True,
    )
    if stock:
        frappe.throw(
            f"Outlet {doc.name} tidak dapat dinonaktifkan karena gudang {stock.warehouse} "
            f"masih memiliki stok untuk Item {stock.item_code}."
        )


def ensure_warehouse_custom_fields():
    """Warehouse (outlet): outlet photo + "Show Address in E-Invoice" flag (idempotent).

    Field names carry no `custom_` prefix so callers read them like native fields
    (same rule as Address latitude/longitude). ``warehouse_photo`` is the outlet
    photo on the Outlet form (PNG >= 600x600 is checked by the form);
    ``show_address_in_einvoice`` is the "Tampilkan Alamat di E-invoice" checkbox.
    """
    create_custom_fields(
        {
            "Warehouse": [
                {
                    "fieldname": "warehouse_photo",
                    "label": "Outlet Photo",
                    "fieldtype": "Attach Image",
                    "insert_after": "warehouse_name",
                },
                {
                    "fieldname": "show_address_in_einvoice",
                    "label": "Show Address in E-Invoice",
                    "fieldtype": "Check",
                    "default": "0",
                    "insert_after": "warehouse_photo",
                },
            ]
        }
    )


def ensure_pos_profile_custom_fields():
    """POS Profile: cashier permission "allow warehouse change" (idempotent).

    ERPNext v16 POS Profile has four of the five cashier permissions
    (``allow_rate_change``, ``allow_discount_change``, ``hide_unavailable_items``,
    ``disable_rounded_total``); "ganti gudang" has no native field (the name only
    survives in a stale comment in ``pos_invoice.py``), so it is added here. No
    ``custom_`` prefix so callers read it like a native field.
    """
    create_custom_fields(
        {
            "POS Profile": [
                {
                    "fieldname": "allow_warehouse_change",
                    "label": "Allow User to Change Warehouse",
                    "fieldtype": "Check",
                    "default": "0",
                    "insert_after": "allow_discount_change",
                }
            ]
        }
    )


# Custom fields the web app used to create on its own. Replaced by native/baseapp
# fields (Warehouse.warehouse_photo, Warehouse.show_address_in_einvoice,
# Address.latitude/longitude, Warehouse.parent_warehouse, POS Profile.tc_name ->
# Terms and Conditions). Removed once via baseapp.patches.remove_obsolete_custom_fields.
OBSOLETE_CUSTOM_FIELDS = {
    "Warehouse": ("custom_outlet_photo", "custom_outlets"),
    "Address": ("custom_latitude", "custom_longitude"),
    "POS Profile": ("custom_kebijakan_retur", "custom_catatan_invoice"),
}


def remove_obsolete_custom_fields():
    """Delete the custom fields the web app used to create itself (idempotent).

    The orphaned database columns (if any) are harmless and left in place; the
    fields are gone from the DocType meta so they no longer appear in forms/APIs.
    """
    for doctype, fieldnames in OBSOLETE_CUSTOM_FIELDS.items():
        for fieldname in fieldnames:
            name = frappe.db.get_value(
                "Custom Field", {"dt": doctype, "fieldname": fieldname}, "name"
            )
            if name:
                frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)


def ensure_sales_taxes_custom_fields():
    """Add custom_rates to the Sales Taxes and Charges child table (idempotent).

    Fieldtype is JSON, which in Frappe only accepts a JSON-encoded *string* — a
    raw list is rejected ("Value for ... cannot be a list"). So the REST payload
    on each `taxes` row must be: "custom_rates": "[5, 10, 15]".
    On read the value comes back as a string, so the frontend must JSON.parse it.
    """
    create_custom_fields(
        {
            "Sales Taxes and Charges": [
                {
                    "fieldname": "custom_rates",
                    "label": "Rates",
                    "fieldtype": "JSON",
                    "insert_after": "rate",
                    "description": 'JSON array of alternative rates as text, e.g. "[5, 10, 15]"',
                }
            ]
        }
    )


def ensure_dynamic_product_bundle_custom_fields():
    """Add the is_dynamic_product_bundle flag to Item (idempotent).

    Bundle structure (options / allowed items / allowed item groups) lives in the
    standalone doctypes Dynamic Product Bundle Option / Item / Item Group.
    """
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": "is_dynamic_product_bundle",
                    "label": "Is Dynamic Product Bundle",
                    "fieldtype": "Check",
                    "default": "0",
                    "insert_after": "is_stock_item",
                    "in_standard_filter": 1,
                    "description": (
                        "Paket yang komponen isinya dipilih dinamis oleh kasir saat transaksi. "
                        "Struktur pilihan diatur di Dynamic Product Bundle Option / Item / Item Group."
                    ),
                }
            ]
        }
    )


def ensure_dynamic_bundle_transaction_custom_fields():
    """Custom fields for the DPB transaction (idempotent).

    - Item.bundle_pricing_mode: how the bundle row is priced.
    - Sales Invoice Item.bundle_selections / POS Invoice Item.bundle_selections:
      the cashier's component choices (child doctype Dynamic Bundle Selection).

    Run after the Dynamic Bundle Selection doctype exists (doctypes sync before
    after_install/after_migrate). Both sales item tables get the field because
    POS Invoice uses its own child doctype, not Sales Invoice Item.
    """
    selection_field = {
        "fieldname": "bundle_selections",
        "label": "Bundle Selections",
        "fieldtype": "Table",
        "options": "Dynamic Bundle Selection",
        "no_copy": 1,
        "description": (
            "Komponen paket dinamis yang dipilih kasir (qty per 1 unit paket). "
            "Diisi frontend; backend memvalidasi dan menghitung harga."
        ),
    }

    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": "bundle_pricing_mode",
                    "label": "Bundle Pricing Mode",
                    "fieldtype": "Select",
                    "options": "Fixed Package\nComponent Priced",
                    "default": "Fixed Package",
                    "insert_after": "is_dynamic_product_bundle",
                    "in_standard_filter": 1,
                    "description": (
                        "Wajib untuk paket dinamis. Fixed Package = harga baris paket dari Price List; "
                        "Component Priced = harga dihitung backend dari harga komponen."
                    ),
                }
            ],
            "Sales Invoice Item": [
                {**selection_field, "insert_after": "item_code"}
            ],
            "POS Invoice Item": [
                {**selection_field, "insert_after": "item_code"}
            ],
        }
    )


def ensure_item_reorder_custom_fields():
    """Add max_stock_level to Item Reorder child (per item + warehouse).

    Informational / notification only — the field does NOT trigger any stock
    logic in ERPNext. Idempotent; safe to run on install & every migrate.
    """
    create_custom_fields(
        {
            "Item Reorder": [
                {
                    "fieldname": "max_stock_level",
                    "label": "Max Stock Level",
                    "fieldtype": "Float",
                    "non_negative": 1,
                    "insert_after": "material_request_type",
                }
            ]
        }
    )


def ensure_item_sales_quantity_custom_fields():
    """Add sales quantity limits to Item (idempotent)."""
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": "min_sales_qty",
                    "label": "Minimum Sales Qty",
                    "fieldtype": "Float",
                    "default": "0.00",
                    "non_negative": 1,
                    "depends_on": "eval: doc.is_sales_item",
                    "insert_after": "sales_uom",
                    "description": "Minimum sales quantity in Stock UOM; 0 means no minimum.",
                },
                {
                    "fieldname": "max_sales_qty",
                    "label": "Maximum Sales Qty",
                    "fieldtype": "Float",
                    "default": "0.00",
                    "non_negative": 1,
                    "depends_on": "eval: doc.is_sales_item",
                    "insert_after": "min_sales_qty",
                    "description": "Maximum sales quantity in Stock UOM; 0 means no maximum.",
                },
                {
                    "fieldname": "sales_qty_multiple",
                    "label": "Sales Qty Multiple",
                    "fieldtype": "Float",
                    "default": "0.00",
                    "non_negative": 1,
                    "depends_on": "eval: doc.is_sales_item",
                    "insert_after": "max_sales_qty",
                    "description": "Required sales quantity multiple in Stock UOM; 0 disables this limit.",
                },
            ]
        }
    )


ITEM_HASHTAG_FIELD = "hashtags"
HASHTAG_PATTERN = re.compile(r"^[a-z0-9_-]{1,50}$")


def ensure_item_hashtag_custom_fields():
    """Add the hashtags child table to Item (idempotent).

    A child table and not a delimited text column: the UI has to be able to ask for
    exactly "promo" without also getting "promo2026". On a text column that needs
    `regex` (which cannot use an index); a child row matches with `=`
    ([['hashtags.hashtag', '=', 'promo']]) on an indexed column.

    Every Item keeps its own list — template and each variant separately. Nothing is
    copied down: copy_attributes_to_variant() (erpnext/controllers/item_variant.py:444)
    only carries over fields that are `reqd` or listed in the `Variant Field` doctype,
    and this field is neither. The frontend decides what a variant inherits.
    """
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": ITEM_HASHTAG_FIELD,
                    "label": "Hashtags",
                    "fieldtype": "Table",
                    "options": "Item Hashtag",
                    "insert_after": "description",
                    "description": (
                        "Hashtag produk (tanpa tanda #, huruf kecil). Satu hashtag per baris, "
                        "dipilih dari master Hashtag."
                    ),
                }
            ]
        }
    )


def ensure_hashtag_master(value):
    """Make sure `value` exists in the Hashtag master; return True when it does.

    `Item Hashtag.hashtag` is a Link to the Hashtag master, so a value without a master
    row cannot be stored. Outside setup paths an unknown hashtag is refused instead of
    silently created: the frontend offers the existing values and creates new ones
    through the master's own CRUD (frappe.client.*). During install / migrate / patch the
    master row is created on the fly so fixtures and patches never lose data.
    """
    if frappe.db.exists("Hashtag", value):
        return True

    if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
        frappe.get_doc({"doctype": "Hashtag", "hashtag": value}).insert(ignore_permissions=True)
        return True

    return False


def normalize_item_hashtags(doc, method=None):
    """Hook: Item.validate — canonicalise the hashtags child table.

    The frontend may send "#Promo" or "Promo"; everything is stored as "promo" so the
    stored value is predictable and the exact-match filter keeps working. Blank rows are
    dropped and duplicates (after normalisation) collapse to the first one — that also
    keeps a filter on `in` from matching the same item twice.

    Runs in the parent's validate on purpose. Document._save() calls
    run_before_save_methods() (which runs validate) *before* update_children()
    (frappe/model/document.py:594-608), so these rows are still unwritten and the
    normalised values are what actually gets stored. It is also the only place that can
    see the sibling rows: a child controller cannot detect duplicates across rows, nor
    report "Row #3".

    Child tables are replace-all on save (same rule as uoms/barcodes), so dropping rows
    here really does delete them from the database.
    """
    rows = doc.get(ITEM_HASHTAG_FIELD) or []
    if not rows:
        return

    # never fight app/site setup — patches and fixtures create Items freely
    strict = not (frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch)

    seen = set()
    keep = []
    for position, row in enumerate(rows, start=1):
        raw = (row.get("hashtag") or "").strip()
        value = raw.lstrip("#").strip().lower()

        if not value:
            continue

        if not HASHTAG_PATTERN.match(value):
            if strict:
                frappe.throw(
                    frappe._(
                        "Row #{0}: hashtag {1} is not valid. Use lowercase letters, digits, "
                        "- and _ only (max 50 characters)."
                    ).format(row.idx or position, frappe.bold(raw)),
                    title=frappe._("Invalid Hashtag"),
                )
            continue

        if value in seen:
            continue

        if not ensure_hashtag_master(value):
            frappe.throw(
                frappe._(
                    "Row #{0}: hashtag {1} belum terdaftar. Buat dulu di master Hashtag."
                ).format(row.idx or position, frappe.bold(raw)),
                title=frappe._("Unknown Hashtag"),
            )

        seen.add(value)
        row.hashtag = value
        keep.append(row)

    doc.set(ITEM_HASHTAG_FIELD, keep)


def sync_country_phone_flags():
    """Sync phone_code & flag_emoji into Country from data/country.json (by iso2)."""
    data_file = pathlib.Path(__file__).parent / "data" / "country.json"
    if not data_file.exists():
        frappe.log_error(
            f"country.json not found at {data_file}. "
            "Place the file there to sync phone_code/flag_emoji into Country.",
            "baseapp: sync_country_phone_flags",
        )
        return

    countries = json.loads(data_file.read_text(encoding="utf-8"))
    for row in countries:
        name = frappe.db.get_value("Country", {"code": row.get("iso2")}, "name")
        if name:
            frappe.db.set_value(
                "Country",
                name,
                {"phone_code": row.get("phonecode"), "flag_emoji": row.get("emoji")},
                update_modified=False,
            )


KEEP_GENDERS = ("Male", "Female", "Prefer not to say")


def sync_genders():
    """Keep only Male / Female / Prefer not to say in Gender master (idempotent)."""
    # Ensure the 3 desired genders exist (create if missing)
    for gender_name in KEEP_GENDERS:
        if not frappe.db.exists("Gender", gender_name):
            frappe.get_doc({"doctype": "Gender", "gender": gender_name}).insert(
                ignore_permissions=True
            )

    # Remove other genders, unless they are referenced by existing documents
    for name in frappe.get_all("Gender", pluck="name"):
        if name in KEEP_GENDERS:
            continue
        try:
            frappe.delete_doc("Gender", name, ignore_permissions=True)
        except frappe.exceptions.LinkExistsError:
            pass


def disable_all_role():
    """Disable the 'All' role so it doesn't appear in role lists (idempotent)."""
    if frappe.db.exists("Role", "All"):
        frappe.db.set_value("Role", "All", "disabled", 1)


def sync_warehouse_type():
    """Seed a "Store" Warehouse Type on every site (idempotent)."""
    if not frappe.db.exists("Warehouse Type", "Store"):
        frappe.get_doc(
            {"doctype": "Warehouse Type", "name": "Store", "description": "Store"}
        ).insert(ignore_permissions=True)


BANK_SEED = (
    "Bank Central Asia (BCA)",
    "Bank Mandiri",
    "Bank Rakyat Indonesia (BRI)",
    "Bank Negara Indonesia (BNI)",
    "Bank Syariah Indonesia (BSI)",
    "Bank Tabungan Negara (BTN)",
    "Bank CIMB Niaga",
    "Bank Permata",
    "Bank Danamon",
    "Bank Mega",
    "Bank OCBC NISP",
    "Bank Panin",
)


def ensure_bank_custom_fields():
    """Bank: optional ``country`` (Link -> Country) for the "Bank per negara"
    dropdown."""
    create_custom_fields(
        {
            "Bank": [
                {
                    "fieldname": "country",
                    "label": "Negara",
                    "fieldtype": "Link",
                    "options": "Country",
                    "insert_after": "website",
                    "in_standard_filter": 1,
                },
            ]
        }
    )


def sync_banks():
    """Seed common Indonesian banks (idempotent).

    ponytail: seeds name + country only (no SWIFT/website) — add those fields
    to BANK_SEED when a consumer actually needs them. Existing records are
    never overwritten; only a blank ``country`` is filled.
    """
    country = "Indonesia" if frappe.db.exists("Country", "Indonesia") else None
    for bank_name in BANK_SEED:
        if not frappe.db.exists("Bank", bank_name):
            frappe.get_doc(
                {"doctype": "Bank", "bank_name": bank_name, "country": country}
            ).insert(ignore_permissions=True)
        elif country and not frappe.db.get_value("Bank", bank_name, "country"):
            frappe.db.set_value(
                "Bank", bank_name, "country", country, update_modified=False
            )


MAIN_BANK_ACCOUNT = {
    "account_number": "1120.001",
    "account_name": "Rekening Bank Utama",
    "is_group": 0,
    "account_type": "Bank",
    "root_type": "Asset",
    "report_type": "Balance Sheet",
}


def _seed_account(
    company,
    *,
    account_number,
    account_name,
    parent_number,
    account_type=None,
    root_type="Asset",
    report_type="Balance Sheet",
):
    """Create a ledger Account under a numbered group parent (per company).

    Idempotent & multi-site safe: skips when an account with the same
    account_name + is_group=0 already exists for that company, and only creates
    it when the parent group account (matched by account_number + is_group=1)
    exists in the company's COA. Returns the new account name or None when
    skipped / failed (failure is logged, never raised).
    """
    if frappe.db.exists(
        "Account", {"company": company, "account_name": account_name, "is_group": 0}
    ):
        return None

    parent = frappe.db.get_value(
        "Account", {"company": company, "account_number": parent_number, "is_group": 1}, "name"
    )
    if not parent:
        frappe.log_error(
            f"Parent account number '{parent_number}' not found for company {company}; "
            f"skipping creation of '{account_name}'.",
            "baseapp: _seed_account",
        )
        return None

    doc = {
        "doctype": "Account",
        "account_number": account_number,
        "account_name": account_name,
        "is_group": 0,
        "root_type": root_type,
        "report_type": report_type,
        "company": company,
        "parent_account": parent,
        "account_currency": frappe.get_cached_value("Company", company, "default_currency"),
    }
    if account_type:
        doc["account_type"] = account_type

    try:
        return frappe.get_doc(doc).insert(ignore_permissions=True).name
    except Exception:
        # e.g. root/child company COA restrictions — log and move on so a single
        # company never aborts app install/migrate.
        frappe.log_error(frappe.get_traceback(), f"baseapp: _seed_account ({company})")
        return None


def sync_main_bank_account():
    """Seed a "Rekening Bank Utama" ledger under "1120.000 - Bank" per company (idempotent)."""
    for company in frappe.get_all("Company", pluck="name"):
        _seed_account(
            company,
            account_number=MAIN_BANK_ACCOUNT["account_number"],
            account_name=MAIN_BANK_ACCOUNT["account_name"],
            parent_number="1120.000",
            account_type=MAIN_BANK_ACCOUNT["account_type"],
        )


def sync_payment_gateway_account():
    """Seed a "Piutang Payment Gateway" ledger under "1132.000 - Piutang Lain lain" per company.

    account_type deliberately left empty (generic ledger), as decided by the user.
    """
    for company in frappe.get_all("Company", pluck="name"):
        _seed_account(
            company,
            account_number="1132.002",
            account_name="Piutang Payment Gateway",
            parent_number="1132.000",
        )


WRITE_OFF_ACCOUNT_NEEDLES = ("selisih pembayaran", "round off", "pembulatan")


def _find_account_by_name(company, needles):
    """First ledger account of the company whose name contains one of the needles."""
    rows = frappe.get_all(
        "Account",
        filters={"company": company, "is_group": 0},
        fields=["name"],
        order_by="account_number asc",
    )
    lowered = [needle.lower() for needle in needles]
    for row in rows:
        name = (row.name or "").lower()
        if any(needle in name for needle in lowered):
            return row.name
    return None


def sync_company_write_off_accounts():
    """Fill ``Company.write_off_account`` from the existing COA when it is empty.

    The POS Profile save requires ``write_off_account``; the app resolves it from
    the company first (COA sementara until the accountant's final names arrive).
    Existing values are never overwritten; a company without a matching account
    is skipped silently.
    """
    for company in frappe.get_all("Company", pluck="name"):
        if frappe.db.get_value("Company", company, "write_off_account"):
            continue
        account = _find_account_by_name(company, WRITE_OFF_ACCOUNT_NEEDLES)
        if account:
            frappe.db.set_value("Company", company, "write_off_account", account, update_modified=False)


MODE_OF_PAYMENT_SEED = (
    # (Mode of Payment, default type, sumber akun default)
    # Tunai = Cash, Transfer = Wire Transfer, Kartu = Credit Card (ERPNext default
    # masters); QRIS + Piutang are added. Names stay English so we never duplicate
    # the masters ERPNext already ships with (the app groups them to Indonesian
    # labels: Tunai / Transfer / Kartu / QRIS).
    ("Cash", "Cash", "cash"),
    ("Wire Transfer", "Bank", "bank"),
    ("Credit Card", "Bank", "bank"),
    ("QRIS", "General", "bank"),
    ("Piutang", "General", "receivable"),
)


def _default_mode_of_payment_account(company, source):
    """Pick the default account for a Mode of Payment (COA sementara).

    The existing COA is used as-is so a POS Profile passes ERPNext validation
    ("Mode of Payment ... should have a default account for company"); the tenant
    may change the mapping later. ERPNext only accepts ledger accounts of type
    Bank, Cash or Receivable here, so QRIS uses the bank account for now (the
    gateway/clearing account 1132.002 has no account_type and is rejected).
    Order: seeded main bank (1120.001) -> lowest numbered Bank account; main cash
    (1111.002) -> Cash account; Piutang uses Company.default_receivable_account.
    """

    def by_number(number):
        return frappe.db.get_value(
            "Account", {"company": company, "account_number": number, "is_group": 0}, "name"
        )

    def by_type(account_type):
        return frappe.db.get_value(
            "Account",
            {"company": company, "is_group": 0, "account_type": account_type},
            "name",
            order_by="account_number asc",
        )

    if source == "bank":
        return by_number("1120.001") or by_type("Bank")
    if source == "cash":
        return by_number("1111.002") or by_type("Cash")
    if source == "receivable":
        return frappe.db.get_value("Company", company, "default_receivable_account") or by_type(
            "Receivable"
        )
    return None


def sync_mode_of_payments():
    """Seed the POS payment methods on ERPNext's standard Mode of Payment masters (idempotent).

    Standard masters already ship with a default account per Company on most sites;
    a row is appended only when that (method, company) pair has none. Existing
    records never get their type or account overwritten — only ``enabled`` is
    turned on.
    """
    for mop_name, mop_type, source in MODE_OF_PAYMENT_SEED:
        if not frappe.db.exists("Mode of Payment", mop_name):
            frappe.get_doc(
                {
                    "doctype": "Mode of Payment",
                    "mode_of_payment": mop_name,
                    "type": mop_type,
                    "enabled": 1,
                }
            ).insert(ignore_permissions=True)
        elif not frappe.db.get_value("Mode of Payment", mop_name, "enabled"):
            frappe.db.set_value("Mode of Payment", mop_name, "enabled", 1, update_modified=False)

        for company in frappe.get_all("Company", pluck="name"):
            if frappe.db.exists("Mode of Payment Account", {"parent": mop_name, "company": company}):
                continue
            account = _default_mode_of_payment_account(company, source)
            if not account:
                continue
            doc = frappe.get_doc("Mode of Payment", mop_name)
            doc.append("accounts", {"company": company, "default_account": account})
            doc.save(ignore_permissions=True)


ITEM_GROUP_ROOT = "All Item Groups"
DEFAULT_ITEM_GROUP = "Non Category"
CUSTOMER_GROUP_ROOT = "All Customer Groups"
DEFAULT_CUSTOMER_GROUP = "Non Category"


def collapse_item_groups():
    """Collapse the Item Group master to "All Item Groups" + "Non Category".

    Destructive and meant to run exactly once: every other Item Group is deleted --
    the ERPNext seeded ones ("Default", "Products", "Raw Material", "Services",
    "Sub Assemblies", "Consumable") *and* any group created by the user. Items,
    already saved documents and the Stock Settings default are repointed to
    "Non Category" (is_group = 0, so it stays selectable on Item).

    Deliberately NOT called from enforce_baseapp_settings(): that hook runs on
    every `bench migrate`, which would keep wiping Item Groups created after
    go-live. It is registered in hooks.after_install (fresh installs) and as
    baseapp.patches.collapse_item_groups (sites that already have the app, whose
    install already marked every existing patch as completed).
    """
    if not frappe.db.exists("DocType", "Item Group"):
        # baseapp is normally installed after erpnext; stay safe on a bare bench
        return

    if not frappe.db.exists("Item Group", ITEM_GROUP_ROOT):
        frappe.get_doc(
            {"doctype": "Item Group", "item_group_name": ITEM_GROUP_ROOT, "is_group": 1}
        ).insert(ignore_permissions=True)

    if not frappe.db.exists("Item Group", DEFAULT_ITEM_GROUP):
        frappe.get_doc(
            {
                "doctype": "Item Group",
                "item_group_name": DEFAULT_ITEM_GROUP,
                "parent_item_group": ITEM_GROUP_ROOT,
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)

    # 1. every stored pointer to a group -- Item, transaction rows, already saved
    #    documents, configuration tables -- moves to the single leaf group
    for row in _item_group_columns():
        _repoint_item_group(row.table_name, row.column_name)

    # 2. default used when creating new items
    if frappe.db.exists("DocType", "Stock Settings"):
        frappe.db.set_single_value("Stock Settings", "item_group", DEFAULT_ITEM_GROUP)

    # 3. drop every other group, deepest first (on_trash refuses a non-empty group)
    for name in frappe.get_all(
        "Item Group",
        filters={"name": ("not in", [ITEM_GROUP_ROOT, DEFAULT_ITEM_GROUP])},
        pluck="name",
        order_by="lft desc",
    ):
        frappe.delete_doc("Item Group", name, force=True, ignore_permissions=True)

    frappe.clear_cache()


def _item_group_columns():
    """Every (table, column) in this site's DB that stores an Item Group.

    Read from the schema instead of a hardcoded doctype list: being off by one
    table (e.g. "Stock Entry Detail", which also denormalises item_group) silently
    leaves broken links behind. "other_item_group" (Pricing Rule / Promotional
    Scheme) is a separate filter field with the same semantics.
    """
    return frappe.db.sql(
        """select table_name, column_name
        from information_schema.columns
        where table_schema = database()
            and table_name like %s
            and column_name in ('item_group', 'other_item_group')""",
        ("tab%",),
        as_dict=True,
    )


def collapse_customer_groups():
    """Collapse the Customer Group master to root + "Non Category" leaf.

    Destructive and meant to run once: ERPNext Setup Wizard seeds Commercial /
    Individual / Non Profit / Government (and demo data may add more). All stored
    customer_group pointers (Customer, transactions, Lead.customer_group, child
    tables) move to "Non Category", Selling Settings default points to it, and
    every other group is deleted. Same pattern as collapse_item_groups().

    Deliberately NOT in enforce_baseapp_settings(): later groups created by the
    tenant (e.g. VIP) must survive `bench migrate`. Registered in
    hooks.after_install + baseapp.patches.collapse_customer_groups.
    """
    if not frappe.db.exists("DocType", "Customer Group"):
        return

    # make sure Lead columns exist before repointing them
    ensure_lead_customer_type_custom_fields()
    ensure_lead_customer_group_custom_fields()

    roots = frappe.get_all(
        "Customer Group",
        filters={"is_group": 1, "parent_customer_group": ("is", "not set")},
        pluck="name",
        limit=1,
    )
    root = roots[0] if roots else CUSTOMER_GROUP_ROOT
    if not frappe.db.exists("Customer Group", root):
        frappe.get_doc(
            {"doctype": "Customer Group", "customer_group_name": root, "is_group": 1}
        ).insert(ignore_permissions=True)

    if not frappe.db.exists("Customer Group", DEFAULT_CUSTOMER_GROUP):
        frappe.get_doc(
            {
                "doctype": "Customer Group",
                "customer_group_name": DEFAULT_CUSTOMER_GROUP,
                "parent_customer_group": root,
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)

    for row in _customer_group_columns():
        _repoint_customer_group(row.table_name, row.column_name)

    if frappe.db.exists("DocType", "Selling Settings"):
        frappe.db.set_single_value("Selling Settings", "customer_group", DEFAULT_CUSTOMER_GROUP)
        frappe.db.set_default("Customer Group", DEFAULT_CUSTOMER_GROUP)

    for name in frappe.get_all(
        "Customer Group",
        filters={"name": ("not in", [root, DEFAULT_CUSTOMER_GROUP])},
        pluck="name",
        order_by="lft desc",
    ):
        frappe.delete_doc("Customer Group", name, force=True, ignore_permissions=True)

    frappe.clear_cache()


def _customer_group_columns():
    """Every (table, column) in this site's DB that stores a Customer Group."""
    return frappe.db.sql(
        """select table_name, column_name
        from information_schema.columns
        where table_schema = database()
            and table_name like %s
            and column_name in ('customer_group', 'other_customer_group')""",
        ("tab%",),
        as_dict=True,
    )


def _repoint_customer_group(table, column):
    """Point every stored value of `column` at DEFAULT_CUSTOMER_GROUP (raw UPDATE)."""
    frappe.db.sql(
        f"update `{table}` set `{column}` = %s where ifnull(`{column}`, '') != %s",
        (DEFAULT_CUSTOMER_GROUP, DEFAULT_CUSTOMER_GROUP),
    )


def _repoint_item_group(table, column):
    """Point every stored value of `column` at DEFAULT_ITEM_GROUP.

    Raw UPDATE on purpose: these are denormalised/historical columns, so we want
    no validation, no set_value overhead, untouched "modified" timestamps, and a
    NULL-safe comparison. Both identifiers come from information_schema, with
    `table` already restricted to the tab* doctype tables.
    """
    frappe.db.sql(
        f"update `{table}` set `{column}` = %s where ifnull(`{column}`, '') != %s",
        (DEFAULT_ITEM_GROUP, DEFAULT_ITEM_GROUP),
    )


def sync_attribute_value_and_abbr(doc, method=None):
    """Hook: Item Attribute.before_validate — user only fills the attribute value.

    `abbr` ends up identical to `attribute_value`. It is kept only because
    make_variant_item_code() still reads it to build a variant's item_name
    ("{template_item_name}-{abbr}"); item_code is unaffected because variants get a
    series code from assign_variant_item_code(). The Desk grid hides the column and no
    longer requires it (see enforce_baseapp_settings).

    before_validate, not validate, on purpose — frappe/model/document.py:

        1389  run_before_save_methods()
        1403      run_method("before_validate")   <- here
        1405      if flags.ignore_validate: return
        1409      run_method("validate")
         826  _validate_mandatory()              <- inside _validate(), later

    A value filled here therefore still satisfies Item Attribute Value.abbr's `reqd`
    check, and also survives import paths that set ignore_validate.
    """
    if doc.numeric_values:
        return  # ERPNext clears the table for numeric attributes

    for row in doc.item_attribute_values or []:
        value = (row.attribute_value or "").strip()
        abbr = (row.abbr or "").strip()

        if not value and not abbr:
            # Either one would do; say so explicitly instead of letting
            # validate_duplication() crash on a None abbr.
            frappe.throw(
                frappe._("Row {0}: fill Attribute Value (Abbreviation is derived).").format(row.idx),
                title=frappe._("Item Attribute Value"),
            )

        # attribute_value is canonical; abbr always mirrors it.
        value = value or abbr
        row.attribute_value = value
        row.abbr = value


ITEM_NAMING_SERIES = "YY.MM.######"


def enable_item_naming_series():
    """Switch Item master to baseapp's server-side auto-numbering.

    Generated codes look like "2609000001" (YY.MM. + a 6 digit monthly counter).
    With the mode on, Item.autoname() ignores any item_code sent by the client and
    overwrites it with the generated name — except for variants, which keep an
    explicit item_code and only fall back to "{template}-{abbr}" when it is empty.

    Two ordered steps, the second being the one that actually activates the mode:

    1. replace the "options" of the Item.naming_series field — this drives both the
       Desk dropdown and get_default_naming_series().
    2. save Stock Settings: only StockSettings.validate() writes the
       __default.item_naming_by value that Item.autoname() reads, and it is also
       what calls set_by_naming_series() to create the Item property setters
       (item_code hidden + not mandatory, naming_series visible).

    One-shot on purpose: NOT part of enforce_baseapp_settings(), so a deliberate
    change made later in Desk is not reverted on every migrate. Registered in
    hooks.after_install (fresh installs) and as
    baseapp.patches.enable_item_naming_series (sites that already have the app,
    whose install already marked every shipped patch as completed).
    """
    # baseapp is normally installed after erpnext; stay safe on a bare bench
    if not frappe.db.exists("DocType", "Item"):
        return

    # 1. the Series format itself. PropertySetter.validate() clears the Item meta
    #    cache, so the new options are picked up immediately.
    make_property_setter("Item", "naming_series", "options", ITEM_NAMING_SERIES, "Text")

    # 2. flip the mode. save() — not set_value/db.set_single_value — because only
    #    validate() writes the __default that Item.autoname() reads.
    stock_settings = frappe.get_single("Stock Settings")
    if stock_settings.item_naming_by != "Naming Series":
        stock_settings.item_naming_by = "Naming Series"
        stock_settings.save()


MINIMUM_PASSWORD_SCORE = 1


def set_minimum_password_score():
    """Turn the password policy on and set its minimum score.

    The score is only ever *read* while the policy is on: User.test_password_strength()
    returns {} straight away when enable_password_policy is falsy
    (frappe/core/doctype/user/user.py:995-998). And SystemSettings.validate() blanks the
    score on every save while the policy is off
    (frappe/core/doctype/system_settings/system_settings.py:122-127) — including writes
    coming through the API, because frappe.client.save/set_value both run validate().
    Writing the score on its own would therefore be both inert and short lived, so the
    policy is enabled together with it.

    frappe.db.set_single_value() writes tabSingles directly and skips validate(). That is
    safe here: the pair written below would pass validate() anyway (policy on + score > 0).

    One-shot on purpose: NOT part of enforce_baseapp_settings(), so a later, deliberate
    change to the policy is not reverted on every migrate. Registered in
    hooks.after_install (fresh installs) and as
    baseapp.patches.set_minimum_password_score (sites that already have the app, whose
    install already marked every shipped patch as completed).
    """
    # baseapp is normally installed after frappe; stay safe on a bare bench
    if not frappe.db.exists("DocType", "System Settings"):
        return

    frappe.db.set_single_value("System Settings", "enable_password_policy", 1)
    frappe.db.set_single_value("System Settings", "minimum_password_score", MINIMUM_PASSWORD_SCORE)

    # set_single_value() already clears the document cache, but System Settings is also
    # cached in Redis (the "system_settings" key and client_cache); flush so the policy is
    # live without waiting for a bench restart.
    frappe.clear_cache()


def assign_variant_item_code(doc, method=None):
    """Give a variant a plain series code instead of "{template}-{abbr}".

    Without this, Item.autoname() -> make_variant_item_code() codes a variant
    "{template_item_code}-{abbr}" (erpnext/controllers/item_variant.py:524), whose
    width depends on the length of Item Attribute Value.abbr *and* on how many
    attributes the template carries. The code doubles as the printed barcode, so
    a variable width eats module width on a fixed-size label.

    before_insert runs *before* set_new_name() (frappe/model/document.py:468 vs
    479), and Item.autoname() only derives a variant code when item_code is empty
    -- so filling item_code here is what makes the override stick.

    The series key is the same one non-variants use ("YY.MM.######.#####" still
    counts in 6 digits, the trailing ".#####" is skipped because series_set is
    already True), so plain items, templates and variants all draw from one
    monthly counter and can never collide.
    """
    if not doc.get("variant_of"):
        return

    doc.item_code = make_autoname(f"{ITEM_NAMING_SERIES}.#####")

    # create_variant() has already set the readable "{template_item_name}-{abbr}"
    # name; a manual insert has not, and Item.validate() would then fall back to
    # item_name = item_code -- i.e. a product literally called "2609000012".
    if not doc.item_name:
        from erpnext.controllers.item_variant import make_variant_item_code

        template = frappe.get_cached_doc("Item", doc.variant_of)
        probe = frappe._dict({"item_code": None, "item_name": None, "attributes": doc.attributes})
        make_variant_item_code(template.item_code, template.item_name, probe)
        doc.item_name = probe.item_name


def rebuild_variant_item_name(variant, template=None):
    """Recompute a variant's item_name from its template — item_code is left alone.

    Reuses ERPNext's own make_variant_item_code() rather than formatting the string
    here, so the result is byte identical to what a freshly created variant gets
    (same "-" separator, same numeric-attribute fallback).

    Only the name is returned. item_code is deliberately untouched: it is the series
    code that doubles as the printed barcode, so recomputing it would break both.
    """
    from erpnext.controllers.item_variant import make_variant_item_code

    template = template or frappe.get_cached_doc("Item", variant.variant_of)

    probe = frappe._dict({"item_code": None, "item_name": None, "attributes": variant.attributes})
    make_variant_item_code(template.item_code, template.item_name, probe)

    return probe.item_name if probe.item_name != variant.item_name else None


def sync_variant_item_names(doc, method=None):
    """Hook: Item.on_update — renaming a template renames its variants too.

    ERPNext skips item_name on purpose when it re-saves the variants of an edited
    template: copy_attributes_to_variant() lists it in exclude_fields
    (erpnext/controllers/item_variant.py:449). Renaming "KAOS" to "T-SHIRT" therefore
    leaves every variant still called "KAOS-S". This hook closes that gap.

    Placement matters. doc_events run *after* the controller method (Document.hook,
    frappe/model/document.py:1636), so Item.on_update's own update_variants() — which
    re-saves each variant (erpnext/stock/doctype/item/item.py:826) — has already
    finished and these writes are the last word. From validate/before_save they would
    simply be overwritten.

    Item Variant Settings > "Do not update variants on save" is deliberately ignored:
    that setting governs copying template *fields* onto variants, not naming. Remove
    the hook from hooks.py to switch the cascade off.

    Only renames cascade — existing variants are never repaired, and a template that
    is not renamed never touches its variants. Runs synchronously (unlike ERPNext's
    update_variants, which enqueues above 30 variants); a template with a very large
    number of variants would need the same enqueue treatment.
    """
    if not doc.get("has_variants") or not doc.item_name:
        return

    # never fan out from app/site setup — patches and fixtures create Items freely
    if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
        return

    previous = doc.get_doc_before_save()
    if not previous or previous.item_name == doc.item_name:
        return

    # Resolve everything before writing anything: one clashing name must leave the
    # whole family untouched instead of half renamed.
    renames = []
    claimed = {}
    for name in frappe.db.get_all(
        "Item", filters={"variant_of": doc.name}, pluck="name", order_by="name asc"
    ):
        variant = frappe.get_doc("Item", name)
        new_name = rebuild_variant_item_name(variant, doc)
        if not new_name:
            continue

        active = item_name_matches(new_name, exclude_name=name)["active"]
        if active:
            frappe.throw(
                frappe._(
                    "Cannot rename variant {0} to {1}: that Item Name is already used by active Item(s) {2}."
                ).format(
                    frappe.bold(name),
                    frappe.bold(new_name),
                    ", ".join(frappe.bold(row.name) for row in active[:5]),
                ),
                title=frappe._("Variant Name Clash"),
            )

        # Two variants can compute the same name — e.g. template attributes Warna and
        # Ukuran both abbreviated "M", on variants carrying only one of the two. Only a
        # NEWLY created collision blocks; twins that are already identical are left as
        # they are rather than blocking an unrelated rename.
        twin = claimed.get(new_name)
        if twin and twin[1] != variant.item_name:
            frappe.throw(
                frappe._(
                    "Variants {0} and {1} would both be renamed to {2}. Adjust the attribute value abbreviation or the template name first."
                ).format(frappe.bold(twin[0]), frappe.bold(name), frappe.bold(new_name)),
                title=frappe._("Variant Name Clash"),
            )
        claimed.setdefault(new_name, (name, variant.item_name))

        renames.append((name, new_name))

    for name, new_name in renames:
        # update_modified=False: bookkeeping, not a user edit — matches ERPNext's own
        # rename_variant_item_code().
        frappe.db.set_value("Item", name, "item_name", new_name, update_modified=False)


def set_default_item_barcode(doc, method=None):
    """A new Item with no barcode of its own gets one equal to its item_code.

    Only on create (doc.is_new()) and only when the client sent no barcode at all.
    Barcodes the client did send are never second-guessed, and an existing Item is
    never repaired: update_child_table() replaces the child table wholesale, so
    re-adding a row here would quietly override a deletion the frontend asked for.

    before_validate, not validate: doc_events run *after* the controller method
    (Document.hook, frappe/model/document.py:1636), so running first means the row
    we append is still covered by Item.validate_barcode()'s global uniqueness
    check.

    barcode_type is left empty on purpose: any non-empty type makes
    validate_barcode() run barcodenumber's check digit test, which rejects
    everything that is not exactly 8/12/13 digits -- so "2609000001" would fail
    and take the whole Item insert down with it.
    """
    if not doc.is_new() or doc.get("barcodes") or not doc.item_code:
        return

    doc.append("barcodes", {"barcode": doc.item_code, "uom": doc.stock_uom})


def normalize_item_name(value):
    """Comparison key for Item Name: case insensitive, surrounding space ignored."""
    return (value or "").strip().lower()


def item_name_matches(item_name, exclude_name=None):
    """Items whose item_name matches `item_name`, split by whether they are active.

    Equality leans on the column collation (Frappe builds tables with
    utf8mb4_unicode_ci, which is case insensitive) so the index on item_name still
    applies. The Python re-check keeps the rule explicit instead of inherited from
    the schema. `exclude_name` is the Item being saved, so an UPDATE never matches
    itself.
    """
    normalized = normalize_item_name(item_name)
    if not normalized:
        return {"active": [], "inactive": []}

    rows = frappe.db.get_all(
        "Item",
        filters=[["item_name", "=", normalized], ["name", "!=", exclude_name or ""]],
        fields=["name", "item_name", "disabled"],
        order_by="disabled asc, name asc",
        limit=50,
    )
    rows = [row for row in rows if normalize_item_name(row.item_name) == normalized]

    return {
        "active": [row for row in rows if not row.disabled],
        "inactive": [row for row in rows if row.disabled],
    }


def prevent_duplicate_item_name(doc, method=None):
    """Hook: Item.validate — refuse an Item Name already held by an ACTIVE Item.

    ERPNext ships no check at all here: item.json marks only item_code unique,
    Item.validate() never looks at duplicates, and item.js has no client side check
    either — so two Items may share a name freely. That hurts because item_name is
    Item.title_field (used for document titles and notifications) and is the only
    human readable handle left, now that item_code is an opaque series number.

    Only ACTIVE duplicates block. A name held solely by disabled Items stays
    usable: the frontend pre-checks with baseapp.api.check_item_name and asks the
    user whether to reactivate the old Item instead of creating a new one.
    """
    # never fight app/site setup — fixtures and patches legitimately create Items
    if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
        return

    if not doc.item_name:
        return

    active = item_name_matches(doc.item_name, doc.name)["active"]
    if not active:
        return

    frappe.throw(
        frappe._("Item Name {0} is already used by active Item(s) {1}.").format(
            frappe.bold(doc.item_name), ", ".join(frappe.bold(row.name) for row in active[:5])
        ),
        title=frappe._("Duplicate Item Name"),
    )


PRODUCT_BUNDLE_ITEM_FLAG = "is_product_bundle"


def ensure_product_bundle_custom_fields():
    """Add the is_product_bundle flag to Item (idempotent).

    The flag is derived from the Product Bundle master through
    sync_product_bundle_item_flag(): an enabled bundle sets it to 1, while a
    disabled or deleted bundle sets it to 0. Frontend may still send the value,
    but the next Product Bundle save/delete reconciles it.

    `read_only` / `no_copy` are passed explicitly as 0 (not simply omitted) because
    create_custom_fields only writes the keys it is given — dropping a key would leave
    the old value behind on sites that already have the field.
    """
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": PRODUCT_BUNDLE_ITEM_FLAG,
                    "label": "Is Product Bundle",
                    "fieldtype": "Check",
                    "default": "0",
                    "read_only": 0,
                    "no_copy": 0,
                    "insert_after": "is_dynamic_product_bundle",
                    "in_standard_filter": 1,
                    "description": (
                        "Paket statis (doctype Product Bundle): 1 = Item ini punya Product Bundle "
                        "aktif. Disinkronkan otomatis dari Product Bundle; nilai manual akan "
                        "ditimpa saat bundle disimpan/dinonaktifkan/dihapus."
                    ),
                }
            ]
        }
    )


def ensure_manufactured_item_custom_fields():
    """Add the is_manufactured_item flag to Item (idempotent).

    Marks Items that are manufactured in-house (produk manufaktur). Like
    is_dynamic_product_bundle and is_product_bundle this is a plain manual flag:
    ERPNext keeps no "manufactured" marker on Item (only default_bom /
    include_item_in_manufacturing / is_sub_contracted_item), so the value is owned by
    the user / frontend.
    """
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": "is_manufactured_item",
                    "label": "Is Manufactured Item",
                    "fieldtype": "Check",
                    "default": "0",
                    "insert_after": "is_product_bundle",
                    "in_standard_filter": 1,
                    "description": (
                        "1 = Item adalah produk manufaktur (diproduksi sendiri). "
                        "Diisi manual - tidak diturunkan dari BOM."
                    ),
                }
            ]
        }
    )


def ensure_item_favorite_custom_fields():
    """Add the is_favorite flag to Item (idempotent).

    A **global** flag: one column per Item, shared by every user (not per user and
    not per device). Written only through baseapp.api.set_item_favorite(), so the
    product document is not saved and its `modified` timestamp is left alone.

    `in_standard_filter` makes it available in the Desk filter bar; `get_list`
    filters it like any other Item field.
    """
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": "is_favorite",
                    "label": "Is Favorite",
                    "fieldtype": "Check",
                    "default": "0",
                    "insert_after": "disabled",
                    "in_standard_filter": 1,
                    "description": (
                        "Produk favorit (bintang): 1 = tampil di akses cepat POS / daftar Produk. "
                        "Satu nilai untuk semua user. Diubah lewat baseapp.api.set_item_favorite."
                    ),
                }
            ]
        }
    )


# Price list -> Item field. "Standard Selling" is the selling price list (Price List.selling = 1)
# and carries Item.standard_rate ("Standard Selling Rate"); "Standard Buying" carries
# Item.valuation_rate, the valuation / cost rate. This direction keeps the selling list from
# being overwritten with the cost of goods by sync_standard_item_prices().
STANDARD_ITEM_PRICE_FIELDS = {
    "Standard Selling": "standard_rate",
    "Standard Buying": "valuation_rate",
}


def prevent_standard_price_list_deletion(doc, method=None):
    """Keep the standard price lists required by Item rate synchronization."""
    if doc.name in STANDARD_ITEM_PRICE_FIELDS:
        frappe.throw(
            frappe._("{0} cannot be deleted because it is required for Item price synchronization.").format(
                frappe.bold(doc.name)
            ),
            title=frappe._("Standard Price List"),
        )


def _is_current_general_stock_uom_price(price, stock_uom, today):
    valid_from = getdate(price.valid_from) if price.valid_from else None
    valid_upto = getdate(price.valid_upto) if price.valid_upto else None

    return (
        price.uom == stock_uom
        and not price.customer
        and not price.supplier
        and not price.batch_no
        and not flt(price.packing_unit)
        and (not valid_from or valid_from <= today)
        and (not valid_upto or valid_upto >= today)
    )


def sync_standard_item_prices(doc, method=None):
    """Ensure an Item's stock UOM prices match its rates in the standard price lists."""
    today = getdate(nowdate())

    for price_list, item_field in STANDARD_ITEM_PRICE_FIELDS.items():
        rate = flt(doc.get(item_field))
        if rate < 0:
            continue

        matches = frappe.get_all(
            "Item Price",
            filters={"item_code": doc.name, "price_list": price_list, "uom": doc.stock_uom},
            fields=[
                "name",
                "uom",
                "price_list_rate",
                "valid_from",
                "valid_upto",
                "customer",
                "supplier",
                "batch_no",
                "packing_unit",
            ],
            order_by="valid_from desc, modified desc",
            limit_page_length=0,
        )
        item_price = next(
            (
                row
                for row in matches
                if _is_current_general_stock_uom_price(row, doc.stock_uom, today)
            ),
            None,
        )

        if item_price:
            if flt(item_price.price_list_rate) != rate:
                price_doc = frappe.get_doc("Item Price", item_price.name)
                price_doc.price_list_rate = rate
                price_doc.save()
        elif rate > 0:
            frappe.get_doc(
                {
                    "doctype": "Item Price",
                    "item_code": doc.name,
                    "price_list": price_list,
                    "uom": doc.stock_uom,
                    "price_list_rate": rate,
                }
            ).insert()


def sync_item_rate_from_standard_price(doc, method=None):
    """Mirror changes to a standard stock-UOM Item Price onto its Item rate field."""
    previous = doc.get_doc_before_save()
    if not previous or flt(previous.price_list_rate) == flt(doc.price_list_rate):
        return

    item_field = STANDARD_ITEM_PRICE_FIELDS.get(doc.price_list)
    if not item_field:
        return

    item = frappe.db.get_value("Item", doc.item_code, ["stock_uom", item_field], as_dict=True)
    if not item or not _is_current_general_stock_uom_price(doc, item.stock_uom, getdate(nowdate())):
        return

    rate = flt(doc.price_list_rate)
    if flt(item.get(item_field)) != rate:
        frappe.db.set_value("Item", doc.item_code, item_field, rate, update_modified=False)


def _set_product_bundle_flag(item_code, value):
    """Write Item.is_product_bundle without touching Item.modified or its hooks."""
    if not item_code:
        return
    current = frappe.db.get_value("Item", item_code, PRODUCT_BUNDLE_ITEM_FLAG)
    if current != value:
        frappe.db.set_value(
            "Item", item_code, PRODUCT_BUNDLE_ITEM_FLAG, value, update_modified=False
        )


def sync_product_bundle_item_flag(doc, method=None):
    """Mirror a Product Bundle's enabled/disabled state onto its Item.

    Registered on Product Bundle `on_update` and `on_trash`. An enabled bundle
    sets is_product_bundle=1; a disabled or deleted bundle sets it to 0. If the
    bundle's item code is changed, the previous Item's flag is cleared too.
    """
    if method != "on_trash":
        previous = doc.get_doc_before_save()
        if previous and previous.new_item_code != doc.new_item_code:
            _set_product_bundle_flag(previous.new_item_code, 0)

    flag = 0 if (method == "on_trash" or doc.disabled) else 1
    _set_product_bundle_flag(doc.new_item_code, flag)


def ensure_customer_identity_custom_fields():
    """Add optional identity fields to Customer (idempotent).

    Field names carry no `custom_` prefix so callers read them like native fields.
    Both fields are optional (`reqd` is not set): `nik` is the Indonesian identity
    number (only relevant when the business country is Indonesia) and
    `date_of_birth` is the customer's birth date. There is no server-side
    validation; visibility per country/business type is decided by the app
    (Segment Profile -> Negara, D-028).
    """
    create_custom_fields(
        {
            "Customer": [
                {
                    "fieldname": "nik",
                    "label": "NIK",
                    "fieldtype": "Data",
                    "insert_after": "tax_id",
                    "description": (
                        "Nomor Induk Kependudukan (opsional, hanya relevan untuk Indonesia)."
                    ),
                },
                {
                    "fieldname": "date_of_birth",
                    "label": "Date of Birth",
                    "fieldtype": "Date",
                    "insert_after": "gender",
                    "description": "Tanggal lahir pelanggan (opsional).",
                },
            ]
        }
    )


def ensure_employee_identity_custom_fields():
    """Add optional identity fields to Employee (idempotent).

    `nik` (NIK / ID number) and `tax_id` (NPWP / Tax ID) have no native columns on
    Employee in v16 — they only exist once the HRD add-on is installed. Field names
    carry no `custom_` prefix so the form reads them like native fields.
    """
    if not frappe.db.exists("DocType", "Employee"):
        return
    create_custom_fields(
        {
            "Employee": [
                {
                    "fieldname": "nik",
                    "label": "NIK",
                    "fieldtype": "Data",
                    "insert_after": "personal_email",
                    "description": "Nomor Induk Kependudukan (opsional).",
                },
                {
                    "fieldname": "tax_id",
                    "label": "NPWP",
                    "fieldtype": "Data",
                    "insert_after": "nik",
                    "description": "Nomor Pokok Wajib Pajak (opsional).",
                },
            ]
        }
    )

def ensure_responsible_employee_custom_fields():
    """Add the Penanggung Jawab field (Link -> Employee) to Lead and Customer.

    Decision 2026-12-21 (option B): `responsible_employee` is independent from
    the native `lead_owner` (User). `lead_owner` stays the technical owner
    (default logged-in user); `responsible_employee` is the business person in
    charge. It is optional (may be empty, e.g. tenants without HRD), and an
    Employee without a linked user is allowed. Old Leads are not backfilled.

    `responsible_employee_name` mirrors Employee.employee_name (read only,
    hidden) so lists can show the name without reading the Employee doctype.
    """
    fields = [
        {
            "fieldname": "responsible_employee",
            "label": "Penanggung Jawab",
            "fieldtype": "Link",
            "options": "Employee",
            "insert_after": "lead_owner",
            "in_standard_filter": 1,
            "description": (
                "Karyawan (Employee) yang menangani prospek/pelanggan ini "
                "(opsional; boleh kosong)."
            ),
        },
        {
            "fieldname": "responsible_employee_name",
            "label": "Penanggung Jawab (Nama)",
            "fieldtype": "Data",
            "read_only": 1,
            "fetch_from": "responsible_employee.employee_name",
            "insert_after": "responsible_employee",
            "hidden": 1,
            "print_hide": 1,
        },
    ]
    create_custom_fields(
        {
            "Lead": fields,
            "Customer": [
                {**fields[0], "insert_after": "lead_name"},
                {**fields[1]},
            ],
        }
    )


def ensure_responsible_customer_custom_fields():
    """Add "dibawa oleh pelanggan siapa" (Link -> Customer) to Lead and Customer.

    Referral tracking: an existing Customer (e.g. a doctor) recommends us to a
    new prospect, so the Penanggung Jawab is that Customer, not an Employee.
    Optional, independent from `responsible_employee`. Lead value is copied to
    Customer on conversion (enrich_customer_from_lead).

    `responsible_customer_name` mirrors Customer.customer_name (read only,
    hidden) so lists can show the name without reading Customer.
    """
    fields = [
        {
            "fieldname": "responsible_customer",
            "label": "Penanggung Jawab (Pelanggan)",
            "fieldtype": "Link",
            "options": "Customer",
            "insert_after": "responsible_employee_name",
            "in_standard_filter": 1,
            "description": (
                "Pelanggan yang merekomendasikan/membawa prospek atau pelanggan "
                "ini (opsional; boleh kosong)."
            ),
        },
        {
            "fieldname": "responsible_customer_name",
            "label": "Penanggung Jawab Pelanggan (Nama)",
            "fieldtype": "Data",
            "read_only": 1,
            "fetch_from": "responsible_customer.customer_name",
            "insert_after": "responsible_customer",
            "hidden": 1,
            "print_hide": 1,
        },
    ]
    create_custom_fields({"Lead": fields, "Customer": fields})


def validate_responsible_customer(doc, method=None):
    """A party cannot be its own referrer (would form a self-loop)."""
    if doc.get("responsible_customer") and doc.get("responsible_customer") == doc.name:
        frappe.throw("Penanggung Jawab (Pelanggan) tidak boleh sama dengan pelanggan ini.")


def ensure_customer_utm_source_custom_fields():
    """Add the "Sumber" field to Customer, mirroring Lead.utm_source.

    Decision 2026-12-21 (option A): Lead keeps the native UTM Source link field
    `utm_source` (formerly `source`); Customer has no equivalent, so this custom
    field receives the Lead value on conversion. Label is the UI label "Sumber"
    (value = a UTM Source record, e.g. Walk In / Reference / Instagram).
    """
    create_custom_fields(
        {
            "Customer": [
                {
                    "fieldname": "utm_source",
                    "label": "Sumber",
                    "fieldtype": "Link",
                    "options": "UTM Source",
                    "insert_after": "responsible_employee_name",
                    "in_standard_filter": 1,
                    "description": (
                        "Sumber datangnya pelanggan (opsional; mis. Walk In, "
                        "Reference, Instagram). Disalin dari Lead.utm_source."
                    ),
                }
            ]
        }
    )


def ensure_lead_customer_group_custom_fields():
    """Add "Kategori" (customer_group) to Lead, default Non Category.

    Options are Customer Group leaves (link_filters is_group = 0); copied to
    Customer.customer_group on conversion. Not mandatory so old Leads stay
    editable (collapse_customer_groups repoints blanks to Non Category).
    """
    create_custom_fields(
        {
            "Lead": [
                {
                    "fieldname": "customer_group",
                    "label": "Kategori",
                    "fieldtype": "Link",
                    "options": "Customer Group",
                    "default": DEFAULT_CUSTOMER_GROUP,
                    "insert_after": "customer_type",
                    "link_filters": json.dumps([["Customer Group", "is_group", "=", 0]]),
                    "description": (
                        "Kategori prospek (Link Customer Group). Disalin ke "
                        "Customer.customer_group saat konversi."
                    ),
                }
            ]
        }
    )


def ensure_lead_customer_type_custom_fields():
    """Add "Badan Usaha" (customer_type) to Lead, matching Customer's options.

    Decision 2026-12-21 (option b): explicit Perorangan/Perusahaan selection on
    Lead (default Individual), instead of deriving it from company_name only.
    Copied to Customer.customer_type on conversion (enrich_customer_from_lead).
    Not mandatory so existing Leads stay editable.
    """
    create_custom_fields(
        {
            "Lead": [
                {
                    "fieldname": "customer_type",
                    "label": "Badan Usaha",
                    "fieldtype": "Select",
                    "options": "Individual\nCompany",
                    "default": "Individual",
                    "insert_after": "company_name",
                    "description": (
                        "Jenis badan usaha prospek (Perorangan/Perusahaan). "
                        "Disalin ke Customer saat konversi."
                    ),
                }
            ]
        }
    )


PARTY_TYPE_OPTIONS = {
    ("Customer", "customer_type"): "Individual\nCompany",
    ("Supplier", "supplier_type"): "Company\nIndividual",
}


def ensure_party_type_options():
    """Narrow the "Badan Usaha" (party type) options on Customer and Supplier.

    ERPNext ships Company / Individual / Partnership on both Select fields. The
    app only offers Perorangan (Individual) and Perusahaan (Company), so Partnership
    is dropped through a Property Setter. The doctype defaults are left alone:
    Customer stays Company at doctype level (the app fills Individual when the
    caller leaves it empty) and Supplier defaults to Company.
    """
    for (doctype, fieldname), options in PARTY_TYPE_OPTIONS.items():
        make_property_setter(doctype, fieldname, "options", options, "Text")


BUSINESS_OWNER_ROLE_PROFILE = "Business Owner"


def sync_business_owner_role_profile():
    """Ensure Role Profile "Business Owner" (all enabled roles) exists, then
    point every non-standard user at it (idempotent, one-shot via patch).

    ERPNext's User form has no role picker in this app (UI shows Role Profile),
    so legacy users without a profile get full access through this profile.
    Frappe re-derives User.roles from the profile on save.
    """
    roles = sorted(
        frappe.get_all(
            "Role", filters={"disabled": 0, "name": ["!=", "All"]}, pluck="name"
        )
    )
    if frappe.db.exists("Role Profile", BUSINESS_OWNER_ROLE_PROFILE):
        profile = frappe.get_doc("Role Profile", BUSINESS_OWNER_ROLE_PROFILE)
        if sorted(row.role for row in profile.roles) != roles:
            profile.roles = []
            for role in roles:
                profile.append("roles", {"role": role})
            profile.save(ignore_permissions=True)
    else:
        frappe.get_doc(
            {
                "doctype": "Role Profile",
                "role_profile": BUSINESS_OWNER_ROLE_PROFILE,
                "roles": [{"role": role} for role in roles],
            }
        ).insert(ignore_permissions=True)

    for name in frappe.get_all(
        "User",
        filters={
            "name": ["not in", ["Administrator", "Guest"]],
            "role_profile_name": ["!=", BUSINESS_OWNER_ROLE_PROFILE],
        },
        pluck="name",
    ):
        doc = frappe.get_doc("User", name)
        doc.role_profiles = []
        doc.append("role_profiles", {"role_profile": BUSINESS_OWNER_ROLE_PROFILE})
        doc.save(ignore_permissions=True)

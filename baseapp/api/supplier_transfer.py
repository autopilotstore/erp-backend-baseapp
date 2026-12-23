"""Supplier export/import endpoint for the Contacts module (tab Supplier).

Mirrors ``customer_transfer.py`` with the Supplier column set from
``prd_contacts.md`` §11.1:

    ID · Nama Pemasok * · Kategori · Badan Usaha · Telepon Utama ·
    Email Utama · Nomor Pajak · Nama Bank · Nama Rekening · Nomor Rekening

* Template: row 1 instructions, row 2 headers, rows 3-4 examples. The importer
  reads headers dynamically and ignores the sample rows if left untouched.
* Dropdowns are generated from current masters (Supplier Group, Bank);
  Badan Usaha stays Perorangan/Perusahaan.
* Import handles Supplier + primary Contact (phone/email) + Bank Account.
* ID = Supplier.name: blank inserts, filled updates. Duplicate ``supplier_name``
  rows are skipped.
* Export follows the active UI filters and adds read-only Status / Dibuat Oleh /
  Tanggal Buat columns. XLSX only.
"""

import base64
import io

import frappe
from frappe import _

SHEET_NAME = "Supplier"
LISTS_SHEET = "_Lists"
MAX_DATA_ROW = 1000

BASE_HEADERS = [
    "ID",
    "Nama Pemasok *",
    "Kategori",
    "Badan Usaha",
    "Telepon Utama",
    "Email Utama",
    "Nomor Pajak",
    "Nama Bank",
    "Nama Rekening",
    "Nomor Rekening",
]
AUTO_EXPORT_HEADERS = ["Status", "Dibuat Oleh", "Tanggal Buat"]
SUPPLIER_TYPE_LABELS = ["Perusahaan", "Perorangan"]
SUPPLIER_TYPE_MAP = {
    "perorangan": "Individual",
    "individual": "Individual",
    "perusahaan": "Company",
    "company": "Company",
}

HEADER_ALIASES = {
    "id": "id",
    "nama pemasok": "supplier_name",
    "nama supplier": "supplier_name",
    "supplier name": "supplier_name",
    "nama": "supplier_name",
    "kategori": "supplier_group",
    "group": "supplier_group",
    "badan usaha": "supplier_type",
    "supplier type": "supplier_type",
    "telepon utama": "mobile_no",
    "telepon": "mobile_no",
    "mobile no": "mobile_no",
    "email utama": "email_id",
    "email": "email_id",
    "nomor pajak": "tax_id",
    "npwp": "tax_id",
    "tax id": "tax_id",
    "nama bank": "bank",
    "nama rekening": "account_name",
    "nomor rekening": "bank_account_no",
    "no rekening": "bank_account_no",
    "status": "status",
    "dibuat oleh": "owner",
    "tanggal buat": "creation",
}

SAMPLE_SIGNATURES = (
    {"supplier_name": "PT Sumber Pangan", "mobile_no": "+62 21 555-0202"},
    {"supplier_name": "Makmur Jaya", "mobile_no": "+62 812-8888-1111"},
)


def _sample_rows(masters):
    """Example rows built from live masters so every lookup value is real."""
    groups, banks = masters

    def first(values):
        counts = {}
        for value in values:
            counts[value] = counts.get(value, 0) + 1
        return next((value for value in values if counts[value] == 1), None)

    return [
        {
            "supplier_name": "PT Sumber Pangan",
            "supplier_group": first(groups),
            "supplier_type": "Perusahaan",
            "mobile_no": "+62 21 555-0202",
            "email_id": "halo@sumberpangan.com",
            "tax_id": "01.234.567.8-000.000",
            "bank": first(banks),
            "account_name": "PT Sumber Pangan",
            "bank_account_no": "1234567890",
        },
        {
            "supplier_name": "Makmur Jaya",
            "supplier_group": first(groups),
            "supplier_type": "Perorangan",
            "mobile_no": "+62 812-8888-1111",
            "email_id": "makmurjaya@gmail.com",
        },
    ]


def _template_headers():
    return list(BASE_HEADERS)


def _export_headers():
    return _template_headers() + AUTO_EXPORT_HEADERS


def _header_key(raw):
    text = str(raw or "").replace("\u00a0", " ").strip()
    while text.endswith("*"):
        text = text[:-1].strip()
    text = " ".join(text.split()).casefold()
    return HEADER_ALIASES.get(text)


def _cell_text(value):
    if value is None:
        return ""
    if hasattr(value, "strftime") and not isinstance(value, str):
        try:
            return value.strftime("%Y-%m-%d")
        except Exception:
            return str(value)
    return str(value).strip()


def _require_supplier_manage():
    if not frappe.has_permission("Supplier", "write"):
        frappe.throw(
            _("Anda tidak memiliki wewenang mengelola modul Kontak (Supplier)."),
            frappe.PermissionError,
        )


def _masters():
    groups = frappe.get_all(
        "Supplier Group",
        filters={"is_group": 0},
        pluck="name",
        order_by="name asc",
    )
    banks = frappe.get_all("Bank", pluck="name", order_by="name asc")
    return groups, banks


def _add_list_column(ws, column, values):
    for row_index, value in enumerate(dict.fromkeys(values), start=1):
        ws.cell(row=row_index, column=column, value=value)
    return len(dict.fromkeys(values))


def ws_column_letter(index):
    from openpyxl.utils import get_column_letter

    return get_column_letter(index)


def _make_template_workbook():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    groups, banks = _masters()
    headers = _template_headers()
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME

    instruction = (
        "PETUNJUK: * = wajib. ID kosong = tambah baru; ID terisi = perbarui data. "
        "Badan Usaha = Perorangan/Perusahaan. Nama Bank/Kategori = pilih dari dropdown. "
        "Baris contoh di bawah otomatis dilewati."
    )
    ws.cell(row=1, column=1, value=instruction)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(1, len(headers)))
    ws.cell(row=1, column=1).alignment = Alignment(wrap_text=True, vertical="center")
    ws.cell(row=1, column=1).font = Font(bold=True, color="1F4E79")
    ws.cell(row=1, column=1).fill = PatternFill("solid", fgColor="DDEBF7")
    ws.row_dimensions[1].height = 42

    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(bold=True, color="FFFFFF")
    for col_index, header in enumerate(headers, start=1):
        cell = ws.cell(row=2, column=col_index, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_offset, sample in enumerate(_sample_rows((groups, banks)), start=3):
        for col_index, header in enumerate(headers, start=1):
            key = _header_key(header)
            if key and sample.get(key):
                ws.cell(row=row_offset, column=col_index, value=sample[key])

    for col_index, header in enumerate(headers, start=1):
        ws.column_dimensions[ws.cell(row=2, column=col_index).column_letter].width = max(16, len(header) + 3)

    lists = wb.create_sheet(LISTS_SHEET)
    list_columns = [
        (groups, "A"),
        (banks, "B"),
    ]
    list_ranges = {}
    for list_index, (values, _letter) in enumerate(list_columns, start=1):
        unique_values = list(dict.fromkeys(v for v in values if v))
        if not unique_values:
            continue
        letter = ws_column_letter(list_index)
        count = _add_list_column(lists, list_index, unique_values)
        list_ranges[list_index] = (letter, count, f"SupplierImportList{list_index}")
    lists.cell(row=1, column=3, value="Badan Usaha")
    list_ranges["supplier_type"] = (
        "C",
        _add_list_column(lists, 3, SUPPLIER_TYPE_LABELS),
        "SupplierImportSupplierType",
    )
    lists.sheet_state = "hidden"

    def add_validation(header_name, source):
        col_index = None
        for idx, header in enumerate(headers, start=1):
            if _header_key(header) == header_name:
                col_index = idx
                break
        if not col_index or not source:
            return
        letter, count, range_name = source
        if not count:
            return
        wb.defined_names[range_name] = DefinedName(
            range_name,
            attr_text=f"'{LISTS_SHEET}'!${letter}$1:${letter}${count}",
        )
        dv = DataValidation(
            type="list",
            formula1=f"={range_name}",
            allow_blank=True,
        )
        ws.add_data_validation(dv)
        col_letter = ws_column_letter(col_index)
        dv.add(f"{col_letter}3:{col_letter}{MAX_DATA_ROW}")

    add_validation("supplier_group", list_ranges.get(1))
    add_validation("bank", list_ranges.get(2))
    add_validation("supplier_type", list_ranges.get("supplier_type"))

    ws.freeze_panes = "A3"
    return wb


@frappe.whitelist()
def download_supplier_import_template():
    """Download the Supplier XLSX import template (instructions + header + 2 sample rows)."""
    _require_supplier_manage()
    wb = _make_template_workbook()
    buffer = io.BytesIO()
    wb.save(buffer)
    from frappe.desk.utils import provide_binary_file

    provide_binary_file("Template Impor Supplier", "xlsx", buffer.getvalue())


def _parse_filters(raw):
    if not raw:
        return []
    try:
        parsed = frappe.parse_json(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    return parsed if isinstance(parsed, list) else []


def _format_datetime(value):
    if not value:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)


def _user_display_map(names):
    names = [name for name in set(names) if name]
    if not names:
        return {}
    rows = frappe.get_all(
        "User",
        filters={"name": ["in", names]},
        fields=["name", "full_name"],
        limit_page_length=0,
    )
    return {row.name: row.full_name or row.name for row in rows}


@frappe.whitelist()
def export_suppliers(filters=None):
    """Export Supplier rows as XLSX, following the active UI filters."""
    _require_supplier_manage()
    from openpyxl import Workbook
    from frappe.desk.utils import provide_binary_file

    fields = [
        "name",
        "supplier_name",
        "supplier_group",
        "supplier_type",
        "tax_id",
        "supplier_primary_contact",
        "email_id",
        "mobile_no",
        "owner",
        "creation",
        "disabled",
    ]

    rows = frappe.get_all(
        "Supplier",
        filters=_parse_filters(filters),
        fields=fields,
        order_by="modified desc",
        limit_page_length=0,
    )

    contact_names = [row.supplier_primary_contact for row in rows if row.supplier_primary_contact]
    contact_map = {}
    if contact_names:
        for contact in frappe.get_all(
            "Contact",
            filters={"name": ["in", list(set(contact_names))]},
            fields=["name", "email_id", "mobile_no"],
            limit_page_length=0,
        ):
            contact_map[contact.name] = contact

    supplier_names = [row.name for row in rows]
    bank_map = {}
    if supplier_names:
        bank_rows = frappe.get_all(
            "Bank Account",
            filters=[
                ["party_type", "=", "Supplier"],
                ["party", "in", supplier_names],
                ["disabled", "=", 0],
            ],
            fields=["name", "party", "bank", "account_name", "bank_account_no", "is_default"],
            order_by="is_default desc, creation asc",
            limit_page_length=0,
        )
        for bank in bank_rows:
            bank_map.setdefault(bank.party, bank)

    user_map = _user_display_map([row.owner for row in rows if row.owner])

    all_headers = _export_headers()
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    for col_index, header in enumerate(all_headers, start=1):
        ws.cell(row=1, column=col_index, value=header)
        ws.column_dimensions[ws_column_letter(col_index)].width = max(16, len(header) + 3)

    for row_index, row in enumerate(rows, start=2):
        contact = contact_map.get(row.supplier_primary_contact) or frappe._dict()
        email = row.email_id or contact.get("email_id") or ""
        mobile = row.mobile_no or contact.get("mobile_no") or ""
        bank = bank_map.get(row.name) or frappe._dict()
        values = {
            "id": row.name,
            "supplier_name": row.supplier_name,
            "supplier_group": row.supplier_group or "",
            "supplier_type": {
                "Individual": "Perorangan",
                "Company": "Perusahaan",
            }.get(row.supplier_type, row.supplier_type or ""),
            "mobile_no": mobile,
            "email_id": email,
            "tax_id": row.tax_id or "",
            "bank": bank.get("bank") or "",
            "account_name": bank.get("account_name") or "",
            "bank_account_no": bank.get("bank_account_no") or "",
        }
        auto_values = {
            "status": "Nonaktif" if row.disabled else "Aktif",
            "owner": user_map.get(row.owner, row.owner or ""),
            "creation": _format_datetime(row.creation),
        }
        for col_index, header in enumerate(all_headers, start=1):
            key = _header_key(header)
            if key in auto_values:
                value = auto_values[key]
            elif key in values:
                value = values[key]
            else:
                value = ""
            ws.cell(row=row_index, column=col_index, value=value or None)

    buffer = io.BytesIO()
    wb.save(buffer)
    provide_binary_file("Export Supplier", "xlsx", buffer.getvalue())


def _contact_name_fields(display_name, supplier_type):
    name = str(display_name or "").strip()
    if not name:
        return {"first_name": ""}
    if supplier_type == "Company":
        return {"company_name": name}
    parts = name.split()
    if len(parts) <= 1:
        return {"first_name": name}
    return {"first_name": parts[0], "last_name": " ".join(parts[1:])}


def _lookup_map(rows, keys=("name",)):
    result = {}
    for row in rows:
        for key in keys:
            value = str(row.get(key) or "").strip().casefold()
            if value:
                result.setdefault(value, []).append(row.get("name"))
    return result


def _resolve_single(mapping, value, label):
    text = str(value or "").strip()
    if not text:
        return None
    matches = list(dict.fromkeys(mapping.get(text.casefold(), [])))
    if not matches:
        frappe.throw(_("{0} \"{1}\" tidak ditemukan di master.").format(label, text))
    if len(matches) > 1:
        frappe.throw(_("{0} \"{1}\" ambigu, lebih dari satu data cocok.").format(label, text))
    return matches[0]


def _read_supplier_sheet(filename, filedata):
    from openpyxl import load_workbook

    if not filedata:
        frappe.throw(_("File import wajib diunggah."), frappe.ValidationError)
    if filename and not str(filename).lower().endswith((".xlsx", ".xlsm")):
        frappe.throw(_("Format file harus XLSX."), frappe.ValidationError)
    try:
        raw = base64.b64decode(filedata, validate=False)
    except Exception:
        frappe.throw(_("File import tidak valid."), frappe.ValidationError)
    try:
        wb = load_workbook(io.BytesIO(raw), data_only=True)
    except Exception:
        frappe.throw(_("File XLSX tidak dapat dibaca."), frappe.ValidationError)
    ws = wb[SHEET_NAME] if SHEET_NAME in wb.sheetnames else wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        frappe.throw(_("File import kosong."), frappe.ValidationError)

    header_index = None
    header_keys = []
    for index, row in enumerate(rows[:10]):
        keys = [_header_key(cell) for cell in row]
        if "id" in keys and "supplier_name" in keys:
            header_index = index
            header_keys = keys
            break
    if header_index is None:
        frappe.throw(_("Header kolom Supplier tidak ditemukan (pastikan ada kolom ID dan Nama Pemasok)."))

    data_rows = []
    for excel_row_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        values = {}
        for col_index, key in enumerate(header_keys):
            if not key:
                continue
            cell = row[col_index] if col_index < len(row) else None
            values[key] = _cell_text(cell)
        if not any(values.values()):
            continue
        if _is_sample_row(values, header_keys):
            continue
        data_rows.append((excel_row_number, values))
    return data_rows


def _is_sample_row(values, header_keys):
    for signature in SAMPLE_SIGNATURES:
        keys = [key for key in signature if key in header_keys]
        if keys and all(
            _cell_text(values.get(key)) == _cell_text(signature[key]) for key in keys
        ):
            return True
    return False


def _find_duplicate_supplier(supplier_name, exclude_name=None):
    rows = frappe.get_all(
        "Supplier",
        filters={"supplier_name": supplier_name},
        fields=["name"],
        limit_page_length=2,
    )
    for row in rows:
        if not exclude_name or row.name != exclude_name:
            return row.name
    return None


def _resolve_supplier_lookups():
    groups = frappe.get_all(
        "Supplier Group",
        filters={"is_group": 0},
        fields=["name"],
        limit_page_length=0,
    )
    banks = frappe.get_all("Bank", fields=["name", "bank_name"], limit_page_length=0)
    return {
        "groups": _lookup_map(groups),
        "banks": _lookup_map(banks, keys=("name", "bank_name")),
    }


def _sync_primary_contact(supplier, supplier_name, supplier_type, email, mobile):
    email = (email or "").strip()
    mobile = (mobile or "").strip()
    if not email and not mobile:
        return

    contact_name = str(supplier.supplier_primary_contact or "").strip()
    contact = frappe.get_doc("Contact", contact_name) if contact_name and frappe.db.exists("Contact", contact_name) else None
    if contact is None:
        identity = _contact_name_fields(supplier_name, supplier_type)
        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "status": "Open",
                "is_primary_contact": 1,
                **identity,
                "links": [
                    {"link_doctype": "Supplier", "link_name": supplier.name}
                ],
            }
        )
        if email:
            contact.append("email_ids", {"email_id": email, "is_primary": 1})
        if mobile:
            contact.append("phone_nos", {"phone": mobile, "is_primary_mobile_no": 1})
        contact.insert(ignore_permissions=True)
        supplier.supplier_primary_contact = contact.name
        supplier.save(ignore_permissions=True)
        return

    contact.is_primary_contact = 1
    if email:
        existing_rows = list(contact.get("email_ids") or [])
        extras = [
            row
            for row in existing_rows
            if not (row.get("is_primary") in (1, "1", True))
            and str(row.get("email_id") or "").strip().lower() != email.lower()
        ]
        contact.set("email_ids", [])
        contact.append("email_ids", {"email_id": email, "is_primary": 1})
        for row in extras:
            contact.append("email_ids", {"email_id": row.get("email_id"), "is_primary": 0})
    if mobile:
        existing_rows = list(contact.get("phone_nos") or [])
        extras = [
            row
            for row in existing_rows
            if not (row.get("is_primary_mobile_no") in (1, "1", True))
            and str(row.get("phone") or "").strip() != mobile
        ]
        contact.set("phone_nos", [])
        contact.append("phone_nos", {"phone": mobile, "is_primary_mobile_no": 1})
        for row in extras:
            contact.append(
                "phone_nos",
                {
                    "phone": row.get("phone"),
                    **({"label": row.get("label")} if row.get("label") else {}),
                    "is_primary_mobile_no": 0,
                },
            )
    contact.save(ignore_permissions=True)


def _sync_bank_account(supplier, bank, account_name, bank_account_no):
    bank = (bank or "").strip()
    account_name = (account_name or "").strip()
    bank_account_no = (bank_account_no or "").strip()
    if not bank and not account_name and not bank_account_no:
        return
    if not bank or not account_name:
        frappe.throw(_("Nama Bank dan Nama Rekening wajib diisi bila kolom bank diisi."))
    existing = frappe.get_all(
        "Bank Account",
        filters={"party_type": "Supplier", "party": supplier.name, "disabled": 0},
        fields=["name"],
        order_by="is_default desc, creation asc",
        limit_page_length=1,
    )
    if existing:
        doc = frappe.get_doc("Bank Account", existing[0].name)
        doc.bank = bank
        doc.account_name = account_name
        doc.bank_account_no = bank_account_no
        doc.save(ignore_permissions=True)
        return
    frappe.get_doc(
        {
            "doctype": "Bank Account",
            "party_type": "Supplier",
            "party": supplier.name,
            "bank": bank,
            "account_name": account_name,
            "bank_account_no": bank_account_no,
            "is_default": 1,
            "disabled": 0,
        }
    ).insert(ignore_permissions=True)


def _process_import_row(row_number, values, lookups, processed_names):
    row_id = _cell_text(values.get("id"))
    supplier_name = _cell_text(values.get("supplier_name"))
    if not supplier_name:
        raise frappe.ValidationError(_("Nama Pemasok wajib diisi."))

    supplier_type_text = _cell_text(values.get("supplier_type"))
    supplier_type = SUPPLIER_TYPE_MAP.get(supplier_type_text.casefold()) if supplier_type_text else ""
    if supplier_type_text and not supplier_type:
        raise frappe.ValidationError(_("Badan Usaha harus Perorangan atau Perusahaan."))

    existing = frappe.get_doc("Supplier", row_id) if row_id and frappe.db.exists("Supplier", row_id) else None
    if row_id and not existing:
        raise frappe.ValidationError(_("ID Supplier \"{0}\" tidak ditemukan.").format(row_id))

    duplicate = _find_duplicate_supplier(supplier_name, exclude_name=existing.name if existing else None)
    if duplicate or supplier_name.casefold() in processed_names:
        return {"status": "skipped", "id": row_id, "supplier_name": supplier_name, "message": _("Duplikat supplier_name, baris dilewati.")}

    processed_names.add(supplier_name.casefold())

    if existing:
        supplier = existing
    else:
        supplier = frappe.get_doc({"doctype": "Supplier"})
        if not frappe.has_permission("Supplier", "create"):
            frappe.throw(_("Anda tidak memiliki izin membuat Supplier."), frappe.PermissionError)
    if existing and not frappe.has_permission("Supplier", "write"):
        frappe.throw(_("Anda tidak memiliki izin mengubah Supplier."), frappe.PermissionError)

    supplier.supplier_name = supplier_name
    if supplier_type:
        supplier.supplier_type = supplier_type
    elif not existing:
        supplier.supplier_type = "Company"

    group_text = _cell_text(values.get("supplier_group"))
    if group_text:
        supplier.supplier_group = _resolve_single(lookups["groups"], group_text, _("Kategori"))
    tax_id = _cell_text(values.get("tax_id"))
    if tax_id:
        supplier.tax_id = tax_id

    bank = _cell_text(values.get("bank"))
    account_name = _cell_text(values.get("account_name"))
    bank_account_no = _cell_text(values.get("bank_account_no"))
    if bank:
        bank = _resolve_single(lookups["banks"], bank, _("Nama Bank"))
    elif account_name or bank_account_no:
        raise frappe.ValidationError(_("Nama Bank wajib diisi bila kolom bank diisi."))

    if existing:
        supplier.save(ignore_permissions=True)
        action = "updated"
    else:
        supplier.insert(ignore_permissions=True)
        action = "created"

    _sync_primary_contact(
        supplier,
        supplier_name,
        supplier.supplier_type or supplier_type or "Company",
        _cell_text(values.get("email_id")),
        _cell_text(values.get("mobile_no")),
    )
    _sync_bank_account(supplier, bank, account_name, bank_account_no)
    return {"status": action, "id": supplier.name, "supplier_name": supplier_name}


@frappe.whitelist(methods=["POST"])
def import_suppliers(filename=None, filedata=None):
    """Import Supplier rows from the XLSX template (insert/update by ID)."""
    _require_supplier_manage()
    if not filedata:
        frappe.throw(_("File import wajib diunggah."), frappe.ValidationError)

    rows = _read_supplier_sheet(filename, filedata)
    lookups = _resolve_supplier_lookups()
    processed_names = set()
    summary = {"total": len(rows), "created": 0, "updated": 0, "skipped": 0, "failed": 0, "issues": []}

    for row_number, values in rows:
        savepoint = f"supplier_import_{row_number}"
        frappe.db.savepoint(savepoint)
        try:
            result = _process_import_row(row_number, values, lookups, processed_names)
            status = result["status"]
            if status == "created":
                summary["created"] += 1
            elif status == "updated":
                summary["updated"] += 1
            else:
                summary["skipped"] += 1
            if status in ("skipped", "failed"):
                summary["issues"].append({"row": row_number, **result})
        except Exception as exc:
            frappe.db.rollback(save_point=savepoint)
            frappe.clear_messages()
            summary["failed"] += 1
            message = str(exc) or _("Baris gagal diproses.")
            summary["issues"].append(
                {
                    "row": row_number,
                    "status": "failed",
                    "id": _cell_text(values.get("id")),
                    "supplier_name": _cell_text(values.get("supplier_name")),
                    "message": message,
                }
            )

    return summary

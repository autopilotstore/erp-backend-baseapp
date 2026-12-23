"""Customer export/import endpoint for the Contacts module (tab Customer).

Decisions (2026-12-23):
* Template: row 1 instructions, row 2 headers, rows 3-4 examples. The importer
  reads headers dynamically and ignores the sample rows if left untouched.
* Dropdowns are generated from current masters (Customer Group, UTM Source,
  Bank); Customer Type stays Perorangan/Perusahaan.
* Import handles Customer + primary Contact (phone/email) + Bank Account.
* ID = Customer.name: blank inserts, filled updates. Duplicate ``customer_name``
  rows are skipped.
* Export follows the active UI filters and adds read-only Status / Dibuat Oleh /
  Tanggal Buat columns. XLSX only.
"""

import base64
import io
from collections import defaultdict

import frappe
from frappe import _

SHEET_NAME = "Customer"
LISTS_SHEET = "_Lists"
MAX_DATA_ROW = 1000

BASE_HEADERS = [
    "ID",
    "Nama Lengkap *",
    "Kategori",
    "Badan Usaha",
    "Telepon Utama",
    "Email Utama",
    "NIK",
    "Nomor Pajak",
    "Tanggal Lahir",
]
BANK_HEADERS = ["Nama Bank", "Nama Rekening", "Nomor Rekening"]
REFERRAL_HEADERS = ["Referral Karyawan", "Referral Pelanggan"]
AUTO_EXPORT_HEADERS = ["Status", "Dibuat Oleh", "Tanggal Buat"]
CUSTOMER_TYPE_LABELS = ["Perorangan", "Perusahaan"]
CUSTOMER_TYPE_MAP = {
    "perorangan": "Individual",
    "individual": "Individual",
    "perusahaan": "Company",
    "company": "Company",
}

HEADER_ALIASES = {
    "id": "id",
    "nama lengkap": "customer_name",
    "nama pelanggan": "customer_name",
    "nama": "customer_name",
    "customer name": "customer_name",
    "kategori": "customer_group",
    "group": "customer_group",
    "badan usaha": "customer_type",
    "customer type": "customer_type",
    "telepon utama": "mobile_no",
    "telepon": "mobile_no",
    "mobile no": "mobile_no",
    "email utama": "email_id",
    "email": "email_id",
    "nik": "nik",
    "nomor pajak": "tax_id",
    "npwp": "tax_id",
    "tax id": "tax_id",
    "tanggal lahir": "date_of_birth",
    "date of birth": "date_of_birth",
    "referral karyawan": "responsible_employee",
    "referral pelanggan": "responsible_customer",
    "sumber": "utm_source",
    "source": "utm_source",
    "nama bank": "bank",
    "nama rekening": "account_name",
    "nomor rekening": "bank_account_no",
    "status": "status",
    "dibuat oleh": "owner",
    "tanggal buat": "creation",
}

SAMPLE_SIGNATURES = (
    {"customer_name": "Toko Maju Jaya", "mobile_no": "+62 21 555-0101"},
    {"customer_name": "Rina Wijaya", "mobile_no": "+62 812-9999-0000"},
)


def _sample_rows(masters):
    """Example rows built from the live masters so every lookup value is real.

    ponytail: values are only picked from the master lists, never invented —
    if a master is empty the sample cell is skipped instead of naming a value
    the importer would reject.
    """
    groups, sources, banks, employees, customers = masters

    def first(values):
        # first value that is unambiguous for the import lookup
        counts = {}
        for value in values:
            counts[value] = counts.get(value, 0) + 1
        return next((value for value in values if counts[value] == 1), None)

    return [
        {
            "customer_name": "Toko Maju Jaya",
            "customer_group": first(groups),
            "customer_type": "Perusahaan",
            "mobile_no": "+62 21 555-0101",
            "email_id": "halo@tokomaju.com",
            "tax_id": "01.234.567.8-000.000",
            "responsible_employee": first(employees),
            "utm_source": first(sources),
            "bank": first(banks),
            "account_name": "Toko Maju Jaya",
            "bank_account_no": "1234567890",
        },
        {
            "customer_name": "Rina Wijaya",
            "customer_group": first(groups),
            "customer_type": "Perorangan",
            "mobile_no": "+62 812-9999-0000",
            "email_id": "rina@gmail.com",
            "nik": "3201234567890001",
            "date_of_birth": "1990-05-12",
            "responsible_employee": first(employees),
            "responsible_customer": first(customers),
            "utm_source": first(sources),
        },
    ]


def _has_customer_field(fieldname):
    return frappe.get_meta("Customer").has_field(fieldname)


def _template_headers():
    headers = list(BASE_HEADERS)
    headers.append(REFERRAL_HEADERS[0])
    headers.append(REFERRAL_HEADERS[1])
    headers.append("Sumber")
    headers.extend(BANK_HEADERS)
    return headers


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


def _require_customer_manage():
    if not frappe.has_permission("Customer", "write"):
        frappe.throw(
            _("Anda tidak memiliki wewenang mengelola modul Kontak (Customer)."),
            frappe.PermissionError,
        )


def _masters():
    groups = frappe.get_all(
        "Customer Group",
        filters={"is_group": 0},
        pluck="name",
        order_by="name asc",
    )
    sources = frappe.get_all("UTM Source", pluck="name", order_by="name asc")
    banks = frappe.get_all("Bank", pluck="name", order_by="name asc")
    employees = frappe.get_all(
        "Employee",
        filters={"status": "Active"},
        pluck="employee_name",
        order_by="employee_name asc",
    )
    customers = frappe.get_all("Customer", pluck="customer_name", order_by="customer_name asc")
    return groups, sources, banks, employees, customers


def _add_list_column(ws, column, values):
    for row_index, value in enumerate(dict.fromkeys(values), start=1):
        ws.cell(row=row_index, column=column, value=value)
    return len(dict.fromkeys(values))


def _make_template_workbook():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    groups, sources, banks, employees, customers = _masters()
    headers = _template_headers()
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME

    instruction = (
        "PETUNJUK: * = wajib. ID kosong = tambah baru; ID terisi = perbarui data. "
        "Badan Usaha = Perorangan/Perusahaan. NIK hanya Indonesia (negara lain = ID). "
        "Nama Bank/Sumber/Kategori/Referral = pilih dari dropdown. Baris contoh di bawah otomatis dilewati."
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

    for row_offset, sample in enumerate(
        _sample_rows((groups, sources, banks, employees, customers)), start=3
    ):
        for col_index, header in enumerate(headers, start=1):
            key = _header_key(header)
            if key and sample.get(key):
                ws.cell(row=row_offset, column=col_index, value=sample[key])

    for col_index, header in enumerate(headers, start=1):
        ws.column_dimensions[ws.cell(row=2, column=col_index).column_letter].width = max(16, len(header) + 3)

    lists = wb.create_sheet(LISTS_SHEET)
    list_columns = [
        (groups, "A"),
        (sources, "B"),
        (banks, "C"),
    ]
    list_ranges = {}
    for list_index, (values, _letter) in enumerate(list_columns, start=1):
        unique_values = list(dict.fromkeys(v for v in values if v))
        if not unique_values:
            continue
        letter = ws_column_letter(list_index)
        count = _add_list_column(lists, list_index, unique_values)
        list_ranges[list_index] = (letter, count, f"CustomerImportList{list_index}")
    lists.cell(row=1, column=4, value="Badan Usaha")
    list_ranges["customer_type"] = (
        "D",
        _add_list_column(lists, 4, CUSTOMER_TYPE_LABELS),
        "CustomerImportCustomerType",
    )
    list_ranges["employees"] = (
        "E",
        _add_list_column(lists, 5, employees),
        "CustomerImportEmployees",
    )
    list_ranges["customers"] = (
        "F",
        _add_list_column(lists, 6, customers),
        "CustomerImportCustomers",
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

    add_validation("customer_group", list_ranges.get(1))
    add_validation("utm_source", list_ranges.get(2))
    add_validation("bank", list_ranges.get(3))
    add_validation("customer_type", list_ranges.get("customer_type"))
    add_validation("responsible_employee", list_ranges.get("employees"))
    add_validation("responsible_customer", list_ranges.get("customers"))

    ws.freeze_panes = "A3"
    return wb


def ws_column_letter(index):
    from openpyxl.utils import get_column_letter

    return get_column_letter(index)


@frappe.whitelist()
def download_customer_import_template():
    """Download the Customer XLSX import template (instructions + header + 2 sample rows)."""
    _require_customer_manage()
    from openpyxl import Workbook  # noqa: F401 (ensures dependency available early)

    wb = _make_template_workbook()
    buffer = io.BytesIO()
    wb.save(buffer)
    from frappe.desk.utils import provide_binary_file

    provide_binary_file("Template Impor Customer", "xlsx", buffer.getvalue())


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


def _employee_display_map():
    rows = frappe.get_all("Employee", fields=["name", "employee_name"], limit_page_length=0)
    return {row.name: row.employee_name or row.name for row in rows}


def _customer_display_map(names):
    names = [name for name in set(names) if name]
    if not names:
        return {}
    rows = frappe.get_all(
        "Customer",
        filters={"name": ["in", names]},
        fields=["name", "customer_name"],
        limit_page_length=0,
    )
    return {row.name: row.customer_name or row.name for row in rows}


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
def export_customers(filters=None):
    """Export Customer rows as XLSX, following the active UI filters."""
    _require_customer_manage()
    from openpyxl import Workbook
    from frappe.desk.utils import provide_binary_file

    fields = [
        "name",
        "customer_name",
        "customer_group",
        "customer_type",
        "nik",
        "tax_id",
        "date_of_birth",
        "responsible_employee",
        "responsible_customer",
        "utm_source",
        "customer_primary_contact",
        "email_id",
        "mobile_no",
        "owner",
        "creation",
        "disabled",
    ]

    rows = frappe.get_all(
        "Customer",
        filters=_parse_filters(filters),
        fields=fields,
        order_by="modified desc",
        limit_page_length=0,
    )

    contact_names = [row.customer_primary_contact for row in rows if row.customer_primary_contact]
    contact_map = {}
    if contact_names:
        for contact in frappe.get_all(
            "Contact",
            filters={"name": ["in", list(set(contact_names))]},
            fields=["name", "email_id", "mobile_no"],
            limit_page_length=0,
        ):
            contact_map[contact.name] = contact

    customer_names = [row.name for row in rows]
    bank_map = {}
    if customer_names:
        bank_rows = frappe.get_all(
            "Bank Account",
            filters=[
                ["party_type", "=", "Customer"],
                ["party", "in", customer_names],
                ["disabled", "=", 0],
            ],
            fields=["name", "party", "bank", "account_name", "bank_account_no", "is_default"],
            order_by="is_default desc, creation asc",
            limit_page_length=0,
        )
        for bank in bank_rows:
            bank_map.setdefault(bank.party, bank)

    employee_map = _employee_display_map()
    referral_customer_map = _customer_display_map(
        [row.get("responsible_customer") for row in rows if row.get("responsible_customer")]
    )
    user_map = _user_display_map([row.owner for row in rows if row.owner])

    headers = _template_headers()
    all_headers = headers + AUTO_EXPORT_HEADERS
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    for col_index, header in enumerate(all_headers, start=1):
        ws.cell(row=1, column=col_index, value=header)
        ws.column_dimensions[ws_column_letter(col_index)].width = max(16, len(header) + 3)

    for row_index, row in enumerate(rows, start=2):
        contact = contact_map.get(row.customer_primary_contact) or frappe._dict()
        email = row.email_id or contact.get("email_id") or ""
        mobile = row.mobile_no or contact.get("mobile_no") or ""
        bank = bank_map.get(row.name) or frappe._dict()
        values = {
            "id": row.name,
            "customer_name": row.customer_name,
            "customer_group": row.customer_group or "",
            "customer_type": {
                "Individual": "Perorangan",
                "Company": "Perusahaan",
            }.get(row.customer_type, row.customer_type or ""),
            "mobile_no": mobile,
            "email_id": email,
            "nik": row.get("nik") or "",
            "tax_id": row.tax_id or "",
            "date_of_birth": _cell_text(row.date_of_birth),
            "responsible_employee": employee_map.get(row.responsible_employee, row.responsible_employee or ""),
            "responsible_customer": referral_customer_map.get(
                row.get("responsible_customer"), row.get("responsible_customer") or ""
            ),
            "utm_source": row.utm_source or "",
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
    provide_binary_file("Export Customer", "xlsx", buffer.getvalue())


def _contact_name_fields(display_name, customer_type):
    name = str(display_name or "").strip()
    if not name:
        return {"first_name": ""}
    if customer_type == "Company":
        return {"company_name": name}
    parts = name.split()
    if len(parts) <= 1:
        return {"first_name": name}
    return {"first_name": parts[0], "last_name": " ".join(parts[1:])}


def _lookup_map(rows, keys=("name", "employee_name")):
    result = defaultdict(list)
    for row in rows:
        for key in keys:
            value = str(row.get(key) or "").strip().casefold()
            if value:
                result[value].append(row.get("name"))
    return result


def _resolve_single(mapping, value, label):
    text = str(value or "").strip()
    if not text:
        return None
    matches = []
    folded = text.casefold()
    for name in mapping.get(folded, []):
        if name and name not in matches:
            matches.append(name)
    if not matches:
        frappe.throw(_("{0} \"{1}\" tidak ditemukan di master.").format(label, text))
    if len(matches) > 1:
        frappe.throw(_("{0} \"{1}\" ambigu, lebih dari satu data cocok.").format(label, text))
    return matches[0]


def _read_customer_sheet(filename, filedata):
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
        if "id" in keys and "customer_name" in keys:
            header_index = index
            header_keys = keys
            break
    if header_index is None:
        frappe.throw(_("Header kolom Customer tidak ditemukan (pastikan ada kolom ID dan Nama Lengkap)."))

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
    """A sample row is recognised by its fixed columns only (name + phone).

    Lookup columns (group/source/bank/employee/customer) come from the live
    masters and may differ per site, so they must not be part of the match.
    """
    for signature in SAMPLE_SIGNATURES:
        keys = [key for key in signature if key in header_keys]
        if keys and all(
            _cell_text(values.get(key)) == _cell_text(signature[key]) for key in keys
        ):
            return True
    return False


def _validate_date(value):
    text = _cell_text(value)
    if not text:
        return ""
    try:
        date = frappe.utils.getdate(text)
    except Exception:
        frappe.throw(_("Tanggal Lahir \"{0}\" harus berformat YYYY-MM-DD.").format(text))
    return date.strftime("%Y-%m-%d")


def _find_duplicate_customer(customer_name, exclude_name=None):
    filters = {"customer_name": customer_name}
    rows = frappe.get_all("Customer", filters=filters, fields=["name"], limit_page_length=2)
    for row in rows:
        if not exclude_name or row.name != exclude_name:
            return row.name
    return None


def _resolve_customer_lookups():
    groups = frappe.get_all(
        "Customer Group",
        filters={"is_group": 0},
        fields=["name"],
        limit_page_length=0,
    )
    sources = frappe.get_all(
        "UTM Source",
        fields=["name", "description"],
        limit_page_length=0,
    )
    banks = frappe.get_all("Bank", fields=["name", "bank_name"], limit_page_length=0)
    employees = frappe.get_all(
        "Employee",
        filters={"status": "Active"},
        fields=["name", "employee_name"],
        limit_page_length=0,
    )
    customers = frappe.get_all(
        "Customer",
        fields=["name", "customer_name"],
        limit_page_length=0,
    )
    return {
        "groups": _lookup_map(groups, keys=("name",)),
        "sources": _lookup_map(sources, keys=("name", "description")),
        "banks": _lookup_map(banks, keys=("name", "bank_name")),
        "employees": _lookup_map(employees, keys=("name", "employee_name")),
        "customers": _lookup_map(customers, keys=("name", "customer_name")),
    }


def _sync_primary_contact(customer, customer_name, customer_type, email, mobile):
    email = (email or "").strip()
    mobile = (mobile or "").strip()
    if not email and not mobile:
        return

    contact_name = str(customer.customer_primary_contact or "").strip()
    contact = frappe.get_doc("Contact", contact_name) if contact_name and frappe.db.exists("Contact", contact_name) else None
    if contact is None:
        identity = _contact_name_fields(customer_name, customer_type)
        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "status": "Open",
                "is_primary_contact": 1,
                **identity,
                "links": [
                    {"link_doctype": "Customer", "link_name": customer.name}
                ],
            }
        )
        if email:
            contact.append("email_ids", {"email_id": email, "is_primary": 1})
        if mobile:
            contact.append("phone_nos", {"phone": mobile, "is_primary_mobile_no": 1})
        contact.insert(ignore_permissions=True)
        customer.customer_primary_contact = contact.name
        customer.save(ignore_permissions=True)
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
            contact.append(
                "email_ids",
                {"email_id": row.get("email_id"), "is_primary": 0},
            )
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
                    **( {"label": row.get("label")} if row.get("label") else {} ),
                    "is_primary_mobile_no": 0,
                },
            )
    contact.save(ignore_permissions=True)


def _sync_bank_account(customer, bank, account_name, bank_account_no):
    bank = (bank or "").strip()
    account_name = (account_name or "").strip()
    bank_account_no = (bank_account_no or "").strip()
    if not bank and not account_name and not bank_account_no:
        return
    if not bank or not account_name:
        frappe.throw(_("Nama Bank dan Nama Rekening wajib diisi bila kolom bank diisi."))
    existing = frappe.get_all(
        "Bank Account",
        filters={"party_type": "Customer", "party": customer.name, "disabled": 0},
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
            "party_type": "Customer",
            "party": customer.name,
            "bank": bank,
            "account_name": account_name,
            "bank_account_no": bank_account_no,
            "is_default": 1,
            "disabled": 0,
        }
    ).insert(ignore_permissions=True)


def _process_import_row(row_number, values, lookups, processed_names):
    row_id = _cell_text(values.get("id"))
    customer_name = _cell_text(values.get("customer_name"))
    if not customer_name:
        raise frappe.ValidationError(_("Nama Lengkap wajib diisi."))

    customer_type_text = _cell_text(values.get("customer_type"))
    customer_type = CUSTOMER_TYPE_MAP.get(customer_type_text.casefold()) if customer_type_text else ""
    if customer_type_text and not customer_type:
        raise frappe.ValidationError(_("Badan Usaha harus Perorangan atau Perusahaan."))

    existing = frappe.get_doc("Customer", row_id) if row_id and frappe.db.exists("Customer", row_id) else None
    if row_id and not existing:
        raise frappe.ValidationError(_("ID Customer \"{0}\" tidak ditemukan.").format(row_id))

    duplicate = _find_duplicate_customer(customer_name, exclude_name=existing.name if existing else None)
    if duplicate or customer_name.casefold() in processed_names:
        return {"status": "skipped", "id": row_id, "customer_name": customer_name, "message": _("Duplikat customer_name, baris dilewati.")}

    processed_names.add(customer_name.casefold())

    if existing:
        customer = existing
    else:
        customer = frappe.get_doc({"doctype": "Customer"})
        if not frappe.has_permission("Customer", "create"):
            frappe.throw(_("Anda tidak memiliki izin membuat Customer."), frappe.PermissionError)
    if existing and not frappe.has_permission("Customer", "write"):
        frappe.throw(_("Anda tidak memiliki izin mengubah Customer."), frappe.PermissionError)

    customer.customer_name = customer_name
    if customer_type:
        customer.customer_type = customer_type
    elif not existing:
        customer.customer_type = "Individual"

    group_text = _cell_text(values.get("customer_group"))
    if group_text:
        customer.customer_group = _resolve_single(lookups["groups"], group_text, _("Kategori"))
    source_text = _cell_text(values.get("utm_source"))
    if source_text:
        customer.utm_source = _resolve_single(lookups["sources"], source_text, _("Sumber"))
    tax_id = _cell_text(values.get("tax_id"))
    if tax_id:
        customer.tax_id = tax_id
    if _has_customer_field("nik"):
        nik = _cell_text(values.get("nik"))
        if nik:
            customer.nik = nik
    date_of_birth = _cell_text(values.get("date_of_birth"))
    if date_of_birth:
        customer.date_of_birth = _validate_date(date_of_birth)
    referral_employee = _cell_text(values.get("responsible_employee"))
    if referral_employee:
        customer.responsible_employee = _resolve_single(
            lookups["employees"], referral_employee, _("Referral Karyawan")
        )
    referral_customer = _cell_text(values.get("responsible_customer"))
    if referral_customer:
        customer.responsible_customer = _resolve_single(
            lookups["customers"], referral_customer, _("Referral Pelanggan")
        )

    bank = _cell_text(values.get("bank"))
    account_name = _cell_text(values.get("account_name"))
    bank_account_no = _cell_text(values.get("bank_account_no"))
    if bank:
        bank = _resolve_single(lookups["banks"], bank, _("Nama Bank"))
    elif account_name or bank_account_no:
        raise frappe.ValidationError(_("Nama Bank wajib diisi bila kolom bank diisi."))

    if existing:
        customer.save(ignore_permissions=True)
        action = "updated"
    else:
        customer.insert(ignore_permissions=True)
        action = "created"

    _sync_primary_contact(
        customer,
        customer_name,
        customer.customer_type or customer_type or "Individual",
        _cell_text(values.get("email_id")),
        _cell_text(values.get("mobile_no")),
    )
    _sync_bank_account(customer, bank, account_name, bank_account_no)
    return {"status": action, "id": customer.name, "customer_name": customer_name}


@frappe.whitelist(methods=["POST"])
def import_customers(filename=None, filedata=None):
    """Import Customer rows from the XLSX template (insert/update by ID)."""
    _require_customer_manage()
    if not filedata:
        frappe.throw(_("File import wajib diunggah."), frappe.ValidationError)

    rows = _read_customer_sheet(filename, filedata)
    lookups = _resolve_customer_lookups()
    processed_names = set()
    summary = {"total": len(rows), "created": 0, "updated": 0, "skipped": 0, "failed": 0, "issues": []}

    for row_number, values in rows:
        savepoint = f"customer_import_{row_number}"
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
            message = str(exc)
            if hasattr(exc, "args") and not message:
                message = _("Baris gagal diproses.")
            summary["issues"].append(
                {
                    "row": row_number,
                    "status": "failed",
                    "id": _cell_text(values.get("id")),
                    "customer_name": _cell_text(values.get("customer_name")),
                    "message": message,
                }
            )

    return summary

"""Lead export/import endpoint for the Contacts module (tab Prospek/Lead).

Mirrors ``customer_transfer.py`` so the three tabs share one UX:

* Template: row 1 instructions, row 2 headers, rows 3-4 examples. The importer
  reads headers dynamically and ignores untouched sample rows.
* Dropdowns come from current masters (Customer Group leaf, UTM Source, active
  Employees, Customers) plus fixed lists Badan Usaha and 7 status CRM Lead.
* ID = Lead.name: blank inserts, filled updates. Duplicate rows (same email or
  same lead_name) are skipped and reported.
* Export follows the active UI filters and adds read-only Dibuat Oleh /
  Tanggal Buat columns. Status uses the same 7 labels as the template.
"""

import base64
import io
from collections import defaultdict

import frappe
from frappe import _

SHEET_NAME = "Lead"
LISTS_SHEET = "_Lists"
MAX_DATA_ROW = 1000

BASE_HEADERS = [
    "ID",
    "Nama *",
    "Kategori",
    "Badan Usaha",
    "Telepon Utama",
    "Email Utama",
    "Referral Karyawan",
    "Referral Pelanggan",
    "Sumber",
    "Status",
]
AUTO_EXPORT_HEADERS = ["Dibuat Oleh", "Tanggal Buat"]
CUSTOMER_TYPE_LABELS = ["Perorangan", "Perusahaan"]
CUSTOMER_TYPE_MAP = {
    "perorangan": "Individual",
    "individual": "Individual",
    "perusahaan": "Company",
    "company": "Company",
}
# (value stored on Lead.status, label shown/exported in the sheet)
LEAD_STATUS_LABELS = [
    ("Lead", "Prospek"),
    ("Replied", "Dihubungi"),
    ("Quotation", "Penawaran"),
    ("Interested", "Tertarik"),
    ("Lost Quotation", "Tidak Tertarik"),
    ("Do Not Contact", "Jangan Dihubungi"),
    ("Converted", "Konversi jadi Pelanggan"),
]
LEAD_STATUS_MAP = {}
for _value, _label in LEAD_STATUS_LABELS:
    LEAD_STATUS_MAP[_value.casefold()] = _value
    LEAD_STATUS_MAP[_label.casefold()] = _value
# Legacy Select values still present on older rows.
LEAD_STATUS_MAP.update({"open": "Open", "opportunity": "Opportunity"})
LEAD_STATUS_DISPLAY = {value: label for value, label in LEAD_STATUS_LABELS}
LEAD_STATUS_DISPLAY.update({"Open": "Open", "Opportunity": "Opportunity"})

HEADER_ALIASES = {
    "id": "id",
    "nama": "lead_name",
    "nama lengkap": "lead_name",
    "nama prospek": "lead_name",
    "lead name": "lead_name",
    "kategori": "customer_group",
    "group": "customer_group",
    "badan usaha": "customer_type",
    "customer type": "customer_type",
    "telepon utama": "mobile_no",
    "telepon": "mobile_no",
    "mobile no": "mobile_no",
    "email utama": "email_id",
    "email": "email_id",
    "referral karyawan": "responsible_employee",
    "referral pelanggan": "responsible_customer",
    "sumber": "utm_source",
    "source": "utm_source",
    "status": "status",
    "dibuat oleh": "owner",
    "tanggal buat": "creation",
}

SAMPLE_SIGNATURES = (
    {"lead_name": "Budi Santoso", "mobile_no": "+62 812-3456-7890"},
    {"lead_name": "PT Sumber Makmur", "mobile_no": "+62 21 555-0199"},
)


def _sample_rows(masters):
    """Example rows built from the live masters so every lookup value is real."""
    groups, sources, employees, customers = masters

    def first(values):
        counts = {}
        for value in values:
            counts[value] = counts.get(value, 0) + 1
        return next((value for value in values if counts[value] == 1), None)

    return [
        {
            "lead_name": "Budi Santoso",
            "customer_group": first(groups),
            "customer_type": "Perorangan",
            "mobile_no": "+62 812-3456-7890",
            "email_id": "budi.santoso@email.com",
            "responsible_employee": first(employees),
            "utm_source": first(sources),
            "status": "Prospek",
        },
        {
            "lead_name": "PT Sumber Makmur",
            "customer_group": first(groups),
            "customer_type": "Perusahaan",
            "mobile_no": "+62 21 555-0199",
            "email_id": "info@sumbermakmur.co.id",
            "responsible_employee": first(employees),
            "responsible_customer": first(customers),
            "utm_source": first(sources),
            "status": "Dihubungi",
        },
    ]


def _template_headers():
    return list(BASE_HEADERS)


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


def _require_lead_manage():
    if not frappe.has_permission("Lead", "write"):
        frappe.throw(
            _("Anda tidak memiliki wewenang mengelola modul Kontak (Lead)."),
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
    employees = frappe.get_all(
        "Employee",
        filters={"status": "Active"},
        pluck="employee_name",
        order_by="employee_name asc",
    )
    customers = frappe.get_all(
        "Customer", pluck="customer_name", order_by="customer_name asc"
    )
    return groups, sources, employees, customers


def _add_list_column(ws, column, values):
    for row_index, value in enumerate(dict.fromkeys(values), start=1):
        ws.cell(row=row_index, column=column, value=value)
    return len(dict.fromkeys(values))


def _make_template_workbook():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    groups, sources, employees, customers = _masters()
    headers = _template_headers()
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME

    instruction = (
        "PETUNJUK: * = wajib. ID kosong = tambah baru; ID terisi = perbarui data. "
        "Badan Usaha = Perorangan/Perusahaan. Kategori/Sumber/Referral/Status = pilih dari dropdown. "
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

    for row_offset, sample in enumerate(
        _sample_rows((groups, sources, employees, customers)), start=3
    ):
        for col_index, header in enumerate(headers, start=1):
            key = _header_key(header)
            if key and sample.get(key):
                ws.cell(row=row_offset, column=col_index, value=sample[key])

    for col_index, header in enumerate(headers, start=1):
        ws.column_dimensions[ws.cell(row=2, column=col_index).column_letter].width = max(
            16, len(header) + 3
        )

    lists = wb.create_sheet(LISTS_SHEET)
    list_ranges = {}
    for list_index, (values, range_name) in enumerate(
        (
            (groups, "LeadImportGroups"),
            (sources, "LeadImportSources"),
            (employees, "LeadImportEmployees"),
            (customers, "LeadImportCustomers"),
        ),
        start=1,
    ):
        unique_values = list(dict.fromkeys(v for v in values if v))
        if not unique_values:
            continue
        letter = ws_column_letter(list_index)
        count = _add_list_column(lists, list_index, unique_values)
        list_ranges[range_name] = (letter, count, range_name)
    list_ranges["customer_type"] = (
        "E",
        _add_list_column(lists, 5, CUSTOMER_TYPE_LABELS),
        "LeadImportCustomerType",
    )
    list_ranges["status"] = (
        "F",
        _add_list_column(lists, 6, [label for _value, label in LEAD_STATUS_LABELS]),
        "LeadImportStatus",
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
        dv = DataValidation(type="list", formula1=f"={range_name}", allow_blank=True)
        ws.add_data_validation(dv)
        col_letter = ws_column_letter(col_index)
        dv.add(f"{col_letter}3:{col_letter}{MAX_DATA_ROW}")

    add_validation("customer_group", list_ranges.get("LeadImportGroups"))
    add_validation("utm_source", list_ranges.get("LeadImportSources"))
    add_validation("responsible_employee", list_ranges.get("LeadImportEmployees"))
    add_validation("responsible_customer", list_ranges.get("LeadImportCustomers"))
    add_validation("customer_type", list_ranges.get("customer_type"))
    add_validation("status", list_ranges.get("status"))

    ws.freeze_panes = "A3"
    return wb


def ws_column_letter(index):
    from openpyxl.utils import get_column_letter

    return get_column_letter(index)


@frappe.whitelist()
def download_lead_import_template():
    """Download the Lead XLSX import template (instructions + header + 2 sample rows)."""
    _require_lead_manage()
    wb = _make_template_workbook()
    buffer = io.BytesIO()
    wb.save(buffer)
    from frappe.desk.utils import provide_binary_file

    provide_binary_file("Template Impor Lead", "xlsx", buffer.getvalue())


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
def export_leads(filters=None):
    """Export Lead rows as XLSX, following the active UI filters."""
    _require_lead_manage()
    from openpyxl import Workbook
    from frappe.desk.utils import provide_binary_file

    fields = [
        "name",
        "lead_name",
        "company_name",
        "customer_group",
        "customer_type",
        "email_id",
        "mobile_no",
        "responsible_employee",
        "responsible_customer",
        "utm_source",
        "status",
        "owner",
        "creation",
    ]
    rows = frappe.get_all(
        "Lead",
        filters=_parse_filters(filters),
        fields=fields,
        order_by="modified desc",
        limit_page_length=0,
    )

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
        display_name = row.lead_name or row.company_name or ""
        values = {
            "id": row.name,
            "lead_name": display_name,
            "customer_group": row.customer_group or "",
            "customer_type": {
                "Individual": "Perorangan",
                "Company": "Perusahaan",
            }.get(row.customer_type, row.customer_type or ""),
            "mobile_no": row.mobile_no or "",
            "email_id": row.email_id or "",
            "responsible_employee": employee_map.get(
                row.responsible_employee, row.responsible_employee or ""
            ),
            "responsible_customer": referral_customer_map.get(
                row.responsible_customer, row.responsible_customer or ""
            ),
            "utm_source": row.utm_source or "",
            "status": LEAD_STATUS_DISPLAY.get(row.status, row.status or ""),
        }
        auto_values = {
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
    provide_binary_file("Export Lead", "xlsx", buffer.getvalue())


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


def _read_lead_sheet(filename, filedata):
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
        if "id" in keys and "lead_name" in keys:
            header_index = index
            header_keys = keys
            break
    if header_index is None:
        frappe.throw(_("Header kolom Lead tidak ditemukan (pastikan ada kolom ID dan Nama)."))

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


def _find_duplicate_lead(lead_name, email_id, exclude_name=None):
    checks = []
    if email_id:
        checks.append({"email_id": email_id})
    if lead_name:
        checks.append({"lead_name": lead_name})
    for filters in checks:
        rows = frappe.get_all("Lead", filters=filters, fields=["name"], limit_page_length=2)
        for row in rows:
            if not exclude_name or row.name != exclude_name:
                return row.name
    return None


def _resolve_lead_lookups():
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
        "employees": _lookup_map(employees, keys=("name", "employee_name")),
        "customers": _lookup_map(customers, keys=("name", "customer_name")),
    }


def _set_lead_name_fields(lead, display_name, customer_type):
    lead.lead_name = display_name
    if customer_type == "Company":
        lead.company_name = display_name
        lead.first_name = display_name
        lead.middle_name = ""
        lead.last_name = ""
        return
    parts = display_name.split()
    lead.company_name = ""
    lead.first_name = parts[0]
    lead.middle_name = ""
    lead.last_name = " ".join(parts[1:])


def _parse_lead_status(value):
    text = _cell_text(value)
    if not text:
        return None
    resolved = LEAD_STATUS_MAP.get(text.casefold())
    if not resolved:
        frappe.throw(
            _("Status \"{0}\" tidak valid. Pilih salah satu status Lead.").format(text)
        )
    return resolved


def _process_import_row(values, lookups, processed_keys):
    row_id = _cell_text(values.get("id"))
    display_name = _cell_text(values.get("lead_name"))
    if not display_name:
        raise frappe.ValidationError(_("Nama wajib diisi."))

    customer_type_text = _cell_text(values.get("customer_type"))
    customer_type = (
        CUSTOMER_TYPE_MAP.get(customer_type_text.casefold()) if customer_type_text else ""
    )
    if customer_type_text and not customer_type:
        raise frappe.ValidationError(_("Badan Usaha harus Perorangan atau Perusahaan."))

    existing = (
        frappe.get_doc("Lead", row_id)
        if row_id and frappe.db.exists("Lead", row_id)
        else None
    )
    if row_id and not existing:
        raise frappe.ValidationError(_("ID Lead \"{0}\" tidak ditemukan.").format(row_id))

    email_id = _cell_text(values.get("email_id"))
    duplicate = _find_duplicate_lead(
        display_name, email_id, exclude_name=existing.name if existing else None
    )
    dedupe_keys = [key for key in (email_id.casefold() if email_id else "", display_name.casefold()) if key]
    if duplicate or any(key in processed_keys for key in dedupe_keys):
        return {
            "status": "skipped",
            "id": row_id,
            "lead_name": display_name,
            "message": _("Duplikat Lead (email/nama sama), baris dilewati."),
        }
    processed_keys.update(dedupe_keys)

    if existing:
        if not frappe.has_permission("Lead", "write"):
            frappe.throw(_("Anda tidak memiliki izin mengubah Lead."), frappe.PermissionError)
        lead = existing
    else:
        if not frappe.has_permission("Lead", "create"):
            frappe.throw(_("Anda tidak memiliki izin membuat Lead."), frappe.PermissionError)
        lead = frappe.get_doc({"doctype": "Lead"})

    resolved_type = customer_type or lead.customer_type or "Individual"
    _set_lead_name_fields(lead, display_name, resolved_type)
    if customer_type:
        lead.customer_type = customer_type
    elif not existing:
        lead.customer_type = "Individual"

    if email_id:
        lead.email_id = email_id
    mobile_no = _cell_text(values.get("mobile_no"))
    if mobile_no:
        lead.mobile_no = mobile_no

    group_text = _cell_text(values.get("customer_group"))
    if group_text:
        lead.customer_group = _resolve_single(lookups["groups"], group_text, _("Kategori"))
    source_text = _cell_text(values.get("utm_source"))
    if source_text:
        lead.utm_source = _resolve_single(lookups["sources"], source_text, _("Sumber"))
    referral_employee = _cell_text(values.get("responsible_employee"))
    if referral_employee:
        lead.responsible_employee = _resolve_single(
            lookups["employees"], referral_employee, _("Referral Karyawan")
        )
    referral_customer = _cell_text(values.get("responsible_customer"))
    if referral_customer:
        lead.responsible_customer = _resolve_single(
            lookups["customers"], referral_customer, _("Referral Pelanggan")
        )

    status = _parse_lead_status(values.get("status"))
    if existing and existing.status == "Converted" and status and status != "Converted":
        raise frappe.ValidationError(
            _("Status yang sudah dikonversi menjadi pelanggan tidak dapat diubah.")
        )
    if status:
        lead.status = status
    elif not existing:
        lead.status = "Lead"

    if existing:
        lead.save(ignore_permissions=True)
        action = "updated"
    else:
        lead.insert(ignore_permissions=True)
        action = "created"
    return {"status": action, "id": lead.name, "lead_name": display_name}


@frappe.whitelist(methods=["POST"])
def import_leads(filename=None, filedata=None):
    """Import Lead rows from the XLSX template (insert/update by ID)."""
    _require_lead_manage()
    if not filedata:
        frappe.throw(_("File import wajib diunggah."), frappe.ValidationError)

    rows = _read_lead_sheet(filename, filedata)
    lookups = _resolve_lead_lookups()
    processed_keys = set()
    summary = {"total": len(rows), "created": 0, "updated": 0, "skipped": 0, "failed": 0, "issues": []}

    for row_number, values in rows:
        savepoint = f"lead_import_{row_number}"
        frappe.db.savepoint(savepoint)
        try:
            result = _process_import_row(values, lookups, processed_keys)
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
                    "lead_name": _cell_text(values.get("lead_name")),
                    "message": message,
                }
            )

    return summary

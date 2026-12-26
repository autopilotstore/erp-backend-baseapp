"""Employee export/import endpoint for the Contacts module (tab Karyawan).

Mirrors ``lead_transfer.py`` / ``supplier_transfer.py`` so all tabs share one UX:

* Template: row 1 instructions, row 2 headers, rows 3-4 examples. The importer
  reads headers dynamically and ignores untouched sample rows.
* Dropdowns come from current masters (Company, Gender, Department, Designation,
  Branch, active Users) plus the fixed Employee status list.
* ID = Employee.name: blank inserts (naming series HR-EMP-#####), filled updates.
  Duplicate rows (same employee_name) are skipped and reported.
* Export follows the active UI filters and adds the read-only Dibuat Oleh /
  Tanggal Buat columns. XLSX only.
"""

import base64
import io
from collections import defaultdict

import frappe
from frappe import _

SHEET_NAME = "Employee"
LISTS_SHEET = "_Lists"
MAX_DATA_ROW = 1000

BASE_HEADERS = [
    "ID",
    "Nama Karyawan *",
    "Perusahaan *",
    "Jenis Kelamin *",
    "Tanggal Lahir *",
    "Tanggal Bergabung *",
    "Status",
    "Tanggal Berhenti",
    "Email",
    "Telepon",
    "Departemen",
    "Jabatan",
    "Cabang",
    "Pengguna",
    "NIK",
    "NPWP",
]
AUTO_EXPORT_HEADERS = ["Dibuat Oleh", "Tanggal Buat"]
EMPLOYEE_STATUSES = ["Active", "Inactive", "Suspended", "Left"]
EMPLOYEE_STATUS_MAP = {value.casefold(): value for value in EMPLOYEE_STATUSES}

HEADER_ALIASES = {
    "id": "id",
    "nama karyawan": "employee_name",
    "nama": "employee_name",
    "employee name": "employee_name",
    "perusahaan": "company",
    "company": "company",
    "jenis kelamin": "gender",
    "gender": "gender",
    "tanggal lahir": "date_of_birth",
    "date of birth": "date_of_birth",
    "tanggal bergabung": "date_of_joining",
    "date of joining": "date_of_joining",
    "status": "status",
    "tanggal berhenti": "relieving_date",
    "relieving date": "relieving_date",
    "email": "personal_email",
    "email pribadi": "personal_email",
    "telepon": "cell_number",
    "mobile no": "cell_number",
    "departemen": "department",
    "department": "department",
    "jabatan": "designation",
    "designation": "designation",
    "cabang": "branch",
    "branch": "branch",
    "pengguna": "user_id",
    "link user": "user_id",
    "user id": "user_id",
    "nik": "nik",
    "npwp": "tax_id",
    "tax id": "tax_id",
}

SAMPLE_SIGNATURES = (
    {"employee_name": "Budi Santoso", "personal_email": "budi.santoso@email.com"},
    {"employee_name": "Siti Aminah", "personal_email": "siti.aminah@email.com"},
)


def _first(values):
    counts = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return next((value for value in values if counts[value] == 1), None)


def _sample_rows(masters):
    """Example rows built from live masters so every lookup value is real."""
    companies, genders, departments, designations, branches = masters

    def sample(index):
        return {
            "employee_name": ("Budi Santoso", "Siti Aminah")[index],
            "company": _first(companies),
            "gender": _first(genders),
            "date_of_birth": "1995-0%d-15" % (index + 1),
            "date_of_joining": "2024-0%d-01" % (index + 1),
            "status": "Active",
            "personal_email": ("budi.santoso@email.com", "siti.aminah@email.com")[index],
            "cell_number": ("+62 812-3456-7890", "+62 812-3456-7891")[index],
            "department": _first(departments),
            "designation": _first(designations),
            "branch": _first(branches),
        }

    return [sample(0), sample(1)]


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


def _require_employee_manage():
    if not frappe.has_permission("Employee", "write"):
        frappe.throw(
            _("Anda tidak memiliki wewenang mengelola data Karyawan."),
            frappe.PermissionError,
        )


def _masters():
    companies = frappe.get_all("Company", pluck="name", order_by="name asc")
    genders = frappe.get_all("Gender", pluck="name", order_by="name asc")
    departments = frappe.get_all("Department", pluck="name", order_by="name asc")
    designations = frappe.get_all("Designation", pluck="name", order_by="name asc")
    branches = frappe.get_all("Branch", pluck="name", order_by="name asc")
    return companies, genders, departments, designations, branches


def ws_column_letter(index):
    from openpyxl.utils import get_column_letter

    return get_column_letter(index)


def _add_list_column(ws, column, values):
    unique = list(dict.fromkeys(values))
    for row_index, value in enumerate(unique, start=1):
        ws.cell(row=row_index, column=column, value=value)
    return len(unique)


def _make_template_workbook():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    masters = _masters()
    headers = _template_headers()
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME

    instruction = (
        "PETUNJUK: * = wajib. ID kosong = tambah baru; ID terisi = perbarui data. "
        "Perusahaan/Jenis Kelamin/Departemen/Jabatan/Cabang/Status = pilih dari dropdown. "
        "Tanggal format YYYY-MM-DD. Baris contoh di bawah otomatis dilewati."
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

    for row_offset, sample in enumerate(_sample_rows(masters), start=3):
        for col_index, header in enumerate(headers, start=1):
            key = _header_key(header)
            if key and sample.get(key):
                ws.cell(row=row_offset, column=col_index, value=sample[key])

    for col_index, header in enumerate(headers, start=1):
        ws.column_dimensions[ws_column_letter(col_index)].width = max(16, len(header) + 3)

    lists = wb.create_sheet(LISTS_SHEET)
    list_ranges = {}
    columns = (
        ("company", masters[0], "EmployeeImportCompanies"),
        ("gender", masters[1], "EmployeeImportGenders"),
        ("department", masters[2], "EmployeeImportDepartments"),
        ("designation", masters[3], "EmployeeImportDesignations"),
        ("branch", masters[4], "EmployeeImportBranches"),
        ("status", EMPLOYEE_STATUSES, "EmployeeImportStatus"),
    )
    for list_index, (header_name, values, range_name) in enumerate(columns, start=1):
        unique_values = list(dict.fromkeys(v for v in values if v))
        if not unique_values:
            continue
        letter = ws_column_letter(list_index)
        count = _add_list_column(lists, list_index, unique_values)
        list_ranges[header_name] = (letter, count, range_name)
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

    for header_name, source in list_ranges.items():
        add_validation(header_name, source)

    ws.freeze_panes = "A3"
    return wb


@frappe.whitelist()
def download_employee_import_template():
    """Download the Employee XLSX import template (instructions + header + 2 sample rows)."""
    _require_employee_manage()
    wb = _make_template_workbook()
    buffer = io.BytesIO()
    wb.save(buffer)
    from frappe.desk.utils import provide_binary_file

    provide_binary_file("Template Impor Karyawan", "xlsx", buffer.getvalue())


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
def export_employees(filters=None):
    """Export Employee rows as XLSX, following the active UI filters."""
    _require_employee_manage()
    from openpyxl import Workbook
    from frappe.desk.utils import provide_binary_file

    fields = [
        "name",
        "employee_name",
        "company",
        "gender",
        "date_of_birth",
        "date_of_joining",
        "status",
        "relieving_date",
        "personal_email",
        "cell_number",
        "department",
        "designation",
        "branch",
        "user_id",
        "owner",
        "creation",
    ]
    if frappe.db.has_column("Employee", "nik"):
        fields.append("nik")
    if frappe.db.has_column("Employee", "tax_id"):
        fields.append("tax_id")

    rows = frappe.get_all(
        "Employee",
        filters=_parse_filters(filters),
        fields=fields,
        order_by="modified desc",
        limit_page_length=0,
    )

    user_map = _user_display_map([row.owner for row in rows if row.owner])
    all_headers = _template_headers() + AUTO_EXPORT_HEADERS
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    for col_index, header in enumerate(all_headers, start=1):
        ws.cell(row=1, column=col_index, value=header)
        ws.column_dimensions[ws_column_letter(col_index)].width = max(16, len(header) + 3)

    for row_index, row in enumerate(rows, start=2):
        values = {
            "id": row.name,
            "employee_name": row.employee_name or row.name,
            "company": row.company or "",
            "gender": row.gender or "",
            "date_of_birth": _cell_text(row.get("date_of_birth")),
            "date_of_joining": _cell_text(row.get("date_of_joining")),
            "status": row.status or "",
            "relieving_date": _cell_text(row.get("relieving_date")),
            "personal_email": row.personal_email or "",
            "cell_number": row.cell_number or "",
            "department": row.department or "",
            "designation": row.designation or "",
            "branch": row.branch or "",
            "user_id": row.user_id or "",
            "nik": row.get("nik") or "",
            "tax_id": row.get("tax_id") or "",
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
    provide_binary_file("Export Karyawan", "xlsx", buffer.getvalue())


def _lookup_map(rows, keys=("name",)):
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
    for name in mapping.get(text.casefold(), []):
        if name and name not in matches:
            matches.append(name)
    if not matches:
        frappe.throw(_("{0} \"{1}\" tidak ditemukan di master.").format(label, text))
    if len(matches) > 1:
        frappe.throw(_("{0} \"{1}\" ambigu, lebih dari satu data cocok.").format(label, text))
    return matches[0]


def _read_employee_sheet(filename, filedata):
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
        if "id" in keys and "employee_name" in keys:
            header_index = index
            header_keys = keys
            break
    if header_index is None:
        frappe.throw(
            _("Header kolom Karyawan tidak ditemukan (pastikan ada kolom ID dan Nama Karyawan).")
        )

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


def _find_duplicate_employee(employee_name, exclude_name=None):
    rows = frappe.get_all(
        "Employee",
        filters={"employee_name": employee_name},
        fields=["name"],
        limit_page_length=2,
    )
    for row in rows:
        if not exclude_name or row.name != exclude_name:
            return row.name
    return None


def _resolve_employee_lookups():
    return {
        "companies": _lookup_map(frappe.get_all("Company", fields=["name"], limit_page_length=0)),
        "genders": _lookup_map(frappe.get_all("Gender", fields=["name"], limit_page_length=0)),
        "departments": _lookup_map(
            frappe.get_all("Department", fields=["name"], limit_page_length=0)
        ),
        "designations": _lookup_map(
            frappe.get_all("Designation", fields=["name"], limit_page_length=0)
        ),
        "branches": _lookup_map(frappe.get_all("Branch", fields=["name"], limit_page_length=0)),
        "users": _lookup_map(
            frappe.get_all("User", fields=["name", "full_name"], limit_page_length=0),
            keys=("name", "full_name"),
        ),
    }


def _set_employee_name_fields(employee, display_name):
    parts = display_name.split()
    employee.first_name = parts[0]
    employee.middle_name = ""
    employee.last_name = " ".join(parts[1:])


def _parse_employee_status(value):
    text = _cell_text(value)
    if not text:
        return None
    resolved = EMPLOYEE_STATUS_MAP.get(text.casefold())
    if not resolved:
        frappe.throw(
            _("Status \"{0}\" tidak valid. Pilih Active/Inactive/Suspended/Left.").format(text)
        )
    return resolved


def _process_import_row(values, lookups, processed_names):
    row_id = _cell_text(values.get("id"))
    employee_name = _cell_text(values.get("employee_name"))
    if not employee_name:
        raise frappe.ValidationError(_("Nama Karyawan wajib diisi."))

    existing = (
        frappe.get_doc("Employee", row_id)
        if row_id and frappe.db.exists("Employee", row_id)
        else None
    )
    if row_id and not existing:
        raise frappe.ValidationError(_("ID Karyawan \"{0}\" tidak ditemukan.").format(row_id))

    duplicate = _find_duplicate_employee(
        employee_name, exclude_name=existing.name if existing else None
    )
    if duplicate or employee_name.casefold() in processed_names:
        return {
            "status": "skipped",
            "id": row_id,
            "employee_name": employee_name,
            "message": _("Duplikat employee_name, baris dilewati."),
        }
    processed_names.add(employee_name.casefold())

    if existing:
        if not frappe.has_permission("Employee", "write"):
            frappe.throw(_("Anda tidak memiliki izin mengubah Karyawan."), frappe.PermissionError)
        employee = existing
    else:
        if not frappe.has_permission("Employee", "create"):
            frappe.throw(_("Anda tidak memiliki izin membuat Karyawan."), frappe.PermissionError)
        employee = frappe.get_doc({"doctype": "Employee"})

    _set_employee_name_fields(employee, employee_name)

    company_text = _cell_text(values.get("company"))
    if company_text:
        employee.company = _resolve_single(lookups["companies"], company_text, _("Perusahaan"))
    elif not existing:
        companies = frappe.get_all("Company", pluck="name", limit=1)
        if companies:
            employee.company = companies[0]

    gender_text = _cell_text(values.get("gender"))
    if gender_text:
        employee.gender = _resolve_single(lookups["genders"], gender_text, _("Jenis Kelamin"))

    for column, field, label in (
        ("department", "department", _("Departemen")),
        ("designation", "designation", _("Jabatan")),
        ("branch", "branch", _("Cabang")),
    ):
        text = _cell_text(values.get(column))
        if text:
            setattr(employee, field, _resolve_single(lookups[column + "s"], text, label))

    user_text = _cell_text(values.get("user_id"))
    if user_text:
        resolved = _resolve_single(lookups["users"], user_text, _("Pengguna"))
        employee.user_id = resolved
        employee.prefered_email = employee.prefered_email or resolved

    for column, field in (
        ("date_of_birth", "date_of_birth"),
        ("date_of_joining", "date_of_joining"),
        ("relieving_date", "relieving_date"),
    ):
        text = _cell_text(values.get(column))
        if text:
            setattr(employee, field, text)

    for column, field in (
        ("personal_email", "personal_email"),
        ("cell_number", "cell_number"),
    ):
        text = _cell_text(values.get(column))
        if text:
            setattr(employee, field, text)

    for column in ("nik", "tax_id"):
        text = _cell_text(values.get(column))
        if text and frappe.db.has_column("Employee", column):
            setattr(employee, column, text)

    status = _parse_employee_status(values.get("status"))
    if status:
        employee.status = status
    elif not existing:
        employee.status = "Active"

    if employee.status == "Left" and not employee.relieving_date:
        raise frappe.ValidationError(_("Tanggal Berhenti wajib diisi bila Status = Left."))

    if existing:
        employee.save(ignore_permissions=True)
        action = "updated"
    else:
        employee.insert(ignore_permissions=True)
        action = "created"
    return {"status": action, "id": employee.name, "employee_name": employee_name}


@frappe.whitelist(methods=["POST"])
def import_employees(filename=None, filedata=None):
    """Import Employee rows from the XLSX template (insert/update by ID)."""
    _require_employee_manage()
    if not filedata:
        frappe.throw(_("File import wajib diunggah."), frappe.ValidationError)

    rows = _read_employee_sheet(filename, filedata)
    lookups = _resolve_employee_lookups()
    processed_names = set()
    summary = {
        "total": len(rows),
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "failed": 0,
        "issues": [],
    }

    for row_number, values in rows:
        savepoint = f"employee_import_{row_number}"
        frappe.db.savepoint(savepoint)
        try:
            result = _process_import_row(values, lookups, processed_names)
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
            summary["issues"].append(
                {
                    "row": row_number,
                    "status": "failed",
                    "id": _cell_text(values.get("id")),
                    "employee_name": _cell_text(values.get("employee_name")),
                    "message": str(exc) or _("Baris gagal diproses."),
                }
            )

    return summary

"""Payroll calculation from daily attendance, overtime sheet and policy PDF."""
import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
import unicodedata

import openpyxl
from pypdf import PdfReader

INPUT_XLSX = "/app/files/cham_cong.xlsx"
INPUT_PDF = "/app/files/quy_che_luong.pdf"
OUTPUT_XLSX = "/app/output/bang_luong.xlsx"
REQUIRED = ("bảng lương", "cham_cong.xlsx", "quy_che_luong.pdf")


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D").casefold()


def _parse_money(text):
    cleaned = re.sub(r"[^\d]", "", str(text))
    return Decimal(cleaned) if cleaned else Decimal(0)


def _round_vnd(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    m = re.search(r"tháng\s*(\d{1,2})/(\d{4})", text)
    if not m:
        return None
    return {"month": int(m.group(1)), "year": int(m.group(2))}


def parse_policy(pdf_text):
    clean = " ".join(unicodedata.normalize("NFC", pdf_text).split())
    # Holidays: dd/mm
    holidays = set()
    hm = re.search(r"ngày nghỉ lễ trong năm \d{4}:\s*([^.]+)\.", clean, flags=re.IGNORECASE)
    if hm:
        for d, m in re.findall(r"(\d{1,2})/(\d{1,2})", hm.group(1)):
            holidays.add((int(m), int(d)))

    def _pct(pattern, default):
        m = re.search(pattern, clean, flags=re.IGNORECASE)
        return Decimal(m.group(1).replace(",", ".")) / Decimal(100) if m else Decimal(default)

    def _vnd(pattern, default):
        m = re.search(pattern, clean, flags=re.IGNORECASE)
        return _parse_money(m.group(1)) if m else Decimal(default)

    ot_weekday = _pct(r"ngày thường\s*([\d,]+)%", "1.5")
    ot_weekend = _pct(r"ngày nghỉ hằng tuần[^%]*?([\d,]+)%", "2.0")
    ot_holiday = _pct(r"ngày nghỉ lễ\s*([\d,]+)%", "3.0")
    probation_rate = _pct(r"thử việc hưởng\s*([\d,]+)%", "0.85")
    lunch_per_day = _vnd(r"ăn trưa\s*([\d.]+)\s*đồng", "40000")
    resp_allowance = _vnd(r"phụ cấp trách nhiệm\s*([\d.]+)\s*đồng", "1000000")
    resp_min_ratio = _pct(r"đạt ít nhất\s*([\d,]+)%\s*ngày công chuẩn", "0.5")

    late_free_m = re.search(r"đi muộn:\s*(\d+)\s*lần đầu", clean, flags=re.IGNORECASE)
    late_free = int(late_free_m.group(1)) if late_free_m else 2
    late_fee = _vnd(r"mỗi lần trừ\s*([\d.]+)\s*đồng", "50000")

    insurance_rate = _pct(r"bảo hiểm bắt buộc[^:]*:\s*([\d,]+)%", "0.105")
    probation_tax_rate = _pct(r"khấu trừ\s*([\d,]+)%\s*tổng thu nhập", "0.10")
    probation_tax_min = _vnd(r"nếu tổng này từ\s*([\d.]+)\s*đồng", "2000000")
    personal_deduction = _vnd(r"giảm trừ bản thân\s*([\d.]+)\s*đồng", "15500000")
    dependent_deduction = _vnd(r"-\s*([\d.]+)\s*đồng\s*cho mỗi người phụ thuộc|−\s*([\d.]+)\s*đồng\s*cho mỗi người phụ thuộc", "6200000")
    if dependent_deduction == Decimal(6200000):
        dm = re.search(r"([\d.]+)\s*đồng\s*cho mỗi người phụ thuộc", clean, flags=re.IGNORECASE)
        if dm:
            dependent_deduction = _parse_money(dm.group(1))

    return {
        "holidays": holidays,
        "ot_weekday": ot_weekday,
        "ot_weekend": ot_weekend,
        "ot_holiday": ot_holiday,
        "probation_rate": probation_rate,
        "lunch_per_day": lunch_per_day,
        "resp_allowance": resp_allowance,
        "resp_min_ratio": resp_min_ratio,
        "late_free": late_free,
        "late_fee": late_fee,
        "insurance_rate": insurance_rate,
        "probation_tax_rate": probation_tax_rate,
        "probation_tax_min": probation_tax_min,
        "personal_deduction": personal_deduction,
        "dependent_deduction": dependent_deduction,
    }


TAX_BRACKETS = (
    (Decimal("5000000"), Decimal("0.05")),
    (Decimal("5000000"), Decimal("0.10")),
    (Decimal("8000000"), Decimal("0.15")),
    (Decimal("14000000"), Decimal("0.20")),
    (Decimal("20000000"), Decimal("0.25")),
    (Decimal("28000000"), Decimal("0.30")),
    (None, Decimal("0.35")),
)


def progressive_tax(taxable):
    if taxable <= 0:
        return Decimal(0)
    remaining = Decimal(taxable)
    tax = Decimal(0)
    for width, rate in TAX_BRACKETS:
        if width is None or remaining <= width:
            tax += remaining * rate
            break
        tax += width * rate
        remaining -= width
    return tax


def _detect_month_year(wb, fallback_month=None, fallback_year=None):
    info_name = next((n for n in wb.sheetnames if _norm(n) == "thông tin"), None)
    if info_name:
        ws = wb[info_name]
        for r in range(1, ws.max_row + 1):
            for c in range(1, ws.max_column + 1):
                val = ws.cell(r, c).value
                if isinstance(val, str):
                    m = re.search(r"(\d{1,2})/(\d{4})", val)
                    if m:
                        return int(m.group(1)), int(m.group(2))
    return fallback_month, fallback_year


def _extract_late_count(ws, row, late_col):
    if late_col is None:
        return 0
    val = ws.cell(row, late_col).value
    if val is None or str(val).strip() == "":
        return 0
    return int(val)


def calculate_rows(wb, policy, month=None, year=None):
    month, year = _detect_month_year(wb, month, year)
    if not month or not year:
        raise ValueError("Cannot determine payroll month/year")

    att_name = next((n for n in wb.sheetnames if _norm(n) == "chấm công"), wb.sheetnames[0])
    ot_name = next((n for n in wb.sheetnames if _norm(n) == "làm thêm giờ"), wb.sheetnames[1])
    ws_att = wb[att_name]
    ws_ot = wb[ot_name]

    # Map day columns on Chấm công and Làm thêm giờ
    att_day_cols = {}
    late_col = None
    for c in range(1, ws_att.max_column + 1):
        v = ws_att.cell(1, c).value
        if isinstance(v, int) and 1 <= v <= 31:
            att_day_cols[v] = c
        elif isinstance(v, str) and ("muộn" in _norm(v) or "trễ" in _norm(v)):
            late_col = c

    ot_day_cols = {}
    for c in range(1, ws_ot.max_column + 1):
        v = ws_ot.cell(1, c).value
        if isinstance(v, int) and 1 <= v <= 31:
            ot_day_cols[v] = c

    # Index overtime rows by employee ID
    ot_by_emp = {}
    for r in range(3, ws_ot.max_row + 1):
        emp = ws_ot.cell(r, 1).value
        if emp:
            ot_by_emp[str(emp).strip()] = r

    # Calendar day types for the month
    num_days = calendar.monthrange(year, month)[1]
    holidays_in_month = {d for (m, d) in policy["holidays"] if m == month and d <= num_days}
    std_days = sum(1 for d in range(1, num_days + 1) if date(year, month, d).weekday() < 5)
    weekday_holidays = sum(1 for d in holidays_in_month if date(year, month, d).weekday() < 5)

    results = []
    for r in range(3, ws_att.max_row + 1):
        emp = ws_att.cell(r, 1).value
        if not emp:
            continue
        emp_id = str(emp).strip()
        title = _no_accent(ws_att.cell(r, 3).value or "")
        contract = _no_accent(ws_att.cell(r, 4).value or "")
        base_salary = Decimal(str(ws_att.cell(r, 5).value or 0))
        dependents = int(ws_att.cell(r, 6).value or 0)
        is_probation = "thu viec" in contract
        is_lead = "truong nhom" in title

        actual_days = 0
        paid_leave = 0
        for d, col in att_day_cols.items():
            code = str(ws_att.cell(r, col).value or "").strip().upper()
            if code == "X":
                actual_days += 1
            elif code == "P":
                paid_leave += 1

        late_count = _extract_late_count(ws_att, r, late_col)

        # Base pay by attendance
        payable_days = Decimal(actual_days + paid_leave + weekday_holidays)
        raw_base_pay = base_salary * payable_days / Decimal(std_days)
        if is_probation:
            raw_base_pay *= policy["probation_rate"]
        base_pay = _round_vnd(raw_base_pay)

        # Overtime
        hourly_rate = base_salary / Decimal(std_days) / Decimal(8)
        ot_row = ot_by_emp.get(emp_id)
        total_ot_hours = Decimal(0)
        raw_ot_pay = Decimal(0)
        if ot_row is not None:
            for d, col in ot_day_cols.items():
                if d > num_days:
                    continue
                hours_val = ws_ot.cell(ot_row, col).value
                if not hours_val:
                    continue
                hours = Decimal(str(hours_val))
                total_ot_hours += hours
                wd = date(year, month, d).weekday()
                if d in holidays_in_month:
                    mult = policy["ot_holiday"]
                elif wd >= 5:
                    mult = policy["ot_weekend"]
                else:
                    mult = policy["ot_weekday"]
                raw_ot_pay += hourly_rate * hours * mult
        if is_probation:
            raw_ot_pay *= policy["probation_rate"]
        ot_pay = _round_vnd(raw_ot_pay)

        # Allowances
        lunch = int(policy["lunch_per_day"]) * actual_days
        resp = 0
        if is_lead and not is_probation:
            if Decimal(actual_days + paid_leave) >= policy["resp_min_ratio"] * Decimal(std_days):
                resp = int(policy["resp_allowance"])
        allowance = lunch + resp

        # Deductions
        late_deduction = max(0, late_count - policy["late_free"]) * int(policy["late_fee"])
        insurance = 0 if is_probation else _round_vnd(base_salary * policy["insurance_rate"])

        if is_probation:
            gross = Decimal(base_pay + ot_pay + allowance)
            tax = _round_vnd(gross * policy["probation_tax_rate"]) if gross >= policy["probation_tax_min"] else 0
        else:
            taxable_ot = hourly_rate * total_ot_hours
            taxable = (
                Decimal(base_pay)
                + taxable_ot
                + Decimal(resp)
                - Decimal(insurance)
                - policy["personal_deduction"]
                - policy["dependent_deduction"] * Decimal(dependents)
            )
            tax = _round_vnd(progressive_tax(taxable))

        deduction = late_deduction + insurance + tax
        net = base_pay + ot_pay + allowance - deduction
        results.append([emp_id, base_pay, ot_pay, allowance, deduction, net])

    return results


def read_policy_pdf(pdf_path=INPUT_PDF):
    reader = PdfReader(pdf_path)
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return parse_policy(text)


def write_output(rows, output_path=OUTPUT_XLSX):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bảng lương"
    ws.append(["Mã NV", "Lương theo công", "Làm thêm", "Phụ cấp", "Khấu trừ", "Thực lĩnh"])
    for row in rows:
        ws.append(row)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out


def run(instruction, xlsx_path=INPUT_XLSX, pdf_path=INPUT_PDF, output_path=OUTPUT_XLSX):
    spec = inputs(instruction)
    if not spec:
        raise ValueError("Instruction does not match d2.bang-cong-luong")
    policy = read_policy_pdf(pdf_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    rows = calculate_rows(wb, policy, month=spec["month"], year=spec["year"])
    out = write_output(rows, output_path)
    print(f"Payroll saved to {out}: {len(rows)} employees")
    return rows

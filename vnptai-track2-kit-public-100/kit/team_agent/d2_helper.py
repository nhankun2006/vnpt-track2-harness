"""One lightweight shared helper module for D2 tasks inside `execute`.

Provides generic normalization, parsing, PDF reading, and output-schema verification.
Does NOT solve tasks directly — the agent reasons over the real task files and policies.
"""
import csv
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re
import unicodedata


def norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return (
        "".join(ch for ch in raw if unicodedata.category(ch) != "Mn")
        .replace("đ", "d")
        .replace("Đ", "D")
        .casefold()
    )


def norm_code(value):
    if value is None:
        return ""
    return re.sub(r"[\s\-]+", "", unicodedata.normalize("NFC", str(value)).strip().upper())


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?", text)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def parse_month(value):
    text = no_accent(value).strip()
    m = re.fullmatch(r"(?:thang|t)?\s*(\d{1,2})\s*/\s*(\d{4})", text)
    if not m:
        return None
    month, year = int(m.group(1)), int(m.group(2))
    return (year, month) if 1 <= month <= 12 else None


def parse_amount(value):
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(round(value))
    text = unicodedata.normalize("NFC", str(value)).strip()
    if not text or text == "-":
        return 0
    cleaned = re.sub(r"\s*(?:đ|vnd|vnđ)\s*$", "", text, flags=re.IGNORECASE).strip().replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", cleaned):
        return int(cleaned.replace(".", ""))
    if re.fullmatch(r"-?\d+", cleaned):
        return int(cleaned)
    raise ValueError(f"Unrecognized amount: {value!r}")


def parse_revenue(value):
    if value is None:
        return Decimal(0), "VND"
    if isinstance(value, (int, float)):
        return Decimal(str(value)), "VND"
    text = unicodedata.normalize("NFC", str(value)).strip()
    if not text or text == "-":
        return Decimal(0), "VND"
    currency = "VND"
    if re.search(r"\busd\b", text, flags=re.IGNORECASE):
        currency = "USD"
        text = re.sub(r"\s*usd\s*$", "", text, flags=re.IGNORECASE).strip()
    else:
        text = re.sub(r"\s*(?:đ|vnd|vnđ)\s*$", "", text, flags=re.IGNORECASE).strip()
    text = text.replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", text):
        return Decimal(text.replace(".", "")), currency
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return Decimal(text), currency
    raise ValueError(f"Unrecognized revenue: {value!r}")


def round_half_up(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def read_pdf_text(path):
    from pypdf import PdfReader

    reader = PdfReader(path)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def verify_output(family, output_path):
    """Lightweight schema/format check for a D2 deliverable. Returns list of issues."""
    issues = []
    path = Path(output_path)
    if not path.is_file():
        return [f"Missing output file: {path}"]

    if family == "d2.bang-cong-luong":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.active
        expected = ["Mã NV", "Lương theo công", "Làm thêm", "Phụ cấp", "Khấu trừ", "Thực lĩnh"]
        headers = [ws.cell(1, c).value for c in range(1, 7)]
        if headers != expected:
            issues.append(f"Header mismatch: {headers!r} != {expected!r}")
        for r in range(2, ws.max_row + 1):
            vals = [ws.cell(r, c).value for c in range(1, 7)]
            if vals[0] is None:
                continue
            for idx, v in enumerate(vals[1:], 1):
                if not isinstance(v, int):
                    issues.append(f"Row {r} col {idx + 1} is not int: {v!r}")
            if all(isinstance(v, int) for v in vals[1:]):
                if vals[5] != vals[1] + vals[2] + vals[3] - vals[4]:
                    issues.append(f"Row {r} net mismatch: {vals}")

    elif family == "d2.duyet-thanh-toan-ncc":
        with path.open(encoding="utf-8") as f:
            rows = list(csv.reader(f))
        expected = ["Mã đề nghị", "Quyết định", "Số tiền duyệt", "Mã lý do"]
        if not rows or rows[0] != expected:
            issues.append(f"CSV header mismatch: {rows[0] if rows else None!r}")
        for idx, row in enumerate(rows[1:], 2):
            if len(row) != 4:
                issues.append(f"Row {idx} has {len(row)} cols (expected 4)")
                continue
            _, dec, amt, reason = row
            if dec not in ("DUYET", "TU_CHOI"):
                issues.append(f"Row {idx} invalid decision: {dec!r}")
            if not re.fullmatch(r"\d+", amt):
                issues.append(f"Row {idx} invalid amount: {amt!r}")
            if dec == "TU_CHOI" and amt != "0":
                issues.append(f"Row {idx} rejected must have amount 0")
            if dec == "DUYET" and reason not in ("DUYET_DU", "DUYET_KHAU_TRU"):
                issues.append(f"Row {idx} invalid approve reason: {reason!r}")
            if dec == "TU_CHOI" and reason not in ("TAM_GIU_CONG_NO", "HOA_DON_KHONG_HOP_LE", "THIEU_NGHIEM_THU"):
                issues.append(f"Row {idx} invalid reject reason: {reason!r}")

    elif family == "d2.tach-thanh-dong":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb["Kết quả"] if "Kết quả" in wb.sheetnames else wb.worksheets[1]
        if [ws.cell(1, 1).value, ws.cell(1, 2).value] != ["Mã nhân viên", "Số hiệu đơn"]:
            issues.append("Header must be ['Mã nhân viên', 'Số hiệu đơn']")
        for r in range(2, ws.max_row + 1):
            v = ws.cell(r, 2).value
            if v is not None and not isinstance(v, int):
                issues.append(f"Row {r} order ID is not int: {v!r}")

    elif family in ("d2.cong-theo-thang", "d2.max-theo-nhom", "d2.dien-gia-tri"):
        import openpyxl

        openpyxl.load_workbook(path, data_only=True)

    elif family == "d2.duyet-chi-quy":
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("tong_da_duyet", "so_phieu_tu_choi"):
            if key not in data or type(data[key]) is not int:
                issues.append(f"Missing/non-int key {key!r}")

    elif family == "d2.duyet-don-nghi-phep":
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("so_don_duyet", "so_don_tu_choi"):
            if key not in data or type(data[key]) is not int:
                issues.append(f"Missing/non-int key {key!r}")

    return issues

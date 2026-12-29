"""Monthly expense rollup with cutoff day, deduplication, cancellations and notes."""
from datetime import date, datetime
from pathlib import Path
import re
import unicodedata

import openpyxl

INPUT_PATH = "/app/files/data.xlsx"
OUTPUT_PATH = "/app/output/data.xlsx"
REQUIRED = ("sổ chi", "ngày chốt", "nhật ký chi")


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D").casefold()


def normalize_doc_code(value):
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value)).strip().upper()
    return re.sub(r"[\s\-]+", "", text)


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


def parse_amount(value):
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(round(value))
    text = unicodedata.normalize("NFC", str(value)).strip()
    if not text or text == "-":
        return 0
    cleaned = re.sub(r"\s*(?:đ|vnd|vnđ)\s*$", "", text, flags=re.IGNORECASE).strip()
    cleaned = cleaned.replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", cleaned):
        return int(cleaned.replace(".", ""))
    if re.fullmatch(r"-?\d+", cleaned):
        return int(cleaned)
    raise ValueError(f"Unrecognized amount: {value!r}")


def parse_cutoff_day(instruction):
    text = _norm(instruction)
    m = re.search(r"chốt\s*sổ\s*ngày\s*(\d{1,2})", text)
    if m:
        day = int(m.group(1))
        if 1 <= day <= 31:
            return day
    return None


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    if "/app/files/data.xlsx" not in instruction or "/app/output/data.xlsx" not in instruction:
        return None
    cutoff = parse_cutoff_day(instruction)
    if cutoff is None:
        return None
    return {"cutoff_day": cutoff}


def extract_cancelled_code(note):
    if not note:
        return ""
    plain = _no_accent(note)
    if not re.search(r"\bhuy\b", plain):
        return ""
    # Do not treat "khong huy" as cancellation
    if re.search(r"\bkhong\s+huy\b", plain):
        return ""
    raw = unicodedata.normalize("NFC", str(note))
    m = re.search(r"\b([A-Za-z]{1,5}[\s\-]*\d{2,})\b", raw)
    return normalize_doc_code(m.group(1)) if m else ""


def is_excluded_note(note):
    if not note:
        return False
    plain = _no_accent(note)
    # Explicitly allowed / settled notes override keywords
    if re.search(r"\b(khong phai chi ho|khong chi ho|khong phai tra ho)\b", plain):
        return False
    if re.search(r"\b(da quyet toan|hoan ung xong|da hoan ung|tinh vao chi phi)\b", plain):
        return False
    if re.search(r"\b(chi ho|tra ho)\b", plain):
        return True
    if re.search(r"\b(chua quyet toan|cho quyet toan|cho hoan ung|chua hoan ung)\b", plain):
        return True
    if re.search(r"\b(tam ung|ung truoc)\b", plain):
        return True
    return False


def _prev_month(year, month):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def period_bounds(period_str, cutoff_day):
    text = str(period_str or "").strip()
    m = re.fullmatch(r"(\d{1,2})/(\d{4})", text)
    if not m:
        raise ValueError(f"Invalid period: {period_str!r}")
    month, year = int(m.group(1)), int(m.group(2))
    py, pm = _prev_month(year, month)
    start = date(py, pm, cutoff_day + 1)
    end = date(year, month, cutoff_day)
    return start, end


def solve_workbook(wb, cutoff_day=25):
    sheet_name = next((n for n in wb.sheetnames if _norm(n) == "sổ chi"), wb.sheetnames[0])
    ws = wb[sheet_name]

    # Detect summary table (starts at row 1 with "Kỳ" / "Ngày chốt")
    categories = []
    for c in range(3, ws.max_column + 1):
        val = ws.cell(1, c).value
        if val is None or _norm(val) == "ghi chú":
            break
        categories.append((c, str(val).strip()))
    if not categories:
        raise ValueError("Missing expense category headers in summary table")

    summary_rows = []
    r = 2
    while r <= ws.max_row:
        period_val = ws.cell(r, 1).value
        if period_val is None or not re.fullmatch(r"\d{1,2}/\d{4}", str(period_val).strip()):
            break
        cutoff_val = parse_date(ws.cell(r, 2).value)
        day = cutoff_val.day if cutoff_val else cutoff_day
        start, end = period_bounds(str(period_val).strip(), day)
        summary_rows.append((r, str(period_val).strip(), start, end))
        r += 1
    if not summary_rows:
        raise ValueError("Missing summary period rows")

    # Find journal header row
    header_row = None
    for row_idx in range(r, ws.max_row + 1):
        a = _norm(ws.cell(row_idx, 1).value)
        b = _norm(ws.cell(row_idx, 2).value)
        if "ngày" in a and ("số ct" in b or "chứng từ" in b):
            header_row = row_idx
            break
    if header_row is None:
        raise ValueError("Missing journal header row")

    note_col = None
    for c in range(1, ws.max_column + 1):
        if "ghi chú" in _norm(ws.cell(header_row, c).value):
            note_col = c
            break
    if note_col is None:
        note_col = categories[-1][0] + 1

    # First pass: collect cancelled voucher codes across ALL rows (regardless of period)
    journal_rows = []
    cancelled = set()
    for row_idx in range(header_row + 1, ws.max_row + 1):
        dt_val = ws.cell(row_idx, 1).value
        code_raw = ws.cell(row_idx, 2).value
        note = ws.cell(row_idx, note_col).value
        amounts = [parse_amount(ws.cell(row_idx, c).value) for c, _ in categories]
        if dt_val is None and code_raw is None and note is None and all(a == 0 for a in amounts):
            continue
        code = normalize_doc_code(code_raw)
        if not code:
            cancel_target = extract_cancelled_code(note)
            if cancel_target:
                cancelled.add(cancel_target)
            continue
        dt = parse_date(dt_val)
        journal_rows.append((dt, code, amounts, note))

    # Second pass: deduplicate by doc code, skip cancelled / excluded notes, sum by period
    seen = set()
    totals = {period_idx: [0] * len(categories) for period_idx, _, _, _ in summary_rows}
    for dt, code, amounts, note in journal_rows:
        if code in cancelled or code in seen:
            continue
        if is_excluded_note(note):
            continue
        if dt is None:
            continue
        seen.add(code)
        for period_idx, _, start, end in summary_rows:
            if start <= dt <= end:
                for i, amt in enumerate(amounts):
                    totals[period_idx][i] += amt
                break

    for period_idx, _, _, _ in summary_rows:
        for i, (col, _) in enumerate(categories):
            ws.cell(period_idx, col).value = totals[period_idx][i]

    return {
        "periods": [p for _, p, _, _ in summary_rows],
        "categories": [name for _, name in categories],
        "totals": {p: totals[r_idx] for r_idx, p, _, _ in summary_rows},
        "cancelled": sorted(cancelled),
        "counted_docs": len(seen),
    }


def run(instruction, input_path=INPUT_PATH, output_path=OUTPUT_PATH):
    spec = inputs(instruction)
    if not spec:
        raise ValueError("Instruction does not match d2.cong-theo-thang")
    wb = openpyxl.load_workbook(input_path)
    summary = solve_workbook(wb, cutoff_day=spec["cutoff_day"])
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"Monthly totals saved to {out}: {summary['counted_docs']} docs, {len(summary['cancelled'])} cancelled")
    return summary

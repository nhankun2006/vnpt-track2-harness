"""Find max monthly revenue per branch after currency conversion, adjustments and mergers."""
from decimal import Decimal
from pathlib import Path
import re
import unicodedata

import openpyxl

INPUT_PATH = "/app/files/data.xlsx"
OUTPUT_PATH = "/app/output/data.xlsx"
REQUIRED = ("doanh thu", "chi nhánh", "cao nhất", "data.xlsx")


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D").casefold()


def normalize_branch(value):
    if value is None:
        return ""
    return re.sub(r"[\s\-]+", "", str(value).strip().upper())


def parse_month(value):
    text = _no_accent(value).strip()
    m = re.fullmatch(r"(?:thang|t)?\s*(\d{1,2})\s*/\s*(\d{4})", text)
    if not m:
        raise ValueError(f"Unrecognized month: {value!r}")
    month, year = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12):
        raise ValueError(f"Invalid month number: {value!r}")
    return (year, month)


def parse_revenue(value):
    """Return (amount, currency) where currency is 'VND' or 'USD'."""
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


def classify_note(note):
    """Classify note as 'provisional', 'adjustment', or 'base'."""
    if not note:
        return "base"
    plain = _no_accent(note)
    # Negated / finalized mentions override provisional/adjustment keywords
    if re.search(r"\b(khong con tam tinh|het tam tinh|so chinh thuc|da chot)\b", plain):
        return "base"
    if re.search(r"\b(khong co dieu chinh|khong dieu chinh)\b", plain):
        return "base"
    if re.search(r"\b(tam tinh|so tam|cho chot)\b", plain):
        return "provisional"
    if re.search(r"\b(dieu chinh|bo sung|giam tru)\b", plain):
        return "adjustment"
    return "base"


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    if "/app/files/data.xlsx" not in instruction or "/app/output/data.xlsx" not in instruction:
        return None
    return {"input_path": INPUT_PATH, "output_path": OUTPUT_PATH}


def _to_number(value):
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def solve_workbook(wb):
    rev_name = next((n for n in wb.sheetnames if _norm(n) == "doanh thu"), wb.sheetnames[0])
    ws = wb[rev_name]

    # Exchange rates (month -> VND/USD)
    rates = {}
    rate_name = next((n for n in wb.sheetnames if _norm(n) == "tỷ giá"), None)
    if rate_name:
        ws_rate = wb[rate_name]
        for r in range(2, ws_rate.max_row + 1):
            m_val = ws_rate.cell(r, 1).value
            rate_val = ws_rate.cell(r, 2).value
            if m_val is not None and rate_val is not None:
                rates[parse_month(m_val)] = Decimal(str(rate_val))

    # Mergers: (old_branch, target_branch, effective_month)
    mergers = []
    merge_name = next((n for n in wb.sheetnames if _norm(n) == "sáp nhập"), None)
    if merge_name:
        ws_merge = wb[merge_name]
        for r in range(2, ws_merge.max_row + 1):
            old_b = ws_merge.cell(r, 1).value
            new_b = ws_merge.cell(r, 2).value
            eff = ws_merge.cell(r, 3).value
            if old_b and new_b and eff:
                mergers.append((normalize_branch(old_b), normalize_branch(new_b), parse_month(eff)))

    # Read revenue rows and convert USD -> VND
    entries = []
    base_row = {}  # (branch, month) -> row_idx
    totals = {}    # (branch, month) -> Decimal
    for r in range(2, ws.max_row + 1):
        b_raw = ws.cell(r, 1).value
        rev_raw = ws.cell(r, 2).value
        m_raw = ws.cell(r, 3).value
        note = ws.cell(r, 4).value
        if b_raw is None and rev_raw is None and m_raw is None:
            continue
        branch = normalize_branch(b_raw)
        month = parse_month(m_raw)
        amount, currency = parse_revenue(rev_raw)
        if currency == "USD":
            if month not in rates:
                raise ValueError(f"Missing exchange rate for {month}")
            amount = amount * rates[month]
        kind = classify_note(note)
        entries.append((r, branch, month, amount, kind))
        if kind == "provisional":
            continue
        key = (branch, month)
        totals[key] = totals.get(key, Decimal(0)) + amount
        if kind == "base":
            base_row[key] = r

    # Apply mergers (in effective month order, supporting chained mergers)
    merged_out = set()  # (old_branch, month)
    for old_b, new_b, eff in sorted(mergers, key=lambda x: x[2]):
        for (b, m) in list(totals.keys()):
            if b == old_b and m >= eff:
                target_b = new_b
                if (b, m) in merged_out:
                    continue
                amount = totals.get((b, m), Decimal(0))
                totals[(target_b, m)] = totals.get((target_b, m), Decimal(0)) + amount
                merged_out.add((b, m))

    # Eligible base rows for max comparison
    branch_best = {}  # branch -> (max_amount, first_row_idx)
    for r, branch, month, _, kind in entries:
        if kind != "base":
            continue
        key = (branch, month)
        if key in merged_out:
            continue
        val = totals.get(key, Decimal(0))
        prev = branch_best.get(branch)
        if prev is None or val > prev[0]:
            branch_best[branch] = (val, r)

    # Clear column E for all data rows, then write max values
    for r in range(2, ws.max_row + 1):
        ws.cell(r, 5).value = None
    for branch, (val, row_idx) in branch_best.items():
        ws.cell(row_idx, 5).value = _to_number(val)

    return {
        "branches": len(branch_best),
        "merged_entries": len(merged_out),
        "max_by_branch": {b: _to_number(v) for b, (v, _) in sorted(branch_best.items())},
    }


def run(instruction, input_path=INPUT_PATH, output_path=OUTPUT_PATH):
    if not inputs(instruction):
        raise ValueError("Instruction does not match d2.max-theo-nhom")
    wb = openpyxl.load_workbook(input_path)
    summary = solve_workbook(wb)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"Max revenue per branch saved to {out}: {summary['branches']} branches")
    return summary

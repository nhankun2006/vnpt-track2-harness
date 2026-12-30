"""Split delimited order lists per employee into one row per valid numeric order ID."""
from pathlib import Path
import re
import unicodedata

import openpyxl

INPUT_PATH = "/app/files/data.xlsx"
OUTPUT_PATH = "/app/output/data.xlsx"
REQUIRED = ("mỗi dòng một đơn", "mã nhân viên", "data.xlsx")


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D").casefold()


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    if "/app/files/data.xlsx" not in instruction or "/app/output/data.xlsx" not in instruction:
        return None
    return {"input_path": INPUT_PATH, "output_path": OUTPUT_PATH}


def is_cancelled_note(note):
    if not note:
        return False
    plain = _no_accent(note).strip()
    # Explicit keep / non-cancel overrides
    if re.search(r"\b(khong huy|khong rut|da giao|giu lai|thuyet phuc giu|van giao|khong bo)\b", plain):
        return False
    if re.search(r"\b(huy|da rut|khach bo|khong chot|khong thanh|doi y|dung theo|khong nhan)\b", plain):
        return True
    if re.match(r"bo(?:$|\s*[-–—])", plain):
        return True
    return False


def parse_orders(cell_value):
    if cell_value is None:
        return []
    text = unicodedata.normalize("NFC", str(cell_value))
    parts = re.split(r"[\n,;]+", text)
    seen = set()
    result = []
    for part in parts:
        item = part.strip()
        if not item:
            continue
        notes = re.findall(r"\(([^)]*)\)", item)
        if any(is_cancelled_note(n) for n in notes):
            continue
        core = re.sub(r"\([^)]*\)", "", item).strip()
        m = re.fullmatch(r"(?:ĐH|DH|#)?\s*-?\s*(\d+)", core, flags=re.IGNORECASE)
        if not m:
            continue
        order_num = int(m.group(1))
        if order_num not in seen:
            seen.add(order_num)
            result.append(order_num)
    return result


def solve_workbook(wb):
    data_name = next((n for n in wb.sheetnames if _norm(n) == "dữ liệu"), wb.sheetnames[0])
    out_name = next((n for n in wb.sheetnames if _norm(n) == "kết quả"), wb.sheetnames[1])
    ws_in = wb[data_name]
    ws_out = wb[out_name]

    rows_out = []
    for r in range(1, ws_in.max_row + 1):
        emp = ws_in.cell(r, 1).value
        raw_orders = ws_in.cell(r, 2).value
        if emp is None and raw_orders is None:
            continue
        emp_id = str(emp).strip() if emp is not None else ""
        orders = parse_orders(raw_orders)
        if not orders:
            rows_out.append((emp_id, None))
        else:
            for order_num in orders:
                rows_out.append((emp_id, order_num))

    # Clear any extra rows in output sheet beyond header
    if ws_out.max_row > 1:
        ws_out.delete_rows(2, ws_out.max_row - 1)
    # Clear any extra columns beyond B on header row
    if ws_out.max_column > 2:
        for c in range(3, ws_out.max_column + 1):
            ws_out.cell(1, c).value = None

    ws_out.cell(1, 1).value = "Mã nhân viên"
    ws_out.cell(1, 2).value = "Số hiệu đơn"
    for idx, (emp_id, order_num) in enumerate(rows_out, start=2):
        ws_out.cell(idx, 1).value = emp_id
        ws_out.cell(idx, 2).value = order_num

    return {"rows": len(rows_out)}


def run(instruction, input_path=INPUT_PATH, output_path=OUTPUT_PATH):
    if not inputs(instruction):
        raise ValueError("Instruction does not match d2.tach-thanh-dong")
    wb = openpyxl.load_workbook(input_path)
    summary = solve_workbook(wb)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"Split orders saved to {out}: {summary['rows']} rows")
    return summary

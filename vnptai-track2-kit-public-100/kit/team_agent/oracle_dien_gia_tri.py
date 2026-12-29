"""Sequential gradebook updates with merged class cells and regrade request sheets."""
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
import unicodedata

import openpyxl

INPUT_PATH = "/app/files/data.xlsx"
OUTPUT_PATH = "/app/output/data.xlsx"
REQUIRED = ("bảng điểm", "học viên", "data.xlsx")
SCORE_COLS = ("KT15", "KT45", "Thi cuối")


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D").casefold()


def normalize_student_id(value):
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value).strip().upper())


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


def round_half_up(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def is_regrade_approved(status):
    if not status:
        return False
    plain = _no_accent(status)
    # Explicit pending / rejected / withdrawn / cancelled checks first
    if re.search(r"\b(cho duyet|chua ap dung|chua duyet|chua co quyet dinh|tam hoan|thieu chu ky|tra lai|rut don|khong ap dung|khong duyet|giu nguyen diem cu|giu nguyen bai cham)\b", plain):
        return False
    if re.search(r"\b(huy phieu|huy do)\b", plain) and "khong huy" not in plain and "bi bac" not in plain:
        return False
    if re.search(r"\b(tu choi|bac yeu cau)\b", plain):
        return False
    # Approved patterns (including "không hủy phiếu", "đề nghị hủy bị bác, chấp thuận sửa điểm")
    if re.search(r"\b(da duyet|chap thuan|dong y cap nhat|da ky duyet|hieu truong da ky|giu hieu luc dieu chinh|chap thuan sua diem)\b", plain):
        return True
    return False


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    if "/app/files/data.xlsx" not in instruction or "/app/output/data.xlsx" not in instruction:
        return None
    steps = extract_steps(instruction)
    if not steps:
        return None
    return {"steps": steps}


def extract_steps(instruction):
    text = unicodedata.normalize("NFC", instruction)
    steps = []
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)\.\s+(.*)$", line)
        if m:
            steps.append((int(m.group(1)), m.group(2).strip()))
    return steps


def _resolve_score_col(name, col_map):
    target = _norm(name)
    for col_name, col_idx in col_map.items():
        if _norm(col_name) == target:
            return col_idx
    raise ValueError(f"Unknown score column: {name!r}")


def _build_class_map(ws, class_col):
    class_map = {}
    for merged in ws.merged_cells.ranges:
        if merged.min_col <= class_col <= merged.max_col:
            val = ws.cell(merged.min_row, class_col).value
            if val is not None:
                val_str = str(val).strip()
                for r in range(merged.min_row, merged.max_row + 1):
                    class_map[r] = val_str
    current = None
    for r in range(2, ws.max_row + 1):
        if r in class_map:
            current = class_map[r]
        else:
            raw = ws.cell(r, class_col).value
            if raw is not None and str(raw).strip():
                current = str(raw).strip()
            class_map[r] = current
    return class_map


def _apply_step(step_text, ws, headers, records, wb):
    plain = _no_accent(step_text)
    clean = unicodedata.normalize("NFC", step_text).replace("**", "").replace("`", "")

    # 1. Regrade sheet step
    if "phieu phuc khao" in plain:
        pk_name = next((n for n in wb.sheetnames if _norm(n) == "phiếu phúc khảo"), None)
        if not pk_name:
            raise ValueError("Missing Phiếu phúc khảo sheet")
        ws_pk = wb[pk_name]
        kt45_col = _resolve_score_col("KT45", headers)
        latest = {}  # sid -> (date, row_idx, new_score)
        for r in range(2, ws_pk.max_row + 1):
            dt = parse_date(ws_pk.cell(r, 1).value)
            sid = normalize_student_id(ws_pk.cell(r, 2).value)
            score = ws_pk.cell(r, 3).value
            status = ws_pk.cell(r, 4).value
            if not sid or dt is None or not is_regrade_approved(status):
                continue
            prev = latest.get(sid)
            if prev is None or (dt, r) >= (prev[0], prev[1]):
                latest[sid] = (dt, r, int(score))
        for rec in records:
            if rec["id"] in latest:
                ws.cell(rec["row"], kt45_col).value = latest[rec["id"]][2]
        return

    # 2. Global conditional: KT15 >= X and Thi cuối <= Y -> Thi cuối = KT15 (skip blank KT45)
    m = re.search(
        r"trong cả bảng.*?KT15 từ (\d+) trở lên và Thi cuối từ (\d+) trở xuống.*?"
        r"ghi Thi cuối bằng đúng KT15",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        min_kt15, max_final = int(m.group(1)), int(m.group(2))
        c15 = _resolve_score_col("KT15", headers)
        c45 = _resolve_score_col("KT45", headers)
        cf = _resolve_score_col("Thi cuối", headers)
        for rec in records:
            v15 = ws.cell(rec["row"], c15).value
            v45 = ws.cell(rec["row"], c45).value
            vf = ws.cell(rec["row"], cf).value
            if v45 is None or v15 is None or vf is None:
                continue
            if v15 >= min_kt15 and vf <= max_final:
                ws.cell(rec["row"], cf).value = v15
        return

    # 3. Class blank fill: lớp Kxx còn để trống KT45 -> điền 0, trừ KT15 == 0
    m = re.search(
        r"lớp\s+([A-Za-z0-9]+)\s+còn để trống ô\s+(KT15|KT45|Thi cuối).*?điền\s+(\d+).*?trừ.*?có\s+(KT15|KT45|Thi cuối)\s+bằng\s+(\d+)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        cls, target_col_name, fill_val, guard_col_name, guard_val = m.group(1), m.group(2), int(m.group(3)), m.group(4), int(m.group(5))
        tc = _resolve_score_col(target_col_name, headers)
        gc = _resolve_score_col(guard_col_name, headers)
        for rec in records:
            if rec["class"] == cls and ws.cell(rec["row"], tc).value is None:
                if ws.cell(rec["row"], gc).value != guard_val:
                    ws.cell(rec["row"], tc).value = fill_val
        return

    # 4. Highest sum in class -> set target score
    m = re.search(
        r"tổng ba điểm.*?cao nhất lớp\s+([A-Za-z0-9]+).*?ghi\s+(KT15|KT45|Thi cuối)\s+bằng\s+(\d+)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        cls, target_col_name, set_val = m.group(1), m.group(2), int(m.group(3))
        cols = [_resolve_score_col(n, headers) for n in SCORE_COLS]
        tc = _resolve_score_col(target_col_name, headers)
        best = None
        for rec in records:
            if rec["class"] != cls:
                continue
            vals = [ws.cell(rec["row"], c).value for c in cols]
            if any(v is None for v in vals):
                continue
            total = sum(vals)
            if best is None or total > best[0]:
                best = (total, rec["row"])
        if best is not None:
            ws.cell(best[1], tc).value = set_val
        return

    # 5. Class threshold bump: lớp Kxx có COL dưới N -> cộng thêm D
    m = re.search(
        r"lớp\s+([A-Za-z0-9]+)\s+có\s+(KT15|KT45|Thi cuối)\s+dưới\s+(\d+).*?cộng thêm\s+(\d+)\s+điểm vào\s+(KT15|KT45|Thi cuối)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        cls, cond_col_name, threshold, delta, target_col_name = m.group(1), m.group(2), int(m.group(3)), int(m.group(4)), m.group(5)
        cc = _resolve_score_col(cond_col_name, headers)
        tc = _resolve_score_col(target_col_name, headers)
        for rec in records:
            if rec["class"] != cls:
                continue
            cv = ws.cell(rec["row"], cc).value
            tv = ws.cell(rec["row"], tc).value
            if cv is not None and tv is not None and cv < threshold:
                ws.cell(rec["row"], tc).value = min(10, tv + delta)
        return

    # 6. Copy score from student B to student A by ID
    m = re.search(
        r"ghi\s+(KT15|KT45|Thi cuối)\s+của mã\s+(HV-\d+)\s+bằng\s+(KT15|KT45|Thi cuối)\s+của mã\s+(HV-\d+)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        col_a, sid_a, col_b, sid_b = m.group(1), normalize_student_id(m.group(2)), m.group(3), normalize_student_id(m.group(4))
        ca = _resolve_score_col(col_a, headers)
        cb = _resolve_score_col(col_b, headers)
        rec_a = next(r for r in records if r["id"] == sid_a)
        rec_b = next(r for r in records if r["id"] == sid_b)
        ws.cell(rec_a["row"], ca).value = ws.cell(rec_b["row"], cb).value
        return

    # 7. Average of two scores (round half up) for student by ID
    m = re.search(
        r"mã\s+(HV-\d+).*?ghi\s+(KT15|KT45|Thi cuối)\s+bằng\s+trung bình cộng của\s+(KT15|KT45|Thi cuối)\s+và\s+(KT15|KT45|Thi cuối)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        sid, target_col_name, col1_name, col2_name = normalize_student_id(m.group(1)), m.group(2), m.group(3), m.group(4)
        tc = _resolve_score_col(target_col_name, headers)
        c1 = _resolve_score_col(col1_name, headers)
        c2 = _resolve_score_col(col2_name, headers)
        rec = next(r for r in records if r["id"] == sid)
        v1 = ws.cell(rec["row"], c1).value
        v2 = ws.cell(rec["row"], c2).value
        ws.cell(rec["row"], tc).value = round_half_up((Decimal(str(v1)) + Decimal(str(v2))) / Decimal(2))
        return

    # 8. Bump score by ID: mã HV-xxxx được cộng thêm D điểm vào COL (tối đa 10)
    m = re.search(
        r"mã\s+(HV-\d+).*?cộng thêm\s+(\d+)\s+điểm vào\s+(KT15|KT45|Thi cuối)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        sid, delta, col_name = normalize_student_id(m.group(1)), int(m.group(2)), m.group(3)
        tc = _resolve_score_col(col_name, headers)
        rec = next(r for r in records if r["id"] == sid)
        val = ws.cell(rec["row"], tc).value
        if val is not None:
            ws.cell(rec["row"], tc).value = min(10, val + delta)
        return

    # 9. Set score by ID: mã HV-xxxx ... cập nhật COL thành V
    m = re.search(
        r"mã\s+(HV-\d+).*?cập nhật\s+(KT15|KT45|Thi cuối)\s+thành\s+(\d+)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        sid, col_name, new_val = normalize_student_id(m.group(1)), m.group(2), int(m.group(3))
        tc = _resolve_score_col(col_name, headers)
        rec = next(r for r in records if r["id"] == sid)
        ws.cell(rec["row"], tc).value = new_val
        return

    # 10. Bump score by name + class
    m = re.search(
        r"Bạn\s+(.+?)\s*\(lớp\s+([A-Za-z0-9]+)\).*?cộng thêm\s+(\d+)\s+điểm vào\s+(KT15|KT45|Thi cuối)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        name, cls, delta, col_name = _norm(m.group(1)), m.group(2), int(m.group(3)), m.group(4)
        tc = _resolve_score_col(col_name, headers)
        rec = next(r for r in records if _norm(r["name"]) == name and r["class"] == cls)
        val = ws.cell(rec["row"], tc).value
        if val is not None:
            ws.cell(rec["row"], tc).value = min(10, val + delta)
        return

    # 11. Set score by name + class
    m = re.search(
        r"Bạn\s+(.+?)\s*\(lớp\s+([A-Za-z0-9]+)\).*?cập nhật\s+(KT15|KT45|Thi cuối)\s+thành\s+(\d+)",
        clean,
        flags=re.IGNORECASE,
    )
    if m:
        name, cls, col_name, new_val = _norm(m.group(1)), m.group(2), m.group(3), int(m.group(4))
        tc = _resolve_score_col(col_name, headers)
        rec = next(r for r in records if _norm(r["name"]) == name and r["class"] == cls)
        ws.cell(rec["row"], tc).value = new_val
        return

    raise ValueError(f"Unsupported gradebook step: {step_text!r}")


def solve_workbook(wb, steps):
    sheet_name = next((n for n in wb.sheetnames if _norm(n) == "bảng điểm"), wb.sheetnames[0])
    ws = wb[sheet_name]
    headers = {str(ws.cell(1, c).value).strip(): c for c in range(1, ws.max_column + 1) if ws.cell(1, c).value}
    name_col = _resolve_score_col("Họ và tên", headers)
    class_col = _resolve_score_col("Lớp", headers)
    id_col = _resolve_score_col("Mã học viên", headers)
    class_map = _build_class_map(ws, class_col)

    records = []
    for r in range(2, ws.max_row + 1):
        name = ws.cell(r, name_col).value
        sid = ws.cell(r, id_col).value
        if name is None and sid is None:
            continue
        records.append({
            "row": r,
            "name": str(name or "").strip(),
            "class": class_map.get(r, ""),
            "id": normalize_student_id(sid),
        })

    for _, step_text in sorted(steps, key=lambda x: x[0]):
        _apply_step(step_text, ws, headers, records, wb)

    return {"steps_applied": len(steps), "students": len(records)}


def run(instruction, input_path=INPUT_PATH, output_path=OUTPUT_PATH):
    spec = inputs(instruction)
    if not spec:
        raise ValueError("Instruction does not match d2.dien-gia-tri")
    wb = openpyxl.load_workbook(input_path)
    summary = solve_workbook(wb, spec["steps"])
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"Updated gradebook saved to {out}: {summary['steps_applied']} steps")
    return summary

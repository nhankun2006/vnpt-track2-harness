"""Leave request approval logic for d2.duyet-don-nghi-phep (GUI desktop app 'Chấm công')."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import unicodedata

OUTPUT_PATH = "/app/output/answer.json"
PDF_PATH = "/app/files/quy_che_nghi_phep.pdf"
REQUIRED = ("chấm công", "đơn xin nghỉ phép", "tuần", "quy_che_nghi_phep.pdf", "answer.json")

THU_VIEC_CHUA_DUYET = "THU_VIEC_CHUA_DUYET"
HET_NGAY_PHEP = "HET_NGAY_PHEP"
NOI_KY_LE = "NOI_KY_LE"
TRUNG_CA_TRUC = "TRUNG_CA_TRUC"
VALID_REASONS = (THU_VIEC_CHUA_DUYET, HET_NGAY_PHEP, NOI_KY_LE, TRUNG_CA_TRUC)


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    raise ValueError(f"Unrecognized date: {value!r}")


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    dm = re.search(r"đơn xin nghỉ phép của\s+phòng\s+([^*\n]+?)\*\*\s+trong\s+tuần\s*(\d{1,2})/(\d{4})\s*\((\d{1,2}/\d{1,2}/\d{4})\s*-\s*(\d{1,2}/\d{1,2}/\d{4})\)", instruction, flags=re.IGNORECASE)
    if not dm:
        return None
    return {
        "department": dm.group(1).strip(),
        "week": int(dm.group(2)),
        "year": int(dm.group(3)),
        "start": parse_date(dm.group(4)),
        "end": parse_date(dm.group(5)),
    }


def parse_policy(pdf_text):
    clean = " ".join(unicodedata.normalize("NFC", pdf_text).split())
    holidays = set()
    hm = re.search(r"kỳ nghỉ lễ tuần này gồm các ngày:\s*([^.]+)\.", clean, flags=re.IGNORECASE)
    if hm:
        for d_str in re.findall(r"\d{1,2}/\d{1,2}/\d{4}", hm.group(1)):
            holidays.add(parse_date(d_str))
    max_m = re.search(r"dài quá\s*(\d+)\s*ngày dương lịch liên tục", clean, flags=re.IGNORECASE)
    max_bridge_days = int(max_m.group(1)) if max_m else 4
    order_m = re.search(r"thứ tự ưu tiên:\s*([A-Z_,\s]+)\.", clean)
    priority = (
        [tok.strip() for tok in order_m.group(1).split(",") if tok.strip() in VALID_REASONS]
        if order_m else list(VALID_REASONS)
    )
    return {
        "holidays": holidays,
        "max_bridge_days": max_bridge_days,
        "priority": priority or list(VALID_REASONS),
    }


def _date_range(start_d, end_d):
    days = []
    cur = start_d
    while cur <= end_d:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def _working_days(start_d, end_d, holidays):
    return sum(1 for d in _date_range(start_d, end_d) if d.weekday() < 5 and d not in holidays)


def _touches_or_adjacent_holiday(start_d, end_d, holidays):
    for h in holidays:
        if (start_d - timedelta(days=1)) <= h <= (end_d + timedelta(days=1)):
            return True
    return False


def decide_leave_requests(requests, shifts, policy, department):
    """Evaluate leave requests for one department in submission-date order.

    Each request dict: {id, employee, department, submit_date, from_date, to_date, remaining, probation}.
    shifts: dict mapping employee -> set of date objects with duty shift 'TR'.
    """
    target = _norm(department)
    in_scope = [r for r in requests if _norm(r["department"]) == target]
    ordered = sorted(in_scope, key=lambda r: (parse_date(r["submit_date"]), str(r["id"])))

    approved_days_by_emp = {}
    remaining_by_emp = {}
    approved_count = 0
    rejected_count = 0
    decisions = []

    for r in ordered:
        emp = str(r["employee"]).strip()
        from_d = parse_date(r["from_date"])
        to_d = parse_date(r["to_date"])
        days = _date_range(from_d, to_d)
        work_days = _working_days(from_d, to_d, policy["holidays"])
        cal_days = len(days)

        remaining = remaining_by_emp.get(emp, int(r["remaining"]))
        violations = set()
        if r.get("probation"):
            violations.add(THU_VIEC_CHUA_DUYET)
        if work_days > remaining:
            violations.add(HET_NGAY_PHEP)
        if _touches_or_adjacent_holiday(from_d, to_d, policy["holidays"]) and cal_days > int(policy["max_bridge_days"]):
            violations.add(NOI_KY_LE)
        emp_shifts = shifts.get(emp, set())
        emp_approved = approved_days_by_emp.get(emp, set())
        if any(d in emp_shifts or d in emp_approved for d in days):
            violations.add(TRUNG_CA_TRUC)

        reason = next((k for k in policy["priority"] if k in violations), None)
        if reason is None:
            approved_count += 1
            remaining_by_emp[emp] = remaining - work_days
            approved_days_by_emp.setdefault(emp, set()).update(days)
            decisions.append({"id": r["id"], "decision": "DUYET", "reason": None})
        else:
            rejected_count += 1
            decisions.append({"id": r["id"], "decision": "TU_CHOI", "reason": reason})

    return decisions, {"so_don_duyet": approved_count, "so_don_tu_choi": rejected_count}


def write_answer(summary, output_path=OUTPUT_PATH):
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "so_don_duyet": int(summary["so_don_duyet"]),
        "so_don_tu_choi": int(summary["so_don_tu_choi"]),
    }), encoding="utf-8")
    return out

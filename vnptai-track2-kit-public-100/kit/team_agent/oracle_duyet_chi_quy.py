"""Cash fund voucher approval logic for d2.duyet-chi-quy (GUI desktop app 'Sổ quỹ')."""
from datetime import date, datetime
import json
from pathlib import Path
import re
import unicodedata

OUTPUT_PATH = "/app/output/answer.json"
PDF_PATH = "/app/files/quy_che_chi_tien_mat.pdf"
REQUIRED = ("sổ quỹ", "phiếu chi", "tuần", "quy_che_chi_tien_mat.pdf", "answer.json")

DA_HUY = "DA_HUY"
THIEU_CHUNG_TU = "THIEU_CHUNG_TU"
VUOT_HAN_MUC = "VUOT_HAN_MUC"
VUOT_SO_DU = "VUOT_SO_DU"
VALID_REASONS = (DA_HUY, THIEU_CHUNG_TU, VUOT_HAN_MUC, VUOT_SO_DU)


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _parse_money(text):
    return int(re.sub(r"[^\d]", "", str(text)))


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
    m = re.search(
        r"tuần\s*(\d{1,2})/(\d{4})\**\s*\([^)]*?(\d{1,2}/\d{1,2}/\d{4})\s*(?:đến|-)\s*(?:chủ nhật\s*)?(\d{1,2}/\d{1,2}/\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return {
        "week": int(m.group(1)),
        "year": int(m.group(2)),
        "start": parse_date(m.group(3)),
        "end": parse_date(m.group(4)),
    }


def parse_policy(pdf_text):
    clean = " ".join(unicodedata.normalize("NFC", pdf_text).split())
    limit_m = re.search(r"hạn mức một phiếu chi tiền mặt:\s*([\d.]+)\s*đ", clean, flags=re.IGNORECASE)
    doc_m = re.search(r"số tiền trên\s*([\d.]+)\s*đ\s*phải kèm chứng từ", clean, flags=re.IGNORECASE)
    bal_m = re.search(r"số dư quỹ tuần này là\s*([\d.]+)\s*đ", clean, flags=re.IGNORECASE)
    order_m = re.search(r"thứ tự ưu tiên\s*([A-Z_,\s]+)\.", clean)
    priority = (
        [tok.strip() for tok in order_m.group(1).split(",") if tok.strip() in VALID_REASONS]
        if order_m else list(VALID_REASONS)
    )
    return {
        "limit": _parse_money(limit_m.group(1)) if limit_m else 15000000,
        "doc_required_above": _parse_money(doc_m.group(1)) if doc_m else 5000000,
        "balance": _parse_money(bal_m.group(1)) if bal_m else 0,
        "priority": priority or list(VALID_REASONS),
    }


def decide_vouchers(vouchers, policy, start_date, end_date):
    """Evaluate vouchers in submission-order priority within [start_date, end_date].

    Each voucher dict: {code, date, amount, submit_order, has_document, cancelled}.
    Returns (decisions_list, summary_dict).
    """
    in_scope = [v for v in vouchers if start_date <= parse_date(v["date"]) <= end_date]
    ordered = sorted(in_scope, key=lambda v: (int(v["submit_order"]), str(v["code"])))
    remaining = int(policy["balance"])
    approved_total = 0
    rejected_count = 0
    decisions = []

    for v in ordered:
        amount = int(v["amount"])
        violations = set()
        if v.get("cancelled"):
            violations.add(DA_HUY)
        if amount > int(policy["doc_required_above"]) and not v.get("has_document"):
            violations.add(THIEU_CHUNG_TU)
        if amount > int(policy["limit"]):
            violations.add(VUOT_HAN_MUC)
        if amount > remaining:
            violations.add(VUOT_SO_DU)

        reason = next((r for r in policy["priority"] if r in violations), None)
        if reason is None:
            remaining -= amount
            approved_total += amount
            decisions.append({"code": v["code"], "decision": "DUYET", "reason": None})
        else:
            rejected_count += 1
            decisions.append({"code": v["code"], "decision": "TU_CHOI", "reason": reason})

    return decisions, {"tong_da_duyet": approved_total, "so_phieu_tu_choi": rejected_count}


def write_answer(summary, output_path=OUTPUT_PATH):
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "tong_da_duyet": int(summary["tong_da_duyet"]),
        "so_phieu_tu_choi": int(summary["so_phieu_tu_choi"]),
    }), encoding="utf-8")
    return out

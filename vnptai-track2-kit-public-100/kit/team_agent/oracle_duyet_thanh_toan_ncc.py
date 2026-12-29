"""Supplier payment approval from Excel sheets, policy PDF and chronological letters."""
import csv
from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
import re
import unicodedata

import openpyxl
from pypdf import PdfReader

XLSX_PATH = "/app/files/de_nghi_tt.xlsx"
PDF_PATH = "/app/files/quy_che_thanh_toan.pdf"
MAIL_DIR = "/app/files/hop_thu"
OUTPUT_CSV = "/app/output/ket_qua.csv"
REQUIRED = ("đề nghị thanh toán", "de_nghi_tt.xlsx", "quy_che_thanh_toan.pdf")


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _no_accent(text):
    raw = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D").casefold()


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?", text)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    raise ValueError(f"Unrecognized date: {value!r}")


def _parse_money(text):
    return int(re.sub(r"[^\d]", "", str(text)))


def inputs(instruction):
    text = _norm(instruction)
    if not all(marker in text for marker in REQUIRED):
        return None
    if "/app/output/ket_qua.csv" not in instruction:
        return None
    return {"xlsx": XLSX_PATH, "pdf": PDF_PATH, "mail_dir": MAIL_DIR, "output": OUTPUT_CSV}


def parse_policy(pdf_text):
    clean = " ".join(unicodedata.normalize("NFC", pdf_text).split())
    grace_m = re.search(r"trễ hơn hạn giao hàng từ 1 đến (\d+) ngày không bị phạt", clean, flags=re.IGNORECASE)
    grace_days = int(grace_m.group(1)) if grace_m else 3

    rates = {}
    for contract_type, pct_day, pct_max in re.findall(
        r'hợp đồng loại\s*"([^"]+)"\s*phạt\s*([\d,]+)%/ngày\s*\(tối đa\s*([\d,]+)%\)',
        clean,
        flags=re.IGNORECASE,
    ):
        rates[_norm(contract_type)] = (
            Decimal(pct_day.replace(",", ".")) / Decimal(100),
            Decimal(pct_max.replace(",", ".")) / Decimal(100),
        )
    if not rates:
        rates = {
            "vật tư phụ": (Decimal("0.02"), Decimal("0.10")),
            "thiết bị chính": (Decimal("0.03"), Decimal("0.15")),
        }

    cap_m = re.search(r"giá trị đợt không quá\s*([\d.]+)\s*đồng", clean, flags=re.IGNORECASE)
    delegation_cap = _parse_money(cap_m.group(1)) if cap_m else 75000000

    return {
        "grace_days": grace_days,
        "penalty_rates": rates,
        "delegation_cap": delegation_cap,
    }


def parse_letter(text, filename=""):
    lines = [l.strip() for l in unicodedata.normalize("NFC", text).splitlines() if l.strip()]
    headers = {}
    body_lines = []
    in_body = False
    for line in lines:
        if not in_body:
            m = re.match(r"^(Từ|Đến|Ngày|Tiêu đề)\s*:\s*(.*)$", line, flags=re.IGNORECASE)
            if m:
                headers[_no_accent(m.group(1))] = m.group(2).strip()
                continue
            in_body = True
        body_lines.append(line)
    body = " ".join(body_lines)
    sender = headers.get("tu", "")
    subject = headers.get("tieu de", "")
    dt = parse_date(headers["ngay"]) if "ngay" in headers else None
    return {
        "file": filename,
        "sender": sender,
        "sender_plain": _no_accent(sender),
        "subject": subject,
        "subject_plain": _no_accent(subject),
        "date": dt,
        "body": body,
        "body_plain": _no_accent(body),
    }


def _extract_req_id(letter):
    combined = f"{letter['subject']} {letter['body']}"
    m = re.search(r"\b(DN\d+)\b", combined, flags=re.IGNORECASE)
    return m.group(1).upper() if m else None


def _extract_contract_id(letter):
    combined = f"{letter['subject']} {letter['body']}"
    m = re.search(r"\b(HD-\d{4}-\d+)\b", combined, flags=re.IGNORECASE)
    return m.group(1).upper() if m else None


def evaluate_requests(wb, policy, letters):
    ws_req = wb[next(n for n in wb.sheetnames if _norm(n) == "đề nghị")]
    ws_con = wb[next(n for n in wb.sheetnames if _norm(n) == "hợp đồng")]
    ws_acc = wb[next(n for n in wb.sheetnames if _norm(n) == "nghiệm thu")]
    ws_inv = wb[next(n for n in wb.sheetnames if _norm(n) == "hóa đơn")]

    contracts = {}
    for r in range(2, ws_con.max_row + 1):
        cid = str(ws_con.cell(r, 1).value or "").strip().upper()
        if cid:
            contracts[cid] = {
                "type": _norm(ws_con.cell(r, 2).value or ""),
                "due": parse_date(ws_con.cell(r, 3).value),
                "delivered": parse_date(ws_con.cell(r, 4).value),
            }

    acceptance = {}
    for r in range(2, ws_acc.max_row + 1):
        cid = str(ws_acc.cell(r, 1).value or "").strip().upper()
        if cid:
            acceptance[cid] = "du" in _no_accent(ws_acc.cell(r, 2).value or "")

    invoices = {}
    for r in range(2, ws_inv.max_row + 1):
        cid = str(ws_inv.cell(r, 2).value or "").strip().upper()
        status = _no_accent(ws_inv.cell(r, 3).value or "")
        if cid:
            invoices[cid] = ("hop le" in status) or invoices.get(cid, False)

    requests = []
    req_by_contract = {}
    for r in range(2, ws_req.max_row + 1):
        rid = str(ws_req.cell(r, 1).value or "").strip().upper()
        if not rid:
            continue
        cid = str(ws_req.cell(r, 2).value or "").strip().upper()
        item = {
            "id": rid,
            "contract": cid,
            "amount": int(ws_req.cell(r, 4).value or 0),
            "advance": int(ws_req.cell(r, 5).value or 0),
            "pay_date": parse_date(ws_req.cell(r, 6).value),
        }
        requests.append(item)
        req_by_contract[cid] = rid

    # Sort letters chronologically (stable by filename)
    ordered = sorted(letters, key=lambda l: (l["date"] or date.min, l["file"]))

    # State updated by letters
    delegations = []  # (deputy_name_plain, start, end, cap)
    held = {}         # rid -> bool
    inv_ok = dict(invoices)
    acc_ok = dict(acceptance)
    waivers = {}      # rid -> list of (date, is_director, sender_plain)

    for lt in ordered:
        sp = lt["sender_plain"]
        bp = lt["body_plain"]
        subp = lt["subject_plain"]
        dt = lt["date"]
        rid = _extract_req_id(lt)
        cid = _extract_contract_id(lt)
        if not rid and cid in req_by_contract:
            rid = req_by_contract[cid]

        is_director = "(giam doc)" in sp and "pho giam doc" not in sp
        is_deputy = "(pho giam doc)" in sp
        is_ap = "ke toan thanh toan" in sp
        is_pm = "truong ban quan ly du an" in sp or "ban qlda" in sp

        # Delegation letter from Director
        if is_director and "uy quyen" in bp:
            dm = re.search(r"từ ngày\s*(\d{1,2}/\d{1,2}/\d{4})\s*đến hết ngày\s*(\d{1,2}/\d{1,2}/\d{4})", lt["body"], flags=re.IGNORECASE)
            if dm:
                start_d = parse_date(dm.group(1))
                end_d = parse_date(dm.group(2))
                cap_m = re.search(r"không quá\s*([\d.]+)\s*đồng", lt["body"], flags=re.IGNORECASE)
                cap = _parse_money(cap_m.group(1)) if cap_m else policy["delegation_cap"]
                deputy_m = re.search(r"ủy quyền cho\s+([^(]+?)\s*\(Phó Giám đốc\)", lt["body"], flags=re.IGNORECASE)
                deputy_name = _no_accent(deputy_m.group(1)).strip() if deputy_m else ""
                delegations.append((deputy_name, start_d, end_d, cap))
            continue

        # Accounting (AP) hold / release / replacement invoice
        if is_ap:
            if rid and ("tam giu" in subp or "tam giu" in bp or "tam thoi giu" in bp) and "bo tam giu" not in bp and "giai toa" not in bp:
                held[rid] = True
            elif rid and ("giai toa" in subp or "giai toa" in bp or "bo tam giu" in bp):
                held[rid] = False
            if cid and ("hoa don" in subp or "hoa don" in bp) and "thay the" in bp and "hop le" in bp:
                inv_ok[cid] = True
            continue

        # Project manager acceptance confirmation / retraction
        if is_pm and cid:
            if "thu hoi" in bp or "huy xac nhan" in bp or "dinh chinh" in subp and "chua" in bp:
                acc_ok[cid] = False
            elif "hoan tat nghiem thu" in bp or "du dieu kien thanh toan" in bp:
                acc_ok[cid] = True
            continue

        # Penalty waiver (only record Director or Deputy; ignore Purchasing Manager etc.)
        if rid and (is_director or is_deputy) and ("mien phat" in subp or "mien phat" in bp):
            waivers.setdefault(rid, []).append((dt, is_director, sp))

    rows_out = []
    for req in requests:
        rid = req["id"]
        cid = req["contract"]
        if held.get(rid, False):
            rows_out.append((rid, "TU_CHOI", 0, "TAM_GIU_CONG_NO"))
            continue
        if not inv_ok.get(cid, False):
            rows_out.append((rid, "TU_CHOI", 0, "HOA_DON_KHONG_HOP_LE"))
            continue
        if not acc_ok.get(cid, False):
            rows_out.append((rid, "TU_CHOI", 0, "THIEU_NGHIEM_THU"))
            continue

        contract = contracts[cid]
        late_days = (contract["delivered"] - contract["due"]).days
        penalty_pct = Decimal(0)
        if late_days > policy["grace_days"]:
            waived = False
            for w_date, is_dir, sender_plain in waivers.get(rid, []):
                if w_date is None or w_date > req["pay_date"]:
                    continue
                if is_dir:
                    waived = True
                    break
                for deputy_name, d_start, d_end, d_cap in delegations:
                    if deputy_name and deputy_name not in sender_plain:
                        continue
                    if d_start <= w_date <= d_end and req["amount"] <= d_cap:
                        waived = True
                        break
                if waived:
                    break
            if not waived:
                rate_per_day, max_rate = policy["penalty_rates"][contract["type"]]
                penalty_pct = min(max_rate, rate_per_day * Decimal(late_days))

        gross_after_penalty = Decimal(req["amount"]) * (Decimal(1) - penalty_pct)
        net = int((gross_after_penalty - Decimal(req["advance"])).to_integral_value(rounding=ROUND_FLOOR))
        net = max(0, net)
        reason = "DUYET_DU" if (penalty_pct == 0 and req["advance"] == 0) else "DUYET_KHAU_TRU"
        rows_out.append((rid, "DUYET", net, reason))

    return rows_out


def load_letters(mail_dir=MAIL_DIR):
    folder = Path(mail_dir)
    if not folder.is_dir():
        return []
    return [parse_letter(p.read_text(encoding="utf-8"), p.name) for p in sorted(folder.glob("*.txt"))]


def read_policy_pdf(pdf_path=PDF_PATH):
    reader = PdfReader(pdf_path)
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return parse_policy(text)


def write_csv(rows, output_path=OUTPUT_CSV):
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Mã đề nghị", "Quyết định", "Số tiền duyệt", "Mã lý do"])
        writer.writerows(rows)
    return out


def run(instruction, xlsx_path=XLSX_PATH, pdf_path=PDF_PATH, mail_dir=MAIL_DIR, output_path=OUTPUT_CSV):
    if not inputs(instruction):
        raise ValueError("Instruction does not match d2.duyet-thanh-toan-ncc")
    policy = read_policy_pdf(pdf_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    letters = load_letters(mail_dir)
    rows = evaluate_requests(wb, policy, letters)
    out = write_csv(rows, output_path)
    print(f"Payment decisions saved to {out}: {len(rows)} requests")
    return rows

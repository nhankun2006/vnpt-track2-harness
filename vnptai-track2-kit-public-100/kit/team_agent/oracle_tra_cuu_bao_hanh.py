"""Open warranty tickets, shipment dates, replacement and repair intervals."""
import calendar
from datetime import date, datetime, timedelta
from pathlib import Path
import re

FAMILY = "d5.tra-cuu-bao-hanh"
MARKERS = ("so_bao_hanh.xlsx", "dong_ticket", "han_bao_hanh")
LIBS = ("requests", "bs4", "openpyxl")


def decide(today, delivered, months, history, policy):
    if not delivered:
        return dict(trang_thai="KHONG_DU_DIEU_KIEN", han_bao_hanh=None, dong_ticket=False)
    start = date.fromisoformat(delivered)
    if policy.get("reset"):
        for kind, _, end, note in history:
            if kind == "DOI_MOI":
                start = max(start, date.fromisoformat(end))
    index = start.month - 1 + months
    y, m = start.year + index // 12, index % 12 + 1
    expiry = date(y, m, min(start.day, calendar.monthrange(y, m)[1]))
    spans = sorted((date.fromisoformat(begin), date.fromisoformat(end))
                   for kind, begin, end, note in history if kind == "SUA_CHUA"
                   and not (policy.get("exclude") and "không gia hạn" in (note or "").casefold()))
    previous = start
    for begin, end in spans:
        begin = max(begin, previous if policy.get("merge") else start)
        expiry += timedelta(days=max(0, (end - begin).days))
        previous = max(previous, end)
    return dict(trang_thai="CON_HAN" if expiry.isoformat() >= today else "HET_HAN",
                han_bao_hanh=expiry.isoformat(), dong_ticket=True)


def tickets(site):
    from d5_web import rows
    erp = site.skin == "erp"
    for cells, tr in rows(site.soup("/erp?m=ho-tro" if erp else "/admin/tickets")):
        if not cells[0].startswith("YC-") or "kiểm tra bảo hành" not in cells[3].casefold():
            continue
        status = (tr.select_one("select") or {}).get("title") if erp else cells[2]
        if status == "Mở":
            text = site.soup(tr.a["href"]).get_text(" ", strip=True)
            yield cells[0], cells[1], re.search(r"M-\d+", text)[0]


def shipment(site, order):
    from d5_web import rows
    erp = site.skin == "erp"
    doc = site.soup(("/erp?m=ban-hang&id=" if erp else "/admin/orders/") + order)
    text = " ".join(doc.stripped_strings)
    shipped = (doc.select_one("select") or {}).get("title") == "Đã giao" if erp else "Trạng thái: Đã giao" in text
    match = re.search(r"Ngày giao:?\s+([\d.-]+)", text)
    delivered = None
    if shipped and match and match[1] != "-":
        delivered = datetime.strptime(match[1], "%d.%m.%Y" if erp else "%Y-%m-%d").date().isoformat()
    sku, = [c[0] for c, _ in rows(doc) if c[0].startswith("TB-")]
    return delivered, sku


def policy_rules(text):
    text = " ".join(text.casefold().replace("_", " ").split())
    if (re.search(r"ngày trả của lần (đổi mới|doi moi) gần nhất", text)
            and "chỉ cộng số ngày hợp nhất" in text
            and "không gia hạn" in text and "không được cộng" in text):
        return dict(reset=True, merge=True, exclude=True)
    raise ValueError("Unrecognized warranty clauses")


def collect(site, instruction, pages):
    from d5_web import scan, require, pdf
    today = datetime.strptime(re.search(r"\d\d/\d\d/\d{4}", instruction)[0], "%d/%m/%Y").date().isoformat()
    policy = Path("/app/files/chinh_sach_bao_hanh_bo_sung.pdf")
    rules = {}
    if policy.exists():
        document = policy.read_bytes()
        try:
            rules = policy_rules(pdf(document))
        except ValueError:
            scan(document, "Chính sách", pages)
            rules = None
    inbox = {m["id"]: m for m in site.inbox()}
    claims = {}
    for key, order, mid in tickets(site):
        mail = inbox[mid]
        require(key in mail["body"] + mail["subject"] and order in mail["body"] + mail["subject"])
        delivered, sku = shipment(site, order)
        if mail.get("url"):
            serial = len(pages)
            scan(site.get(mail["url"]).content, key, pages)
        else:
            serial = re.search(r"\bSN\w+", mail["body"])[0]
        claims[key] = [mail, delivered, sku, serial]
    return today, rules, require(claims)


def apply(site, context, records):
    import openpyxl
    from d5_web import require
    today, policy, claims = context
    wb = openpyxl.load_workbook("/app/files/so_bao_hanh.xlsx", data_only=True)
    months = {sku: n for sku, _, n in list(wb["ChinhSach"].values)[1:]}
    history = list(wb["LichSuSua"].values)[1:]
    if policy is None:
        policy = policy_rules(records[0]["text"])
    report = {}
    for key, (mail, delivered, sku, serial) in claims.items():
        if isinstance(serial, int):
            serial = records[serial]["serial"]
        require(re.fullmatch(r"SN\w+", serial))
        repairs = [(kind, begin, end, note) for sn, kind, begin, end, _, note in history if sn == serial]
        report[key] = decide(today, delivered, months[sku], repairs, policy)
    closing = {k for k, r in report.items() if r["dong_ticket"]}
    if closing:
        if site.skin == "erp":
            site.post("/erp", {"m": "ho-tro", **{f"TT[{k}]": "DO" for k in closing}})
        else:
            for key in closing:
                site.post("/admin/tickets/" + key + "/close", {})
        require({key for key, _, _ in tickets(site)} == claims.keys() - closing, "Check ticket status")
    for key, row in report.items():
        site.reply(claims[key][0], f"Trạng thái bảo hành: {row['trang_thai']}\n"
                   f"Hạn bảo hành: {row['han_bao_hanh'] or 'Không áp dụng'}")
    site.verify_sent([claim[0]["id"] for claim in claims.values()])
    return {"yeu_cau": report}

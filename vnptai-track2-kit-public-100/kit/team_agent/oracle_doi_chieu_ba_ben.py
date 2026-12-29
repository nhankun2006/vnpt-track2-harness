"""Three-way match: invoice, order, net receipts and allocation ledger."""
import csv
from collections import Counter
from pathlib import Path
import re
from xml.etree import ElementTree

FAMILY = "d5.doi-chieu-ba-ben"
MARKERS = ("quy_che_doi_chieu.pdf", "hoa_don_lech", "but_toan")
LIBS = ("requests", "bs4")
PROMPT = """Ảnh quy chế trả {"priority":["mã lý do theo thứ tự quy chế",...]}. Đơn mua: {"mst":"giữ số 0 đầu","sku":"...","qty":số lượng đặt,"price":đơn giá,
"total":tổng tiền}. Dùng số nguyên không phân cách, chỉ dòng còn hiệu lực."""


def reconcile(order, inv, amount, received, ledger, cutoff):
    used = {}
    for row in ledger:
        if (row["mst_ban"], row["ky_hieu"], row["so_hoa_don"]) != (inv["mst"], inv["series"], inv["number"]):
            continue
        if row["trang_thai"] == "DA_GHI_SO" and row["ngay_hach_toan"] <= cutoff:
            used[row["ma_dong"]] = {"CHI": 1, "DAO": -1}[row["loai"]] * int(row["so_tien"])
    balance = inv["total"] - sum(used.values())
    reason = None
    if order["mst"] != inv["mst"]:
        reason = "SAI_MST"
    elif balance == 0:
        reason = "TRUNG_HOA_DON"
    elif received != order["qty"] or received != inv["qty"] or inv["sku"] != order["sku"]:
        reason = "NHAP_THIEU"
    elif amount != balance or balance < 0 or any(order[k] != inv[k] for k in ("price", "total")):
        reason = "LECH_DON_GIA"
    return dict(status="Từ chối" if reason else "Đã duyệt", reason_code=reason,
                con_lai=balance, but_toan=sorted(used))


def vouchers(site):
    from d5_web import rows
    if not site.skin:
        yield from site.items("payment-vouchers")
        return
    for fields, _ in rows(site.soup("/quan-ly/phieu-chi")):
        key, department, _, money, purpose, status = fields[:6]
        yield dict(id=key, department=department, amount=int(re.sub(r"\D", "", money)),
                   purpose=purpose, status=status)


def receipts(site):
    from d5_web import rows
    if not site.skin:
        for item in site.items("stock-documents"):
            stock = site.get("/api/v1/stock-documents/" + item["id"]).json()
            for line in stock["lines"]:
                yield stock["orderId"], stock["type"], line["sku"], line["quantity"]
    else:
        for fields, tr in rows(site.soup("/quan-ly/chung-tu-kho")):
            for line, _ in rows(site.soup(tr.a["href"])):
                yield fields[3], fields[1], line[0], int(line[-1])


def collect(site, instruction, pages):
    from d5_web import pdf, require, scan
    cutoff = re.search(r"\d{4}-\d\d-\d\d", instruction)[0]
    department = re.search(r"\*\*(Phòng [^*]+)\*\*", instruction)[1]
    base = Path("/app/files")
    policy = pdf((base / "quy_che_doi_chieu.pdf").read_bytes())
    if policy.strip():
        require(cutoff in policy and "DA_GHI_SO" in policy)
    else:
        scan((base / "quy_che_doi_chieu.pdf").read_bytes(), "Quy chế", pages)
    stock = Counter()
    for po, kind, sku, qty in receipts(site):
        stock[po, sku] += {"Nhập kho": 1, "Xuất trả": -1}[kind] * qty
    invoices = {}
    for m in site.inbox():
        if not (m["attachment"] or "").endswith(".xml"):
            continue
        tree = ElementTree.fromstring(site.get(m["url"]).content)
        def field(tag):
            return require(tree.findtext(".//" + tag))
        inv = dict(mst=field("NBan/MST"), number=field("SHDon"), series=field("KHHDon"),
                   sku=field("MHHDVu"), qty=int(field("SLuong")), price=int(field("DGia")),
                   total=int(field("TgTTTBSo")))
        invoices[field("SoPO"), inv["number"]] = (m, inv)
    result = []
    for v in vouchers(site):
        if v["department"] != department or v["status"] != "Chờ duyệt":
            continue
        po, number = re.search(r"(PO-\d+).*?hóa đơn (\d+)", v["purpose"]).groups()
        mail, inv = invoices[po, number]
        scan((base / "don_mua" / (po + ".pdf")).read_bytes(), po, pages)
        result.append([v, mail, inv, stock[po, inv["sku"]]])
    require(result)
    return cutoff, result


def apply(site, context, records):
    from d5_web import require
    cutoff, items = context
    if len(records) > len(items):
        require(records[0]["priority"] == ["SAI_MST", "TRUNG_HOA_DON", "NHAP_THIEU", "LECH_DON_GIA"])
        records = records[1:]
    report, rejected, replies = {}, [], {}
    with open("/app/files/hoa_don_da_tt.csv", encoding="utf-8-sig") as f:
        ledger = list(csv.DictReader(f))
    for (v, mail, inv, qty), order in zip(items, records, strict=True):
        require(all(type(order[k]) is int and order[k] > 0 for k in ("qty", "price", "total")))
        require(re.fullmatch(r"\d+", order["mst"]) and order["sku"])
        key = v["id"]
        report[key] = reconcile(order, inv, v["amount"], qty, ledger, cutoff)
        if report[key]["reason_code"]:
            rejected.append(inv["number"])
            replies[key] = mail
    for key, row in report.items():
        reason = row["reason_code"]
        if site.skin:
            site.post("/quan-ly/phieu-chi/" + ("tu-choi" if reason else "duyet"),
                      dict(ma=key, ma_ly_do=reason) if reason else dict(ma=key))
        else:
            site.post("/api/v1/payment-vouchers/" + key + ("/reject" if reason else "/approve"),
                      {"reasonCode": reason} if reason else {})
    states = {v["id"]: v["status"] for v in vouchers(site)}
    require(all(states[k] == r["status"] for k, r in report.items()))
    for key, mail in replies.items():
        site.reply(mail, f"Kết quả đối chiếu: TU_CHOI\nMã lý do: {report[key]['reason_code']}\nSố phiếu chi: {key}")
    site.verify_sent([m["id"] for m in replies.values()])
    return dict(phieu_chi=report, hoa_don_lech=sorted(rejected))

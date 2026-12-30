"""Reconcile a blind count against the warehouse balance at closing time."""
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import re

if __package__:
    from .warehouse import number, pdf, rows
else:
    from warehouse import number, pdf, rows

PROMPT = """Chép biên bản kiểm kê ảnh thành JSON {"rows":[[STT,"mã hàng",số đếm,"ghi chú"],...]}.
Chép đủ từng dòng, giữ dấu gạch nối, ghép mã xuống dòng, ghi rõ hàng giữ hộ. Chỉ JSON."""


def inputs(text):
    m = re.search(r"Cuối ngày (\d+/\d+/\d+).*?\((KHO-[\w-]+)\).*?kiểm kê số ([\w-]+).*?"
                  r"(/app/files/bien_ban_kiem_ke/[\w-]+\.(?:pdf|png))", text)
    if m and all(word in text for word in ("quy_che_kiem_ke.pdf", "dieu_chinh", "phan_loai")):
        return m.groups()


def pdf_rows(text):
    return [[int(i), sku, int(q), ""] for i, sku, q in re.findall(
        r"(?m)^(\d+) ([A-Z0-9-]+) .+? (\d+)$", re.sub(r"- +(?=[A-Z0-9])", "-", text))]


def reconcile(records, stock, movements, prior, policy, extended):
    rates = {name.strip(): Decimal(rate.replace(",", ".")) for name, rate in
             re.findall(r"(?m)^([^\n%]+?) +([\d,]+)% *$", policy)}
    if not rates or not records or "TRONG_DINH_MUC" not in policy or "CHO_XU_LY" not in policy:
        raise ValueError("Missing stocktake data")
    counts, rejected = Counter(), []
    for n, (index, sku, qty, note) in enumerate(records, 1):
        if int(index) != n or int(qty) < 0:
            raise ValueError("Invalid row")
        reason = None
        if sku not in stock:
            reason = "KHONG_THUOC_KHO"
        elif "giữ hộ" in note.casefold():
            reason = "HANG_GIU_HO"
        if reason:
            if not extended or reason not in policy:
                raise ValueError("Unknown count row")
            rejected.append({"dong": n, "ma_ly_do": reason})
        else:
            counts[sku] += int(qty)
    adjustments, value = [], 0
    for sku, counted in counts.items():
        current, group, cost = stock[sku]
        book = current - movements.get(sku, 0) - prior.get(sku, 0)
        delta = counted - book
        if delta:
            allowed = int(book * rates.get(group, Decimal(0)) / 100)
            kind = "TRONG_DINH_MUC" if 0 < -delta <= allowed else "CHO_XU_LY"
            adjustments.append(dict(ma_hang=sku, so_luong=delta, phan_loai=kind))
            value += delta * cost
    answer = {"dieu_chinh": adjustments}
    if extended:
        answer.update(loai_khoi_bien_ban=rejected, tong_gia_tri_chenh_lech=value)
    return answer


def inventory(shop, wh):
    paths = {"/": f"/api/v1/inventory?warehouse={wh}", "/admin": "/admin/kho",
             "/erp": f"/erp?m=ton-kho&kho={wh}", "/quan-ly": f"/quan-ly/ton-kho?ma_kho={wh}"}
    stock = {}
    for page in shop.pages(paths[shop.entry]):
        if shop.entry == "/":
            if page["warehouseId"] == wh:
                stock[page["sku"]] = (int(page["quantity"]), page["category"], int(page.get("unitCost") or 0))
            continue
        for table in page.select("table"):
            if shop.entry == "/admin" and table.find_previous("h2").text.split()[0] != wh:
                continue
            for row in rows(table):
                if shop.entry != "/admin" and row[0].split()[0] != wh:
                    continue
                i = {"/admin": 0, "/erp": 2, "/quan-ly": 1}[shop.entry]
                stock[row[i]] = (number(row[i+4]), row[i+3], number(row[i+5]) if len(row) > i+5 else 0)
    if not stock:
        raise ValueError("Warehouse unavailable")
    return stock


def ledger(shop, wh, cutoff, ref):
    start = (cutoff + timedelta(days=1)).isoformat()
    paths = {"/": f"/api/v1/stock-documents?warehouse={wh}&from={start}",
             "/admin": f"/admin/kho/phieu?kho={wh}&tu={start}",
             "/erp": f"/erp?m=kho&kho={wh}&tu={start}",
             "/quan-ly": f"/quan-ly/chung-tu-kho?ma_kho={wh}&tu_ngay={start}"}
    movements, prior = Counter(), Counter()
    for page in shop.pages(paths[shop.entry]):
        if shop.entry == "/":
            docs = [(page["type"], page["warehouseId"], page.get("countRef"), page["date"][:10],
                     "/api/v1/stock-documents/" + page["id"])]
        else:
            docs = []
            for tr in page.select("table tr"):
                cells = [c.get_text(strip=True) for c in tr.select("td")]
                if len(cells) < 7:
                    continue
                stamp = cells[6].replace(".", "/")
                if "/" in stamp:
                    stamp = datetime.strptime(stamp, "%d/%m/%Y").date().isoformat()
                docs.append((cells[1], cells[2].split()[0], cells[5], stamp, tr.a["href"]))
        for kind, warehouse, count_ref, stamp, href in docs:
            if warehouse != wh or date.fromisoformat(stamp) <= cutoff:
                continue
            if count_ref != ref and kind not in ("Nhập kho", "Xuất kho"):
                continue
            detail = shop.get(href)
            if shop.entry == "/":
                lines = [(line["sku"], int(line["quantity"])) for line in detail["lines"]]
            else:
                lines = [(row[0], number(row[3])) for row in rows(detail.table)]
            if not lines:
                raise ValueError("Missing stock lines")
            for sku, qty in lines:
                if count_ref == ref:
                    prior[sku] += qty
                else:
                    movements[sku] += qty if kind == "Nhập kho" else -qty
    return movements, prior


def prepare(shop, instruction, vision):
    stamp, wh, ref, path = inputs(instruction)
    closing = datetime.strptime(stamp, "%d/%m/%Y").date()
    records = vision["rows"] if path.endswith(".png") else pdf_rows(pdf(path))
    rules = pdf(Path("/app/files/quy_che_kiem_ke.pdf"))
    stock = inventory(shop, wh)
    moves, prior = ledger(shop, wh, closing, ref)
    answer = reconcile(records, stock, moves, prior, rules, "loai_khoi_bien_ban" in instruction)
    target = {r["ma_hang"]: r["so_luong"] for r in answer["dieu_chinh"]}
    if any(target.get(k) != v for k, v in prior.items()):
        raise ValueError("Conflicting existing adjustment")
    return dict(warehouse=wh, ref=ref, cutoff=closing.isoformat(), answer=answer, target=target,
                expected={k: v[0] + target.get(k, 0) - prior[k] for k, v in stock.items()})


def commit(shop, plan):
    wh, ref, target = plan["warehouse"], plan["ref"], plan["target"]
    cutoff = date.fromisoformat(plan["cutoff"])
    _, prior = ledger(shop, wh, cutoff, ref)
    fields = {"m": "ton-kho", "MOI[SO_BB]": ref}
    for sku, qty in target.items():
        if sku in prior:
            if prior[sku] != qty:
                raise RuntimeError("Conflicting adjustment")
            continue
        if shop.entry == "/erp":
            fields[f"DC[{wh}/{sku}]"] = str(qty)
        elif shop.entry == "/admin":
            shop.post("/admin/kho/kiem-ke", dict(warehouse_id=wh, sku=sku, qty=qty, count_ref=ref))
        elif shop.entry == "/quan-ly":
            shop.post("/quan-ly/chung-tu-kho/dieu-chinh-kiem-ke",
                      dict(ma_kho=wh, ma_hang=sku, so_luong=qty, so_bien_ban=ref))
        else:
            shop.post("/api/v1/inventory/adjustments",
                      dict(warehouseId=wh, sku=sku, quantity=str(qty), countRef=ref, note=""))
    if len(fields) > 2:
        shop.post("/erp", fields)
    if {k: v[0] for k, v in inventory(shop, wh).items()} != plan["expected"]:
        raise RuntimeError("Inventory mismatch")
    if dict(ledger(shop, wh, cutoff, ref)[1]) != target:
        raise RuntimeError("Adjustment document mismatch")

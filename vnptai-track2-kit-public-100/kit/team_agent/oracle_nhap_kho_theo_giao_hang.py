"""Receive delivery notes against outstanding purchase-order quantities."""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import re

if __package__:
    from .warehouse import number, pdf, rows
else:
    from warehouse import number, pdf, rows

PROMPT = """Chép mỗi ảnh phiếu giao thành một phần tử JSON theo thứ tự ảnh.
{"notes":[{"ref":"số phiếu giao nguyên văn","vendor":"tên công ty bên giao","tax":"MST bên giao",
"final":false,"lines":[["số đơn mua DMH-...","mã hàng",thực nhận,hỏng], ...]}]}
Chép đủ tất cả các dòng. Dùng cột viết tay Thực nhận và Hỏng (ô Hỏng trống là 0), không lấy
cột Số lượng giao in sẵn. Nếu gộp nhiều đơn, ghi đúng đơn cho từng dòng. Giữ số 0 đầu mã.
final=true chỉ khi bên bán ghi giao lần cuối và không giao tiếp. Chỉ JSON."""
INVALID = "DON_MUA_KHONG_HOP_LE"


def inputs(text):
    m = re.search(r"nhận (\d+) phiếu giao hàng.*?bản (PDF|chụp)", text)
    if not m or not all(k in text for k in ("/app/files/phieu_giao/", "quy_trinh_nhap_kho.pdf",
                                             "chenh_lech", "tu_choi")):
        return None
    return int(m[1]), m[2] == "chụp"


def parse_pdf(text):
    vendor, tax = re.search(r"Bên giao: (.+?) · Mã số thuế: (\d+)", text).groups()
    order = re.search(r"đơn đặt hàng số: (DMH-\d+)", text)[1]
    lines = re.findall(r"(?m)^(\d+) ([\w.-]+) .+? (\d+)$", text)
    if not lines or [int(r[0]) for r in lines] != list(range(1, len(lines)+1)):
        raise ValueError("Incomplete delivery table")
    return dict(ref=re.search(r"Số: (\S+)", text)[1], vendor=vendor, tax=tax, final=False,
                lines=[[order, sku, int(q), 0] for _, sku, q in lines])


def read_order(shop, code):
    if not re.fullmatch(r"DMH-\d+", code):
        raise ValueError("Invalid purchase order identifier")
    path = {"/": "/api/v1/purchase-orders/", "/erp": "/erp?m=don-mua&id=",
            "/admin": "/admin/don-mua/", "/quan-ly": "/quan-ly/don-mua/xem?ma="}[shop.entry]
    page = shop.get(path + code, optional=True)
    if page is None:
        return None
    if shop.entry == "/":
        if page["id"] != code:
            raise ValueError("Order mismatch")
        return dict(status=page["status"], warehouse=page["warehouseId"], vendor=page["supplierName"],
                    tax=page["supplierTaxCode"], receipts=[r["deliveryNote"] for r in page["receipts"]
                                                           if not r.get("reversedBy")],
                    lines={r["sku"]: [int(r["ordered"]), int(r["received"]), int(r["unitPrice"])]
                           for r in page["lines"]})
    text = page.get_text(" ", strip=True)
    if not page.h1 or code not in page.h1.text:
        raise ValueError("Unexpected order page")
    full_text = text
    text = text.split("Ngày đặt", 1)[0]
    text = "Nhà cung cấp" + text.rsplit("Nhà cung cấp", 1)[1]
    vendor, tax, warehouse = re.search(
        r"Nhà cung cấp:? (?:NCC-\d+ - )?(.+?)(?: \(NCC-\d+\))?(?: ·)? Mã số thuế:? (\d+) "
        r"Kho nhận:? .*?(KHO-[\w-]+)", text).groups()
    if shop.entry == "/erp":
        label = page.find(attrs={"name": f"TT[{code}]"}) or page.select_one(".tt-ma[title]")
        status = label["title"]
    else:
        status = re.search(r"(?:Trạng thái|Tình trạng): (Chờ giao|Nhận một phần|Đã nhận đủ|Đã đóng|Đã hủy)", full_text)[1]
    lines, receipts = {}, []
    for table in page.select("table"):
        headers = [th.get_text(strip=True) for th in table.select("th")]
        if "Đơn giá" in headers:
            for r in rows(table):
                lines[r[0]] = [number(r[3]), number(r[4]), number(r[6])]
        elif any("giao" in h.casefold() or "số pg" in h.casefold() for h in headers):
            if len(headers) >= 6 and "Kho" in headers:
                receipts.extend(r[3] for r in rows(table) if len(r) >= 6 and not r[-1])
    if not lines:
        raise ValueError("No order lines")
    return dict(status=status, warehouse=warehouse, vendor=vendor, tax=tax, lines=lines, receipts=receipts)


def solve(notes, orders, rules, include_total):
    orders = deepcopy(orders)
    answer = {"chenh_lech": [], "tu_choi": []}
    operations, seen = [], set()
    total = 0
    for note in notes:
        ref = note["ref"]
        if not ref or ref in seen or not note["lines"] or type(note["final"]) is not bool:
            raise ValueError("Incomplete or duplicate delivery")
        seen.add(ref)
        groups = defaultdict(dict)
        for code, sku, actual, broken in note["lines"]:
            if sku in groups[code] or not 0 <= broken <= actual:
                raise ValueError("Invalid delivery quantities")
            groups[code][sku] = (actual, broken)
        reason = None
        if any(not orders[c] or orders[c]["status"] in ("Đã hủy", "Đã đóng") for c in groups):
            reason = INVALID
        elif "SAI_NCC" in rules and any((orders[c]["vendor"], orders[c]["tax"]) !=
                                         (note["vendor"], note["tax"]) for c in groups):
            reason = "SAI_NCC"
        if reason:
            answer["tu_choi"].append(dict(phieu_giao=ref, ma_ly_do=reason))
            continue
        for code, items in groups.items():
            order = orders[code]
            if ref in order["receipts"]:
                raise ValueError("Delivery already posted without a local checkpoint")
            before = {k: r[1] for k, r in order["lines"].items()}
            accepted = {}
            for sku, (actual, broken) in items.items():
                ordered, received, price = order["lines"][sku]
                remaining = ordered - received
                if remaining < 0:
                    raise ValueError("Invalid order balance")
                good = actual - broken
                qty = min(good, remaining)
                if qty:
                    accepted[sku] = qty
                    total += qty * price
                    order["lines"][sku][1] += qty
                for kind, count in (("HONG", broken), ("GIAO_THUA", good-qty), ("GIAO_THIEU", remaining-qty)):
                    if count:
                        if kind not in rules:
                            raise ValueError("Unknown discrepancy policy")
                        answer["chenh_lech"].append(dict(phieu_giao=ref, ma_hang=sku, loai=kind, so_luong=count))
            close = "Đóng đơn mua." in rules and note["final"] and any(
                r[0] > r[1] for r in order["lines"].values())
            if close:
                order["status"] = "Đã đóng"
            operations.append(dict(code=code, ref=ref, warehouse=order["warehouse"], before=before,
                                   quantities=accepted, close=close))
    if include_total:
        answer["tong_gia_tri_nhap"] = total
    return dict(answer=answer, operations=operations)


def prepare(shop, instruction, vision):
    count, scanned = inputs(instruction)
    rules = pdf("/app/files/quy_trinh_nhap_kho.pdf")
    if INVALID not in rules or "GIAO_THUA" not in rules or "GIAO_THIEU" not in rules:
        raise ValueError("Unsupported receipt policy")
    notes = vision["notes"] if scanned else [
        parse_pdf(pdf(path)) for path in sorted(Path("/app/files/phieu_giao").glob("*.pdf"))]
    if len(notes) != count:
        raise ValueError("Missing delivery notes")
    codes = {line[0] for note in notes for line in note["lines"]}
    orders = {code: read_order(shop, code) for code in codes}
    return solve(notes, orders, rules, "tong_gia_tri_nhap" in instruction)


def submit(shop, op, close):
    code, ref, wh, quantities = (op[k] for k in ("code", "ref", "warehouse", "quantities"))
    reason = "Bên bán giao lần cuối, không giao tiếp phần còn thiếu theo " + ref
    if shop.entry == "/":
        base = "/api/v1/purchase-orders/" + code
        if close:
            shop.post(base + "/close", dict(reason=reason))
        else:
            shop.post(base + "/receipts", dict(deliveryNote=ref, warehouseId=wh, note="",
                                               lines=[dict(sku=k, quantity=str(v)) for k, v in quantities.items()]))
    elif shop.entry == "/erp":
        data = {f"TT[{code}]": "DO", f"LYDO[{code}]": reason} if close else {
            "MOI[SO_PG]": ref, "MOI[KHO]": wh, **{f"NHAP[{k}]": v for k, v in quantities.items()}}
        shop.post("/erp", {"m": "don-mua", "id": code, **data})
    elif shop.entry == "/admin":
        data = dict(reason=reason) if close else dict(delivery_ref=ref, warehouse_id=wh,
                                                      **{"qty_" + k: v for k, v in quantities.items()})
        shop.post("/admin/don-mua/" + code + ("/dong" if close else "/nhap-kho"), data)
    else:
        data = dict(ly_do_dong=reason) if close else dict(so_phieu_giao=ref, kho_nhap=wh,
                                                        **{"nhap_" + k: v for k, v in quantities.items()})
        shop.post("/quan-ly/don-mua/" + ("dong" if close else "nhap-kho"), {"ma": code, **data})


def commit(shop, plan):
    for op in plan["operations"]:
        code, ref = op["code"], op["ref"]
        order = read_order(shop, code)
        expected = {k: v + op["quantities"].get(k, 0) for k, v in op["before"].items()}
        if order["warehouse"] != op["warehouse"]:
            raise RuntimeError("Receiving warehouse changed")
        if op["quantities"] and ref not in order["receipts"]:
            if {k: r[1] for k, r in order["lines"].items()} != op["before"]:
                raise RuntimeError("Order changed before receipt")
            submit(shop, op, False)
            order = read_order(shop, code)
        if ({k: r[1] for k, r in order["lines"].items()} != expected
                or (op["quantities"] and order["receipts"].count(ref) != 1)):
            raise RuntimeError("Receipt verification failed")
        if op["close"] and order["status"] != "Đã đóng":
            submit(shop, op, True)
            if read_order(shop, code)["status"] != "Đã đóng":
                raise RuntimeError("Closing order failed")

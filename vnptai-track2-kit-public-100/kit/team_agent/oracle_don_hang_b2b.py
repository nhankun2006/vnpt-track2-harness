"""Resolve mail revisions, per-warehouse backlog and effective B2B prices."""
from collections import Counter, defaultdict
import csv
from datetime import datetime
import re

FAMILY = "d5.don-hang-b2b"
MARKERS = ("gia_lech", "khong_nhan", "bang_gia.xlsx")
LIBS = ("PIL", "requests", "bs4", "openpyxl")
PROMPT = """Mỗi ảnh là một tài liệu (có thể gồm nhiều trang). Dùng đúng một trong các dạng:
Cập nhật nhóm giá {"groups":{"KH-...":"Đại lý hoặc Dự án hoặc Lẻ"}} chỉ dòng ✓.
Phiếu giá {"sku":"...", "dealer":giá đại lý, "project":giá dự án} chỉ bảng hiện hành.
Phiếu kho {"sku":"...", "sell":true} hoặc false nếu ngừng bán.
Đơn đặt hàng {"lines":[["SKU",số lượng,đơn giá khách ghi hoặc null],...]}. Số nguyên đồng không dấu."""


def remaining(original, changes, shipments, order, day):
    history = defaultdict(list)
    for sku, qty in original.items():
        history[sku, "TRU_SO"].append(qty)
    for line in sorted(changes, key=lambda r: int(r["lan"])):
        if line["hieu_luc"] > day or line["duyet"] == "DU_THAO":
            continue
        key = line["sku"], line["kho"]
        stack = history[key]
        if line["duyet"] == "DA_CHOT":
            stack.append(int(line["so_luong_chot"]))
        elif line["duyet"] == "HUY_DIEU_CHINH" and len(stack) > int(key[1] == "TRU_SO" and key[0] in original):
            stack.pop()
    sent = Counter()
    for ref, sku, wh, state, date, qty in shipments:
        if ref == order and state == "DA_NHAN" and date <= day:
            sent[sku, wh] += qty
    result = Counter()
    for key, stack in history.items():
        if stack:
            result[key[0]] += max(0, stack[-1] - sent[key])
    return +result


def collect(site, instruction, pages):
    import openpyxl
    from d5_web import require, scan
    day = datetime.strptime(re.search(r"\d\d/\d\d/\d{4}", instruction)[0], "%d/%m/%Y").date().isoformat()
    wb = openpyxl.load_workbook("/app/files/bang_gia.xlsx", data_only=True)
    catalog = {sku: dict(name=name, sell=status == "Đang bán", prices={"Lẻ": retail, "Đại lý": dealer, "Dự án": proj})
               for sku, name, unit, retail, dealer, proj, status in list(wb["Bảng giá hiện hành"].values)[3:] if sku}
    customers = {email: [key, group] for key, _, email, group in list(wb["Khách hàng"].values)[1:]}
    deliveries = list(wb["Sổ giao hàng"].values)[1:] if "Sổ giao hàng" in wb else []
    mails = sorted((m for m in site.inbox() if m["receivedAt"].startswith(day)), key=lambda m: m["receivedAt"])
    for m in mails:
        if m["attachment"]:
            data = site.get(m["url"]).content
            if m["attachment"].endswith(".csv"):
                m["changes"] = list(csv.DictReader(data.decode("utf-8-sig").splitlines()))
            else:
                m["index"] = len(pages)
                scan(data, m["attachment"], pages, checked=True)
    require(mails)
    return day, catalog, customers, deliveries, mails, "Tổng cộng:" in instruction


def canonical(catalog, sku):
    if sku in catalog:
        return sku
    matches = [key for key, item in catalog.items()
               if item["name"].casefold() == str(sku).strip().casefold()]
    if len(matches) == 1:
        return matches[0]
    raise KeyError(sku)


def plan(context, records):
    day, catalog, customers, deliveries, mails, reply = context
    orders = {}
    for m in mails:
        row = records[m["index"]] if "index" in m else {}
        email = m["from"]
        if email not in customers:
            if "index" not in m:
                continue
            if "groups" in row:
                for customer in customers.values():
                    customer[1] = row["groups"].get(customer[0], customer[1])
            elif "sell" in row and type(row["sell"]) is bool:
                catalog[canonical(catalog, row["sku"])]["sell"] = row["sell"]
            else:
                catalog[canonical(catalog, row["sku"])]["prices"].update(
                    {"Đại lý": row["dealer"], "Dự án": row["project"]})
            continue
        body = m["body"]
        lines = [[canonical(catalog, sku), qty, suggested] for sku, qty, suggested in row.get("lines", [])]
        for qty, name in re.findall(r"(?m)^-\s*(\d+)\s+\S+\s+(.+)$", body):
            lines.append([canonical(catalog, name.strip()), int(qty), None])
        if lines:
            orders[email] = dict(lines=lines, changes=[], ref=(m["attachment"] or "").split(".")[0],
                                 quote="chưa chốt" in body or "chưa đặt" in body)
        if email in orders:
            order = orders[email]
            if "changes" in m:
                if order["ref"] not in body:
                    raise ValueError("Unmatched annex")
                order["changes"].extend(m["changes"])
            if "tạm hoãn" in body or "chưa chốt" in body:
                order["quote"] = True
            order["mail"] = m
    mismatch, blocked, jobs = set(), set(), []
    for email, order in orders.items():
        customer, group = customers[email]
        quantities = Counter()
        for sku, qty, suggested in order["lines"]:
            price = catalog[sku]["prices"][group]
            if suggested is not None and suggested != price:
                mismatch.add(sku)
            quantities[sku] += qty
        pending = remaining(quantities, order["changes"], deliveries, order["ref"], day)
        lines = {}
        for sku, qty in pending.items():
            if not catalog[sku]["sell"]:
                blocked.add(sku)
            else:
                lines[sku] = (qty, catalog[sku]["prices"][group])
        total = sum(q * price for q, price in lines.values())
        jobs.append((customer, {} if order["quote"] else lines, order["mail"] if reply else None, total))
    return jobs, dict(gia_lech=sorted(mismatch), khong_nhan=sorted(blocked))


def create(site, customer, lines):
    from d5_web import require, rows
    if not site.skin:
        key = site.post("/api/v1/orders", {"customerId": customer, "note": ""}).json()["id"]
        url = "/api/v1/orders/" + key
        for sku, (qty, price) in lines.items():
            site.post(url + "/lines", dict(sku=sku, quantity=qty, unitPrice=price))
        actual = {r["sku"]: (r["quantity"], r["unitPrice"]) for r in site.get(url).json()["lines"]}
        require(actual == lines)
    else:
        response = site.post("/admin/orders/new", {"customer_id": customer, "note": ""})
        url = response.headers["Location"]
        doc = site.soup(url)
        form = require(doc.select_one("form:has(input[name=sku])"))
        for sku, (qty, price) in lines.items():
            site.post(form["action"], dict(sku=sku, qty=qty, price=price))
        actual = {fields[0]: (int(fields[3]), int(re.sub(r"\D", "", fields[2])))
                  for fields, _ in rows(site.soup(url)) if fields[0] in lines}
        require(actual == lines)


def apply(site, context, records):
    from d5_web import require
    jobs, answer = plan(context, records)
    require(jobs and len({j[0] for j in jobs}) == len(jobs))
    sent = []
    for customer, lines, mail, total in jobs:
        if lines:
            create(site, customer, lines)
        if mail:
            site.reply(mail, f"Tổng cộng: {total} đ")
            sent.append(mail["id"])
    if sent:
        site.verify_sent(sent)
    return answer

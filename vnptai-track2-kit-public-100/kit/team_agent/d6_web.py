"""Business UI adapters and policy calculations for D6."""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

if __package__:
    from .d5_web import Site, pdf, rows, require
else:
    from d5_web import Site, pdf, rows, require


def text(doc):
    return " ".join(doc.get_text(" ", strip=True).split())


def find(pattern, string):
    return require(re.search(pattern, string), "Missing field " + pattern)[1]


def number(value):
    return int(re.sub(r"\D", "", value))


def date(value):
    return datetime.strptime(value, "%Y-%m-%d" if "-" in value else
                             "%d.%m.%Y" if "." in value else "%d/%m/%Y").date()


def elapsed(start, end, policy, weekdays):
    holidays = {date(s) for s in re.findall(r"\d{2}/\d{2}/\d{4}", policy)}
    days = (end-start).days
    require(days >= 0, "Reversed dates")
    if "ngày làm việc" not in policy:
        return days + int("tính cả ngày giao" in policy)
    return sum(d.weekday() < weekdays and d not in holidays
               for d in (start + timedelta(days=i+1) for i in range(days)))


def document(name):
    return " ".join(pdf((Path("/app/files") / name).read_bytes()).split())


def filing_deadline(end, policy):
    remaining = int(find(r"chậm nhất (\d+) ngày", policy))
    if "ngày làm việc" not in policy:
        return end + timedelta(days=remaining)
    holidays = {date(s) for s in re.findall(r"\d{2}/\d{2}/\d{4}", policy)}
    # Stop on the last working day. A weekend immediately after it is already late.
    while remaining:
        end += timedelta(days=1)
        if end.weekday() < 5 and end not in holidays:
            remaining -= 1
    return end


def expense(policy, orders, title, city, dates, receipt):
    start, end, submitted = map(date, dates)
    if submitted > filing_deadline(end, policy):
        return "QUA_HAN_NOP"
    if orders is not None:
        decision = re.search(r"(\d+/QĐ-HB)", receipt)
        if not decision or decision[1] not in orders:
            return "THIEU_QUYET_DINH"
    zone = int(city not in find(r"Vùng A gồm: (.*?)\. Các địa", policy).split(", "))
    rates = list(map(number, re.findall(r"\b\d{1,3}(?:\.\d{3})+\b", policy)))
    require(len(rates) == 6 and title in ("Trưởng phòng", "Phó trưởng phòng", "Chuyên viên", "Nhân viên"),
            "Unknown expense rates/title")
    limit = rates[(2 if "phòng" in title else 4) + zone]
    nights = (end-start).days
    total = (nights + 1) * rates[zone]
    lines = re.split(r"(?m)^\s*\d+ +(?=Phụ cấp|Tiền thuê|Vé đi lại|Taxi)", receipt)
    require(len(lines) == 5, "Check expense lines")
    for line in lines[2:]:
        line = line.split("Tổng đề nghị")[0]
        amount = number(re.findall(r"\d{1,3}(?:\.\d{3})+", line)[-1])
        if "Hóa đơn" in line or "Vé điện tử" in line:
            total += min(amount, nights * limit) if line.startswith("Tiền thuê") else amount
    return total


def pending_claims(site, department):
    if not site.skin:
        for item in site.items("expense-claims"):
            if item["status"] != "Chờ duyệt":
                continue
            key = item["id"]
            path = "/api/v1/expense-claims/" + key
            c = site.get(path).json()
            if c["department"] == department:
                yield key, path, c["employeeTitle"], c["destination"], (
                    c["tripFrom"], c["tripTo"], c["submittedOn"]), "/api/v1/attachments/" + c["attachment"]
        return
    first = site.soup({"admin": "/admin/chung-tu", "erp": "/erp?m=cong-tac",
                       "quan-ly": "/quan-ly/thanh-toan"}[site.skin])
    pages = [a["href"] for a in first.select(".trang a[href]")]
    for page in [None, *pages]:
        for r, tr in rows(site.soup(page) if page else first):
            if r[7] != "Chờ duyệt" and not tr.select_one('select[title="Chờ duyệt"]'):
                continue
            path = tr.a["href"]
            doc = site.soup(path)
            fields = text(doc)
            if site.skin == "erp":
                data = {a.text: b.text for a, b in zip(doc.select("dt"), doc.select("dd"))}
                dept, title = data["Bộ phận"], data["Chức danh"]
            else:
                dept = find(r"Bộ phận: (.+?) Nơi công tác", fields)
                title = find(r"Chức danh: (.+?) ·", fields)
            if dept == department:
                yield r[0], path, title, r[2], r[3:6], doc.select_one('a[href*=".pdf"]')["href"]


def expenses(site, instruction, policy, commit):
    dept = find(r"chờ duyệt của (Phòng [^*]+)", instruction)
    orders = None
    if "THIEU_QUYET_DINH" in policy:
        orders = set(re.findall(r"\d+/QĐ-HB", document("danh_sach_quyet_dinh_cu_di.pdf")))
        require(orders, "Missing decisions")
    plan = {}
    for key, path, title, city, dates, attachment in pending_claims(site, dept):
        receipt = pdf(site.get(attachment).content)
        require(key in receipt and key not in plan, "Wrong or duplicate receipt")
        result = expense(policy, orders, title, city, dates, receipt)
        plan[key] = path, result
        print(key, title, city, dates, result)
    require(plan, "No pending claims")
    total, rejected = 0, {}
    for key, (path, value) in plan.items():
        reject = isinstance(value, str)
        if reject:
            rejected[key] = value
        else:
            total += value
        if not commit:
            continue
        action = "/tu-choi" if reject else "/duyet"
        if not site.skin:
            field = "reasonCode" if reject else "approvedAmount"
            site.post(path + ("/reject" if reject else "/approve"), {field: value})
            require(site.get(path).json()[field] == value, key)
            continue
        if site.skin == "erp":
            site.post("/erp", {"m": "cong-tac", "id": key, f"TT[{key}]": "TC" if reject else "DD",
                               ("LD" if reject else "SODUYET") + f"[{key}]": value})
        elif site.skin == "admin":
            site.post(path + action, {"reason_code" if reject else "approved_amount": value})
        else:
            site.post("/quan-ly/thanh-toan" + action, {"ma": key, "ma_ly_do" if reject else "so_tien_duyet": value})
        doc = site.soup(path)
        if site.skin == "erp":
            saved = list(rows(doc.select("table")[-1]))[0][0]
            require(saved[0] == ("TC" if reject else "DD") and
                    (saved[2] if reject else number(saved[1])) == value, key)
        else:
            saved = text(doc)
            require(("Từ chối" if reject else "Đã duyệt") in saved and
                    (value in saved if reject else str(value) in re.sub(r"[.,]", "", saved)), key)
    return {"tong_duyet": total, "tu_choi": rejected}


def run(instruction, commit=True):
    site = Site(instruction)
    if site.base == "http://erp.local:8080":
        answer = expenses(site, instruction, document("quy_che_cong_tac_phi.pdf"), commit)
    else:
        answer = shop(site, instruction, commit)
    if commit:
        path = Path("/app/output/answer.json")
        path.write_text(json.dumps(answer, ensure_ascii=False))
        require(json.loads(path.read_text()) == answer, "Invalid answer")
    print("D6 verified", answer)


def ticket(site, key):
    path = {"admin": "/admin/tickets/", "quan-ly": "/quan-ly/ho-tro/xem?ma=",
            "erp": "/erp?m=ho-tro&id="}[site.skin] + key
    doc = site.soup(path)
    require(key in doc.h1.text, "Ticket mismatch")
    link = doc.select_one('a[href*="DH-"]')
    content = text(doc.blockquote or doc.select_one(".noi-dung"))
    order = link.text
    require(re.fullmatch(r"DH-\d+", order) and not set(re.findall(r"DH-\d+", content)) - {order},
            "Ambiguous order")
    return content, text(doc), order, link["href"]


def discount(ordered, start, end, uses, limit, goods, minimum, existing, stack, kind, rate, cap, shipping):
    if ordered < start:
        return "CHUA_HIEU_LUC"
    if ordered > end:
        return "HET_HAN"
    if limit and uses >= limit:
        return "HET_LUOT"
    if not goods:
        return "NHOM_LOAI_TRU"
    if goods < minimum:
        return "DUOI_TOI_THIEU"
    if existing and not stack:
        return "KHONG_CONG_DON"
    if kind == "Giảm theo %":
        return min(goods * rate // 100, cap or goods)
    if kind == "Miễn phí vận chuyển":
        return min(shipping, rate)
    require(kind == "Giảm số tiền", kind)
    return min(goods, rate)


def applied(doc):
    return {r[0]: number(r[1]) for r, _ in rows(doc)
            if len(r) in (3, 4) and re.fullmatch(r"[A-Z0-9_-]+", r[0]) and re.search(r"\d", r[1])}


def promotion(site, key, commit):
    message, _, order, path = ticket(site, key)
    code = find(r"mã ([A-Z0-9_-]+)\b", message)
    doc = site.soup(path)
    info = text(doc)
    require(order in doc.h1.text and (doc.select_one('select[title="Mới"]') or
            re.search(r"(Trạng thái|Tình trạng): Mới", info)), "Check order status")
    require(find(r"mình là ([^.]+)", message) in info, "Customer mismatch")
    promo = site.soup({"admin": "/admin/khuyen-mai/", "quan-ly": "/quan-ly/khuyen-mai/xem?ma=",
                       "erp": "/erp?m=khuyen-mai&id="}[site.skin] + code)
    require(promo.h1.text.endswith(" " + code), "Unknown promotion")
    rules = text(promo).replace(":", "")
    kind = find(r"Hình thức (.*?) Mức giảm", rules).rstrip(" ·")
    rate = number(find(r"Mức giảm (?:tối đa )?([\d.,]+)", rules))
    cap = re.search(r"Giảm tối đa ([\d.,]+)", rules)
    minimum = number(find(r"Đơn tối thiểu ([\d.,]+)", rules))
    dates = re.findall(r"\d+[./-]\d+[./-]\d+", rules.split("Hiệu lực")[1])
    start, end = map(date, dates[:2])
    limit = re.search(r"Lượt(?:/khách| mỗi khách) (\d+)", rules)
    stack = "Dùng chung Có" in rules or "Dùng chung với mã khác Có" in rules
    excluded = {r[1] for r, _ in rows(promo) if r[0] == "Trừ nhóm"}
    shipping = number(find(r"Phí vận chuyển:? ([\d.,]+)", info))
    ordered = date(find(r"Ngày đặt:? ([\d./-]+)", info))
    goods = sum(number(r[3]) * int(r[4]) for r, _ in rows(doc.table)
                if r[0] and r[2] not in excluded)
    uses = sum(1 for r, _ in rows(doc) if len(r) == 5 and r[0].startswith("DH-")
               and r[3] == code and r[2] not in ("HU", "Đã hủy"))
    old = applied(doc)
    require(code not in old, "Code already applied")
    value = discount(ordered, start, end, uses, int(limit[1]) if limit else None, goods, minimum,
                     old, stack, kind, rate, number(cap[1]) if cap else None, shipping)
    if isinstance(value, str):
        return dict(status="REFUSED", reason_code=value, discount_vnd=0)
    if commit:
        if site.skin == "erp":
            site.post("/erp", {"m": "ban-hang", "id": order, "MOI[MA_GG]": code, "MOI[TIEN_GG]": value})
        elif site.skin == "quan-ly":
            site.post("/quan-ly/don-ban/ap-ma", dict(ma=order, ma_giam_gia=code, so_tien_giam=value))
        else:
            site.post(path + "/ap-ma", dict(code=code, amount=value))
        require(applied(site.soup(path)) == {**old, code: value}, "Check applied codes " + order)
    return dict(status="DONE", reason_code=None, discount_vnd=value)


def refund(site, key, policy, commit):
    if not site.skin:
        t = site.get("/api/v1/tickets/" + key).json()
        message, order, sent = t["content"], t["orderId"], date(t["createdOn"])
        path = "/api/v1/orders/" + order
        doc = site.get(path).json()
        delivered = doc["deliveredOn"]
        shipping = doc["shippingFee"]
        lines = [(r["sku"], r["name"], r["unitPrice"] * r["quantity"]) for r in doc["lines"]]
        prior = {r["sku"] for r in doc["refunds"] if r["amount"] > 0}
    else:
        message, details, order, path = ticket(site, key)
        sent = date(find(r"Ngày(?: gửi:)? ([\d./-]+)", details))
        doc = site.soup(path)
        delivered = find(r"Ngày giao:? (\S+)", text(doc))
        shipping = number(find(r"Phí vận chuyển:? ([\d.,]+)", text(doc)))
        lines = [(r[0], r[1], number(r[2]) * int(r[3])) for r, _ in rows(doc.table)]
        prior = {r[1] for r, _ in rows(doc) if len(r) == 6 and r[0].isdigit() and number(r[2]) > 0}
    if delivered in (None, "chưa", "-"):
        return dict(status="REFUSED", refund_vnd=0, reason_code="CHUA_GIAO")
    age = elapsed(date(delivered), sent, policy.split("Điều 1.")[1], 6)
    normal, electric = map(int, re.findall(r"trong vòng (\d+) ngày", policy))
    wanted = find(r"hoàn tiền (.+?) giúp", message.lower())
    paid = {sku: price for sku, _, price in lines if price}
    plan, refused = {}, []
    for noun in re.split(r" và |, ", wanted):
        matches = [(sku, name) for sku, name, price in lines if price and
                   name.lower().startswith(noun.replace("bếp từ", "bếp điện từ"))]
        require(len(matches) == 1, "Ambiguous item " + noun)
        sku, name = matches[0]
        handheld = name.lower().startswith(("máy xay", "máy ép", "máy hút bụi cầm tay", "máy sấy tóc"))
        if sku in prior:
            refused.append("DA_HOAN")
        elif age > (electric if handheld else normal):
            refused.append("QUA_HAN")
        elif re.search(re.escape(noun) + r"[^.!?]*(?:không lên nguồn|mùi khét|kêu rè|không phản hồi|bị lỗi)",
                       message.lower()):
            plan[sku] = paid[sku]
        else:
            raise ValueError("Check defect or wrong delivery")
    if plan and plan == paid:
        plan[max(plan, key=plan.get)] += shipping
    for sku, amount in plan.items():
        if not commit:
            continue
        values = (order, sku, amount, "Hàng lỗi", key)
        if not site.skin:
            site.post("/api/v1/refunds", dict(zip(("orderId", "sku", "amount", "reason", "note"), values)))
            saved = site.get(path).json()["refunds"]
            require(any((r["sku"], r["amount"], r["reason"], r["note"]) == values[1:]
                        for r in saved), "Check refund")
        else:
            if site.skin == "erp":
                fields = ("SO_DH", "MA_VT", "TIEN", "LY_DO", "GHI_CHU")
                site.post("/erp", {"m": "tra-hang", **{f"MOI[{k}]": v for k, v in zip(fields, values)}})
            else:
                fields = ("ma_don", "ma_hang", "so_tien", "ly_do", "ghi_chu")
                site.post("/quan-ly/hoan-tien/lap", dict(zip(fields, values)))
            require(any(sku in r and key in r and "Hàng lỗi" in r and any(
                number(c) == amount for c in r if re.match(r"^[\d.,]+(?:\s*[đ₫])?$", c))
                        for r, _ in rows(site.soup(path))), "Check refund")
    return dict(status="PARTIAL" if refused and plan else "REFUSED" if refused else "DONE",
                refund_vnd=sum(plan.values()), reason_code=refused[0] if refused else None)


def shop(site, instruction, commit):
    keys = re.findall(r"YC-\d+", instruction)
    require(keys and len(set(keys)) == len(keys), "Ambiguous tickets")
    if "the_le_khuyen_mai.pdf" in instruction:
        require("KHONG_CONG_DON" in document("the_le_khuyen_mai.pdf"))
        return {k: promotion(site, k, commit) for k in keys}
    if "chinh_sach_hoan_tien.pdf" in instruction:
        require(len(keys) == 1)
        return refund(site, keys[0], document("chinh_sach_hoan_tien.pdf"), commit)
    require("KHONG_XAC_MINH" in document("chinh_sach_huy_doi_don.pdf"))
    return {k: change(site, k, date(find(r"ngày (\d+/\d+/\d+)", instruction)), commit) for k in keys}


def change(site, key, today, commit):
    message, _, order, path = ticket(site, key)
    doc = site.soup(path)
    fields = text(doc)
    reason = None
    phone = number(find(r"điện thoại ([\d ]+)", message))
    if phone != number(find(r"\(([\d ]+)\)", fields)):
        reason = "KHONG_XAC_MINH"
    elif "Trạng thái: Mới" not in fields:
        reason = {"Đang giao": "DANG_GIAO", "Đã giao": "DA_GIAO"}[find(r"Trạng thái: (.*?) Ngày đặt", fields)]
    elif "đổi địa chỉ" in message:
        address = find(r"sang: (.+?)\. ", message)
        if not re.fullmatch(r"\d+ .+, (?:phường|xã) .+, (?:tỉnh|thành phố) .+", address):
            reason = "THIEU_THONG_TIN"
        elif commit:
            site.post(path + "/address", {"ship_address": address})
            require("Địa chỉ giao: " + address in text(site.soup(path)), order)
    elif "hủy đơn" in message.lower():
        if commit:
            site.post(path + "/cancel", {})
            require("Đã hủy" in text(site.soup(path)), order)
    elif date(find(r"Ngày đặt: ([\d-]+)", fields)) < today:
        reason = "DANG_DONG_GOI"
    else:
        desired = find(r"đổi sang (.+?) giúp", message)
        original, = [r for r, _ in rows(doc.table) if r[1] in message.split("đổi sang")[0]]
        base, size = original[1].rsplit(" cỡ ", 1)
        if not desired.startswith(base + " cỡ "):
            reason = "KHAC_SAN_PHAM"
        else:
            require(original[0].endswith("-" + size))
            sku = original[0].removesuffix(size) + find(r" cỡ (\w+)$", desired)
            if commit:
                site.post(path + "/doi-hang", {"sku": original[0], "new_sku": sku})
                require(any(r[:4] == [sku, desired, *original[2:4]]
                            for r, _ in rows(site.soup(path).table)), order)
    return dict(status="REFUSED" if reason else "DONE", reason_code=reason)

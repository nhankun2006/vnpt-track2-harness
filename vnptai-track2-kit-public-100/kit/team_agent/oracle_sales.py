"""Read-only monthly sales report, executed inside the task environment."""
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
import re
import subprocess

POLICY = "/app/files/quy_uoc_bao_cao_doanh_so.pdf"
ADMIN = "http://shop.local:8080/admin"
MONTH = r"(?P<month>0[1-9]|1[012])/(?P<year>\d{4})"
PATTERNS = {
    "sku": rf"Mặt hàng bán chạy nhất tháng {MONTH} qua kênh (?P<channel>Website|Cửa hàng|Sàn TMĐT) là mã hàng nào",
    "count": rf"Tháng {MONTH} có bao nhiêu đơn đã giao",
    "customers": rf"Những khách hàng nào có tổng mua tháng {MONTH} vượt (?P<limit>[\d.]+) đ",
    "net": rf"Doanh số thuần tháng {MONTH} là bao nhiêu",
}


def parse_questions(instruction):
    questions = {}
    lines = re.findall(r"(?m)^\d+\. \(`(q\d+)`\) (.+?)\?", instruction)
    for key, text in lines:
        for kind, pattern in PATTERNS.items():
            match = re.fullmatch(pattern, text)
            if match:
                fields = match.groupdict()
                questions[key] = (kind, fields["year"] + "-" + fields["month"],
                                  fields.get("channel"), fields.get("limit"))
                break
        else:
            return None
    if len(lines) == len(questions) == 4:
        return questions


def refund_month(delivered, created, close_day):
    next_month = (delivered.replace(day=28) + timedelta(days=4)).replace(day=1)
    period = delivered if created <= next_month.replace(day=close_day) else created
    return period.isoformat()[:7]


def money(value):
    return int(value.removesuffix("₫").strip().replace(".", ""))


def solve(questions, table, close_day):
    sales = {m for kind, m, _, _ in questions.values() if kind in ("net", "customers")}
    rankings = {(m, ch) for kind, m, ch, _ in questions.values() if kind == "sku"}
    orders = {}
    counts, net, customers, units, gross = Counter(), Counter(), Counter(), Counter(), Counter()

    def add(month, order, amount):
        net[month] += amount
        if order["Hạng khách"] in ("Lẻ", "Sỉ"):
            customers[month, order["Mã khách"]] += amount

    for order in table("orders"):
        if order["Trạng thái"] != "Đã giao":
            continue
        oid = order["Mã đơn"]
        orders[oid] = order
        month = order["Ngày giao"][:7]
        counts[month] += 1
        channel = order["Kênh"]
        if month not in sales and (month, channel) not in rankings:
            continue
        for item in table("orders/" + oid):
            price, qty = money(item["Đơn giá"]), int(item["SL"])
            if price:
                key = (month, channel, item["SKU"])
                units[key] += qty
                gross[key] += price * qty
                add(month, order, price * qty)

    # Late refunds can belong to a requested period even for much older orders.
    for refund in table("refunds"):
        order = orders.get(refund["Đơn"])
        if order:
            month = refund_month(date.fromisoformat(order["Ngày giao"]),
                                 date.fromisoformat(refund["Tạo lúc"][:10]), close_day)
            add(month, order, -money(refund["Số tiền"]))

    answers = {}
    for key, (kind, month, channel, limit) in questions.items():
        if kind == "count":
            answers[key] = counts[month]
        elif kind == "net":
            answers[key] = net[month]
        elif kind == "customers":
            answers[key] = sorted(cid for (m, cid), total in customers.items()
                                  if m == month and total > money(limit))
        elif kind == "sku":
            candidates = [k for k in units if k[:2] == (month, channel)]
            best = max(candidates, key=lambda k: (units[k], gross[k]), default=None)
            answers[key] = best[2] if best else "KHONG_DU_DU_LIEU"
    return answers


def run(questions):
    import tools

    policy = " ".join(subprocess.check_output(["pdftotext", "-layout", POLICY, "-"], text=True).split())
    close = re.search(r"khóa sổ hết ngày (\d+) của tháng kế tiếp", policy)
    if not close or "thì chọn mã có tiền hàng" not in policy:
        raise ValueError("Unsupported reporting policy")

    def table(path):
        page = tools.inspect_html(url=ADMIN + "/" + path, cookie_file="/app/.session")
        return tools.extract_snapshot(path=page["output_path"], ref=page["tables"][0]["ref"])

    answers = solve(questions, table, int(close[1]))
    output = Path("/app/output/answer.json")
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(answers, ensure_ascii=False), encoding="utf-8")
    if json.loads(output.read_text(encoding="utf-8")) != answers:
        raise ValueError("Report verification failed")
    print("Sales report verified")

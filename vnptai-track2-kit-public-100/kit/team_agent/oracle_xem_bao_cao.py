"""Validate the year and the financial identities before calculating the margin."""
from decimal import Decimal, ROUND_HALF_UP
import re

FIELDS = 3


def recognize(text):
    fields = re.findall(r"trường '([^']+)'", text)
    if len(fields) != FIELDS or "hai chữ số thập phân" not in text:
        return
    year = re.fullmatch(r"tỷ suất lợi nhuận năm (\d{4}) \(%\) = lợi nhuận sau thuế chia doanh thu thuần",
                        fields[0])
    if (year and fields[1] == "số hiệu báo cáo in ở trang đầu" and
            fields[2] == f"chi nhánh có doanh thu năm {year[1]} cao nhất trong bảng doanh thu theo chi nhánh"):
        return int(year[1])


PROMPT = """Từ trang đầu và bảng doanh thu theo chi nhánh trên các trang, chép JSON
{"year":2020,"code":"số hiệu nguyên văn sau Số:","net":0,"cost":0,
"before_tax":0,"tax":0,"after_tax":0,"table_year":2020,"branches":[["tên",0]]}.
year và table_year lần lượt là năm in ở tiêu đề báo cáo và năm trên cột doanh thu.
net là doanh thu thuần (sau khi trừ giảm trừ), cost là tổng chi phí hoạt động.
before_tax là lợi nhuận trước thuế, tax là số tiền thuế, after_tax là lợi nhuận sau thuế.
Chép đủ mọi dòng của bảng chi nhánh. Tiền là số nguyên đồng, không dấu phân cách."""


def solve(year, data):
    if data["year"] != year or data["table_year"] != year:
        raise ValueError("wrong reporting year")
    net, cost, before, tax, profit = values = [
        data[key] for key in ("net", "cost", "before_tax", "tax", "after_tax")]
    if (any(type(v) is not int for v in values) or net <= 0 or net - cost != before
            or before - tax != profit or not re.fullmatch(r"[\w./-]+", data["code"])):
        raise ValueError("inconsistent report")
    totals = {}
    for name, revenue in data["branches"]:
        if (not isinstance(name, str) or not name.strip() or type(revenue) is not int
                or revenue < 0 or name in totals):
            raise ValueError("invalid branch")
        totals[name] = revenue
    if len(totals) < 2:
        raise ValueError("incomplete branch comparison")
    maximum = max(totals.values())
    winner, = [branch for branch in totals if totals[branch] == maximum]
    margin = (Decimal(profit) * 100 / net).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return str(margin), data["code"], winner

"""Select exactly one matching invoice using the printed store name."""
from datetime import datetime
import re

FIELDS = 4
UNKNOWN = "không đọc được"


def recognize(text):
    count = re.findall(r"\*\*(\d+) chứng từ\*\*", text)
    target = re.findall(r"\*\*đúng một\*\* hóa đơn của cửa hàng \*\*([^*]+)\*\*", text)
    if (len(count) == len(target) == 1 and UNKNOWN in text and
            re.findall(r"\| `(\w+)` \|", text) == ["ten_cua_hang", "dia_chi", "thoi_gian", "tong_tien"]):
        return int(count[0]), target[0]


PROMPT = """Chép từng trang theo thứ tự, không bỏ qua hóa đơn khác loại. Trả JSON
{"invoices":[["tên cửa hàng in trên hóa đơn","địa chỉ","dd/mm/yyyy hh:mm",0]]}.
Giữ đúng dấu tiếng Việt, chữ hoa thường và chữ số. Ô cuối là tổng thanh toán sau giảm giá,
số nguyên đồng không dấu phân cách. Không lấy tiền khách đưa hoặc tiền thừa.
Nếu trường mờ hay không có, ghi null, không đoán từ trường khác. Phân biệt nhà thuốc và quầy thuốc."""


def solve(spec, data):
    count, store = spec
    invoices = data["invoices"]
    if not isinstance(invoices, list) or len(invoices) != count:
        raise ValueError("incomplete invoice list")
    matches = []
    for name, address, time, total in invoices:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("unidentified store")
        if " ".join(name.casefold().split()) == store:
            matches.append((name, address, time, total))
    (name, address, time, total), = matches
    if address is not None and (not isinstance(address, str) or not address.strip()):
        raise ValueError("invalid address")
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError("invalid payment")
    if time is not None:
        time = datetime.strptime(time, "%d/%m/%Y %H:%M").strftime("%d/%m/%Y %H:%M")
    return name, address or UNKNOWN, time or UNKNOWN, UNKNOWN if total is None else str(total)

"""Read retail receipt fields and select one sale from a three-day set."""
import re
from datetime import datetime

DIRECTORY = "/app/files/hoa_don"
OUTPUT = "/app/output/ket_qua.csv"
HEADER = ["ten_cua_hang", "dia_chi", "thoi_gian", "tong_tien", "tong_ca_ba_hoa_don"]
UNKNOWN = "không đọc được"
PROMPT = """Mỗi ảnh trả về [id, "tên cửa hàng", "địa chỉ", "dd/mm/yyyy", "hh:mm", tong_tien, ma_hoa_don].
Chép chính xác cả dấu, hoa thường, phân biệt các tên gần giống. Giờ có thể nằm ở dòng riêng.
Mã hóa đơn là chuỗi hoặc null nếu không in, không dùng số bàn. Tổng thanh toán cuối cùng
in đậm sau giảm giá là số nguyên không dấu nhóm, không lấy cộng tiền hàng, tiền khách đưa
hay tiền trả lại. Nếu trường nào bị mờ hoặc thiếu ghi null. Tuyệt đối không suy ra số bị mờ
từ các số khác, kể cả khi tính được từ tiền thừa."""


def recognize(text):
    if not all(key in text for key in (DIRECTORY + "/", OUTPUT, " | ".join(HEADER), UNKNOWN)):
        return
    names = re.findall(r"\*\*ba\*\* hóa đơn của \*\*([^*]+)\*\*", text)
    dates = re.findall(r"hóa đơn lập ngày (\d{2}/\d{2}/\d{4})", text)
    if len(names) == len(dates) == 1:
        return names[0], datetime.strptime(dates[0], "%d/%m/%Y").date()


def receipts(records):
    seen = set()
    for name, address, date, time, total, code in records:
        if (not isinstance(name, str) or not name.strip() or not isinstance(date, str)
                or any(v is not None and (not isinstance(v, str) or not v.strip())
                       for v in (address, time, code))
                or (total is not None and (type(total) is not int or total < 0))):
            raise ValueError("invalid receipt")
        day = datetime.strptime(date, "%d/%m/%Y").date()
        if time:
            time = datetime.strptime(time, "%H:%M").strftime("%H:%M")
        name = " ".join(name.split())
        key = name.casefold(), code or (day, time, address, total)
        if key in seen:
            raise ValueError("possible duplicate receipt")
        seen.add(key)
        yield name, address, day, time, total


def solve(spec, records):
    store, target = spec
    sales = [r for r in receipts(records) if r[0].casefold() == store.casefold()]
    if len(sales) != 3 or len({r[2] for r in sales}) != 3:
        raise ValueError("expected three distinct days")
    (name, address, day, time, total), = [r for r in sales if r[2] == target]
    stamp = f"{day:%d/%m/%Y} {time}" if time else UNKNOWN
    combined = UNKNOWN if any(r[4] is None for r in sales) else sum(r[4] for r in sales)
    return [[name, address or UNKNOWN, stamp, UNKNOWN if total is None else total, combined]]

"""Evaluate quotes in the order and units specified by the procurement memo."""
from datetime import date

from team_agent.oracle_cap_nhat_thong_tin_khach import GUIDE, Review as DesktopReview


PROMPT = GUIDE + """
Khi mở thư yêu cầu ghi ngay trước khi mở PDF
{"event":"request","id":"M-...","email":"...","date":"YYYY-MM-DD","days":số ngày giao tối đa,
"qty":{"kho":số lượng từng chiếc}}. Mở PDF rồi ghi đúng mã lý do theo thứ tự Điều trong PDF:
{"event":"policy","rules":{"valid":"mã hết hạn","signed":"mã thiếu chữ ký","seal":"mã thiếu dấu",
"delivery":"mã giao trễ"}}. Nếu chung lý do dùng cùng mã.
Với từng NCC xem hết báo giá rồi ghi {"event":"quote","id":"NCC-...","signed":true,"seal":true,
"until":"YYYY-MM-DD","days":số ngày giao,"pack":chiếc mỗi kiện,"unit":đơn giá một kiện,
"threshold":từ bao nhiêu kiện,"percent":số phần trăm giảm,"fee":phí giao mỗi kho,
"free":ngưỡng miễn phí giao tính bằng đồng}. Nhãn đỏ ĐÃ KÝ VÀ ĐÓNG DẤU xác nhận cả hai.
Khi đủ gửi {"event":"plan","count":số NCC}.
"""


def delivered_cost(q, quantities):
    total = 0
    if q["pack"] <= 0 or not 0 <= q["percent"] <= 100:
        raise ValueError("Check pack size or discount")
    for qty in quantities:
        packs = (qty + q["pack"] - 1) // q["pack"]
        discount = q["percent"] if packs >= q["threshold"] else 0
        amount = packs * q["unit"] * (100 - discount) // 100
        total += amount + (q["fee"] if amount < q["free"] else 0)
    return total


def evaluate(request, quotes):
    qty = request["qty"]
    if not qty or any(type(x) is not int or x <= 0 for x in qty.values()):
        raise ValueError("Check warehouse quantities")
    eligible, rejected = [], {}
    for code, q in quotes.items():
        if type(q["signed"]) is not bool or type(q["seal"]) is not bool:
            raise ValueError("Read stamp and signature")
        checks = dict(signed=q["signed"], seal=q["seal"],
                      valid=date.fromisoformat(q["until"]) >= date.fromisoformat(request["date"]),
                      delivery=q["days"] <= request["days"])
        if set(request["rules"]) != checks.keys():
            raise ValueError("Check policy")
        for field, reason in request["rules"].items():
            if not checks[field]:
                rejected[code] = reason
                break
        else:
            cost = delivered_cost(q, qty.values())
            if type(cost) is not int or cost <= 0:
                raise ValueError("Check cost")
            eligible.append((cost, code))
    total, selected = min(eligible)
    return dict(de_xuat=selected, tong_gia_tri=total, bi_loai=rejected)


class Review(DesktopReview):
    def collect(self, e):
        if e["event"] == "request" and e["id"].startswith("M-") and "@" in e["email"]:
            self.request = e
        elif e["event"] == "policy" and hasattr(self, "request"):
            self.request["rules"] = e["rules"]
        elif e["event"] == "quote" and e["id"].startswith("NCC-"):
            self.letters[e["id"]] = e
        else:
            raise ValueError("Review tender request")

    def plan(self, count):
        if not hasattr(self, "request") or not count or count != len(self.letters):
            raise ValueError("Check mail and quote count")
        answer = evaluate(self.request, self.letters)
        body = (f"Nhà cung cấp đề xuất: {answer['de_xuat']}\nTổng giá trị: {answer['tong_gia_tri']} đồng\n"
                f"Báo giá bị loại: {', '.join(sorted(answer['bi_loai'])) or 'Không'}")
        self.jobs = {self.request["id"]: dict(close=None, email=self.request["email"],
                                              subject="Tờ trình lựa chọn nhà cung cấp", body=body)}
        self.answer = answer

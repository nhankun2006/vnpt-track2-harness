"""Compute the requested income from the initial, not extended, probation."""
import re

FIELD_COUNTS = {"monthly": 3, "annual": 2}


def recognize(text):
    fields = re.findall(r"trường '([^']+)'", text)
    if (fields == ["mức lương chính thức", "phụ cấp trách nhiệm", "tổng thu nhập hàng tháng"]
            and "lương chính thức cộng phụ cấp trách nhiệm" in text):
        return "monthly"
    if (fields == ["mức lương thử việc", "tổng lương 12 tháng đầu"]
            and "không gia hạn thử việc, không gồm phụ cấp" in text):
        return "annual"


PROMPT = """Đọc các trang hợp đồng lao động. Chỉ chép các điều khoản, không tính tổng.
Trả JSON {"months":0,"trial":0,"salary":0,"responsibility":0}.
months là số tháng thử việc ban đầu theo điều khoản thời hạn, trial là lương thử việc ban đầu,
salary là mức lương chính thức sau thử việc, responsibility là phụ cấp trách nhiệm mỗi tháng.
Không dùng thời gian hay lương gia hạn, không dùng phụ cấp kiêm nhiệm. Đọc đến trang cuối.
Tiền là số nguyên đồng không dấu phân cách. Nếu không thấy phụ cấp trách nhiệm ghi null."""


def solve(mode, data):
    salary = data["salary"]
    if type(salary) is not int or salary <= 0:
        raise ValueError("missing base salary")
    if mode == "monthly":
        allowance = data["responsibility"]
        if type(allowance) is not int or allowance < 0:
            raise ValueError("missing responsibility allowance")
        return str(salary), str(allowance), str(salary + allowance)
    months, trial = data["months"], data["trial"]
    if (mode != "annual" or type(months) is not int or not 0 < months <= 12
            or type(trial) is not int or trial <= 0):
        raise ValueError("invalid probation")
    return str(trial), str(months * trial + (12 - months) * salary)

"""Filter purchase lines without collapsing repeated product codes."""
import csv
from datetime import datetime
from io import StringIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory

PDF = "/app/files/danh_sach.pdf"
OUTPUT = "/app/output/ket_qua.csv"


def recognize(text):
    required = (PDF, OUTPUT, "cả hai điều kiện", "`ma,ten,gia`", "cột thành tiền", "không cần dòng tiêu đề")
    criteria = re.findall(r"ngày mua trong tháng (\d{1,2})/(\d{4}) và số lượng từ (\d+) trở lên", text)
    if len(criteria) == 1 and all(item in text for item in required):
        month, year, minimum = map(int, criteria[0])
        if 1 <= month <= 12 and year:
            return month, year, minimum


def solve(pages, criteria):
    month, year, minimum = criteria
    pending = []
    selected = []
    for page in pages:
        lines = [" ".join(line.split()) for line in page.splitlines() if line.strip()]
        if len(lines) < 3 or lines[1] != "Mã Tên hàng Số lượng Ngày mua Thành tiền (đ)":
            raise ValueError("missing purchase table")
        for line in lines[2:]:
            pending.append(line)
            if not line.endswith(" đ"):
                continue
            row = re.fullmatch(r"(\S+) (.+?) (\d+) (\d{2}/\d{2}/\d{4}) (\d+(?:\.\d{3})*) đ",
                               " ".join(pending))
            if not row or re.search(r"\d{2}/\d{2}/\d{4}", row[2]):
                raise ValueError("incomplete or merged purchase rows")
            code, name, quantity, date, amount = row.groups()
            day = datetime.strptime(date, "%d/%m/%Y")
            if (day.month, day.year) == (month, year) and int(quantity) >= minimum:
                selected.append([code, name, str(int(amount.replace(".", "")))])
            pending.clear()
    if pending:
        raise ValueError("truncated purchase row")
    return selected


def run(criteria, source=PDF, output=OUTPUT):
    from pypdf import PdfReader
    pages = PdfReader(source).pages
    if not pages:
        raise ValueError("empty purchase list")
    selected = solve((page.extract_text() for page in pages), criteria)
    stream = StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows(selected)
    target = Path(output)
    with TemporaryDirectory(dir=target.parent) as tmp:
        path = Path(tmp) / target.name
        path.write_bytes(stream.getvalue().encode())
        with path.open(encoding="utf-8", newline="") as f:
            if list(csv.reader(f)) != selected:
                raise ValueError("CSV verification failed")
        path.replace(target)
    print("PDF verified", len(selected))

"""Tender document eligibility, deduplication and verified original file copies."""
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
import re
import shutil

FAMILY = "d5.ho-so-du-thau"
MARKERS = ("trung_lap", "ho_so_du_thau", "het_han")
LIBS = ("requests", "bs4")
PROMPT = """Mỗi ảnh gồm các trang của một tài liệu, ngày YYYY-MM-DD.
Thư mời thầu trả {"names":{"mã loại":"tên tệp nộp chính xác.pdf",...}}.
Công văn làm rõ trả {"opening":"ngày mở điều chỉnh","months":số tháng nghiệm thu,"minimum":số triệu đồng}.
Phụ lục đính chính trả {"days":số ngày tối thiểu ở dòng ✓}.
"""
DOCUMENT_PROMPT = """Mỗi ảnh đúng một tài liệu, ghi ngày YYYY-MM-DD. Trả phẳng, không bọc trong data hay file_name.
Đọc từng tiêu đề độc lập. Thông báo và biên bản nội bộ ngoài danh mục chỉ trả {"code":null}.
Giấy đăng ký doanh nghiệp là GPKD, báo cáo tài chính là BCTC, hợp đồng tương tự là HDTT,
chứng chỉ năng lực là CCNL, cam kết bảo hành là CKBH. Không dùng số lưu trữ làm mã loại.
Với mỗi tài liệu dự thầu trả
{"code":"GPKD/BCTC/HDTT/CCNL hoặc mã loại khác","archive":"số lưu trữ văn thư","issued":"ngày cấp",
"expiry":"ngày hết hạn ở dòng ✓ hoặc null nếu vô hạn","duration":số ngày từ ngày cấp nếu ghi theo ngày hoặc null,
"audited":true nếu đã kiểm toán,"accepted":"ngày nghiệm thu hoặc null nếu chưa","value":giá trị triệu đồng}.
Không lấy ngày ở dòng ✗. Chỉ ghi true khi đã xác nhận."""


def document_date(value):
    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", value):
        return datetime.strptime(value, "%d/%m/%Y").date()
    return date.fromisoformat(value)


def select(rules, docs):
    opening = document_date(rules["opening"])
    month = opening.year * 12 + opening.month - 1 - rules["months"]
    y, m = divmod(month, 12)
    oldest = date(y, m + 1, min(opening.day, calendar.monthrange(y, m + 1)[1]))
    threshold = opening + timedelta(days=rules["days"])
    archives, candidates, expired = defaultdict(list), defaultdict(list), set()
    for filename, item in sorted(docs.items()):
        code = item["code"]
        if code not in rules["names"]:
            continue
        if not item["archive"]:
            raise ValueError("Missing archive number")
        archives[code, item["archive"]].append(filename)
        if code == "BCTC" and item["audited"] is not True:
            continue
        if code == "HDTT" and (not item["accepted"] or item["value"] < rules["minimum"]
                               or not oldest <= document_date(item["accepted"]) <= opening):
            continue
        issued = document_date(item["issued"])
        if issued > opening:
            continue
        expiry = document_date(item["expiry"]) if item["expiry"] else date.max
        if item.get("duration") is not None:
            expiry = issued + timedelta(days=item["duration"])
        if expiry < threshold:
            expired.add(code)
        else:
            candidates[code].append((issued, filename))
    chosen = {code: max(files, key=lambda pair: pair[0])[1] for code, files in candidates.items()}
    duplicates = sorted(group for group in archives.values() if len(group) > 1)
    order = list(rules["names"])
    return chosen, dict(hop_le=[code for code in order if code in chosen],
                        het_han=[code for code in order if code in expired and code not in chosen],
                        trung_lap=duplicates)


def collect(site, instruction, pages):
    from d5_web import pdf, require, scan
    rules, invitation = {}, None
    for mail in site.inbox():
        if not mail.get("url"):
            continue
        data = site.get(mail["url"]).content
        text = pdf(data) if data.startswith(b"%PDF") else ""
        if "thư mời" in mail["subject"].lower():
            invitation = mail
        if not text.strip():
            scan(data, mail["subject"], pages)
        elif "GPKD" in text:
            names = re.findall(r"(?m)^\s*([A-Z]{3,})\s+.*?([\w-]+\.pdf)", text)
            rules["names"] = dict(require(names))
        else:
            text = " ".join(text.split())
            stamp = re.search(r"\d\d/\d\d/\d{4}", text)[0]
            rules.update(opening=datetime.strptime(stamp, "%d/%m/%Y").date().isoformat(),
                         months=int(re.search(r"(\d+) tháng", text)[1]),
                         minimum=int(re.search(r"(\d+) triệu", text)[1]))
    names = []
    for path in sorted(Path("/app/ho_so").glob("*.pdf")):
        scan(path.read_bytes(), path.name, pages)
        names.append(path.name)
    return rules, require(invitation), require(names)


def apply(site, context, records):
    from d5_web import require
    rules, letter, names = context
    for row in records[:-len(names)]:
        rules.update(row)
    chosen, report = select(rules, dict(zip(names, records[-len(names):], strict=True)))
    dest = Path("/app/output/ho_so_du_thau")
    dest.mkdir(exist_ok=True)
    targets = {code: rules["names"][code] for code in chosen}
    require(all(re.fullmatch(r"[\w-]+\.pdf", f) for f in targets.values()))
    require(len(set(targets.values())) == len(chosen) and chosen and not any(dest.iterdir()))
    for code, name in chosen.items():
        source = Path("/app/ho_so") / name
        target = dest / targets[code]
        shutil.copyfile(source, target)
        require(target.read_bytes() == source.read_bytes())
    missing = sorted(rules["names"].keys() - chosen.keys())
    site.reply(letter, f"Số tài liệu hợp lệ: {len(chosen)}\nTài liệu hết hạn hoặc thiếu: {', '.join(missing) or 'Không'}")
    site.verify_sent([letter["id"]])
    return report

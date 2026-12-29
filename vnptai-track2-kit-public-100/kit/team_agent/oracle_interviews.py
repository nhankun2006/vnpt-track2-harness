"""Interview scheduling for the recruitment mailbox. Runs in the task container."""
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
import re

MAIL = "http://mail.local:8080/mail"
NOTICE = "/app/files/thong_bao_lich_lam_viec.png"
NOTICE_PROMPT = """Chép dữ liệu từ ảnh thành đúng một đối tượng JSON, không giải thích.
"holidays": danh sách ngày có nhãn Nghỉ lễ, "working": danh sách ngày có nhãn Làm việc,
"slots": danh sách từng ca có nhãn Được xếp, bỏ giờ nghỉ trưa.
Dùng các mảng chuỗi, ngày DD/MM/YYYY, ca HH:MM-HH:MM. Không suy diễn thêm ngày."""
TIME = r"(\d{1,2})[:h](\d{2})\s*[-–—]\s*(\d{1,2})[:h](\d{2})"
RANGE = re.compile(r"(\d{1,2}/\d{1,2}/\d{4})\s*(?:khung(?: giờ)?\s*)?\(?\s*" + TIME, re.I)


def matches(instruction):
    return all(item in instruction for item in (
        "quy_che_phong_van.pdf", "lich_trong.xlsx", "lich_phong_van.json",
        MAIL, NOTICE, "/app/.session", "in_reply_to", "DE_NGHI_DOI_LICH"))


def day(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    return datetime.strptime(value, "%d/%m/%Y").date().isoformat()


def hours(parts):
    h, m, end_h, end_m = map(int, parts)
    if h >= 24 or end_h >= 24 or m >= 60 or end_m >= 60:
        raise ValueError("Invalid clock time")
    return f"{h:02}:{m:02}-{end_h:02}:{end_m:02}"


def parse_hours(value):
    match = re.fullmatch(TIME, value.strip(), re.I)
    if not match:
        raise ValueError("Malformed time range")
    return hours(match.groups())


def read_notice(text):
    data, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
    if not all(isinstance(data.get(k), list) for k in ("holidays", "working", "slots")):
        raise ValueError("Invalid calendar transcription")
    holidays = set(map(day, data["holidays"]))
    working = set(map(day, data["working"]))
    slots = {parse_hours(item) for item in data["slots"]}
    # This policy has three morning and four afternoon one-hour sessions.
    expected = {f"{h:02}:30-{h+1:02}:30" for h in (8, 9, 10, 13, 14, 15, 16)}
    if holidays & working or not (holidays or working) or slots != expected:
        raise ValueError("Incomplete or conflicting interview notice")
    return holidays, slots


def pdf_text(source):
    from pypdf import PdfReader
    return " ".join(" ".join(page.extract_text() for page in PdfReader(source).pages).split())


def read_policy(path):
    text = pdf_text(path)
    required = ("email chính chủ", "60 phút", "liền kề", "cùng một buổi",
                "qua giờ nghỉ trưa", "nhiều ứng viên nhất", "tổng hạng nguyện vọng nhỏ nhất",
                "không đánh lại hạng", "mã ứng viên tăng dần", "ngày giờ sớm hơn")
    limit = re.search(r"tối đa (\d+) cuộc phỏng vấn", text)
    if not limit or not all(rule in text for rule in required):
        raise ValueError("Unsupported interview policy")
    return int(limit[1])


def read_workbook(path):
    from openpyxl import load_workbook
    book = load_workbook(path, data_only=True, read_only=True)
    addresses, busy = {}, set()
    try:
        for sheet in book:
            for row in sheet.values:
                if not row or row[0] is None:
                    continue
                key = str(row[0]).strip()
                if re.fullmatch(r"UV-\d+", key):
                    email = row[2].strip().casefold()
                    if key in addresses or email in addresses.values() or "@" not in email:
                        raise ValueError("Invalid candidate directory")
                    addresses[key] = email
                elif key.startswith("PV-"):
                    busy.add((day(row[1]), parse_hours(row[2])))
    finally:
        book.close()
    if not addresses:
        raise ValueError("Missing candidate directory")
    return addresses, busy


def extra_busy(content):
    text = pdf_text(BytesIO(content))
    blocked = set()
    rows = list(RANGE.finditer(text))
    if not rows or len(rows) != len(re.findall(r"PV-\d+", text)):
        raise ValueError("Incomplete busy calendar")
    for row in rows:
        status = re.match(r"\s*(Đã hủy|Bận|✓|✗)", text[row.end():], re.I)
        if not status:
            raise ValueError("Missing busy status")
        if status[1].casefold() in ("bận", "✓"):
            blocked.add((day(row[1]), hours(row.groups()[1:])))
    return blocked


@dataclass(frozen=True)
class Message:
    mid: str
    sender: str
    subject: str
    received: str
    body: str


def latest_requests(addresses, messages):
    by_sender = {address: uv for uv, address in addresses.items()}
    latest = {}
    for message in sorted(messages, key=lambda m: (datetime.fromisoformat(m.received), int(m.mid[2:]))):
        uv = by_sender.get(message.sender.strip().casefold())
        ids = set(re.findall(r"\bUV-\d+\b", message.subject + " " + message.body))
        if not uv or (ids and ids != {uv}):
            continue
        choices = [(day(d), hours(t)) for d, *t in RANGE.findall(message.body)]
        if choices:
            latest[uv] = (message.mid, choices)
    if latest.keys() != addresses.keys():
        raise ValueError("Missing authenticated preferences")
    return latest


def available(requests, holidays, slots, busy):
    def allowed(d, t):
        return (d not in holidays and t in slots and
                not any(d == b and t[:5] < span[-5:] and span[:5] < t[-5:] for b, span in busy))

    options = {}
    for uv, (_, preferences) in requests.items():
        options[uv] = {}
        for rank, slot in enumerate(preferences, 1):
            if allowed(*slot):
                options[uv].setdefault(slot, rank)
    return options


def fits(schedule, slot, limit):
    d, t = slot
    same_day = [s for date, s in schedule.values() if date == d]
    # Touching endpoints are adjacent. The lunch gap separates the two sessions.
    return len(same_day) < limit and all(t[-5:] < s[:5] or s[-5:] < t[:5] for s in same_day)


def solve(options, limit):
    order = sorted(options)
    current, best = {}, {}
    best_key = None

    def search(i, total):
        nonlocal best, best_key
        possible = len(current) + len(order) - i
        if possible < len(best) or (possible == len(best) and best_key and total > best_key[1]):
            return
        if i == len(order):
            key = (-len(current), total, tuple(current.get(uv, ("~", "")) for uv in order))
            if best_key is None or key < best_key:
                best_key, best = key, current.copy()
            return
        uv = order[i]
        for slot, rank in options[uv].items():
            if fits(current, slot, limit):
                current[uv] = slot
                search(i + 1, total + rank)
                del current[uv]
        search(i + 1, total)

    search(0, 0)
    return best


def validate(schedule, options, limit):
    checked = {}
    for uv, slot in schedule.items():
        if slot not in options[uv] or not fits(checked, slot, limit):
            raise ValueError("Invalid interview schedule")
        checked[uv] = slot


def table(page, required):
    for node in page.find_all("table"):
        rows = [[cell.get_text(" ", strip=True) for cell in tr.find_all(["td", "th"])]
                for tr in node.find_all("tr")]
        if rows and required.issubset(rows[0]):
            return [dict(zip(rows[0], row, strict=True)) for row in rows[1:] if row]
    raise ValueError("Missing mailbox table")


class Mailbox:
    def __init__(self, cookie):
        import requests
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Cookie"] = cookie.strip()

    def page(self, path=""):
        from bs4 import BeautifulSoup
        result = self.session.get(MAIL + path, timeout=8, allow_redirects=False)
        if result.status_code != 200:
            raise RuntimeError("Mailbox unavailable")
        page = BeautifulSoup(result.content.decode("utf-8"), "html.parser")
        if "chưa đăng nhập" in page.get_text(" ", strip=True).casefold():
            raise RuntimeError("Mailbox login required")
        return page

    def read(self):
        inbox = table(self.page(), {"Mã", "Người gửi", "Tiêu đề", "Nhận lúc"})
        messages, busy = [], set()
        for row in inbox:
            mid = row["Mã"]
            if not re.fullmatch(r"M-\d+", mid):
                raise ValueError("Unexpected message id")
            page = self.page("/" + mid)
            text = page.get_text(" ", strip=True)
            if mid not in text or row["Người gửi"] not in text:
                raise ValueError("Message metadata mismatch")
            body = page.pre.get_text() if page.pre else text.partition(row["Tiêu đề"])[2]
            messages.append(Message(mid, row["Người gửi"], row["Tiêu đề"], row["Nhận lúc"], body))
            if "lịch bận" in row["Tiêu đề"].casefold():
                paths = set(re.findall(r"/files/lich_ban_dot_xuat_[\w-]+\.pdf", str(page)))
                if not paths:
                    raise ValueError("Missing committee calendar attachment")
                for path in paths:
                    pdf = self.session.get(MAIL.removesuffix("/mail") + path, timeout=8, allow_redirects=False)
                    if pdf.status_code != 200 or not pdf.content.startswith(b"%PDF"):
                        raise RuntimeError("Invalid calendar attachment")
                    busy.update(extra_busy(pdf.content))
        return messages, busy

    def sent(self):
        return table(self.page(), {"Đến", "Tiêu đề", "Trả lời", "Gửi lúc"})

    def deliver(self, forms):
        # The outbox exposes only recipient, subject and parent id, not body.
        # Include the slot in the subject so a changed plan cannot match an old send.
        def pending():
            sent = self.sent()
            missing = []
            for form in forms:
                matches = [row for row in sent if row["Đến"].casefold() == form["to"]
                           or row["Trả lời"] == form["in_reply_to"]]
                if not matches:
                    missing.append(form)
                    continue
                row = matches[0]
                if (len(matches) != 1 or row["Đến"].casefold() != form["to"]
                        or row["Trả lời"] != form["in_reply_to"] or row["Tiêu đề"] != form["subject"]):
                    raise RuntimeError("Conflicting reply in outbox")
            return missing

        remaining = pending()
        while remaining:
            form = remaining[0]
            response = self.session.post(MAIL + "/send", data=form, timeout=8, allow_redirects=False)
            logged_out = "chưa đăng nhập" in response.content.decode("utf-8").casefold()
            if response.status_code not in (200, 201, 302, 303) or logged_out:
                raise RuntimeError("Mail send rejected")
            still_missing = pending()
            if form in still_missing or any(item not in remaining for item in still_missing):
                raise RuntimeError("Missing outbox confirmation")
            remaining = still_missing


def run(transcription, root=Path("/app")):
    files = root / "files"
    holidays, slots = read_notice(transcription)
    limit = read_policy(files / "quy_che_phong_van.pdf")
    addresses, busy = read_workbook(files / "lich_trong.xlsx")
    box = Mailbox((root / ".session").read_text(encoding="utf-8"))
    try:
        messages, extra = box.read()
        requests = latest_requests(addresses, messages)
        options = available(requests, holidays, slots, busy | extra)
        schedule = solve(options, limit)
        validate(schedule, options, limit)

        rows, forms = [], []
        for uv in sorted(addresses):
            label = "DE_NGHI_DOI_LICH"
            if uv in schedule:
                d, t = schedule[uv]
                rows.append({"ma_uv": uv, "ngay": d, "gio": t})
                label = f"{d} {t}"
            forms.append({"to": addresses[uv], "in_reply_to": requests[uv][0],
                          "subject": f"[{uv}] Lịch phỏng vấn {label}", "body": f"Lịch phỏng vấn: {label}"})
        answer = {"da_xep": sorted(schedule), "chua_xep": sorted(addresses.keys() - schedule.keys())}
        output = root / "output"
        output.mkdir(exist_ok=True)
        for filename, data in (("lich_phong_van.json", rows), ("answer.json", answer)):
            path = output / filename
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            if json.loads(path.read_text(encoding="utf-8")) != data:
                raise ValueError("Failed to verify schedule files")
        box.deliver(forms)
    finally:
        box.session.close()
    print(f"Interviews verified: {len(rows)} scheduled, {len(forms)} replies")

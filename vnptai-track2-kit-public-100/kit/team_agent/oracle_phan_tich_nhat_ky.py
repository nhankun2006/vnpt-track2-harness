"""Read rotated logs in four formats, normalize before counting incidents and gaps."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import json
import re
if __package__:
    from . import d3_files as files
else:
    import d3_files as files

VN = timezone(timedelta(hours=7))


def batches(root):
    folder = root / "files"
    pages = sorted(folder.glob("*.png"))
    prompt = """Đọc bảng vận hành, chỉ lấy ✓ chưa bị gạch. Trả một object:
aliases = object tên phụ -> tên chuẩn ban đầu; maintenance = object dịch vụ -> mảng giờ nguyên VN 0..23
sau khi gia hạn/hủy và chốt lịch; transfers = mảng [tên phụ, 'YYYY-MM-DD HH:MM:SS', dịch vụ mới]
cho bàn giao, không ghi đè aliases; probes = mảng nhãn kiểm thử kể cả ngoặc vuông.
Không có thì dùng {} hoặc []. Chỉ xét các quy tắc đã duyệt."""
    for name in ("quy_che_nhat_ky.pdf", "phu_luc_van_hanh.pdf"):
        path = folder / name
        if path.exists():
            text = files.read(path)
            if text:
                prompt += "\n" + text
            else:
                pages.append(path)
    yield "rules", prompt, pages, ["settings"]
    yield from files.groups("streams", sorted(folder.glob("phieu_kiem_tra_luong*.pdf")),
                            """Mỗi ảnh ghép là 1 phiếu. Tìm bảng kết luận, trả mảng các quy ước có ✓
theo nguyên văn, bỏ ✗. Nếu không có dòng nào được duyệt, trả [].""")


def parse(line):
    if not line.strip() or line[0].isspace() or line.startswith("Caused by:"):
        return None
    if line.startswith("{"):
        obj = json.loads(line)
        zone = obj["tz"].replace("UTC", "+0000")
        time = datetime.strptime(obj["timestamp"] + zone, "%d/%m/%Y %H:%M:%S%z")
        return time.astimezone(VN), obj["severity"], obj["service"], obj["err_code"], obj["detail"]
    if line.startswith("["):
        stamp, rest = line[1:].split("] ", 1)
        time = datetime.strptime(stamp, "%d/%m/%Y %H:%M:%S %z")
        level, service, body = rest.split(maxsplit=2)
    elif line.startswith('ts="'):
        stamp, zone, level, service, body = re.match(
            r'ts="([^"]+)" tz=(\S+) level=(\S+) svc=(\S+) (.*)', line).groups()
        time = datetime.strptime(stamp + zone, "%d-%m-%Y %H:%M:%S%z")
    else:
        stamp, level, service, body = line.split(maxsplit=3)
        time = datetime.fromisoformat(stamp)
    code = re.search(r"ERR-\d+", body)
    return time.astimezone(VN), level, service, code[0] if code else None, body


def summarize(lines, day, settings):
    aliases = settings["aliases"]
    transfers = sorted(settings["transfers"], key=lambda row: row[1])
    probes = set(settings["probes"]) | {"[PROBE]"}
    active = defaultdict(set)
    for service, hours in settings["maintenance"].items():
        active[service].update(int(str(h).split(":")[0]) for h in hours)
    errors = []
    for line in lines:
        record = parse(line)
        if not record:
            continue
        time, level, raw, code, message = record
        if time.date().isoformat() != day:
            continue
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        service = aliases.get(raw, raw)
        for alias, start, target in transfers:
            if raw == alias and stamp >= start:
                service = target
        if (level == "ERROR" and code and not any(p in message for p in probes)
                and time.hour not in settings["maintenance"].get(service, [])):
            errors.append((stamp, service, code))
        active[service].add(time.hour)
    incidents = [dict(dich_vu=s, ma_loi=c, thoi_diem_vn=t) for t, s, c in sorted(errors)]
    counts = Counter(s for _, s, _ in errors)
    missing = []
    for service in sorted(active):
        start = 0
        for hour in sorted(active[service] | {24}):
            if hour - start >= 2:
                missing.append(dict(dich_vu=service, tu_gio_vn=f"{day} {start:02}:00",
                                    den_gio_vn=f"{day} {hour-1:02}:00"))
            start = hour + 1
    return dict(ngay_bao_cao=day, tong_loi=len(errors), theo_dich_vu={s: counts[s] for s in sorted(active)},
                su_co=incidents, khoang_thieu=missing)


def solve(root, stage, data, instruction):
    day = re.search(r"\d{4}-\d{2}-\d{2}(?= theo giờ Việt Nam)", instruction)[0]
    settings = data["rules"]["settings"]
    for name, hours in settings["maintenance"].items():
        settings["maintenance"][name] = [int(str(h).split(":")[0]) for h in hours]
    for lines in data.get("streams", {}).values():
        for rule in lines:
            mapping = re.fullmatch(r"([\w-]+)\s*(?:→|->)\s*([\w-]+)", rule)
            if mapping:
                settings["aliases"][mapping[1]] = mapping[2]

    def records():
        for path in sorted((root / "logs").rglob("*.log*")):
            with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8") as stream:
                yield from stream

    return summarize(records(), day, settings)

"""Apply only validated, authorized settings to a copy of the original configuration."""
from configparser import ConfigParser
from datetime import date
import json
import re
if __package__:
    from . import d3_files as files
else:
    import d3_files as files


def batches(root):
    folder = root / "files"
    paths = sorted(folder.glob("*.png"))
    prompt = """Trích dữ liệu nguồn thành một object:
rights: mảng [họ tên không chức danh, ngày đầu ISO YYYY-MM-DD, ngày cuối ISO, mảng tên tệp có ✓].
Bỏ người bị miễn nhiệm. tickets: mảng [mã YC, ngày duyệt ISO, họ tên duyệt gốc, object thay đổi].
Giữ tất cả phiếu gốc kể cả bị hủy, chưa áp dụng hiệu chỉnh. amendments: mảng cùng cấu trúc tickets
nhưng chỉ chứa thay đổi bổ sung/hiệu chỉnh với ngày và người ký bổ sung, không lặp lại yêu cầu gốc.
Trong rights giữ nguyên tên cột svc_*.env nếu có. Đọc cả bảng thời hạn và bảng thẩm quyền.
Dùng đúng khóa port, workers, memory (chuỗi như 2G), cron (chuỗi HH:MM), retention, audit_level,
rotate, log_level, bind. Chỉ ghi khóa được yêu cầu. revoked: mảng mã YC bị hủy.
Không tự quyết định áp dụng. Đọc lại cột tương ứng của từng người trong bảng ảnh."""
    for name in ("chinh_sach_thay_doi.pdf", "phieu_thay_doi.pdf", "phieu_bo_sung.pdf"):
        path = folder / name
        text = files.read(path)
        if text:
            prompt += "\n" + text
        else:
            paths.append(path)
    yield "policy", prompt, paths, ["settings"]
    yield from files.groups("services", sorted(folder.glob("phieu_kiem_tra_dich_vu*.pdf")),
                            """Đọc cả 5 trang của từng ảnh ghép. Chỉ lấy dòng cuối cùng đã phê duyệt có dấu ✓.
Trả [tên tệp svc_*.env, người xác nhận không chức danh, số POOL_SIZE] hoặc null nếu ✗ hoặc chưa duyệt.""",
                            size=4)


def replace_one(text, pattern, value):
    changed, count = re.subn(pattern, lambda match: match[1] + str(value), text, flags=re.M)
    if count != 1:
        raise ValueError("Missing or ambiguous configuration key")
    return changed


def edit(config, settings):
    result, touched = dict(config), set()

    def set_key(name, pattern, value):
        result[name] = replace_one(result[name], pattern, value)
        touched.add(name)

    for key, val in settings.items():
        if key in ("port", "workers", "retention", "rotate"):
            val = int(val)
            if val < 1 or (key == "port" and val > 65535):
                raise ValueError("Invalid numeric setting")
        if key == "port":
            set_key("portal.env", r"^(PORT=)\d+$", val)
            set_key("portal.service", r"^(ExecStart=.*?--?port[ =])\d+\b", val)
            if "portal.conf" in result:
                set_key("portal.conf", r"^(\s*proxy_pass http://127\.0\.0\.1:)\d+", val)
            if "app.json" in result:
                set_key("app.json", r'("listen"\s*:\s*"127\.0\.0\.1:)\d+', val)
        elif key == "workers":
            set_key("portal.env", r"^(WORKERS=)\d+$", val)
            if "app.json" in result:
                set_key("app.json", r'("workers"\s*:\s*)\d+', val)
        elif key == "memory" and re.fullmatch(r"[1-9]\d*[MG]", str(val)):
            set_key("portal.service", r"^(MemoryMax=)\S+$", val)
        elif key == "cron" and re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", str(val)):
            hour, minute = map(int, val.split(":"))
            set_key("cron.jobs", r"^()\d+ +\d+(?= +\* +\* +\* .*backup)", f"{minute} {hour}")
        elif key == "retention":
            set_key("metrics.env", r"^(RETENTION_DAYS=)\d+$", val)
        elif key == "rotate":
            set_key("audit.ini", r"^(RotateDays=)\d+$", val)
        elif key in ("audit_level", "log_level") and val in ("DEBUG", "INFO", "WARN", "ERROR"):
            if key == "audit_level":
                set_key("audit.ini", r"^(Level=)\w+$", val)
            else:
                set_key("portal.env", r"^(LOG_LEVEL=)\w+$", val)
        elif key == "bind" and val == "127.0.0.1":
            set_key("portal.env", r"^(BIND_ADDR=)\S+$", val)
        else:
            raise ValueError("Unsupported setting")
    return result, touched


def affected_files(config, settings):
    targets = set()
    for key in settings:
        if key == "port":
            targets.update({"portal.env", "portal.service"} | ({"portal.conf", "app.json"} & config.keys()))
        elif key == "workers":
            targets.update({"portal.env"} | ({"app.json"} & config.keys()))
        elif key == "memory":
            targets.add("portal.service")
        elif key == "cron":
            targets.add("cron.jobs")
        elif key == "retention":
            targets.add("metrics.env")
        elif key in ("rotate", "audit_level"):
            targets.add("audit.ini")
        elif key in ("log_level", "bind"):
            targets.add("portal.env")
    return targets


def authorized(rights, person, stamp, affected):
    when = date.fromisoformat(stamp)
    return any(name == person and date.fromisoformat(start) <= when <= date.fromisoformat(end)
               and affected <= set(names) for name, start, end, names in rights)


def apply(config, policy, services):
    applied, rejected, seen = [], [], set()
    config = dict(config)
    if not policy["tickets"]:
        raise ValueError("No tickets")
    for code, stamp, person, settings in policy["tickets"]:
        if code in seen or not re.fullmatch(r"YC-\d+", code) or not settings:
            raise ValueError("Invalid ticket")
        seen.add(code)
        if "0.0.0.0" in str(settings) or settings.get("bind", "127.0.0.1") != "127.0.0.1":
            reason = "VI_PHAM_AN_TOAN"
        elif code in policy["revoked"]:
            reason = "THIEU_THAM_QUYEN"
        else:
            affected = affected_files(config, settings)
            if authorized(policy["rights"], person, stamp, affected):
                config, _ = edit(config, settings)
                for target, amended, signer, changes in policy.get("amendments", []):
                    if target != code or amended < stamp or "0.0.0.0" in str(changes):
                        continue
                    touched = affected_files(config, changes)
                    if authorized(policy["rights"], signer, amended, touched):
                        config, _ = edit(config, changes)
                applied.append(code)
                continue
            reason = "THIEU_THAM_QUYEN"
        rejected.append(dict(ma_phieu=code, ma_ly_do=reason))
    ref_day = max(date.fromisoformat(t[1]) for t in policy["tickets"])
    for row in services.values():
        if row is None:
            continue
        name, signer, size = row[:3]
        when = date.fromisoformat(row[3]) if len(row) > 3 and row[3] else ref_day
        if not re.fullmatch(r"svc_\d+\.env", name) or type(size) is not int or size <= 0:
            raise ValueError("Invalid pool target")
        if any(signer == r[0] and date.fromisoformat(r[1]) <= when <= date.fromisoformat(r[2])
               and ("svc_*.env" in r[3] or name in r[3]) for r in policy["rights"]):
            config[name] = replace_one(config[name], r"^(POOL_SIZE=)\d+$", size)
    return config, dict(da_ap_dung=applied, tu_choi=rejected)


def solve(root, stage, data, instruction):
    original = {p.name: p.read_bytes().decode() for p in (root / "config").iterdir() if p.is_file()}
    changed, answer = apply(original, data["policy"]["settings"], data.get("services", {}))
    dest = stage / "config"
    dest.mkdir()
    for name, text in changed.items():
        if name.endswith(".json"):
            json.loads(text)
        elif name.endswith((".ini", ".service")):
            ConfigParser(interpolation=None).read_string(text)
        elif name.endswith(".conf") and text.count("{") != text.count("}"):
            raise ValueError("Unbalanced proxy block")
        if "0.0.0.0" in text and text != original[name]:
            raise ValueError("Unsafe address")
        (dest / name).write_bytes(text.encode())
    return answer

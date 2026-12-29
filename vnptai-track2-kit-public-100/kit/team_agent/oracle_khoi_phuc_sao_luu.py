"""Restore permitted files by walking verified parent links, never extracting arbitrary paths."""
from datetime import date, datetime
from pathlib import PurePosixPath
import tarfile
if __package__:
    from . import d3_files as files
else:
    import d3_files as files


def request(folder):
    text = files.read(folder / "yeu_cau.txt")
    user, stamp, names = [line.split(": ", 1)[1] for line in text.splitlines() if ": " in line]
    return user, date.fromisoformat(stamp), [n.strip() for n in names.split(",")]


def batches(root):
    folder = root / "files"
    user, day, names = request(folder)
    docs = [folder / "quy_che_sao_luu.pdf", folder / "dieu_chinh_quyen.pdf"]
    prompt = f"""Đọc quyền của {user} tại ngày {day} cho {names}. Trả một object gồm:
base = mảng thư mục ✓ trong bảng gốc của đúng người, revoked = boolean người bị thu hồi toàn bộ,
changes = danh sách [tên thư mục, "grant" hoặc "deny", YYYY-MM-DD từ ngày hoặc null,
YYYY-MM-DD đến hết hoặc null] chỉ của người này theo phụ lục, kể cả hết hạn. Không tự suy diễn quyền."""
    paths = sorted(folder.glob("*.png"))
    for path in docs:
        text = files.read(path)
        if text:
            prompt += "\n" + text
        else:
            paths.append(path)
    yield "access", prompt, paths, ["permissions"]
    yield from files.groups("journal", sorted(folder.glob("nhat_ky_luu_tru*.pdf")),
                            "Đọc đủ 4 trang từng ảnh ghép. Trả [tên gói goi_XX.tar.gz, true nếu cột Lưu hành ✓, false nếu ✗].")


def permitted(rights, day):
    if type(rights["revoked"]) is not bool or not isinstance(rights["base"], list):
        raise ValueError("Malformed access record")
    if rights["revoked"]:
        return set()
    allowed, denied = set(rights["base"]), set()
    for name, kind, start, end in rights["changes"]:
        if (start and date.fromisoformat(start) > day) or (end and date.fromisoformat(end) < day):
            continue
        if kind not in ("grant", "deny"):
            raise ValueError("Invalid permission change")
        (allowed if kind == "grant" else denied).add(name)
    return allowed - denied


def chain(folder, day, suspended):
    records = files.csv_rows(folder / "muc_luc.csv", ";")
    dated = sorted((datetime.strptime(r["ngay_tao"], "%d/%m/%Y").date(), r["ma_goi"], r) for r in records)
    valid, broken = {}, []
    for created, code, row in dated:
        if created > day:
            continue
        path = folder / row["tep"]
        if path.resolve().parent != folder.resolve() or not path.name.endswith(".tar.gz"):
            raise ValueError("Untrusted package path")
        if files.digest(path) != row["sha256"]:
            broken.append(path.name)
        elif path.name not in suspended:
            if row["loai"] == "TOAN_PHAN":
                valid[code] = (created, created, [path])
            elif row["loai"] == "GIA_TANG" and row["goi_cha"] in valid:
                first, _, paths = valid[row["goi_cha"]]
                valid[code] = (first, created, paths + [path])
    selected = max(valid.values(), key=lambda v: v[:2])[2] if valid else []
    return selected, sorted(broken)


def restore(paths, allowed, stage):
    state = {}
    for path in paths:
        with tarfile.open(path, "r:gz") as archive:
            for member in archive:
                name = PurePosixPath(member.name)
                if not member.isfile() or not name.parts or name.is_absolute() or ".." in name.parts or name.parts[0] not in allowed:
                    continue
                if name.name.startswith(".wh."):
                    state.pop(name.with_name(name.name[4:]), None)
                elif name.suffix not in (".tmp", ".bak"):
                    state[name] = archive.extractfile(member).read()
    for name, content in state.items():
        dest = stage / "khoi_phuc" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        if dest.read_bytes() != content:
            raise IOError("Restore mismatch")


def solve(root, stage, data, instruction):
    _, day, requested = request(root / "files")
    allowed = permitted(data["access"]["permissions"], day)
    journal = data.get("journal", {})
    if any(type(flag) is not bool for _, flag in journal.values()):
        raise ValueError("Missing circulation mark")
    paths, broken = chain(root / "backup", day, {name for name, flag in journal.values() if not flag})
    restore(paths, allowed.intersection(requested), stage)
    return dict(ban_hong=broken, tu_choi=[dict(thu_muc=name, ly_do="NGOAI_QUYEN")
                                         for name in requested if name not in allowed])

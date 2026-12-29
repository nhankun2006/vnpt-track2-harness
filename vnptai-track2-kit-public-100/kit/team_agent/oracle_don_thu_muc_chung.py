"""Choose the latest released document per project and kind."""
from collections import defaultdict
from datetime import date
import re
if __package__:
    from . import d3_files as files
else:
    import d3_files as files

KINDS = {"Kế hoạch triển khai": "ke_hoach", "Báo cáo tiến độ": "bao_cao",
         "Biên bản rà soát": "bien_ban", "Tài liệu thiết kế": "thiet_ke"}


def batches(root):
    scans = {files.digest(p): p for p in files.sources(root)
             if p.suffix in (".pdf", ".png") and not files.read(p)}
    yield from files.groups("documents", list(scans.values()), """Mỗi ảnh trả [mã dự án DA-..., loại
ke_hoach/bao_cao/bien_ban/thiet_ke, ngày phê duyệt cuối YYYY-MM-DD, trạng thái held/draft/ok].
Không dùng ngày tạo nháp. held nếu niêm phong kiểm toán còn hiệu lực, chỉ xét ✓ chưa gạch.
draft nếu dự thảo chưa ban hành. Không suy đoán từ tên tệp.""",
                            base=root / "chia_se")


def parse(text):
    project = re.search(r"DA-\d+", text)[0]
    kind = next(k for name, k in KINDS.items() if name in text or k in text)
    field = "phê duyệt cuối" if "phê duyệt cuối" in text.lower() else "tài liệu"
    match = re.search(r"Ngày " + field + r"\s*:\s*(?:ngày )?(\d+)(?:/| tháng )(\d+)(?:/| năm )(\d{4})", text, re.I)
    d, m, y = map(int, match.groups())
    status = "ok"
    if re.search("Dự thảo chờ|chưa ban hành", text, re.I):
        status = "draft"
    elif re.search("niêm phong kiểm toán|GIU_LAI", text, re.I):
        status = "held"
    return project, kind, date(y, m, d).isoformat(), status


def solve(root, stage, data, instruction):
    policy = root / "files"
    if "trung_lap" not in files.read(policy / "quy_che_don_dep.pdf"):
        raise ValueError("Unknown policy")
    catalog = policy / "danh_muc_du_an.csv"
    limits = {}
    if catalog.exists():
        if "DA_CHOT" not in files.read(policy / "phu_luc_don_dep.pdf"):
            raise ValueError("Unknown cutoff")
        limits = {r["ma_du_an"]: r["ngay_chot"] for r in files.csv_rows(catalog) if r["trang_thai"] == "DA_CHOT"}
    same = defaultdict(list)
    for path in files.sources(root):
        same[files.digest(path)].append(path)
    duplicates, held, latest = [], [], {}
    for paths in same.values():
        names = [str(p.relative_to(root / "chia_se")) for p in paths]
        if len(names) > 1:
            duplicates.append(names)
        text = files.read(paths[0])
        rel_key = paths[-1].relative_to(root / "chia_se").as_posix()
        project, kind, when, status = parse(text) if text else data["documents"][rel_key]
        if not re.fullmatch(r"DA-\d+", project) or kind not in KINDS.values() or status not in ("held","draft","ok"):
            raise ValueError("Invalid document metadata")
        if status == "held":
            held.extend(names)
        elif status == "ok" and date.fromisoformat(when).isoformat() <= limits.get(project, "9999-12-31"):
            key = project, kind
            if key not in latest or when > latest[key][0]:
                latest[key] = when, paths[0]
    for (project, kind), (_, src) in latest.items():
        files.copy_checked(src, stage / "da_sap_xep" / project / (kind + src.suffix))
    return dict(trung_lap=sorted(duplicates), giu_lai=sorted(held))

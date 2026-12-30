"""Bounded D3 document review. The model interprets policy and scans, Python handles file operations."""
from datetime import date, datetime
import json
from pathlib import Path
import re
import shutil
import tempfile

if __package__:
    from . import d3_tools as tools
else:
    import d3_tools as tools

BACKUP = "d3.khoi-phuc-sao-luu"
LOGS = "d3.phan-tich-nhat-ky"
PII = "d3.ra-soat-du-lieu-ca-nhan"
CONFIG = "d3.sua-cau-hinh"
CLEAN = "d3.don-thu-muc-chung"
FAMILIES = {CLEAN, BACKUP, LOGS, PII, CONFIG}

# Separate high volume scans from the governing documents. Each panel keeps
# every page of its source, including out-of-order approval and revocation pages.
SUPPLEMENTS = {
    BACKUP: ("nhat_ky_luu_tru_", "journal",
             'Mỗi phiếu trả tên gói và dấu Lưu hành ở bảng ngày niêm yết. '
             'Đọc đúng tên gói trên phiếu, không suy từ số phiếu. '
             'Ví dụ {"0":{"file":"goi_01.tar.gz","active":true}}. ✓ là true, ✗ là false.'),
    LOGS: ("phieu_kiem_tra_luong_", "streams",
           'Mỗi phiếu chỉ lấy ánh xạ được đánh ✓ ở bảng kết luận. Bỏ dòng ✗. '
           'Trả ánh xạ tên phụ sang tên chuẩn hoặc {} nếu không có. Ví dụ {"0":{"alias":"service"},"1":{}}.'),
    CONFIG: ("phieu_kiem_tra_dich_vu_", "services",
             'Đọc bảng phê duyệt của từng phiếu, bỏ đề xuất chưa duyệt. '
             'Nếu ✗ trả null. Nếu ✓ trả tên tệp, họ tên người ký không kèm chức danh và POOL_SIZE. '
             'Mỗi khóa có giá trị null hoặc object với file, signer và size nguyên dương.'),
}

LOG_PROMPT = """Đọc quy chế, mọi bảng và phụ lục. Trả đúng một JSON:
{"aliases":{"tên phụ":"dịch vụ chuẩn"},"maintenance":{"dịch vụ chuẩn":[3,4]},
"transfers":[["tên phụ","YYYY-MM-DD HH:MM:SS","dịch vụ mới"]],"probes":["[PROBE]"]}
Chỉ lấy dòng ✓. Giữ ánh xạ ban đầu trước bàn giao. Gộp gia hạn, bỏ giờ bị hủy.
Giờ bảo trì là số nguyên giờ VN. Giữ cả dịch vụ không bảo trì với [].
Không có ánh xạ thì {}, không có bàn giao thì []. Không chép giá trị ví dụ."""

CONFIG_PROMPT = """Chép dữ kiện, không quyết định duyệt. Trả JSON đúng dạng sau:
{"rights":{"Họ Tên":{"from":"DD/MM/YYYY","to":"DD/MM/YYYY","files":["portal.env"]}},
"tickets":{"YC-123":{"day":"YYYY-MM-DD","signer":"Họ Tên","changes":{"port":8081}}},
"amendments":[{"id":"YC-123","day":"YYYY-MM-DD","signer":"Họ Tên","changes":{"memory":"2G"}}],
"revoked":["YC-456"]}
Trong rights chép đủ các cột ✓ cho từng người, giữ nguyên svc_*.env, bỏ người đã miễn nhiệm.
Trong rights chép nguyên văn ngày/tháng/năm có dấu / trên ảnh, không đổi thứ tự.
Đọc bảng hiệu lực riêng nếu có. Tên đầy đủ không kèm chức danh, dùng cùng cách viết ở mọi bảng.
Chép đủ mọi mã YC trong danh sách gốc, kể cả bị hủy. Lấy ngày phê duyệt, người ký và giá trị MỚI.
Hiệu chỉnh ghi riêng trong amendments với người ký và ngày ký bổ sung. Không có thì [].
Chỉ dùng khóa port, workers, memory ("2G"), cron ("HH:MM"), retention, rotate, audit_level,
log_level, bind ("0.0.0.0" nếu yêu cầu mở mạng). Không lấy giá trị ví dụ."""

PII_PROMPT = """Đối chiếu bảng loại trừ với quy chế. Trả JSON {"excluded":["..."]} chứa
tất cả mã ngoại lệ được liệt kê trong bảng, giữ số 0 đầu, không thêm ví dụ trong quy chế."""
IMAGE_PROMPT = """Đây là bước OCR nội bộ. Chỉ chép các dòng có mã/số đang có hiệu lực,
mỗi dòng là chuỗi "nhãn: giá trị". Chép đủ từng nhóm chữ số, cả số 0 đầu và chữ cái hộ chiếu.
Không tự phân loại CCCD/SDT. Không chép tên người. Dòng không có cột dấu vẫn xét.
Bỏ dòng ✗, gạch ngang, đã hủy, mã số thuế/MST, tổng đài, điện thoại bàn, mã loại trừ.
Mỗi khóa là chỉ số trong ngoặc vuông; giá trị là mảng chuỗi "nhãn: giá trị" hoặc [].
Chép chính xác từng dòng từ ảnh. Không thêm dữ liệu minh họa.
Python sẽ kiểm tra định dạng và chỉ ghi tên loại vào báo cáo cuối."""


# Labels of struck or sample values. OCR may copy them despite the prompt.
REJECTED_LABEL = re.compile(r"đã\s+(?:hủy|huỷ|xóa|xoá)|thử\s+nghiệm|mẫu\s+thử|\(bỏ\)", re.I)


def request(folder):
    lines = tools.read_document(folder / "yeu_cau.txt").splitlines()
    user, day, roots = [line.split(":", 1)[1].strip() for line in lines if ":" in line]
    return user, date.fromisoformat(day).isoformat(), [s.strip() for s in roots.split(",")]


DOC_PROMPT = """Với từng chỉ số, trả [mã dự án,mã loại,ngày duyệt YYYY-MM-DD,trạng thái].
Ví dụ {"0":["DA-123","bien_ban","2026-12-31","ok"]}. Dùng ke_hoach, bao_cao, bien_ban,
thiet_ke. held nếu đang niêm phong, draft nếu chưa ban hành, còn lại ok.
Xem cả trang sau. Chỉ đọc hàng ✓ không gạch ngang. Không lấy ngày tạo nháp.
Không tự loại bản cũ, bản trùng hoặc quá hạn. Nếu không có chỉ số trả {}."""


def mask_cancelled_labels(sheet_path):
    """Hide struck text on a scratch sheet only. Keep borders and adjacent tick columns."""
    from PIL import Image, ImageDraw

    with Image.open(sheet_path) as image:
        page = image.convert("RGB")
    draw = ImageDraw.Draw(page)
    width, height = page.size
    ink = page.convert("L").point(lambda p: int(p < 160)).tobytes()
    for line in re.finditer(rb"\x01{60,}", ink):
        y, x = divmod(line.start(), width)
        length = len(line[0])
        if y < 10 or y + 10 >= height or x + length > width:
            continue
        # A strike intersects glyphs on both sides. Borders have white padding,
        # solid banners have no gaps. Require whitespace above and below the text.
        def density(offset):
            start = line.start() + offset * width
            return sum(ink[start:start + length]) / length

        if (all(0.08 < density(i) < 0.85 for i in (-2, 2))
                and max(density(-9), density(9)) < 0.05):
            draw.rectangle((x, y - 8, x + length - 1, y + 8), fill="white")
    page.save(sheet_path)


def document_date(body):
    """Prefer a labeled final approval over repeated dates or neighboring versions."""
    for label in ("Ngày phê duyệt cuối", "Ngày tài liệu"):
        match = re.search(label + r"\s*:\s*(?:ngày\s+)?(\d{1,2})(?:/|\s+tháng\s+)"
                          r"(\d{1,2})(?:/|\s+năm\s+)(\d{4})", body, re.I)
        if match:
            day, month, year = map(int, match.groups())
            return date(year, month, day).isoformat()
    return None


def document_groups(source):
    groups = {}
    for item in tools.inventory_files(source):
        groups.setdefault(item["sha256"], []).append(item["rel_path"])
    return list(groups.values())


def organize(root, stage, records):
    source = root / "chia_se"
    catalog = root / "files/danh_muc_du_an.csv"
    cutoffs = {row["ma_du_an"]: date.fromisoformat(row["ngay_chot"])
               for row in tools.read_csv_rows(catalog) if row["trang_thai"] == "DA_CHOT"} if catalog.exists() else {}
    groups = document_groups(source)
    held, latest = [], {}
    dest = stage / "da_sap_xep"
    dest.mkdir()
    for paths in groups:
        original = source / paths[0]
        project, kind, day, status = records[original.relative_to(root).as_posix()]
        day = document_date(tools.read_document(original)) or day
        if status == "held":
            held.extend(paths)
        elif status == "ok" and date.fromisoformat(day) <= cutoffs.get(project, date.max):
            key = project, kind
            if key not in latest or day > latest[key][0]:
                latest[key] = day, original
    for (project, kind), (_, original) in latest.items():
        (dest / project).mkdir(exist_ok=True)
        shutil.copyfile(original, dest / project / (kind + original.suffix))
    return {"trung_lap": sorted(g for g in groups if len(g) > 1), "giu_lai": sorted(held)}


def prepare(family, work, root=Path("/app")):
    """Build an inventory and review batches in private scratch space during run()."""
    work = Path(work)
    folder = root / "files"
    before = tools.snapshot_tree_hashes(root)
    extra = []
    policy = []
    text = []
    ticket_days = {}
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix == ".csv":
            continue
        if family in SUPPLEMENTS and path.name.startswith(SUPPLEMENTS[family][0]):
            extra.append(path)
            continue
        body = tools.read_document(path)
        if family == CONFIG and path.name == "phieu_thay_doi.pdf" and body:
            # Text PDFs may wrap a date across two lines inside a table cell.
            ticket_days = {code: date.fromisoformat(re.sub(r"\s+", "", day)).isoformat()
                           for code, day in re.findall(r"(YC-\d+)\s+(\d{4}-\s*\d{2}-\s*\d{2})", body)}
        if body:
            text.append(path.name + "\n" + body)
        else:
            policy.append(path)

    if family == CLEAN:
        prompt = DOC_PROMPT
        keys = []
        for paths in document_groups(root / "chia_se"):
            path = root / "chia_se" / paths[0]
            body = tools.read_document(path)
            if body:
                text.append(f"[{len(keys)}] {body}")
                keys.append(path.relative_to(root).as_posix())
            else:
                extra.append(path)
    elif family == BACKUP:
        user, day, names = request(folder)
        prompt = (f"Chép dữ kiện của riêng {user} tại {day}, thư mục yêu cầu {names}. "
                  'Trả {"base":["thư mục có dấu ✓ ở bảng gốc"],"revoked":false,'
                  '"changes":[{"folder":"tên thư mục","grant":true,"from":null,"to":"YYYY-MM-DD"}]}. '
                  'revoked chỉ true khi bị thu hồi toàn bộ. grant true nếu cấp, false nếu tạm khóa. '
                  'Chép mọi thay đổi kể cả đã hết hạn, null nếu không ghi mốc. Không có thay đổi thì [].')
    elif family == LOGS:
        prompt = LOG_PROMPT
    elif family == CONFIG:
        prompt = CONFIG_PROMPT + "\nTệp thực tế: " + ", ".join(sorted(p.name for p in (root / "config").iterdir()))
    elif family == PII:
        prompt = PII_PROMPT
        extra = [Path(x["abs_path"]) for x in tools.inventory_files(root / "chia_se", include_text_probe=True)
                 if x["ext"] in (*tools.IMAGE_SUFFIXES, ".pdf") and not x["has_text"]]
    else:
        raise ValueError("Unsupported D3 family")

    sheets = tools.build_visual_sheets(policy, work, prefix="policy", items_per_sheet=4)
    batches = [dict(kind=family, prompt=prompt + "\n" + "\n".join(text),
                    images=[Path(s["sheet_path"]).name for s in sheets], keys=[])]
    if family == CLEAN:
        batches[0].update(keys=keys, indices=list(map(str, range(len(keys)))))
    if ticket_days:
        batches[0]["ticket_days"] = ticket_days
    if extra:
        if family == CLEAN:
            kind, question = "documents", DOC_PROMPT
        elif family == PII:
            kind, question = "pii_rows", IMAGE_PROMPT
        else:
            kind, question = SUPPLEMENTS[family][1:]
        scans = tools.build_visual_sheets(extra, work, prefix=kind, base_dir=root,
                                          items_per_sheet=6 if family == PII else 4,
                                          max_dim=3000, focus_tables=family in (PII, CONFIG),
                                          drop_rejected=family == PII)
        for sheet in scans:
            if family == CLEAN:
                mask_cancelled_labels(sheet["sheet_path"])
            keys = [item["key"] for item in sheet["items"]]
            indices = [str(item["index"]) for item in sheet["items"]]
            batches.append(dict(kind=kind, keys=keys, indices=indices,
                                images=[Path(sheet["sheet_path"]).name],
                                prompt=question + "\nDùng đúng các khóa chỉ số trong ngoặc vuông: "
                                + ", ".join(indices) + ". Không bỏ sót khóa."))
    tools.write_json_checked(work / "d3-before.json", before)
    tools.write_json_checked(work / "d3-review.json", batches)


def unique_fields(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Có khóa JSON trùng, cần mỗi khóa đúng một lần")
    return result


def parse_review(batch, content):
    """Check coverage before accepting a batch. Retry only the affected sheet."""
    if not content or "{" not in content:
        raise ValueError("Cần một object JSON")
    obj, _ = json.JSONDecoder(object_pairs_hook=unique_fields).raw_decode(content[content.index("{"):])
    kind = batch["kind"]
    if kind == BACKUP:
        if not (isinstance(obj.get("base"), list) and type(obj.get("revoked")) is bool
                and isinstance(obj.get("changes"), list)):
            raise ValueError("Cần base và changes dạng mảng, revoked true hoặc false")
        for row in obj["changes"]:
            if type(row["grant"]) is not bool or not row["folder"]:
                raise ValueError("Thiếu folder hoặc grant")
            interval(row)
    elif kind == LOGS:
        if not (isinstance(obj.get("aliases"), dict) and isinstance(obj.get("maintenance"), dict)
                and isinstance(obj.get("probes"), list) and isinstance(obj.get("transfers"), list)):
            raise ValueError("Cần aliases, maintenance dạng object và probes, transfers dạng mảng")
    elif kind == CONFIG:
        if not (isinstance(obj.get("tickets"), dict) and obj["tickets"] and isinstance(obj.get("rights"), dict)
                and isinstance(obj.get("amendments"), list) and isinstance(obj.get("revoked"), list)):
            raise ValueError("Cần tickets, rights là object, amendments, revoked là mảng")
        if batch.get("ticket_days"):
            days = {key: row["day"] for key, row in obj["tickets"].items()}
            if days != batch["ticket_days"]:
                raise ValueError("Đối chiếu lại mã và ngày duyệt trong phiếu gốc: "
                                 + json.dumps(batch["ticket_days"], sort_keys=True))
        for rights in obj["rights"].values():
            # Preserve the printed order. Asking the model to convert ambiguous
            # DD/MM dates to ISO can silently switch the month and day.
            for bound in ("from", "to"):
                try:
                    rights[bound] = datetime.strptime(rights[bound], "%d/%m/%Y").date().isoformat()
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError("Chép nguyên văn from và to dạng DD/MM/YYYY trong rights") from exc
            interval(rights)
            if not isinstance(rights["files"], list):
                raise ValueError("files phải là danh sách")
        for code in obj["tickets"]:
            if not re.fullmatch(r"YC-\d+", code):
                raise ValueError("Mã phiếu sai định dạng")
        for row in [*obj["tickets"].values(), *obj["amendments"]]:
            date.fromisoformat(row["day"])
            if not row["signer"] or not isinstance(row["changes"], dict) or not row["changes"]:
                raise ValueError("Mỗi phiếu cần signer và changes dạng object")
            tools.affected_config_files(set(), row["changes"])
    elif kind == PII:
        if not isinstance(obj.get("excluded"), list) or not all(isinstance(x, str) for x in obj["excluded"]):
            raise ValueError("excluded phải là mảng chuỗi")
    else:
        if set(obj) != set(batch["indices"]):
            raise ValueError("Khóa JSON phải là " + ", ".join(batch["indices"]))
        for key, value in obj.items():
            if kind in (CLEAN, "documents"):
                if not (isinstance(value, list) and len(value) == 4 and all(isinstance(v, str) for v in value)
                        and re.fullmatch(r"DA-[0-9]+", value[0])
                        and value[1] in ("ke_hoach", "bao_cao", "bien_ban", "thiet_ke")
                        and value[3] in ("ok", "draft", "held")):
                    raise ValueError(f"Sai mã dự án, loại hoặc trạng thái ở {key}")
                value[2] = date.fromisoformat(value[2]).isoformat()
            if kind == "pii_rows":
                if not isinstance(value, list) or not all(isinstance(row, str) and ":" in row
                                                          and re.search(r"\d", row) for row in value):
                    raise ValueError(f"Cần danh sách chuỗi nhãn: giá trị hoặc [] cho {key}")
                rows = [row for row in value if not REJECTED_LABEL.search(row.split(":", 1)[0])]
                obj[key] = sorted(tools.scan_pii_text("\n".join(rows), excluded=batch["excluded"]))
            if kind == "images" and not (isinstance(value, list) and all(v in tools.PII_TYPES for v in value)):
                raise ValueError(f"Giá trị {key} phải là mảng loại, ví dụ []")
            if kind == "journal" and not (isinstance(value, dict) and type(value.get("active")) is bool
                                           and str(value.get("file")).endswith(".tar.gz")):
                raise ValueError(f"Cần file và active dạng boolean cho {key}")
            if kind == "streams" and not (isinstance(value, dict) and all(isinstance(v, str) for v in value.values())):
                raise ValueError(f"Cần object ánh xạ hoặc {{}} cho {key}")
            if kind == "services" and value is not None and not (
                isinstance(value, dict) and isinstance(value.get("signer"), str)
                and re.fullmatch(r"svc_\d+\.env", str(value.get("file"))) and type(value.get("size")) is int
                and value["size"] > 0
            ):
                raise ValueError(f"Cần file, signer, size nguyên dương hoặc null cho {key}")
        return dict(zip(batch["keys"], (obj[i] for i in batch["indices"]), strict=True))
    return obj


def interval(row):
    first = date.fromisoformat(row["from"]) if row.get("from") else date.min
    last = date.fromisoformat(row["to"]) if row.get("to") else date.max
    if first > last:
        raise ValueError("Invalid date interval")
    return first, last


def in_effect(row, day):
    first, last = interval(row)
    return first <= date.fromisoformat(day) <= last


def permitted_folders(facts, day, requested):
    if facts["revoked"]:
        return set()
    granted, denied = set(facts["base"]), set()
    for change in facts["changes"]:
        if in_effect(change, day):
            (granted if change["grant"] else denied).add(change["folder"])
    return (granted - denied).intersection(requested)


def restore(root, stage, facts, journal):
    _, day, requested = request(root / "files")
    allowed = permitted_folders(facts, day, requested)
    records = tools.verify_tar_catalog(root / "backup/muc_luc.csv", root / "backup")
    suspended = {r["file"] for r in journal.values() if not r["active"]}
    chain, broken = tools.select_backup_chain(records, day, suspended=suspended)
    if not chain and allowed:
        raise ValueError("No verified backup chain")
    tools.extract_backup_chain([r["abs_path"] for r in chain], stage / "khoi_phuc", allowed_roots=allowed)
    return {"ban_hong": broken, "tu_choi": [
        {"thu_muc": name, "ly_do": "NGOAI_QUYEN"} for name in requested if name not in allowed
    ]}


def maintenance_schedule(base, appendix, day):
    """Apply explicit full cancellations and extensions after the base table."""
    schedule = {name: {int(str(hour).split(":")[0]) for hour in hours}
                for name, hours in base.items()}
    heading = re.search(r"PHỤ LỤC[^\n]*?(\d{4}-\d{2}-\d{2})", appendix, re.I)
    if not heading or heading[1] == day:
        sections = re.split(r"(?im)^\s*(Hủy|Gia hạn) bảo trì dịch vụ ([\w.-]+)\s*:", appendix)
        for action, name, text in zip(sections[1::3], sections[2::3], sections[3::3], strict=True):
            if action.casefold() == "hủy" and "toàn bộ" in text.casefold():
                schedule[name] = set()
            elif action.casefold() == "gia hạn":
                schedule.setdefault(name, set()).update(int(h) for h in re.findall(r"\b(\d{1,2}):00\b", text))
    if any(not 0 <= hour < 24 for hours in schedule.values() for hour in hours):
        raise ValueError("Invalid maintenance hour")
    return {name: sorted(hours) for name, hours in schedule.items()}


def report_logs(root, instruction, rules, streams):
    day = re.search(r"\d{4}-\d{2}-\d{2}", instruction)[0]
    records = tools.iter_log_records(root / "logs", target_date=day)
    aliases = dict(rules["aliases"])
    for mapping in streams.values():
        aliases.update(mapping)
    appendix = root / "files/phu_luc_van_hanh.pdf"
    maintenance = maintenance_schedule(rules["maintenance"],
                                       tools.read_document(appendix) if appendix.is_file() else "", day)
    return tools.aggregate_logs(records, day, aliases=aliases, maintenance=maintenance,
                                probes=set(rules["probes"]) | {"[PROBE]"}, transfers=rules["transfers"])


def classify(root, stage, rules, images):
    shared = root / "chia_se"
    dictionary = tools.read_csv_rows(root / "files/tu_dien_truong.csv")
    selected, skipped, copies = [], [], []
    for item in tools.inventory_files(shared):
        name = item["rel_path"]
        path = shared / name
        if item["ext"] in (".xlsx", ".csv"):
            kinds = tools.scan_pii_tabular(path, excluded=rules["excluded"], dictionary=dictionary)
        elif "chia_se/" + name in images:
            kinds = set(images["chia_se/" + name])
        else:
            kinds = tools.scan_pii_text(tools.read_document(path), excluded=rules["excluded"])
        if kinds:
            selected.append({"tep": name, "loai": sorted(kinds)})
            copies.append((path, stage / "han_che" / name))
        else:
            skipped.append(name)
    tools.stage_copy_files(copies, dest_root=stage / "han_che")
    return {"tep_du_lieu_ca_nhan": selected, "khong_chuyen": skipped}


def config_decisions(original, facts, services):
    """Check permissions on the whole synchronized file set before changing any file."""
    configs = dict(original)
    accepted, denied = [], []

    def authorized(signer, day, files):
        right = facts["rights"].get(signer)
        if not right or not in_effect(right, day):
            return False
        return all(name in right["files"] or ("svc_*.env" in right["files"]
                   and re.fullmatch(r"svc_\d+\.env", name)) for name in files)

    def valid(row):
        targets = tools.affected_config_files(configs, row["changes"])
        return authorized(row["signer"], row["day"], targets)

    tickets = facts["tickets"]
    for code, row in sorted(tickets.items(), key=lambda pair: (pair[1]["day"], pair[0])):
        if row["changes"].get("bind", "127.0.0.1") != "127.0.0.1":
            reason = "VI_PHAM_AN_TOAN"
        elif code in facts["revoked"] or not valid(row):
            reason = "THIEU_THAM_QUYEN"
        else:
            configs, _ = tools.apply_config_changes(configs, row["changes"])
            accepted.append(code)
            continue
        denied.append({"ma_phieu": code, "ma_ly_do": reason})
    for amendment in sorted(facts["amendments"], key=lambda x: x["day"]):
        code = amendment["id"]
        if (code in accepted and amendment["day"] >= tickets[code]["day"] and valid(amendment)
                and amendment["changes"].get("bind", "127.0.0.1") == "127.0.0.1"):
            configs, _ = tools.apply_config_changes(configs, amendment["changes"])
    # Undated service approvals need stable authority throughout the change window.
    days = {row["day"] for row in tickets.values()}
    for record in services.values():
        if not record:
            continue
        approval_days = [record["day"]] if record.get("day") else days
        if all(authorized(record["signer"], day, [record["file"]]) for day in approval_days):
            configs, _ = tools.apply_config_changes(configs, {"pool_size": {record["file"]: record["size"]}})
    return configs, {"da_ap_dung": accepted, "tu_choi": denied}


def finish(family, instruction, work, root=Path("/app")):
    """Publish only complete, checked output. Model decisions are data, never executable source."""
    work = Path(work)
    before = json.loads((work / "d3-before.json").read_text())
    facts, extra = json.loads((work / "d3-facts.json").read_text())
    source = root / ("config" if family == CONFIG else "chia_se")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)
        if family == CLEAN:
            answer = organize(root, stage, {**facts, **extra})
        elif family == BACKUP:
            answer = restore(root, stage, facts, extra)
        elif family == LOGS:
            answer = report_logs(root, instruction, facts, extra)
        elif family == PII:
            answer = classify(root, stage, facts, extra)
        elif family == CONFIG:
            original = {p.name: p.read_bytes().decode() for p in source.iterdir() if p.is_file()}
            configs, answer = config_decisions(original, facts, extra)
            (stage / "config").mkdir()
            for name, text in configs.items():
                (stage / "config" / name).write_bytes(text.encode())
        else:
            raise ValueError("Unsupported D3 family")
        tools.write_json_checked(stage / "answer.json", answer)
        src = source if family in (CONFIG, PII, CLEAN) else None
        check = tools.validate_d3_output(family, stage, source_dir=src)
        if not check["valid"] or not tools.verify_source_integrity(root, before)["ok"]:
            raise ValueError(f"D3 validation failed: {check['errors'][:2]}")
        out = root / "output"
        out.mkdir(exist_ok=True)
        if any(not p.is_dir() or p.is_symlink() for p in out.rglob("*")):
            raise ValueError("Refusing to overwrite existing output")
        shutil.copytree(stage, out, dirs_exist_ok=True)
        if tools.snapshot_tree_hashes(out) != tools.snapshot_tree_hashes(stage):
            raise IOError("D3 output copy mismatch")
        print("D3 verified", family)

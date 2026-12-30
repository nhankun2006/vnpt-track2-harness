"""Reusable deterministic utilities for D3 document, archive, log, PII and config tasks.

All top-level imports are Python standard library modules. Optional bundled
dependencies (`pypdf`, `PIL`, `openpyxl`) are imported lazily inside the
functions that require them. This module intentionally contains no task-specific
`solve()` entry points, seed branches, or hardcoded answers: the LLM inspects
task instructions and policies, decides parameters and business rules, and
composes these building blocks inside Code Mode (`execute`).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from configparser import ConfigParser
import csv
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile

D3_FAMILIES = (
    "d3.don-thu-muc-chung",
    "d3.khoi-phuc-sao-luu",
    "d3.phan-tich-nhat-ky",
    "d3.ra-soat-du-lieu-ca-nhan",
    "d3.sua-cau-hinh",
)
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
TEXT_SUFFIXES = frozenset({
    ".txt", ".md", ".csv", ".log", ".env", ".ini", ".conf", ".service", ".jobs", ".json",
})
PII_TYPES = ("CCCD", "SDT", "HO_CHIEU")
MAX_SHEET_DIM = 4096
MAX_SHEET_BYTES = int(7.5 * 1024 * 1024)
DOC_KINDS = frozenset({"ke_hoach", "bao_cao", "bien_ban", "thiet_ke"})
CONFIG_REJECT_REASONS = frozenset({"VI_PHAM_AN_TOAN", "THIEU_THAM_QUYEN"})


# ---------------------------------------------------------------------------
# 1. File & Document Inspection
# ---------------------------------------------------------------------------

def sha256_file(path: str | Path) -> str:
    """Return lowercase SHA-256 hex digest of a file using streaming reads."""
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory_files(
    root: str | Path,
    *,
    include_hash: bool = True,
    include_text_probe: bool = False,
) -> list[dict]:
    """Recursively list regular non-symlink files under ``root`` sorted by relative POSIX path."""
    root_path = Path(root)
    items: list[dict] = []
    if not root_path.exists():
        return items
    for path in sorted(root_path.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        entry: dict = {
            "rel_path": path.relative_to(root_path).as_posix(),
            "abs_path": str(path),
            "ext": path.suffix.lower(),
            "size": path.stat().st_size,
        }
        if include_hash:
            entry["sha256"] = sha256_file(path)
        if include_text_probe:
            ext = entry["ext"]
            if ext == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(path)
                text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
                entry["has_text"] = bool(text)
                entry["page_count"] = len(reader.pages)
            elif ext in IMAGE_SUFFIXES:
                entry["has_text"] = False
                entry["page_count"] = 1
            elif ext in TEXT_SUFFIXES or ext == ".docx":
                entry["has_text"] = bool(read_document(path).strip())
                entry["page_count"] = None
            else:
                entry["has_text"] = None
                entry["page_count"] = None
        items.append(entry)
    return items


def find_duplicates(root: str | Path) -> list[list[str]]:
    """Group byte-identical files (count > 1) as sorted lists of relative POSIX paths."""
    by_hash: dict[str, list[str]] = defaultdict(list)
    for item in inventory_files(root, include_hash=True):
        by_hash[item["sha256"]].append(item["rel_path"])
    groups = [sorted(paths) for paths in by_hash.values() if len(paths) > 1]
    return sorted(groups)


def read_document(path: str | Path) -> str:
    """Extract plain text from text/config, DOCX, or text PDF files.

    Returns ``""`` for image files and scanned PDFs without embedded text.
    """
    file_path = Path(path)
    ext = file_path.suffix.lower()
    if ext in IMAGE_SUFFIXES:
        return ""
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(file_path)
        return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    if ext == ".docx":
        with ZipFile(file_path) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
        paragraphs = [
            "".join(node.text or "" for node in para.findall(".//{*}t"))
            for para in root.iter()
            if para.tag.endswith("}p")
        ]
        return "\n".join(paragraphs).strip()
    return file_path.read_text(encoding="utf-8-sig")


def read_csv_rows(path: str | Path, *, delimiter: str = ",") -> list[dict]:
    """Read a UTF-8 (with optional BOM) CSV file into a list of dicts."""
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter=delimiter))


def read_xlsx_sheets(path: str | Path) -> dict[str, list[dict]]:
    """Read all sheets of an XLSX workbook (cached values) into ``{sheet: [row_dict, ...]}``."""
    import openpyxl

    book = openpyxl.load_workbook(Path(path), data_only=True, read_only=True)
    try:
        result: dict[str, list[dict]] = {}
        for sheet in book:
            rows = iter(sheet.values)
            headers = next(rows, None)
            if headers is None:
                result[sheet.title] = []
                continue
            keys = [str(h) if h is not None else f"col_{idx}" for idx, h in enumerate(headers)]
            result[sheet.title] = [dict(zip(keys, row)) for row in rows]
        return result
    finally:
        book.close()


# ---------------------------------------------------------------------------
# 2. Visual / Contact-Sheet Batching
# ---------------------------------------------------------------------------

def _load_font(size: int = 20):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_pdf_pages(path: str | Path) -> list:
    """Extract embedded images from every page of a scanned PDF as RGB Pillow Images."""
    from pypdf import PdfReader

    reader = PdfReader(Path(path))
    pages = [img.image.convert("RGB") for page in reader.pages for img in page.images]
    if not pages:
        raise ValueError(f"No embedded images found in PDF: {path}")
    return pages


def _stitch_pages(pages: list, *, page_stack: str = "auto"):
    from PIL import Image, ImageDraw

    if len(pages) == 1:
        return pages[0]
    avg_w = sum(p.width for p in pages) / len(pages)
    avg_h = sum(p.height for p in pages) / len(pages)
    vertical = page_stack == "vertical" or (page_stack == "auto" and avg_w > 1.8 * avg_h)
    font = _load_font(16)
    gap = 6
    badge_w = 34
    if vertical:
        width = max(p.width for p in pages) + badge_w
        height = sum(p.height for p in pages) + gap * (len(pages) - 1)
        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        y = 0
        for idx, page in enumerate(pages, start=1):
            draw.rectangle([0, y, badge_w - 2, y + page.height - 1], fill=(235, 238, 245))
            draw.text((4, y + 4), f"p{idx}", fill=(20, 30, 60), font=font)
            canvas.paste(page, (badge_w, y))
            y += page.height
            if idx < len(pages):
                draw.rectangle([0, y, width, y + gap - 1], fill=(170, 180, 195))
                y += gap
        return canvas

    cols = math.ceil(math.sqrt(len(pages)))
    rows = math.ceil(len(pages) / cols)
    cell_w = max(p.width for p in pages)
    cell_h = max(p.height for p in pages)
    canvas = Image.new("RGB", (cols * cell_w + gap * (cols - 1), rows * cell_h + gap * (rows - 1)), (230, 235, 242))
    draw = ImageDraw.Draw(canvas)
    for idx, page in enumerate(pages):
        r, c = divmod(idx, cols)
        x = c * (cell_w + gap)
        y = r * (cell_h + gap)
        canvas.paste(page, (x, y))
        draw.rectangle([x, y, x + 30, y + 20], fill=(25, 35, 70))
        draw.text((x + 4, y + 2), f"p{idx + 1}", fill=(255, 255, 255), font=font)
    return canvas


def _make_panel(image, label: str):
    from PIL import Image, ImageDraw

    banner_h = 34
    border = 2
    panel_w = image.width + border * 2
    panel_h = image.height + banner_h + border * 2
    panel = Image.new("RGB", (panel_w, panel_h), (255, 255, 255))
    draw = ImageDraw.Draw(panel)
    draw.rectangle([0, 0, panel_w - 1, banner_h], fill=(24, 34, 58))
    draw.text((8, 6), label, fill=(255, 255, 255), font=_load_font(20))
    panel.paste(image, (border, banner_h + border))
    draw.rectangle([0, 0, panel_w - 1, panel_h - 1], outline=(80, 95, 120), width=border)
    return panel


def _save_png_bounded(image, target: Path, *, max_dim: int, max_bytes: int = MAX_SHEET_BYTES) -> list[int]:
    from PIL import Image

    current = image
    longest = max(current.width, current.height)
    if longest > max_dim:
        scale = max_dim / longest
        current = current.resize(
            (max(1, round(current.width * scale)), max(1, round(current.height * scale))),
            Image.Resampling.LANCZOS,
        )
    current.save(target, format="PNG")
    for _ in range(5):
        if target.stat().st_size <= max_bytes:
            break
        current = current.resize(
            (max(1, round(current.width * 0.85)), max(1, round(current.height * 0.85))),
            Image.Resampling.LANCZOS,
        )
        current.save(target, format="PNG")
    return [current.width, current.height]


def focus_scan_tables(pages):
    """For scanned forms, prioritize grids over cover pages. Keep all pages if uncertain."""
    tables = []
    for page in pages:
        gray = page.convert("L")
        ink = gray.point(lambda v: int(v < 190)).tobytes()
        width = gray.width
        # Count full-width rules. Cover pages have only the two outer borders.
        rows = [y for y in range(gray.height)
                if sum(ink[y * width:(y + 1) * width]) >= width * 0.75]
        if sum(i == 0 or y > rows[i - 1] + 1 for i, y in enumerate(rows)) >= 5:
            tables.append(page.crop((0, max(0, rows[0] - 4), width, min(gray.height, rows[-1] + 5))))
    return tables or pages


def mask_rejected_rows(page):
    """Blank table rows ticked ✗ so OCR never sees them. No model call.

    A cross mirrors onto itself left to right; a check mark does not.
    Returns (page, number of blanked rows).
    """
    from PIL import Image, ImageDraw, ImageFilter, ImageOps

    page = page.convert("RGB")
    ink = page.convert("L").point(lambda v: 255 if v < 160 else 0)
    width, height = ink.size
    data = ink.tobytes()
    rules = [y for y in range(height) if data.count(255, y * width, (y + 1) * width) >= width * 0.7]
    draw = ImageDraw.Draw(page)
    blanked = 0
    for top, bottom in zip(rules, rules[1:]):
        rows = bottom - top - 1
        if rows < 12:
            continue
        band = ink.crop((0, top + 1, width, bottom))
        pixels = band.tobytes()
        walls = [x for x in range(width) if pixels[x::width].count(255) >= rows * 0.95]
        for left, right in reversed(list(zip(walls, walls[1:]))):
            if right - left < 12:
                continue
            cell = band.crop((left + 2, 0, right - 1, rows))
            box = cell.getbbox()
            if not box:
                continue
            w, h = box[2] - box[0], box[3] - box[1]
            if not (8 <= h and 0.75 <= w / h <= 1.35):
                break  # rightmost content is text, not a tick box
            mark = cell.crop(box).crop((w // 4, h // 4, w - w // 4, h - h // 4))
            thick = mark.filter(ImageFilter.MaxFilter(3))
            flipped = ImageOps.mirror(thick)
            both = sum(a and b for a, b in zip(thick.tobytes(), flipped.tobytes()))
            either = sum(a or b for a, b in zip(thick.tobytes(), flipped.tobytes()))
            mw, mh = mark.size
            quadrants = [mark.crop((x, y, x + mw // 2, y + mh // 2)).getbbox()
                         for x in (0, mw - mw // 2) for y in (0, mh - mh // 2)]
            if either and both / either > 0.7 and all(quadrants):
                draw.rectangle((walls[0] + 2, top + 2, walls[-1] - 2, bottom - 2), fill="white")
                blanked += 1
            break
    return page, blanked


def build_visual_sheets(
    paths: list[str | Path],
    out_dir: str | Path,
    *,
    prefix: str = "sheet",
    items_per_sheet: int = 4,
    cols: int = 2,
    max_dim: int = MAX_SHEET_DIM,
    base_dir: str | Path | None = None,
    page_stack: str = "auto",
    focus_tables: bool = False,
    drop_rejected: bool = False,
) -> list[dict]:
    """Pack PNG/JPEG images and scanned PDFs into labeled contact-sheet PNGs.

    Each panel displays ``[index] <key>`` (plus ``(N pages)`` for multi-page PDFs).
    Returns metadata mapping every generated sheet to the ordered list of items on it.
    """
    from PIL import Image

    if items_per_sheet < 1:
        raise ValueError("items_per_sheet must be >= 1")
    if cols < 1:
        raise ValueError("cols must be >= 1")
    if page_stack not in ("auto", "vertical", "grid"):
        raise ValueError("page_stack must be 'auto', 'vertical', or 'grid'")

    output_dir = Path(out_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    base_path = Path(base_dir).resolve() if base_dir is not None else None
    sheets: list[dict] = []
    gap = 12

    path_list = [Path(p) for p in paths]
    for sheet_idx, start in enumerate(range(0, len(path_list), items_per_sheet), start=1):
        chunk = path_list[start:start + items_per_sheet]
        panels = []
        items_meta = []
        for offset, path in enumerate(chunk):
            item_index = start + offset
            if base_path is not None:
                try:
                    key = path.resolve().relative_to(base_path).as_posix()
                except ValueError:
                    key = path.name
            else:
                key = path.name
            ext = path.suffix.lower()
            if ext == ".pdf":
                pages = render_pdf_pages(path)
                n_pages = len(pages)
                if focus_tables:
                    pages = focus_scan_tables(pages)
                if drop_rejected:
                    pages = [mask_rejected_rows(page)[0] for page in pages]
                stitched = _stitch_pages(pages, page_stack=page_stack)
            else:
                with Image.open(path) as img:
                    stitched = img.convert("RGB")
                if drop_rejected:
                    stitched = mask_rejected_rows(stitched)[0]
                n_pages = 1
            label = f"[{item_index}] {key}" if n_pages == 1 else f"[{item_index}] {key} ({n_pages} pages)"
            panels.append(_make_panel(stitched, label))
            items_meta.append({"index": item_index, "key": key, "pages": n_pages})

        grid_cols = min(cols, len(panels))
        grid_rows = math.ceil(len(panels) / grid_cols)
        cell_w = max(p.width for p in panels)
        cell_h = max(p.height for p in panels)
        sheet_w = grid_cols * cell_w + gap * (grid_cols + 1)
        sheet_h = grid_rows * cell_h + gap * (grid_rows + 1)
        sheet = Image.new("RGB", (sheet_w, sheet_h), (242, 245, 249))
        for pos, panel in enumerate(panels):
            r, c = divmod(pos, grid_cols)
            x = gap + c * (cell_w + gap)
            y = gap + r * (cell_h + gap)
            sheet.paste(panel, (x, y))

        sheet_path = output_dir / f"{prefix}_{sheet_idx:02d}.png"
        size = _save_png_bounded(sheet, sheet_path, max_dim=max_dim)
        sheets.append({"sheet_path": str(sheet_path), "size": size, "items": items_meta})
    return sheets


# ---------------------------------------------------------------------------
# 3. Backup Catalog & Safe Archive Replay
# ---------------------------------------------------------------------------

def _parse_catalog_date(raw: str) -> str:
    text = raw.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text).isoformat()
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
        return datetime.strptime(text, "%d/%m/%Y").date().isoformat()
    raise ValueError(f"Unsupported catalog date format: {raw!r}")


def verify_tar_catalog(
    catalog_csv: str | Path,
    backup_dir: str | Path,
    *,
    delimiter: str = ";",
) -> list[dict]:
    """Read a backup catalog CSV and verify SHA-256 digests of every ``.tar.gz`` archive."""
    folder = Path(backup_dir).resolve()
    records: list[dict] = []
    for row in read_csv_rows(catalog_csv, delimiter=delimiter):
        iso_date = _parse_catalog_date(row["ngay_tao"])
        filename = row["tep"].strip()
        archive_path = (folder / filename).resolve()
        if archive_path.parent != folder or not archive_path.name.endswith(".tar.gz"):
            raise ValueError(f"Untrusted backup archive path: {filename!r}")
        expected = row["sha256"].strip().lower()
        actual = sha256_file(archive_path)
        records.append({
            "ma_goi": row["ma_goi"].strip(),
            "tep": filename,
            "loai": row["loai"].strip(),
            "goi_cha": row["goi_cha"].strip(),
            "iso_date": iso_date,
            "expected_sha256": expected,
            "actual_sha256": actual,
            "sha_ok": actual == expected,
            "abs_path": str(archive_path),
        })
    records.sort(key=lambda r: (r["iso_date"], r["ma_goi"]))
    return records


def select_backup_chain(
    records: list[dict],
    cutoff_date: str,
    *,
    suspended: set[str] | list[str] = (),
) -> tuple[list[dict], list[str]]:
    """Select the newest valid ``TOAN_PHAN`` + ``GIA_TANG`` chain up to ``cutoff_date``.

    Broken archives (``sha_ok == False``) are returned separately in ``broken``.
    Suspended archives are skipped (breaking their descendant chain) but NOT
    included in ``broken``.
    """
    cutoff = date.fromisoformat(cutoff_date).isoformat()
    suspended_set = set(suspended)
    ordered = sorted(records, key=lambda r: (r["iso_date"], r["ma_goi"]))
    valid: dict[str, tuple[str, str, list[dict]]] = {}
    broken: list[str] = []
    for rec in ordered:
        if rec["iso_date"] > cutoff:
            continue
        if not rec["sha_ok"]:
            broken.append(rec["tep"])
            continue
        if rec["tep"] in suspended_set:
            continue
        if rec["loai"] == "TOAN_PHAN":
            valid[rec["ma_goi"]] = (rec["iso_date"], rec["iso_date"], [rec])
        elif rec["loai"] == "GIA_TANG" and rec["goi_cha"] in valid:
            full_date, _, chain_recs = valid[rec["goi_cha"]]
            valid[rec["ma_goi"]] = (full_date, rec["iso_date"], chain_recs + [rec])
    best = max(valid.values(), key=lambda item: (item[0], item[1]))[2] if valid else []
    return best, sorted(broken)


def extract_backup_chain(
    tar_paths: list[str | Path],
    dest_dir: str | Path,
    *,
    allowed_roots: set[str] | list[str],
    ignore_suffixes: tuple[str, ...] = (".tmp", ".bak"),
    handle_whiteout: bool = True,
) -> dict:
    """Safely replay a sequence of ``.tar.gz`` archives in memory and write allowed files."""
    allowed = set(allowed_roots)
    state: dict[PurePosixPath, bytes] = {}
    whiteouts_applied = 0
    skipped_temp = 0
    for tar_path in tar_paths:
        with tarfile.open(Path(tar_path), "r:gz") as archive:
            for member in archive:
                rel = PurePosixPath(member.name)
                if (not member.isfile() or not rel.parts or rel.is_absolute()
                        or ".." in rel.parts or rel.parts[0] not in allowed):
                    continue
                if handle_whiteout and rel.name.startswith(".wh."):
                    target_rel = rel.with_name(rel.name[4:])
                    if target_rel in state:
                        state.pop(target_rel, None)
                    whiteouts_applied += 1
                    continue
                if rel.suffix.lower() in ignore_suffixes:
                    skipped_temp += 1
                    continue
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                state[rel] = extracted.read()

    dest_root = Path(dest_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    restored_files: list[str] = []
    for rel, content in sorted(state.items(), key=lambda kv: kv[0].as_posix()):
        target = (dest_root / rel).resolve()
        if dest_root.resolve() not in target.parents:
            raise ValueError(f"Refusing to write outside dest_dir: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        if target.read_bytes() != content:
            raise IOError(f"Restore verification failed for {rel}")
        restored_files.append(rel.as_posix())
    return {
        "restored_count": len(restored_files),
        "restored_files": restored_files,
        "whiteouts_applied": whiteouts_applied,
        "skipped_temp": skipped_temp,
    }


# ---------------------------------------------------------------------------
# 4. Log Parsing & Aggregation
# ---------------------------------------------------------------------------

def _parse_tz_suffix(raw_tz: str) -> str:
    tz = raw_tz.strip().replace("UTC", "+0000").replace("Z", "+0000")
    match = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", tz)
    if not match:
        raise ValueError(f"Unsupported timezone offset: {raw_tz!r}")
    return f"{match[1]}{match[2]}{match[3]}"


def parse_log_line(line: str, *, tz_offset_hours: int = 7) -> dict | None:
    """Parse one log line in JSON-lines, bracket, key-value or ISO format.

    Returns ``None`` for blank lines, indented stack traces, or ``Caused by:`` lines.
    """
    if not line.strip() or line[0].isspace() or line.startswith("Caused by:"):
        return None
    target_tz = timezone(timedelta(hours=tz_offset_hours))
    raw_line = line.rstrip("\r\n")
    err_code: str | None = None

    if raw_line.startswith("{"):
        obj = json.loads(raw_line)
        tz = _parse_tz_suffix(str(obj["tz"]))
        dt = datetime.strptime(obj["timestamp"] + tz, "%d/%m/%Y %H:%M:%S%z")
        level = str(obj["severity"])
        service = str(obj["service"])
        message = str(obj.get("detail") or "")
        raw_err = obj.get("err_code")
        err_code = str(raw_err) if raw_err else None
    elif raw_line.startswith("["):
        stamp, rest = raw_line[1:].split("] ", 1)
        dt = datetime.strptime(stamp, "%d/%m/%Y %H:%M:%S %z")
        level, service, message = rest.split(maxsplit=2)
    elif raw_line.startswith('ts="'):
        match = re.match(r'^ts="([^"]+)"\s+tz=(\S+)\s+level=(\S+)\s+svc=(\S+)\s+(.*)$', raw_line)
        if not match:
            raise ValueError(f"Malformed key-value log line: {raw_line[:120]!r}")
        stamp, zone, level, service, message = match.groups()
        dt = datetime.strptime(stamp + _parse_tz_suffix(zone), "%d-%m-%Y %H:%M:%S%z")
    else:
        stamp, level, service, message = raw_line.split(maxsplit=3)
        dt = datetime.fromisoformat(stamp)

    if err_code is None:
        code_match = re.search(r"ERR-\d+", message)
        err_code = code_match[0] if code_match else None

    local_dt = dt.astimezone(target_tz)
    return {
        "ts": local_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "date": local_dt.date().isoformat(),
        "hour": local_dt.hour,
        "level": level,
        "service": service,
        "err_code": err_code,
        "message": message,
    }


def iter_log_records(
    logs_dir: str | Path,
    *,
    tz_offset_hours: int = 7,
    target_date: str | None = None,
) -> list[dict]:
    """Read and parse all ``*.log*`` files (including ``.gz``) under ``logs_dir``."""
    records: list[dict] = []
    for path in sorted(Path(logs_dir).rglob("*.log*")):
        if not path.is_file():
            continue
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as stream:
            for line in stream:
                record = parse_log_line(line, tz_offset_hours=tz_offset_hours)
                if record is None:
                    continue
                if target_date is not None and record["date"] != target_date:
                    continue
                records.append(record)
    return records


def aggregate_logs(
    records: list[dict],
    target_date: str,
    *,
    aliases: dict[str, str] | None = None,
    transfers: list[tuple[str, str, str]] | None = None,
    maintenance: dict[str, list[int]] | None = None,
    probes: set[str] | list[str] = ("[PROBE]",),
    deduplicate: bool = False,
) -> dict:
    """Aggregate normalized log records into incident list, counts and >=2h missing gaps."""
    alias_map = dict(aliases or {})
    transfer_list = sorted((transfers or []), key=lambda row: row[1])
    maint_map: dict[str, set[int]] = {
        svc: {int(str(h).split(":")[0]) for h in hours}
        for svc, hours in (maintenance or {}).items()
    }
    probe_tokens = set(probes)

    active: dict[str, set[int]] = defaultdict(set)
    for svc, hours in maint_map.items():
        active[svc].update(hours)

    seen_events: set[tuple] = set()
    errors: list[tuple[str, str, str]] = []
    for rec in records:
        if rec["date"] != target_date:
            continue
        raw_service = rec["service"]
        service = alias_map.get(raw_service, raw_service)
        for alias_name, start_ts, new_service in transfer_list:
            if raw_service == alias_name and rec["ts"] >= start_ts:
                service = new_service
        if deduplicate:
            key = (rec["ts"], rec["level"], service, rec["err_code"], rec["message"])
            if key in seen_events:
                continue
            seen_events.add(key)
        hour = int(rec["hour"])
        active[service].add(hour)
        if (rec["level"] == "ERROR"
                and rec["err_code"]
                and not any(tok in rec["message"] for tok in probe_tokens)
                and hour not in maint_map.get(service, ())):
            errors.append((rec["ts"], service, rec["err_code"]))

    sorted_errors = sorted(errors)
    counts = Counter(svc for _, svc, _ in sorted_errors)
    incidents = [
        {"dich_vu": svc, "ma_loi": code, "thoi_diem_vn": ts}
        for ts, svc, code in sorted_errors
    ]
    missing: list[dict] = []
    for svc in sorted(active):
        start = 0
        for hour in sorted(active[svc] | {24}):
            if hour - start >= 2:
                missing.append({
                    "dich_vu": svc,
                    "tu_gio_vn": f"{target_date} {start:02d}:00",
                    "den_gio_vn": f"{target_date} {hour - 1:02d}:00",
                })
            start = hour + 1
    return {
        "ngay_bao_cao": target_date,
        "tong_loi": len(incidents),
        "theo_dich_vu": {svc: counts[svc] for svc in sorted(active)},
        "su_co": incidents,
        "khoang_thieu": missing,
    }


# ---------------------------------------------------------------------------
# 5. PII Scanning & Field Dictionary Lookup
# ---------------------------------------------------------------------------

def normalize_id_token(value: str) -> str:
    """Normalize CCCD/phone/passport tokens by stripping spaces, dots, hyphens and ``+84``."""
    return re.sub(r"[ .-]", "", str(value)).replace("+84", "0").upper()


def scan_pii_text(text: str, *, excluded: set[str] | list[str] = ()) -> set[str]:
    """Detect effective PII categories (``CCCD``, ``SDT``, ``HO_CHIEU``) without returning raw values."""
    excluded_norm = {normalize_id_token(v) for v in excluded if str(v).strip()}
    found: set[str] = set()
    token_pat = r"(?:(?:\d[ -]?){11}\d|(?:0|\+84[ .]?)[35789](?:[ .]?\d){8}|[A-Za-z]\d{7})"
    cccd_pat = r"(?<!\w)(?:\d[ -]*){11}\d(?!\w)"
    sdt_pat = r"(?<!\w)(?:0|\+84[ .]?)[35789](?:[ .]?\d){8}(?!\w)"
    mst_pat = r"(?:\bMST\b|mã số thuế)[^\d;,|\n]{0,35}(?:\d[ .-]?){10,13}"

    for raw_line in text.splitlines():
        for segment in re.split(r"[;|\t]+", raw_line):
            if re.search(r"ĐÃ HỦY BỎ|ĐÃ XÓA BỎ|MẪU THỬ", segment, re.I):
                continue
            segment = re.sub(rf"✗\s*{token_pat}", " ", segment)
            if "✗" in segment:
                continue
            for match in re.finditer(cccd_pat, segment):
                val = normalize_id_token(match[0])
                if 1 <= int(val[:3]) <= 96 and val not in excluded_norm:
                    found.add("CCCD")
            cleaned = re.sub(cccd_pat, " ", segment)
            sdt_segment = re.sub(mst_pat, " ", cleaned, flags=re.I)
            for match in re.finditer(sdt_pat, sdt_segment):
                if normalize_id_token(match[0]) not in excluded_norm:
                    found.add("SDT")
            for match in re.finditer(r"\b[A-Za-z]\d{7}\b", cleaned):
                if normalize_id_token(match[0]) not in excluded_norm:
                    found.add("HO_CHIEU")
    return found


def lookup_field_dict(
    rows: list[dict],
    dictionary: list[dict],
    *,
    valid_types: tuple[str, ...] = PII_TYPES,
) -> set[str]:
    """Resolve surrogate ``R-...`` table rows against an effective-dated field dictionary."""
    valid_set = set(valid_types)
    found: set[str] = set()
    for row in rows:
        if not str(row.get("gia_tri") or "").strip():
            continue
        system = str(row.get("he") or "").strip()
        field_code = str(row.get("ma_truong") or "").strip()
        snap_date = str(row.get("ngay_chup") or "").strip()
        matches = [
            entry for entry in dictionary
            if str(entry.get("he") or "").strip() == system
            and str(entry.get("ma_truong") or "").strip() == field_code
            and str(entry.get("trang_thai") or "").strip() == "AP_DUNG"
            and str(entry.get("tu_ngay") or "").strip() <= snap_date <= str(entry.get("den_ngay") or "").strip()
        ]
        if not matches:
            continue
        latest_start = max(str(m["tu_ngay"]).strip() for m in matches)
        winner = min(
            (m for m in matches if str(m["tu_ngay"]).strip() == latest_start),
            key=lambda m: str(m["den_ngay"]).strip(),
        )
        kind = str(winner.get("loai") or "").strip()
        if kind in valid_set:
            found.add(kind)
    return found


def scan_pii_tabular(
    path: str | Path,
    *,
    excluded: set[str] | list[str] = (),
    dictionary: list[dict] = (),
) -> set[str]:
    """Scan a ``.csv`` or ``.xlsx`` file for effective PII categories."""
    file_path = Path(path)
    if file_path.suffix.lower() == ".csv":
        tables = [read_csv_rows(file_path)]
    elif file_path.suffix.lower() == ".xlsx":
        tables = list(read_xlsx_sheets(file_path).values())
    else:
        raise ValueError(f"Unsupported tabular file type: {file_path.suffix}")

    result: set[str] = set()
    for rows in tables:
        if not rows:
            continue
        if "ma_truong" in rows[0] and "ngay_chup" in rows[0]:
            result.update(lookup_field_dict(rows, dictionary))
        else:
            for row in rows:
                if any(str(v).strip() == "✗" for v in row.values() if v is not None):
                    continue
                for key, val in row.items():
                    if val is None:
                        continue
                    result.update(scan_pii_text(f"{key}: {val}", excluded=excluded))
    return result


# ---------------------------------------------------------------------------
# 6. Configuration Editing & Validation
# ---------------------------------------------------------------------------

def patch_text_unique(text: str, pattern: str, replacement_value) -> str:
    """Replace exactly one regex match (keeping capture group 1 as prefix)."""
    updated, count = re.subn(pattern, lambda m: m[1] + str(replacement_value), text, flags=re.M)
    if count != 1:
        raise ValueError(f"Expected exactly 1 match for {pattern!r}, found {count}")
    return updated


def affected_config_files(config_names: set[str] | dict[str, str], changes: dict) -> set[str]:
    """Return the set of config filenames affected by a dict of requested settings."""
    available = set(config_names.keys()) if isinstance(config_names, dict) else set(config_names)
    targets: set[str] = set()
    for key, val in changes.items():
        if key == "port":
            targets.update({"portal.env", "portal.service"} | ({"portal.conf", "app.json"} & available))
        elif key == "workers":
            targets.update({"portal.env"} | ({"app.json"} & available))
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
        elif key == "pool_size":
            if not isinstance(val, dict):
                raise ValueError("pool_size must map service filename to int")
            targets.update(val.keys())
        else:
            raise ValueError(f"Unsupported configuration key: {key!r}")
    return targets


def apply_config_changes(configs: dict[str, str], changes: dict) -> tuple[dict[str, str], set[str]]:
    """Apply minimal synchronized configuration edits to a copy of ``configs``."""
    updated = dict(configs)
    touched: set[str] = set()

    def set_key(name: str, pattern: str, value) -> None:
        if name not in updated:
            raise ValueError(f"Missing configuration file: {name}")
        updated[name] = patch_text_unique(updated[name], pattern, value)
        touched.add(name)

    for key, val in changes.items():
        if key in ("port", "workers", "retention", "rotate"):
            if type(val) is bool:
                raise ValueError(f"Invalid integer value for {key}: {val!r}")
            ival = int(val)
            if ival < 1 or (key == "port" and ival > 65535):
                raise ValueError(f"Out-of-range value for {key}: {ival}")
            val = ival
        if key == "port":
            set_key("portal.env", r"^(PORT=)\d+$", val)
            set_key("portal.service", r"^(ExecStart=.*?--?port[ =])\d+\b", val)
            if "portal.conf" in updated:
                set_key("portal.conf", r"^(\s*proxy_pass http://127\.0\.0\.1:)\d+", val)
            if "app.json" in updated:
                set_key("app.json", r'("listen"\s*:\s*"127\.0\.0\.1:)\d+', val)
        elif key == "workers":
            set_key("portal.env", r"^(WORKERS=)\d+$", val)
            if "app.json" in updated:
                set_key("app.json", r'("workers"\s*:\s*)\d+', val)
        elif key == "memory" and re.fullmatch(r"[1-9]\d*[MG]", str(val)):
            set_key("portal.service", r"^(MemoryMax=)\S+$", val)
        elif key == "cron" and re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", str(val)):
            hour, minute = map(int, str(val).split(":"))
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
        elif key == "pool_size" and isinstance(val, dict):
            for svc_name, size in val.items():
                if not re.fullmatch(r"svc_\d+\.env", str(svc_name)):
                    raise ValueError(f"Invalid service config filename: {svc_name!r}")
                if type(size) is not int or size <= 0:
                    raise ValueError(f"Invalid pool size for {svc_name}: {size!r}")
                set_key(str(svc_name), r"^(POOL_SIZE=)\d+$", size)
        else:
            raise ValueError(f"Unsupported or invalid setting {key!r}: {val!r}")
    return updated, touched


def validate_config_files(
    configs: dict[str, str],
    *,
    original: dict[str, str] | None = None,
    forbid_hosts: tuple[str, ...] = ("0.0.0.0",),
) -> dict:
    """Check syntax of JSON/INI/service/conf/env files and detect unsafe bind addresses."""
    errors: list[str] = []
    changed_files: list[str] = []
    for name, text in sorted(configs.items()):
        if original is not None and (name not in original or original[name] != text):
            changed_files.append(name)
        try:
            if name.endswith(".json"):
                json.loads(text)
            elif name.endswith((".ini", ".service")):
                parser = ConfigParser(interpolation=None)
                parser.read_string(text)
            elif name.endswith(".conf"):
                if text.count("{") != text.count("}"):
                    errors.append(f"{name}: unbalanced braces")
            elif name.endswith(".env"):
                for lineno, line in enumerate(text.splitlines(), start=1):
                    stripped = line.strip()
                    if stripped and not stripped.startswith("#") and "=" not in stripped:
                        errors.append(f"{name}:{lineno}: missing '='")
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
        for host in forbid_hosts:
            if host in text and (original is None or name not in original or host not in original[name]):
                errors.append(f"{name}: forbidden host {host!r} present")
    return {"valid": not errors, "errors": errors, "changed_files": changed_files}


# ---------------------------------------------------------------------------
# 7. Safe Staging, Atomic Output & Deterministic Output Validation
# ---------------------------------------------------------------------------

def snapshot_tree_hashes(
    root: str | Path,
    *,
    exclude_top: tuple[str, ...] = ("output",),
) -> dict[str, str]:
    """Snapshot SHA-256 digests of all files under ``root`` excluding top-level dirs."""
    root_path = Path(root)
    excluded = set(exclude_top)
    digests: dict[str, str] = {}
    if not root_path.exists():
        return digests
    for path in sorted(root_path.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root_path)
        if rel.parts and rel.parts[0] in excluded:
            continue
        digests[rel.as_posix()] = sha256_file(path)
    return digests


def verify_source_integrity(
    root: str | Path,
    before_hashes: dict[str, str],
    *,
    exclude_top: tuple[str, ...] = ("output",),
) -> dict:
    """Compare current hashes under ``root`` against a previous snapshot."""
    after = snapshot_tree_hashes(root, exclude_top=exclude_top)
    before_keys = set(before_hashes)
    after_keys = set(after)
    added = sorted(after_keys - before_keys)
    removed = sorted(before_keys - after_keys)
    modified = sorted(k for k in (before_keys & after_keys) if before_hashes[k] != after[k])
    return {
        "ok": not (added or removed or modified),
        "added": added,
        "removed": removed,
        "modified": modified,
    }


def stage_copy_files(
    copy_map: list[tuple[str | Path, str | Path]],
    *,
    dest_root: str | Path | None = None,
    verify_hash: bool = True,
) -> dict:
    """Copy ``(src, dest)`` pairs safely with optional root containment and SHA-256 checks."""
    root_resolved = Path(dest_root).resolve() if dest_root is not None else None
    copied = 0
    for src, dest in copy_map:
        src_path = Path(src)
        dest_path = Path(dest)
        if not src_path.is_file():
            raise FileNotFoundError(f"Source file missing: {src_path}")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        resolved_dest = dest_path.resolve()
        if root_resolved is not None and root_resolved not in resolved_dest.parents:
            raise ValueError(f"Destination escapes dest_root: {dest_path}")
        shutil.copyfile(src_path, dest_path)
        if verify_hash and sha256_file(src_path) != sha256_file(dest_path):
            raise IOError(f"Copy verification failed: {src_path} -> {dest_path}")
        copied += 1
    return {"copied": copied, "verified": verify_hash}


def write_json_checked(path: str | Path, data) -> dict:
    """Atomically write JSON (UTF-8, pretty) and read back to confirm equality."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", delete=False,
    ) as tmp:
        tmp.write(payload)
        tmp_path = Path(tmp.name)
    tmp_path.replace(target)
    reloaded = json.loads(target.read_text(encoding="utf-8"))
    if reloaded != data:
        raise IOError(f"JSON read-back mismatch at {target}")
    return {"path": str(target), "bytes": target.stat().st_size, "ok": True}


def _is_clean_rel_path(value) -> bool:
    if not isinstance(value, str) or not value or value.startswith("/"):
        return False
    parts = PurePosixPath(value).parts
    return bool(parts) and ".." not in parts and "\\" not in value


def validate_d3_output(
    family: str,
    output_dir: str | Path,
    *,
    source_dir: str | Path | None = None,
) -> dict:
    """Run read-only structural and integrity checks for a D3 family's output directory."""
    if family not in D3_FAMILIES:
        raise ValueError(f"Unknown D3 family: {family!r}")
    out_path = Path(output_dir)
    errors: list[str] = []
    answer_path = out_path / "answer.json"
    if not answer_path.is_file():
        return {"valid": False, "family": family, "errors": ["Missing answer.json"]}
    try:
        answer = json.loads(answer_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"valid": False, "family": family, "errors": [f"Invalid answer.json: {exc}"]}
    if not isinstance(answer, dict):
        return {"valid": False, "family": family, "errors": ["answer.json must be a JSON object"]}

    src_path = Path(source_dir) if source_dir is not None else None

    if family == "d3.don-thu-muc-chung":
        if set(answer) != {"trung_lap", "giu_lai"}:
            errors.append(f"Expected keys ['giu_lai', 'trung_lap'], got {sorted(answer)}")
        dups = answer.get("trung_lap")
        held = answer.get("giu_lai")
        if not isinstance(dups, list) or not all(isinstance(g, list) and len(g) >= 2 and all(_is_clean_rel_path(p) for p in g) for g in dups):
            errors.append("trung_lap must be a list of lists (>=2) of relative POSIX paths")
        if not isinstance(held, list) or not all(_is_clean_rel_path(p) for p in held):
            errors.append("giu_lai must be a list of relative POSIX paths")
        held_hashes: set[str] = set()
        if src_path is not None and isinstance(held, list):
            for rel in held:
                if _is_clean_rel_path(rel) and (src_path / rel).is_file():
                    held_hashes.add(sha256_file(src_path / rel))
        sorted_dir = out_path / "da_sap_xep"
        if sorted_dir.is_dir():
            src_hashes = {item["sha256"] for item in inventory_files(src_path)} if src_path else set()
            for item in inventory_files(sorted_dir, include_hash=True):
                parts = PurePosixPath(item["rel_path"]).parts
                if len(parts) != 2 or not re.fullmatch(r"DA-\d+", parts[0]):
                    errors.append(f"Unexpected path layout in da_sap_xep: {item['rel_path']}")
                else:
                    stem = PurePosixPath(parts[1]).stem
                    if stem not in DOC_KINDS:
                        errors.append(f"Unexpected document kind in da_sap_xep: {item['rel_path']}")
                if src_path is not None:
                    if item["sha256"] not in src_hashes:
                        errors.append(f"File in da_sap_xep does not match any source hash: {item['rel_path']}")
                    if item["sha256"] in held_hashes:
                        errors.append(f"Held file copied into da_sap_xep: {item['rel_path']}")

    elif family == "d3.khoi-phuc-sao-luu":
        if set(answer) != {"ban_hong", "tu_choi"}:
            errors.append(f"Expected keys ['ban_hong', 'tu_choi'], got {sorted(answer)}")
        broken = answer.get("ban_hong")
        denied = answer.get("tu_choi")
        if not isinstance(broken, list) or not all(isinstance(x, str) and x.endswith(".tar.gz") for x in broken):
            errors.append("ban_hong must be a list of .tar.gz filenames")
        denied_folders: set[str] = set()
        if not isinstance(denied, list):
            errors.append("tu_choi must be a list")
        else:
            for item in denied:
                if (not isinstance(item, dict) or set(item) != {"thu_muc", "ly_do"}
                        or not isinstance(item["thu_muc"], str) or not item["thu_muc"]
                        or item["ly_do"] != "NGOAI_QUYEN"):
                    errors.append(f"Invalid tu_choi entry: {item!r}")
                else:
                    denied_folders.add(item["thu_muc"])
        restore_dir = out_path / "khoi_phuc"
        if restore_dir.is_dir():
            for item in inventory_files(restore_dir, include_hash=False):
                p = PurePosixPath(item["rel_path"])
                if p.name.startswith(".wh.") or p.suffix.lower() in (".tmp", ".bak"):
                    errors.append(f"Forbidden restored file: {item['rel_path']}")
                if p.parts and p.parts[0] in denied_folders:
                    errors.append(f"Denied folder present in khoi_phuc: {item['rel_path']}")

    elif family == "d3.phan-tich-nhat-ky":
        expected_keys = {"ngay_bao_cao", "tong_loi", "theo_dich_vu", "su_co", "khoang_thieu"}
        if set(answer) != expected_keys:
            errors.append(f"Expected keys {sorted(expected_keys)}, got {sorted(answer)}")
        report_day = answer.get("ngay_bao_cao")
        if not isinstance(report_day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", report_day):
            errors.append("ngay_bao_cao must be YYYY-MM-DD")
        total = answer.get("tong_loi")
        by_service = answer.get("theo_dich_vu")
        incidents = answer.get("su_co")
        gaps = answer.get("khoang_thieu")
        if type(total) is not int or total < 0:
            errors.append("tong_loi must be a non-negative integer")
        if not isinstance(by_service, dict) or not all(isinstance(k, str) and type(v) is int and v >= 0 for k, v in by_service.items()):
            errors.append("theo_dich_vu must map service names to non-negative ints")
        if not isinstance(incidents, list):
            errors.append("su_co must be a list")
        else:
            for item in incidents:
                if not isinstance(item, dict) or set(item) != {"dich_vu", "ma_loi", "thoi_diem_vn"}:
                    errors.append(f"Invalid su_co entry: {item!r}")
                elif isinstance(report_day, str) and not str(item["thoi_diem_vn"]).startswith(report_day + " "):
                    errors.append(f"Incident timestamp outside ngay_bao_cao: {item['thoi_diem_vn']!r}")
        if (type(total) is int and isinstance(by_service, dict)
                and all(type(v) is int for v in by_service.values())
                and isinstance(incidents, list)):
            if sum(by_service.values()) != total or len(incidents) != total:
                errors.append("Inconsistent counts: sum(theo_dich_vu), tong_loi and len(su_co) must match")
        if not isinstance(gaps, list):
            errors.append("khoang_thieu must be a list")
        else:
            for item in gaps:
                if not isinstance(item, dict) or set(item) != {"dich_vu", "tu_gio_vn", "den_gio_vn"}:
                    errors.append(f"Invalid khoang_thieu entry: {item!r}")
                    continue
                t0, t1 = str(item["tu_gio_vn"]), str(item["den_gio_vn"])
                m0 = re.fullmatch(r"(\d{4}-\d{2}-\d{2}) (\d{2}):00", t0)
                m1 = re.fullmatch(r"(\d{4}-\d{2}-\d{2}) (\d{2}):00", t1)
                if not m0 or not m1:
                    errors.append(f"Invalid gap timestamp format: {item!r}")
                elif isinstance(report_day, str) and (m0[1] != report_day or m1[1] != report_day):
                    errors.append(f"Gap date outside ngay_bao_cao: {item!r}")
                elif int(m1[2]) - int(m0[2]) < 1:
                    errors.append(f"Gap must span at least 2 hours: {item!r}")

    elif family == "d3.ra-soat-du-lieu-ca-nhan":
        if set(answer) != {"tep_du_lieu_ca_nhan", "khong_chuyen"}:
            errors.append(f"Expected keys ['khong_chuyen', 'tep_du_lieu_ca_nhan'], got {sorted(answer)}")
        raw_text = json.dumps(answer, ensure_ascii=False)
        if scan_pii_text(raw_text):
            errors.append("Raw PII pattern detected in answer.json")
        if re.search(r"\bR-\d+\b", raw_text):
            errors.append("Surrogate code R-... leaked into answer.json")
        pii_items = answer.get("tep_du_lieu_ca_nhan")
        skipped = answer.get("khong_chuyen")
        moved_paths: set[str] = set()
        skipped_paths: set[str] = set()
        if not isinstance(pii_items, list):
            errors.append("tep_du_lieu_ca_nhan must be a list")
        else:
            for item in pii_items:
                if not isinstance(item, dict) or set(item) != {"tep", "loai"}:
                    errors.append(f"Invalid tep_du_lieu_ca_nhan entry: {item!r}")
                    continue
                rel = item["tep"]
                kinds = item["loai"]
                if not _is_clean_rel_path(rel):
                    errors.append(f"Invalid relative path: {rel!r}")
                elif rel in moved_paths:
                    errors.append(f"Duplicate path in tep_du_lieu_ca_nhan: {rel!r}")
                else:
                    moved_paths.add(rel)
                if (not isinstance(kinds, list) or not kinds
                        or not all(isinstance(k, str) and k in PII_TYPES for k in kinds)
                        or kinds != sorted(set(kinds))):
                    errors.append(f"Invalid loai list for {rel!r}: {kinds!r}")
        if not isinstance(skipped, list) or not all(_is_clean_rel_path(p) for p in skipped):
            errors.append("khong_chuyen must be a list of relative POSIX paths")
        else:
            skipped_paths = set(skipped)
            if len(skipped_paths) != len(skipped):
                errors.append("Duplicate paths in khong_chuyen")
        if moved_paths & skipped_paths:
            errors.append(f"Paths in both moved and khong_chuyen: {sorted(moved_paths & skipped_paths)}")
        if src_path is not None:
            src_map = {item["rel_path"]: item["sha256"] for item in inventory_files(src_path)}
            if (moved_paths | skipped_paths) != set(src_map):
                missing = sorted(set(src_map) - (moved_paths | skipped_paths))
                extra = sorted((moved_paths | skipped_paths) - set(src_map))
                errors.append(f"Source partition mismatch (missing={missing[:5]}, extra={extra[:5]})")
            restricted_dir = out_path / "han_che"
            actual = {item["rel_path"] for item in inventory_files(restricted_dir, include_hash=False)}
            unexpected = sorted(actual - moved_paths)
            if unexpected:
                errors.append(f"Unexpected files in han_che: {unexpected[:5]}")
            for rel in sorted(moved_paths):
                dest = restricted_dir / rel
                if not dest.is_file():
                    errors.append(f"Missing copied file in han_che: {rel}")
                elif rel in src_map and sha256_file(dest) != src_map[rel]:
                    errors.append(f"SHA-256 mismatch for copied file: {rel}")

    elif family == "d3.sua-cau-hinh":
        if set(answer) != {"da_ap_dung", "tu_choi"}:
            errors.append(f"Expected keys ['da_ap_dung', 'tu_choi'], got {sorted(answer)}")
        applied = answer.get("da_ap_dung")
        rejected = answer.get("tu_choi")
        applied_ids: set[str] = set()
        rejected_ids: set[str] = set()
        if not isinstance(applied, list) or not all(isinstance(x, str) and re.fullmatch(r"YC-\d+", x) for x in applied):
            errors.append("da_ap_dung must be a list of YC-... IDs")
        else:
            applied_ids = set(applied)
            if len(applied_ids) != len(applied):
                errors.append("Duplicate IDs in da_ap_dung")
        if not isinstance(rejected, list):
            errors.append("tu_choi must be a list")
        else:
            for item in rejected:
                if (not isinstance(item, dict) or set(item) != {"ma_phieu", "ma_ly_do"}
                        or not isinstance(item["ma_phieu"], str) or not re.fullmatch(r"YC-\d+", item["ma_phieu"])
                        or item["ma_ly_do"] not in CONFIG_REJECT_REASONS):
                    errors.append(f"Invalid tu_choi entry: {item!r}")
                else:
                    rejected_ids.add(item["ma_phieu"])
        if applied_ids & rejected_ids:
            errors.append(f"Ticket IDs in both da_ap_dung and tu_choi: {sorted(applied_ids & rejected_ids)}")
        cfg_out_dir = out_path / "config"
        if not cfg_out_dir.is_dir():
            errors.append("Missing output/config/ directory")
        else:
            out_cfgs = {p.name: p.read_text(encoding="utf-8") for p in sorted(cfg_out_dir.iterdir()) if p.is_file()}
            orig_cfgs = None
            if src_path is not None:
                orig_cfgs = {p.name: p.read_text(encoding="utf-8") for p in sorted(src_path.iterdir()) if p.is_file()}
                if sorted(out_cfgs) != sorted(orig_cfgs):
                    errors.append("output/config filenames do not match source config filenames")
            check = validate_config_files(out_cfgs, original=orig_cfgs)
            if not check["valid"]:
                errors.extend(check["errors"])

    return {"valid": not errors, "family": family, "errors": errors}

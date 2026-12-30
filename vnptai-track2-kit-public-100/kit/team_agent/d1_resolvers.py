"""Parameterized Hybrid Python resolvers for D1 Web ERP tasks (#51, #52, #53).

All top-level imports are Python standard library modules plus ``d1_tools``.
Optional bundled dependencies (`bs4`, `pypdf`, `PIL`, `requests`) are imported
lazily inside the functions that need them.

Resolvers use the original instruction, collected documents and live app data.
Explicit policy clauses are parsed when possible. The reader supplies image
transcriptions and parameters for clauses that need interpretation.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

if __package__:
    from . import d1_tools
else:
    import d1_tools


DEFAULT_SNAPSHOT_PATH = "/tmp/d1_snapshot.json"
DEFAULT_PLAN_PATH = "/tmp/d1_plan.json"
DEFAULT_WORK_DIR = "/tmp/d1_work"
_VALID_SKINS = ("/", "/erp", "/admin", "/quan-ly")
_ORDER_CODE_RE = re.compile(r"\bDMH-\d+\b")
_CLAUSE_START_RE = re.compile(r"^\s*(?:\d+\.|[A-Z][A-Z0-9_]{2,}:|Điều\s+\d+)")


def _parse_date(value: str | date) -> date:
    """Parse ISO ``YYYY-MM-DD`` or Vietnamese ``DD/MM/YYYY`` date string."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    raw = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", raw):
        return date.fromisoformat(raw[:10])
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", raw)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    raise ValueError(f"Unsupported date format: {value!r} (expected DD/MM/YYYY or YYYY-MM-DD)")


def _normalize_skin(base_url: str) -> tuple[str, str]:
    parts = urlsplit(str(base_url).strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"Invalid ERP base_url: {base_url!r}")
    origin = f"{parts.scheme}://{parts.netloc}"
    path = parts.path.rstrip("/")
    if not path or path == "/":
        return origin, "/"
    for candidate in ("/quan-ly", "/admin", "/erp"):
        if path == candidate or path.startswith(candidate + "/"):
            return origin, candidate
    return origin, path


def _load_obj(obj_or_path: dict | str | Path) -> dict:
    if isinstance(obj_or_path, dict):
        return obj_or_path
    p = Path(obj_or_path)
    return json.loads(p.read_text(encoding="utf-8"))


def _compact_policy_text(raw_text: str, *, max_chars: int = 2550) -> str:
    """Keep policy PDF text verbatim when it fits; otherwise trim boilerplate cleanly.

    Preserves every numbered clause, uppercase reason code, table row, percentage,
    formula, and numeric limit verbatim so Step 1 stdout stays well under the
    3000-character Code Mode preview truncation limit. If the full reflowed policy
    exceeds ``max_chars`` by less than the truncation notice (~120 chars), emits it
    intact rather than cutting off the final few characters.
    """
    lines = [" ".join(line.split()) for line in str(raw_text or "").splitlines()]
    lines = [line for line in lines if line]
    verbatim = "\n".join(lines)
    if len(verbatim) <= max_chars + 120:
        return verbatim

    # Reflow wrapped prose lines inside clauses while keeping headings, codes, and table rows.
    merged: list[str] = []
    for line in lines:
        keep_new = (
            not merged
            or bool(_CLAUSE_START_RE.match(line))
            or "%" in line
            or line.startswith(("-", "•", "*"))
        )
        if keep_new:
            merged.append(line)
        else:
            merged[-1] = f"{merged[-1]} {line}"
    reflowed = "\n".join(merged)
    if len(reflowed) <= max_chars + 120:
        return reflowed

    # Drop decorative header/footer subtitle lines (non-clause intro before item 1.).
    first_clause = next((i for i, ln in enumerate(merged) if re.match(r"^1\.", ln)), 0)
    if first_clause > 1:
        trimmed = [merged[0], *merged[first_clause:]]
        candidate = "\n".join(trimmed)
        if len(candidate) <= max_chars + 120:
            return candidate
        merged = trimmed

    # Still too long: preserve as many full clauses as fit and point read_pdf_chunk at the
    # approximate offset in the raw PDF text.
    budget = max_chars - 95
    if budget < 200:
        return reflowed[:max_chars]
    out_lines: list[str] = []
    used = 0
    for ln in merged:
        if used + len(ln) + 1 <= budget:
            out_lines.append(ln)
            used += len(ln) + 1
        else:
            break
    approx_start = max(0, min(len(raw_text), used))
    out_lines.append(f"[... Xem tiep bang d1_tools.read_pdf_chunk(policy_path, start={approx_start}) ...]")
    return "\n".join(out_lines)


def _resolve_live_skin(client: d1_tools.ErpClient, candidate_skin: str, family: str) -> str:
    """Probe the live server to detect the active skin when ``base_url`` omits or mis-specifies it."""
    import requests

    api_probe_by_family = {
        "d1.cap-nhat-gia-hang-loat": ("/api/v1/products?offset=0",),
        "d1.dieu-chinh-ton-kho": ("/api/v1/inventory?offset=0",),
        "d1.nhap-kho-theo-giao-hang": ("/api/v1/purchase-orders?offset=0", "/api/v1/dashboard"),
    }
    html_probe_by_skin = {
        "/quan-ly": ("/quan-ly", "/quan-ly/hang-hoa", "/quan-ly/ton-kho"),
        "/erp": ("/erp", "/erp?m=hang-hoa", "/erp?m=ton-kho"),
        "/admin": ("/admin", "/admin/kho"),
    }

    def _probe(path: str) -> tuple[int, str, str, str]:
        try:
            res = client._session.get(
                client.origin + path,
                allow_redirects=False,
                timeout=min(float(client.timeout), 6.0),
            )
        except requests.RequestException:
            return 0, "", "", ""
        loc = res.headers.get("Location", "")
        if res.status_code in (301, 302, 303, 307, 308) and client._is_auth_redirect(loc):
            raise RuntimeError(f"Session expired: redirected to {loc}")
        ctype = (res.headers.get("Content-Type") or "").lower()
        body = res.content.decode(res.encoding or "utf-8", errors="replace") if res.content else ""
        if res.status_code == 200 and "html" in ctype and any(m in body.casefold() for m in d1_tools._LOGIN_ERROR_WORDS):
            raise RuntimeError(f"Session expired while probing {path}")
        return res.status_code, loc, ctype, body

    def _is_valid_html(status: int, ctype: str, body: str) -> bool:
        if status != 200:
            return False
        if "json" in ctype:
            return False
        low = body.casefold()
        if "không tìm thấy" in low and "<table" not in low and "/quan-ly/" not in low and "/erp?" not in low:
            return False
        return True

    def _is_valid_json_api(status: int, ctype: str, body: str) -> bool:
        if status != 200:
            return False
        if "json" not in ctype and not body.lstrip().startswith("{"):
            return False
        try:
            data = json.loads(body)
        except ValueError:
            return False
        return isinstance(data, dict)

    # 1. Explicit HTML skin provided: verify any of its known entry paths before falling back.
    if candidate_skin in html_probe_by_skin:
        for probe_path in html_probe_by_skin[candidate_skin]:
            status, _, ctype, body = _probe(probe_path)
            if _is_valid_html(status, ctype, body) or status in (301, 302, 303, 307, 308):
                return candidate_skin

    # 2. Candidate is "/" (possibly omitted suffix like http://shop.local:8080) or explicit skin returned 404.
    status_root, loc_root, ctype_root, body_root = _probe("/")
    if status_root in (301, 302, 303, 307, 308) and loc_root:
        loc_path = urlsplit(loc_root).path.rstrip("/")
        for s in ("/quan-ly", "/erp", "/admin"):
            if loc_path == s or loc_path.startswith(s + "/"):
                return s
    if _is_valid_html(status_root, ctype_root, body_root):
        if "/quan-ly/" in body_root or "href='/quan-ly'" in body_root or 'href="/quan-ly"' in body_root:
            return "/quan-ly"
        if "/erp?" in body_root or "/erp/" in body_root:
            return "/erp"
        if "/admin/" in body_root or "href='/admin'" in body_root or 'href="/admin"' in body_root:
            return "/admin"
        if any(marker in body_root for marker in ("app.js", "mot-trang", "Đang tải ứng dụng")):
            return "/"

    # 3. Probe family JSON API for "/" (`mot-trang`).
    for api_path in api_probe_by_family.get(family, ()):
        st, _, ct, body = _probe(api_path)
        if _is_valid_json_api(st, ct, body):
            return "/"

    # 4. Probe HTML skins in priority order.
    for skin_opt in ("/quan-ly", "/erp", "/admin"):
        for probe_path in html_probe_by_skin[skin_opt]:
            st, _, ct, body = _probe(probe_path)
            if _is_valid_html(st, ct, body):
                return skin_opt

    # Fallback keeps minimal unit-test mock servers working unchanged.
    return candidate_skin


def _strip_supplier_prefix(text: str) -> str:
    raw = " ".join(str(text or "").split())
    if " - " in raw and re.match(r"^NCC[-_]?\w+\s+-\s+", raw):
        return raw.split(" - ", 1)[1].strip()
    return raw


def _fetch_catalog(client: d1_tools.ErpClient, skin: str) -> tuple[dict[str, dict], int]:
    """Fetch 100% paginated product catalog across /, /erp, /quan-ly."""
    catalog: dict[str, dict] = {}
    if skin == "/":
        items = client.get_json_paginated("/api/v1/products")
        for row in items:
            sku = str(row.get("sku") or "").strip()
            if not sku:
                continue
            catalog[sku] = {
                "sku": sku,
                "name": str(row.get("name") or "").strip(),
                "unit": str(row.get("unit") or "").strip(),
                "category": str(row.get("category") or "").strip(),
                "supplier": str(row.get("supplierName") or "").strip(),
                "supplier_sku": str(row.get("supplierSku") or "").strip(),
                "status": str(row.get("status") or "").strip(),
                "cost": d1_tools.parse_vnd_int(row["cost"]),
                "price": d1_tools.parse_vnd_int(row["price"]),
            }
        return catalog, client.last_page_count

    from bs4 import BeautifulSoup

    if skin == "/erp":
        pages = client.get_html_paginated("/erp?m=hang-hoa")
        expected_total = None
        if pages:
            soup0 = BeautifulSoup(pages[0]["text"], "html.parser")
            dem = soup0.select_one(".dem")
            if dem:
                m = re.search(r"\d+", dem.get_text(" ", strip=True))
                if m:
                    expected_total = int(m.group(0))
        for page in pages:
            if not page["tables"]:
                continue
            for raw_row in page["tables"][0]["raw_rows"]:
                if len(raw_row) < 9:
                    continue
                sku = raw_row[0]["text"].strip()
                if not sku:
                    continue
                name = raw_row[1]["text"].strip()
                unit = raw_row[2]["text"].strip()
                category = raw_row[3]["text"].strip()
                supplier = _strip_supplier_prefix(raw_row[4]["text"])
                supplier_sku = raw_row[5]["text"].strip()
                status = (raw_row[6]["titles"][0] if raw_row[6]["titles"] else raw_row[6]["text"]).strip()
                cost_raw = raw_row[7]["inputs"][0]["value"] if raw_row[7]["inputs"] else raw_row[7]["text"]
                price_raw = raw_row[8]["inputs"][0]["value"] if raw_row[8]["inputs"] else raw_row[8]["text"]
                catalog[sku] = {
                    "sku": sku,
                    "name": name,
                    "unit": unit,
                    "category": category,
                    "supplier": supplier,
                    "supplier_sku": supplier_sku,
                    "status": status,
                    "cost": d1_tools.parse_vnd_int(cost_raw),
                    "price": d1_tools.parse_vnd_int(price_raw),
                }
        if expected_total is not None and len(catalog) != expected_total:
            raise RuntimeError(
                f"Incomplete /erp catalog pagination: got {len(catalog)} products across {len(pages)} pages, expected {expected_total}"
            )
        return catalog, len(pages)

    if skin == "/quan-ly":
        pages = client.get_html_paginated("/quan-ly/hang-hoa")
        for page in pages:
            if not page["tables"]:
                continue
            for raw_row in page["tables"][0]["raw_rows"]:
                if len(raw_row) < 9:
                    continue
                sku = raw_row[0]["text"].strip()
                if not sku:
                    continue
                catalog[sku] = {
                    "sku": sku,
                    "name": raw_row[1]["text"].strip(),
                    "unit": raw_row[2]["text"].strip(),
                    "category": raw_row[3]["text"].strip(),
                    "supplier": _strip_supplier_prefix(raw_row[4]["text"]),
                    "supplier_sku": raw_row[5]["text"].strip(),
                    "cost": d1_tools.parse_vnd_int(raw_row[6]["text"]),
                    "price": d1_tools.parse_vnd_int(raw_row[7]["text"]),
                    "status": raw_row[8]["text"].strip(),
                }
        return catalog, len(pages)

    raise ValueError(f"Unsupported skin for catalog fetch: {skin!r}")


def _fetch_inventory(client: d1_tools.ErpClient, skin: str, warehouse: str) -> tuple[dict[str, dict], int]:
    """Fetch 100% paginated inventory for ``warehouse`` across all 4 skins."""
    stock: dict[str, dict] = {}
    if skin == "/":
        items = client.get_json_paginated(f"/api/v1/inventory?warehouse={warehouse}")
        for row in items:
            if row.get("warehouseId") != warehouse:
                continue
            sku = str(row.get("sku") or "").strip()
            if not sku:
                continue
            stock[sku] = {
                "sku": sku,
                "quantity": int(d1_tools.parse_vnd_int(row["quantity"])),
                "category": str(row.get("category") or "").strip(),
                "unit_cost": int(d1_tools.parse_vnd_int(row.get("unitCost") or 0)),
            }
        return stock, client.last_page_count

    from bs4 import BeautifulSoup

    paths = {
        "/admin": "/admin/kho",
        "/erp": f"/erp?m=ton-kho&kho={warehouse}",
        "/quan-ly": f"/quan-ly/ton-kho?ma_kho={warehouse}",
    }
    if skin not in paths:
        raise ValueError(f"Unsupported skin for inventory fetch: {skin!r}")

    pages = client.get_html_paginated(paths[skin])
    for page in pages:
        soup = BeautifulSoup(page["text"], "html.parser")
        for table in soup.find_all("table"):
            if skin == "/admin":
                h2 = table.find_previous("h2")
                if not h2 or not h2.get_text(" ", strip=True).split() or h2.get_text(" ", strip=True).split()[0] != warehouse:
                    continue
            for tr in table.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if not cells:
                    continue
                if skin == "/admin":
                    if len(cells) < 5:
                        continue
                    sku, qty_raw, cat, cost_raw = cells[0], cells[4], cells[3], cells[5] if len(cells) > 5 else 0
                elif skin == "/erp":
                    if len(cells) < 7 or cells[0].split()[0] != warehouse:
                        continue
                    sku, qty_raw, cat, cost_raw = cells[2], cells[6], cells[5], cells[7] if len(cells) > 7 else 0
                else:  # /quan-ly
                    if len(cells) < 6 or cells[0].split()[0] != warehouse:
                        continue
                    sku, qty_raw, cat, cost_raw = cells[1], cells[5], cells[4], cells[6] if len(cells) > 6 else 0
                sku = sku.strip()
                if not sku:
                    continue
                stock[sku] = {
                    "sku": sku,
                    "quantity": int(d1_tools.parse_vnd_int(qty_raw)),
                    "category": cat.strip(),
                    "unit_cost": int(d1_tools.parse_vnd_int(cost_raw)) if str(cost_raw).strip() else 0,
                }
    return stock, len(pages)


def _fetch_stock_ledger(
    client: d1_tools.ErpClient,
    skin: str,
    warehouse: str,
    cutoff: date,
    count_ref: str = "",
) -> tuple[dict[str, int], dict[str, int], list[dict], int]:
    """Fetch 100% paginated stock documents strictly AFTER ``cutoff`` date.

    Returns ``(movements_after_cutoff, prior_adjustments, docs_meta, page_count)``.
    Documents dated on or before ``cutoff`` are strictly excluded.
    """
    start = (cutoff + timedelta(days=1)).isoformat()
    movements: Counter[str] = Counter()
    prior: Counter[str] = Counter()
    docs_meta: list[dict] = []

    if skin == "/":
        raw_docs = client.get_json_paginated(f"/api/v1/stock-documents?warehouse={warehouse}&from={start}")
        page_count = client.last_page_count
        doc_entries = []
        for row in raw_docs:
            stamp = str(row.get("date") or "")[:10]
            doc_entries.append(
                (
                    str(row.get("id") or ""),
                    str(row.get("type") or ""),
                    str(row.get("warehouseId") or ""),
                    str(row.get("countRef") or ""),
                    stamp,
                    f"/api/v1/stock-documents/{row.get('id')}",
                )
            )
    else:
        paths = {
            "/admin": f"/admin/kho/phieu?kho={warehouse}&tu={start}",
            "/erp": f"/erp?m=kho&kho={warehouse}&tu={start}",
            "/quan-ly": f"/quan-ly/chung-tu-kho?ma_kho={warehouse}&tu_ngay={start}",
        }
        pages = client.get_html_paginated(paths[skin])
        page_count = len(pages)
        doc_entries = []
        for page in pages:
            if not page["tables"]:
                continue
            for raw_row in page["tables"][0]["raw_rows"]:
                if len(raw_row) < 7:
                    continue
                doc_id = raw_row[0]["text"].strip()
                kind = raw_row[1]["text"].strip()
                doc_wh = raw_row[2]["text"].strip().split()[0] if raw_row[2]["text"].strip() else ""
                doc_ref = raw_row[5]["text"].strip()
                if doc_ref in ("—", "-", "–"):
                    doc_ref = ""
                raw_date = raw_row[6]["text"].strip().replace(".", "/")
                try:
                    stamp = _parse_date(raw_date).isoformat()
                except ValueError:
                    continue
                href = ""
                for cell in raw_row:
                    if cell["links"]:
                        href = cell["links"][0]
                        break
                doc_entries.append((doc_id, kind, doc_wh, doc_ref, stamp, href))

    seen_docs: set[str] = set()
    for doc_id, kind, doc_wh, doc_ref, stamp, href in doc_entries:
        if doc_wh != warehouse:
            continue
        try:
            doc_date = _parse_date(stamp)
        except ValueError as exc:
            raise ValueError(f"Invalid date {stamp!r} on stock document {doc_id}. Check ledger before planning.") from exc
        if doc_date <= cutoff:
            continue
        dedupe_key = doc_id or href
        if dedupe_key in seen_docs:
            continue
        seen_docs.add(dedupe_key)

        is_prior = bool(count_ref and doc_ref == count_ref)
        if not is_prior and kind not in ("Nhập kho", "Xuất kho"):
            continue
        if not href:
            raise RuntimeError(f"Missing detail link for stock document {doc_id!r} ({kind}, {stamp})")

        detail = client.get(href)
        if skin == "/":
            lines = [(str(ln["sku"]).strip(), int(d1_tools.parse_vnd_int(ln["quantity"]))) for ln in detail["json"]["lines"]]
        else:
            if not detail["tables"]:
                raise RuntimeError(f"Missing line table for stock document {doc_id!r} at {href}")
            lines = [
                (r[0]["text"].strip(), int(d1_tools.parse_vnd_int(r[3]["text"])))
                for r in detail["tables"][0]["raw_rows"]
                if len(r) >= 4 and r[0]["text"].strip()
            ]
        if not lines:
            raise RuntimeError(f"Empty stock lines for document {doc_id!r}")

        for sku, qty in lines:
            if is_prior:
                prior[sku] += qty
            else:
                movements[sku] += qty if kind == "Nhập kho" else -qty

        docs_meta.append(
            {
                "id": doc_id,
                "type": kind,
                "date": doc_date.isoformat(),
                "count_ref": doc_ref,
                "line_count": len(lines),
            }
        )

    return dict(movements), dict(prior), docs_meta, page_count


def _parse_price_notice_pdf(text: str) -> dict:
    """Extract candidate supplier notice metadata and rows from PDF text."""
    flat = " ".join(text.split())
    supplier_m = re.search(r"(Công ty [^\n·]+)", text)
    eff_m = re.search(r"giao từ ngày\s+(\d{1,2}/\d{1,2}/\d{4})", flat, flags=re.I)
    rows: list[dict] = []
    section = text
    if "STT" in text:
        section = text.split("STT", 1)[1]
        for stop_tok in ("Mọi thắc mắc", "Trân trọng", "Ghi chú"):
            if stop_tok in section:
                section = section.split(stop_tok, 1)[0]
    for line in section.splitlines():
        cleaned = " ".join(line.split())
        if not cleaned:
            continue
        m = re.fullmatch(
            r"(\d+)\s+([\w-]+)\s+.+?\s+((?:Tăng|Giảm|[+−-])\s*\d+\s*%|[\d.]+(?:\s*(?:đ|₫|vnđ|vnd))?)",
            cleaned,
            flags=re.I,
        )
        if m:
            rows.append(
                {
                    "stt": int(m.group(1)),
                    "supplier_sku": m.group(2).strip(),
                    "raw_value": m.group(3).strip(),
                }
            )
    return {
        "supplier": supplier_m.group(1).strip() if supplier_m else "",
        "effective_date": eff_m.group(1).strip() if eff_m else "",
        "rows": rows,
        "text": flat,
    }


def parse_stocktake_pdf(text: str, inventory: dict, *, expected_count: int | None = None) -> dict:
    """Isolate numbered records before joining wrapped lines. Return only trusted rows and review evidence."""
    blocks = defaultdict(list)
    current = None
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if re.match(r"^(Trưởng ban|Thủ kho|Kế toán kho|STT\b)", line, re.I):
            current = None
            continue
        start = re.match(r"^(\d+)\s+(.+)$", line)
        if current is not None and blocks[current][-1].endswith("-"):
            blocks[current][-1] += line
        elif start:
            current = int(start[1])
            blocks[current].append(start[2])
        elif line and current is not None:
            blocks[current][-1] += " " + line

    rows, issues = [], []
    # Match complete catalogue codes, including whitespace inside a split code.
    patterns = {sku: re.compile(r"\s*".join(map(re.escape, sku)) + r"(?=\s|$)") for sku in inventory}
    limit = expected_count if expected_count is not None else max(blocks, default=0)
    if not 0 < limit <= 10000:
        return {"rows": [], "review": [{"stt": None, "reason": "Inspect PDF and supply full count_rows"}],
                "complete": False, "expected_count": expected_count}
    for n in sorted(set(range(1, limit + 1)) | set(blocks)):
        parts = blocks[n]
        body = parts[0] if parts else ""
        reason = ""
        if not parts:
            reason = "missing STT"
        elif len(parts) > 1:
            reason = "duplicate STT"
        elif not 1 <= n <= limit:
            reason = "unexpected STT"
        else:
            matches = [(sku, m.end()) for sku, pattern in patterns.items() if (m := pattern.match(body))]
            if len(matches) != 1:
                reason = "unknown or ambiguous SKU"
            else:
                sku, end = matches[0]
                # Packaging sizes precede the unit. A trailing number in a note is ambiguous.
                tail = body[end:].strip()
                qty = re.search(r"(?:^|\s)(\d+(?:\.\d{3})*)(?:\s+([^\d]*))?$", tail)
                merged = re.search(r"\b\d+\s+\d+\s+[A-Z0-9]+-", tail)
                numbered_note = re.search(r"\b(?:giữ hộ|ghi chú|lô|đợt)\b.*\d", tail.casefold())
                if merged or numbered_note or not qty or re.search(r"\b\d+\s*$", tail[:qty.start()]) or (
                    qty[2] and "giu ho" not in d1_tools._norm_key(qty[2])
                ):
                    reason = "check quantity or note"
                else:
                    rows.append([n, sku, d1_tools.parse_vnd_int(qty[1]), (qty[2] or "").strip()])
        if reason:
            issues.append({"stt": n, "reason": reason, "source": parts})
    return {"rows": rows, "review": issues, "complete": not issues, "expected_count": limit}


def _approved_table(instruction: str) -> list[dict]:
    rows = []
    for line in instruction.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        if len(cells) == 4 and re.fullmatch(r"[A-Za-z][\w-]*\d", cells[0]):
            rows.append({"sku": cells[0], "cost": d1_tools.parse_vnd_int(cells[2]),
                         "price": d1_tools.parse_vnd_int(cells[3])})
    return rows


def load_snapshot(snapshot_or_path=DEFAULT_SNAPSHOT_PATH) -> dict:
    """Return the complete persisted snapshot. inventory/catalog/orders are mappings keyed by code."""
    return _load_obj(snapshot_or_path)


def snapshot_summary(snapshot_or_path=DEFAULT_SNAPSHOT_PATH) -> dict:
    """Inspect counts, field types and outstanding review only, without network access."""
    snap = load_snapshot(snapshot_or_path)
    return {k: snap[k] for k in ("family", "counts", "schema", "answer_keys", "document_mode",
                                 "completeness", "review")}


def _parse_delivery_pdf(text: str) -> dict:
    """Extract clear printed rows. Request file-local review for ambiguous layouts."""
    ref_m = re.search(r"(?im)^\s*Số:\s*(\S+)", text)
    vendor_m = re.search(r"Bên giao:\s*(.+?)\s*(?:·|[\r\n]+)\s*Mã số thuế:\s*(\d+(?:-\d+)?)", text, re.I)
    flat = d1_tools._norm_key(text)
    codes = set(_ORDER_CODE_RE.findall(text.upper()))
    lines = []
    header = next((d1_tools._norm_key(line) for line in text.splitlines() if re.match(r"^\s*STT\b", line, re.I)), "")
    broken_column = bool(re.search(r"\bhong\b", header))
    multiple_quantities = broken_column and "so luong giao" in flat and "thuc nhan" in flat
    is_final = bool(re.search(r"\b(?:giao lan cuoi|khong giao tiep)\b", flat))
    final_ambiguous = bool(re.search(r"\b(?:khong phai|chua phai) (?:la )?(?:giao )?lan cuoi", flat))
    table = re.split(r"(?im)^\s*(?:Ghi chú của bên giao|Người giao hàng|Thủ kho bên nhận)", text, maxsplit=1)[0]
    for match in re.finditer(r"(?m)^[ \t]*\d+[ \t]+([^\n]+)$", table):
        fields = match[1].split()
        row_orders = [word for word in fields if _ORDER_CODE_RE.fullmatch(word)]
        if len(row_orders) == 1:
            order = row_orders[0]
            fields.remove(order)
        elif len(codes) == 1 and not row_orders:
            order = next(iter(codes))
        else:
            break
        cols = 3 if multiple_quantities else 2 if broken_column else 1
        if len(fields) <= cols or not re.fullmatch(r"[\w.-]+", fields[0]):
            break
        try:
            values = [0 if v in {"—", "–", "-"} else d1_tools.parse_vnd_int(v) for v in fields[-cols:]]
        except ValueError:
            break
        # Printed quantities are safe for the single-quantity form. Handwritten/mixed
        # columns are read from their source images or reviewed per file.
        lines.append([order, fields[0], values[-2] if broken_column else values[-1],
                      values[-1] if broken_column else 0])
    return {"ref": ref_m[1] if ref_m else "", "vendor": vendor_m[1] if vendor_m else "",
            "tax": vendor_m[2] if vendor_m else "", "final": is_final and not final_ambiguous,
            "lines": lines, "ambiguous": final_ambiguous or (broken_column and not multiple_quantities
                                                           and "thuc nhan" not in flat)}


def _read_single_order(client: d1_tools.ErpClient, skin: str, code: str) -> dict | None:
    if not re.fullmatch(r"DMH-\d+", str(code).strip()):
        raise ValueError(f"Invalid purchase order code: {code!r}")
    code = str(code).strip()
    path_map = {
        "/": f"/api/v1/purchase-orders/{code}",
        "/erp": f"/erp?m=don-mua&id={code}",
        "/admin": f"/admin/don-mua/{code}",
        "/quan-ly": f"/quan-ly/don-mua/xem?ma={code}",
    }
    page = client.get(path_map[skin], optional=True)
    if page is None:
        return None
    if skin == "/":
        data = page["json"]
        if not isinstance(data, dict) or data.get("id") != code:
            raise ValueError(f"Order mismatch for {code}")
        return {
            "id": code,
            "status": str(data["status"]),
            "warehouse": str(data["warehouseId"]),
            "vendor": str(data["supplierName"]),
            "tax": str(data["supplierTaxCode"]),
            "receipts": [str(r["deliveryNote"]) for r in data.get("receipts", []) if not r.get("reversedBy")],
            "lines": {
                str(r["sku"]): {
                    "ordered": int(d1_tools.parse_vnd_int(r["ordered"])),
                    "received": int(d1_tools.parse_vnd_int(r["received"])),
                    "unit_price": int(d1_tools.parse_vnd_int(r["unitPrice"])),
                }
                for r in data.get("lines", [])
            },
        }

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page["text"], "html.parser")
    if not soup.h1 or code not in soup.h1.get_text(" ", strip=True):
        raise ValueError(f"Unexpected order page for {code}")
    full_text = soup.get_text(" ", strip=True)
    header_text = full_text.split("Ngày đặt", 1)[0]
    if "Nhà cung cấp" in header_text:
        header_text = "Nhà cung cấp" + header_text.rsplit("Nhà cung cấp", 1)[1]
    meta_m = re.search(
        r"Nhà cung cấp:?\s*(?:NCC-\d+\s*-\s*)?(.+?)(?:\s*\(NCC-\d+\))?(?:\s*·)?\s*"
        r"Mã số thuế:?\s*(\d+)\s*Kho nhận:?\s*.*?(KHO-[\w-]+)",
        header_text,
    )
    if not meta_m:
        raise ValueError(f"Could not parse supplier/tax/warehouse metadata for {code}")
    vendor, tax, warehouse = meta_m.group(1).strip(), meta_m.group(2).strip(), meta_m.group(3).strip()

    if skin == "/erp":
        label = soup.find(attrs={"name": f"TT[{code}]"}) or soup.select_one(".tt-ma[title]")
        if label is None or not label.get("title"):
            raise ValueError(f"Could not parse /erp status title for {code}")
        status = str(label["title"]).strip()
    else:
        st_m = re.search(r"(?:Trạng thái|Tình trạng):\s*(Chờ giao|Nhận một phần|Đã nhận đủ|Đã đóng|Đã hủy)", full_text)
        if not st_m:
            raise ValueError(f"Could not parse status for {code}")
        status = st_m.group(1).strip()

    lines: dict[str, dict] = {}
    receipts: list[str] = []
    for table in page["tables"]:
        headers = table["headers"]
        if "Đơn giá" in headers:
            for r in table["raw_rows"]:
                if len(r) < 7:
                    continue
                sku = r[0]["text"].strip()
                lines[sku] = {
                    "ordered": int(d1_tools.parse_vnd_int(r[3]["text"])),
                    "received": int(d1_tools.parse_vnd_int(r[4]["text"])),
                    "unit_price": int(d1_tools.parse_vnd_int(r[6]["text"])),
                }
        elif any("giao" in h.casefold() or "số pg" in h.casefold() for h in headers):
            if len(headers) >= 6 and "Kho" in headers:
                for r in table["raw_rows"]:
                    if len(r) >= 6 and not r[-1]["text"].strip():
                        receipts.append(r[3]["text"].strip())
    if not lines:
        raise ValueError(f"No line items found on order {code}")
    return {
        "id": code,
        "status": status,
        "warehouse": warehouse,
        "vendor": vendor,
        "tax": tax,
        "receipts": receipts,
        "lines": lines,
    }


def fetch_purchase_orders(
    base_url: str,
    order_codes: list[str],
    *,
    cookie_file: str | Path = "/app/.session",
    skin: str | None = None,
    snapshot_path: str | Path | None = None,
) -> dict[str, dict | None]:
    """Fetch purchase order details across any D1 skin and optionally merge into snapshot."""
    origin, detected_skin = _normalize_skin(base_url)
    active_skin = skin or detected_skin
    unique_codes = sorted({str(c).strip() for c in order_codes if str(c).strip()})
    orders: dict[str, dict | None] = {}
    with d1_tools.erp_client(origin + (active_skin if active_skin != "/" else "/"), cookie_file) as client:
        for code in unique_codes:
            orders[code] = _read_single_order(client, active_skin, code)
    if snapshot_path is not None and Path(snapshot_path).is_file():
        snap = _load_obj(snapshot_path)
        snap.setdefault("orders", {}).update(orders)
        d1_tools.write_json_checked(snapshot_path, snap)
    return orders


def _count_image_table_rows(path: Path) -> int | None:
    """Count body rows in a single ruled table when a complete regular grid is visible."""
    import numpy as np
    from PIL import Image

    with Image.open(path) as source:
        image = source.convert("L")
        image.thumbnail((1200, 1200))
        pixels = np.asarray(image)
    height, width = pixels.shape
    columns = np.arange(width // 7, width - width // 7, 3)
    rows = np.arange(height // 7, height * 6 // 7)
    candidates = set()
    for slope in np.arange(-0.055, 0.056, 0.0025):
        y = rows[:, None] + np.rint(slope * (columns - width // 2)).astype(int)
        dark = (pixels[y, columns] < 160).mean(axis=1)
        rules = rows[dark > 0.69]
        bands = np.split(rules, np.where(np.diff(rules) > 1)[0] + 1)
        if len(bands) < 4 or any(not 0 < len(band) <= 6 for band in bands):
            continue
        spacing = np.diff([band.mean() for band in bands])
        step = np.median(spacing)
        if step >= 12 and np.all((spacing >= step * 0.72) & (spacing <= step * 1.35)):
            candidates.add(len(bands) - 2)  # top rule and one header band
    return next(iter(candidates)) if len(candidates) == 1 else None


def discover_web_task(
    family: str,
    base_url: str,
    *,
    cookie_file: str | Path = "/app/.session",
    files_dir: str | Path = "/app/files",
    warehouse: str | None = None,
    cutoff_date: str | None = None,
    count_ref: str | None = None,
    order_codes: list[str] | None = None,
    instruction: str = "",
    refresh: bool = False,
    snapshot_path: str | Path = DEFAULT_SNAPSHOT_PATH,
    work_dir: str | Path = DEFAULT_WORK_DIR,
) -> dict:
    """Reuse matching snapshot unless refresh=True. Collect ERP data and document evidence.

    - Auto-detects skin (``/``, ``/erp``, ``/admin``, ``/quan-ly``).
    - Snapshots ``/app/files`` SHA-256 hashes.
    - Reads the full policy PDF and saves verbatim text + per-page files.
    - Performs **100% paginated** catalog / inventory / stock-document / PO fetching.
    - Pre-generates zoomed crops in ``work_dir`` for any PNG input documents so the LLM
      can inspect them in ONE parallel ``view_image`` turn.
    - Persists the full snapshot atomically to ``snapshot_path``.
    """
    if family not in ("d1.cap-nhat-gia-hang-loat", "d1.dieu-chinh-ton-kho", "d1.nhap-kho-theo-giao-hang"):
        raise ValueError(f"Unsupported Web ERP family: {family!r}")

    origin, skin = _normalize_skin(base_url)
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    files_root = Path(files_dir)
    files_before = d1_tools.snapshot_hashes(files_root) if files_root.exists() else {}

    instruction = d1_tools._original_instruction() or instruction
    keys = d1_tools.answer_keys(family, instruction)
    inline = _approved_table(instruction) if family == "d1.cap-nhat-gia-hang-loat" else []
    request = dict(family=family, instruction=instruction, base_url=base_url, warehouse=warehouse, cutoff_date=cutoff_date,
                   count_ref=count_ref, order_codes=sorted(order_codes or []), files_dir=str(files_root),
                   work_dir=str(work), answer_keys=keys, inline=inline, cookie_file=str(cookie_file))
    if not refresh and Path(snapshot_path).is_file():
        cached = load_snapshot(snapshot_path)
        if cached.get("request") == request and cached["files_before_hashes"] == files_before:
            return cached["summary"]

    policy_files = sorted(files_root.rglob("quy_*.pdf")) if files_root.exists() else []
    policy_path = str(policy_files[0]) if policy_files else ""
    policy_raw = ""
    policy_pages: list[str] = []
    if policy_files:
        parsed_policy = d1_tools.read_pdf_text(policy_files[0], layout=False)
        policy_raw = parsed_policy["text"]
        policy_pages = parsed_policy["pages"]
        (work / "policy.txt").write_text(policy_raw, encoding="utf-8")
        for idx, page_txt in enumerate(policy_pages, start=1):
            (work / f"policy_p{idx}.txt").write_text(page_txt, encoding="utf-8")

    snapshot: dict = {
        "family": family,
        "origin": origin,
        "skin": skin,
        "base_url": origin + (skin if skin != "/" else "/"),
        "files_dir": str(files_root),
        "files_before_hashes": files_before,
        "policy_path": policy_path,
        "instruction": instruction,
        "policy_page_count": len(policy_pages),
        "policy_char_count": len(policy_raw),
        "policy_digest": policy_raw,
        "work_dir": str(work),
    }

    summary: dict = {
        "family": family,
        "origin": origin,
        "skin": skin,
        "snapshot_path": str(snapshot_path),
        "policy_path": policy_path,
        "policy_page_count": len(policy_pages),
        "policy_char_count": len(policy_raw),
        "policy_digest": policy_raw,
        "document_mode": "none",
        "image_paths": [],
        "crop_paths": [],
        "parsed_docs": None,
        "counts": {},
    }

    with d1_tools.erp_client(origin + (skin if skin != "/" else "/"), cookie_file) as client:
        skin = _resolve_live_skin(client, skin, family)
        client.entry = skin
        resolved_base_url = origin + (skin if skin != "/" else "/")
        snapshot["skin"] = skin
        snapshot["base_url"] = resolved_base_url
        summary["skin"] = skin
        summary["base_url"] = resolved_base_url

        if family == "d1.cap-nhat-gia-hang-loat":
            catalog, page_count = _fetch_catalog(client, skin)
            snapshot["catalog"] = catalog
            snapshot["catalog_pages"] = page_count
            summary["counts"] = {"products": len(catalog), "pages": page_count}

            notice_dir = files_root / "thong_bao_gia"
            pdf_notices = sorted(notice_dir.glob("*.pdf")) if notice_dir.is_dir() else []
            png_notices = sorted(p for p in notice_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg")) if notice_dir.is_dir() else []
            if pdf_notices:
                notice_text = d1_tools.read_pdf_text(pdf_notices[0], layout=False)["text"]
                parsed = _parse_price_notice_pdf(notice_text)
                snapshot["notice_pdf"] = parsed
                numbered = [int(n) for n in re.findall(r"(?m)^[ \t]*(\d+)[ \t]+", notice_text)]
                if not parsed["rows"] or [row["stt"] for row in parsed["rows"]] != numbered or numbered != list(range(1, len(numbered) + 1)):
                    snapshot["review"] = ["Check incomplete notice_pdf rows against notice_pdf.text before supplying price_items"]
                summary["document_mode"] = "pdf_notice"
                summary["parsed_docs"] = {
                    "supplier": parsed["supplier"],
                    "effective_date": parsed["effective_date"],
                    "row_count": len(parsed["rows"]),
                    "rows": parsed["rows"],
                }
            elif png_notices:
                views = d1_tools.prepare_document_views(png_notices, work / "notice_crops", preset="table_bands", scale=1.5)
                img_paths = [str(png_notices[0])]
                for v in views:
                    for meta in v["crops"].values():
                        img_paths.append(meta["path"])
                summary["document_mode"] = "png_notice"
                summary["image_paths"] = img_paths
                snapshot["image_paths"] = img_paths
            else:
                summary["document_mode"] = "inline_table"
                snapshot["price_items"] = inline

        elif family == "d1.dieu-chinh-ton-kho":
            if not warehouse or not cutoff_date:
                raise ValueError("d1.dieu-chinh-ton-kho requires warehouse and cutoff_date")
            cutoff = _parse_date(cutoff_date)
            stock, inv_pages = _fetch_inventory(client, skin, warehouse)
            movements, prior, docs_meta, ledger_pages = _fetch_stock_ledger(
                client, skin, warehouse, cutoff, count_ref=count_ref or ""
            )
            snapshot.update(
                {
                    "warehouse": warehouse,
                    "cutoff_date": cutoff.isoformat(),
                    "count_ref": count_ref or "",
                    "inventory": stock,
                    "movements_after_cutoff": movements,
                    "prior_adjustments": prior,
                    "stock_docs_after_cutoff": docs_meta,
                    "inventory_pages": inv_pages,
                    "ledger_pages": ledger_pages,
                }
            )
            summary["counts"] = {
                "warehouse": warehouse,
                "inventory_skus": len(stock),
                "inventory_pages": inv_pages,
                "docs_after_cutoff": len(docs_meta),
                "ledger_pages": ledger_pages,
                "prior_adj_skus": len(prior),
            }

            bb_dir = files_root / "bien_ban_kiem_ke"
            pdf_bbs = sorted(bb_dir.glob("*.pdf")) if bb_dir.is_dir() else []
            png_bbs = sorted(p for p in bb_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg")) if bb_dir.is_dir() else []
            if pdf_bbs and png_bbs:
                raise ValueError("Both PDF and PNG stocktake files found. Identify the authoritative set.")
            if pdf_bbs:
                bb_text = "\n".join(d1_tools.read_pdf_text(p, layout=False)["text"] for p in pdf_bbs)
                parsed = parse_stocktake_pdf(bb_text, stock)
                snapshot["stocktake_pdf_rows"] = parsed["rows"]
                snapshot["stocktake_pdf_text"] = bb_text
                snapshot["stocktake_row_count"] = parsed["expected_count"]
                snapshot["review"] = parsed["review"]
                summary["document_mode"] = "pdf_stocktake"
                summary["parsed_docs"] = {"row_count": parsed["expected_count"], "review": parsed["review"]}
            elif png_bbs:
                views = d1_tools.prepare_document_views(png_bbs, work / "stocktake_crops", preset="stocktake", scale=1.5)
                crop_paths = [meta["path"] for v in views for meta in v["crops"].values()]
                summary["document_mode"] = "png_stocktake"
                summary["image_paths"] = crop_paths
                summary["crop_paths"] = crop_paths
                snapshot["image_paths"] = crop_paths
                snapshot["stocktake_sources"] = [p.name for p in png_bbs]
                snapshot["stocktake_image_counts"] = {p.name: _count_image_table_rows(p) for p in png_bbs}
                summary["sources"] = snapshot["stocktake_image_counts"]

        elif family == "d1.nhap-kho-theo-giao-hang":
            dn_dir = files_root / "phieu_giao"
            pdf_dns = sorted(dn_dir.glob("*.pdf")) if dn_dir.is_dir() else []
            png_dns = sorted(p for p in dn_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg")) if dn_dir.is_dir() else []
            parsed_notes: list[dict] = []
            discovered_orders: set[str] = set(order_codes or [])
            sources = {}
            if pdf_dns:
                for p in pdf_dns:
                    dn_text = d1_tools.read_pdf_text(p, layout=False)["text"]
                    parsed = _parse_delivery_pdf(dn_text)
                    numbered = [int(n) for n in re.findall(r"(?m)^[ \t]*(\d+)[ \t]+", dn_text)]
                    sources[p.name] = {"row_count": len(numbered) if numbered == list(range(1, len(numbered) + 1)) else 0,
                                       "ref": parsed["ref"]}
                    parsed["source"] = p.name
                    if (parsed["ambiguous"] or not parsed["lines"] or numbered != list(range(1, len(parsed["lines"]) + 1))
                            or not parsed["ref"] or not parsed["vendor"] or not parsed["tax"]):
                        snapshot.setdefault("review", []).append(p.name)
                    parsed_notes.append(parsed)
                    for m in _ORDER_CODE_RE.findall(dn_text.upper()):
                        discovered_orders.add(m)
                snapshot["delivery_pdf_notes"] = parsed_notes
                summary["document_mode"] = "pdf_delivery"
                summary["parsed_docs"] = {"note_count": len(parsed_notes)}
            if png_dns:
                sheets = d1_tools.build_image_zoom_sheets(png_dns, work / "delivery_zoom", prefix="dn", items_per_sheet=1, cols=1)
                views = d1_tools.prepare_document_views(png_dns, work / "delivery_crops", preset="delivery_note", scale=1.5)
                for path, sheet, view in zip(png_dns, sheets, views):
                    sources[path.name] = {"image": sheet["sheet_path"], "row_count": _count_image_table_rows(path),
                                          "crops": {k: v["path"] for k, v in view["crops"].items()}}
                img_paths = [s["sheet_path"] for s in sheets]
                crop_paths = [meta["path"] for v in views for meta in v["crops"].values()]
                summary["document_mode"] = "png_delivery" if not pdf_dns else "mixed_delivery"
                summary["image_paths"] = img_paths
                summary["crop_paths"] = crop_paths
                snapshot["image_paths"] = img_paths
                snapshot["crop_paths"] = crop_paths
            snapshot["delivery_sources"] = sources
            summary["sources"] = {name: info["row_count"] for name, info in sources.items()}

            orders: dict[str, dict | None] = {}
            for code in sorted(discovered_orders):
                orders[code] = _read_single_order(client, skin, code)
            snapshot["orders"] = orders
            summary["counts"] = {
                "delivery_files": len(pdf_dns) + len(png_dns),
                "orders_prefetched": len(orders),
            }

    if ("inventory" in snapshot and not snapshot["inventory"]) or ("catalog" in snapshot and not snapshot["catalog"]):
        raise ValueError("Empty ERP data. Check warehouse/base_url and rerun discovery with refresh=True.")
    snapshot.setdefault("review", [])
    schema = {k: type(v).__name__ for k, v in snapshot.items() if isinstance(v, (dict, list))}
    if snapshot["review"] and summary["parsed_docs"] is not None:
        summary["parsed_docs"]["review"] = snapshot["review"]
    if "inventory" in snapshot:
        schema["inventory"] = "dict[sku -> {quantity,category,unit_cost,sku}]"
    needs_orders = summary["document_mode"] in ("png_delivery", "mixed_delivery")
    summary.update(answer_keys=keys, schema=schema,
                   completeness={"web": not needs_orders, "policy": bool(policy_raw),
                                 "documents": bool(snapshot.get("stocktake_pdf_rows") or
                                                   snapshot.get("delivery_pdf_notes") or
                                                   snapshot.get("price_items") or
                                                   snapshot.get("notice_pdf", {}).get("rows")) and not snapshot["review"]})
    snapshot.update(request=request, summary=summary, **{k: summary[k] for k in
                    ("document_mode", "counts", "schema", "answer_keys", "completeness")})
    d1_tools.write_json_checked(snapshot_path, snapshot)
    return summary


def format_discovery_summary(info: dict, *, max_chars: int = 2960) -> str:
    """Render discovery metadata + policy digest guaranteed under Code Mode stdout limit."""
    header_lines = [
        f"FAMILY: {info.get('family')} | SKIN: {info.get('skin')} | ORIGIN: {info.get('origin')}",
        f"SNAPSHOT: {info.get('snapshot_path')} | COUNTS: {json.dumps(info.get('counts', {}), ensure_ascii=False)}",
        f"DOC_MODE: {info.get('document_mode')} | POLICY_CHARS: {info.get('policy_char_count')} ({info.get('policy_page_count')}p)",
    ]
    if info.get("completeness"):
        header_lines = [
            f"SNAPSHOT: {info['snapshot_path']} | WEB_COMPLETE={info['completeness']['web']} {info['counts']}",
            f"DOC_MODE: {info['document_mode']} | DOC_READY={info['completeness']['documents']}",
        ]
    if info.get("sources"):
        header_lines.append(f"SOURCES: {info['sources']}")
    if info.get("image_paths"):
        header_lines.append(f"VIEW_IMAGES: {json.dumps(info['image_paths'], ensure_ascii=False)}")
    if info.get("parsed_docs") is not None:
        docs = info["parsed_docs"]
        if info.get("completeness") and isinstance(docs, dict):
            docs = {k: v for k, v in docs.items() if k not in ("rows", "notes")}
        docs_json = json.dumps(docs, ensure_ascii=False)
        if len(docs_json) > 900:
            docs_json = docs_json[:890] + "...]"
        header_lines.append(f"PARSED_DOCS: {docs_json}")

    prefix = "\n".join(header_lines) + "\nPOLICY:\n"
    digest = str(info.get("policy_digest") or "")
    # Never append a truncation marker if the entire digest fits under 2960 (< 3000 Code Mode cap).
    if len(prefix) + len(digest) <= max_chars:
        return prefix + digest
    remaining = max_chars - len(prefix)
    if len(digest) > remaining:
        if remaining < 160:
            prefix = "Large metadata: inspect load_snapshot()['summary'] for images/review.\nPOLICY:\n"
            remaining = max_chars - len(prefix)
        cut = max(0, remaining - len(str(info.get("policy_path"))) - 90)
        marker = f"\nNEXT: import d1_tools; print(d1_tools.read_pdf_chunk({info.get('policy_path')!r}, start={cut}))"
        digest = digest[:cut] + marker
    return (prefix + digest)[:max_chars]


def format_plan_summary(res: dict, *, max_chars: int = 1500) -> str:
    """Format a compact (<1500 chars) dry-run summary for any ``resolve_*`` output."""
    ok = bool(res.get("ok"))
    plan_path = res.get("plan_path")
    head_parts = [f"OK: {ok}", f"PLAN_PATH: {plan_path}"]
    if "matched_count" in res:
        head_parts.append(f"MATCHED: {res['matched_count']}")
    if "adjustment_count" in res:
        head_parts.append(f"ADJUSTMENTS: {res['adjustment_count']}")
    if "operations_count" in res:
        head_parts.append(f"OPERATIONS: {res['operations_count']}")
    if "unmatched" in res:
        head_parts.append(f"UNMATCHED: {res['unmatched']}")
    lines = [" | ".join(head_parts)]

    if res.get("promo_checked"):
        lines.append(f"PROMO_CHECKED: {res['promo_checked']} | PROMO_HITS: {res.get('promo_hits', [])}")

    preview = res.get("preview") if res.get("preview") is not None else res.get("targets_preview") or []
    lines.append(f"PREVIEW ({len(preview)} items):")
    for item in preview[:15]:
        lines.append("  " + json.dumps(item, ensure_ascii=False))
    if len(preview) > 15:
        lines.append(f"  ... (+{len(preview) - 15} more)")

    if "answer" in res:
        counts = {k: len(v) if isinstance(v, list) else v for k, v in res["answer"].items()}
        lines.append("REPORT: " + json.dumps(counts, ensure_ascii=False))
    if res.get("warnings"):
        lines.insert(1, "WARNINGS: " + json.dumps(res["warnings"], ensure_ascii=False))
    if res.get("errors"):
        lines.insert(1, "ERRORS: " + json.dumps(res["errors"], ensure_ascii=False))
    if ok and plan_path and not res.get("warnings"):
        lines.append(
            f"NEXT: call d1_resolvers.commit_and_verify_web_task({plan_path!r}, "
            "cookie_file='/app/.session', answer_path='/app/output/answer.json')"
        )

    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    tail = (
        f"\nNEXT: call d1_resolvers.commit_and_verify_web_task({plan_path!r}, "
        "cookie_file='/app/.session', answer_path='/app/output/answer.json')"
        if ok and plan_path and not res.get("warnings")
        else ""
    )
    keep = max(100, max_chars - len(tail) - 20)
    return text[:keep].rstrip() + "\n... [truncated]" + tail


# ---------------------------------------------------------------------------
# Parameterized Dry-Run Resolvers
# ---------------------------------------------------------------------------

def _parse_adjustment_spec(item: dict) -> tuple[int | None, int | None, int | None]:
    """Return ``(cost, rate_percent, explicit_price)`` from a price item dict."""
    explicit_price = item.get("price")
    if explicit_price is not None:
        explicit_price = int(d1_tools.parse_vnd_int(explicit_price))
    if item.get("rate") is not None:
        raw_rate = item["rate"]
        if isinstance(raw_rate, str):
            m = re.fullmatch(r"(Tăng|Giảm|[+−-])\s*(\d+)\s*%", raw_rate.strip(), flags=re.I)
            if m:
                sign = 1 if m.group(1).casefold() in ("tăng", "+") else -1
                return None, sign * int(m.group(2)), explicit_price
            return None, int(raw_rate.strip()), explicit_price
        return None, int(raw_rate), explicit_price
    if item.get("cost") is not None:
        return int(d1_tools.parse_vnd_int(item["cost"])), None, explicit_price
    raw_val = item.get("raw_value")
    if raw_val is not None:
        m = re.fullmatch(r"(Tăng|Giảm|[+−-])\s*(\d+)\s*%", str(raw_val).strip(), flags=re.I)
        if m:
            sign = 1 if m.group(1).casefold() in ("tăng", "+") else -1
            return None, sign * int(m.group(2)), explicit_price
        return int(d1_tools.parse_vnd_int(raw_val)), None, explicit_price
    raise ValueError(f"Price item missing cost/rate/raw_value: {item!r}")


def _ceil_to_step(value: Decimal, step: int) -> int:
    if step <= 0:
        raise ValueError(f"rounding_step must be > 0, got {step}")
    return int((value / Decimal(step)).to_integral_value(rounding=ROUND_CEILING) * step)


def _match_supplier_product(catalog: dict[str, dict], supplier: str, supplier_sku: str) -> list[dict]:
    sup_norm = d1_tools._norm_key(supplier)
    code_norm = str(supplier_sku).strip().casefold()
    exact = [
        p for p in catalog.values()
        if d1_tools._norm_key(p["supplier"]) == sup_norm
        and p["supplier_sku"].strip().casefold() == code_norm
    ]
    if exact:
        return exact
    # Normalized fallback removing spaces/dashes in supplier SKU only (still exact supplier!).
    code_compact = re.sub(r"[\s-]+", "", code_norm)
    return [
        p for p in catalog.values()
        if d1_tools._norm_key(p["supplier"]) == sup_norm
        and re.sub(r"[\s-]+", "", p["supplier_sku"].casefold()) == code_compact
    ]


def _check_active_promo(
    promo_list: list[dict],
    effective: date,
    active_status: str,
) -> bool:
    target_status = d1_tools._norm_key(active_status)
    for p in promo_list:
        if not isinstance(p, dict):
            continue
        if d1_tools._norm_key(p.get("status") or "") != target_status:
            continue
        vf_raw = p.get("validFrom") or p.get("valid_from") or p.get("startDate") or p.get("tu_ngay")
        vt_raw = p.get("validTo") or p.get("valid_to") or p.get("endDate") or p.get("den_ngay")
        if not vf_raw or not vt_raw:
            continue
        vf = _parse_date(vf_raw)
        vt = _parse_date(vt_raw)
        if vf <= effective <= vt:
            return True
    return False


def resolve_price_updates(
    snapshot_or_path: dict | str | Path,
    price_items: list[dict] | None,
    policy_params: dict,
    *,
    plan_path: str | Path = DEFAULT_PLAN_PATH,
    cookie_file: str | Path = "/app/.session",
) -> dict:
    """Dry-run resolver for ``d1.cap-nhat-gia-hang-loat`` parameterized by LLM-read policy."""
    snap = _load_obj(snapshot_or_path)
    catalog: dict[str, dict] = snap["catalog"]
    skin: str = snap["skin"]
    base_url: str = snap["base_url"]

    if price_items is None:
        if snap.get("review"):
            raise ValueError(snap["review"])
        price_items = snap.get("price_items") or snap.get("notice_pdf", {}).get("rows")
        if not price_items:
            raise ValueError("price_items missing. Supply image rows as dicts with supplier_sku and raw_value.")
    mode = str(policy_params.get("mode") or "supplier_notice")
    if mode not in {"approved_table", "supplier_notice"}:
        raise ValueError("policy_params.mode must be approved_table or supplier_notice")
    supplier = str(policy_params.get("supplier") or (snap.get("notice_pdf") or {}).get("supplier") or "").strip()
    eff_raw = policy_params.get("effective_date") or (snap.get("notice_pdf") or {}).get("effective_date")
    effective = _parse_date(eff_raw) if eff_raw else None
    margins_raw = policy_params.get("margins") or {}
    margins = {d1_tools._norm_key(k): Decimal(str(v).replace(",", ".")) for k, v in margins_raw.items()}
    rounding_step = int(policy_params.get("rounding_step", 1))
    exception_order = list(policy_params.get("exception_order") or [])
    discontinued_status = str(policy_params.get("discontinued_status") or "Ngừng kinh doanh")
    active_promo_status = str(policy_params.get("active_promo_status") or "Kích hoạt")

    errors: list[str] = []
    unmatched: list[str] = []
    targets: dict[str, dict] = {}
    da_doi: list[str] = []
    giu: list[dict] = []
    reasons_by_sku: dict[str, str] = {}
    promo_cache: dict[str, list[dict]] = dict(snap.get("promotions") or {})
    promo_checked = 0
    promo_hits: list[str] = []

    # Pre-match items so we only fetch /api/v1/products/{sku} for matched SKUs when needed.
    matched_pairs: list[tuple[dict, dict]] = []
    for idx, item in enumerate(price_items, start=1):
        if not isinstance(item, dict):
            errors.append(f"price_items row {idx}: expected dict with sku/cost/price or supplier_sku/raw_value")
            continue
        if mode == "approved_table":
            sku = str(item.get("sku") or item.get("ma_hang") or item.get("code") or "").strip()
            if sku not in catalog:
                unmatched.append(sku or f"row_{idx}")
                continue
            prod = catalog[sku]
        else:
            if not supplier:
                errors.append("policy_params.supplier is required for mode='supplier_notice'")
                break
            sup_code = str(item.get("supplier_sku") or item.get("code") or item.get("ma_ncc") or "").strip()
            hits = _match_supplier_product(catalog, supplier, sup_code)
            if len(hits) != 1:
                unmatched.append(f"{sup_code} (matches={len(hits)})")
                continue
            prod = hits[0]
        if prod["sku"] in {p["sku"] for _, p in matched_pairs}:
            errors.append(f"Duplicate target SKU matched: {prod['sku']}")
            continue
        matched_pairs.append((item, prod))

    has_promo_rule = "DANG_KHUYEN_MAI" in exception_order
    if has_promo_rule and skin == "/" and effective is None:
        errors.append("policy_params.effective_date is required when DANG_KHUYEN_MAI is in exception_order")
    need_promo = has_promo_rule and effective is not None and (skin == "/" or bool(promo_cache))
    if need_promo and skin == "/":
        missing_promos = [p["sku"] for _, p in matched_pairs if p["sku"] not in promo_cache]
        if missing_promos:
            with d1_tools.erp_client(base_url, cookie_file) as client:
                for sku in missing_promos:
                    detail = client.get(f"/api/v1/products/{sku}")["json"]
                    if detail.get("sku") != sku:
                        raise RuntimeError(f"Product detail mismatch for {sku}")
                    promo_cache[sku] = list(detail.get("promotions") or [])
        promo_checked = len(matched_pairs)
    elif need_promo:
        promo_checked = sum(1 for _, p in matched_pairs if p["sku"] in promo_cache)

    for item, prod in matched_pairs:
        sku = prod["sku"]
        try:
            cost, rate, explicit_price = _parse_adjustment_spec(item)
        except ValueError as exc:
            errors.append(f"{sku}: {exc}")
            continue

        if mode == "approved_table" and explicit_price is not None:
            new_cost = cost if cost is not None else prod["cost"]
            new_price = explicit_price
            if min(new_cost, new_price) <= 0:
                errors.append(f"{sku}: non-positive price ({new_cost}, {new_price})")
                continue
            targets[sku] = {**prod, "cost": new_cost, "price": new_price}
            da_doi.append(sku)
            continue

        if rate is not None:
            cost_dec = (Decimal(prod["cost"]) * (Decimal(100) + Decimal(rate))) / Decimal(100)
            if cost_dec != int(cost_dec):
                errors.append(f"{sku}: non-integer adjusted cost {cost_dec}")
                continue
            new_cost = int(cost_dec)
        else:
            new_cost = int(cost)
        if new_cost <= 0:
            errors.append(f"{sku}: non-positive adjusted cost {new_cost}")
            continue

        cat_key = d1_tools._norm_key(prod["category"])
        if cat_key not in margins:
            errors.append(f"{sku}: missing margin for category {prod['category']!r}")
            continue
        gross = Decimal(new_cost) * (Decimal(100) + margins[cat_key]) / Decimal(100)
        calc_price = _ceil_to_step(gross, rounding_step)

        reason = None
        for ex in exception_order:
            if ex == "NGUNG_KINH_DOANH" and prod["status"].strip().casefold() == discontinued_status.strip().casefold():
                reason = ex
                break
            if ex == "DANG_KHUYEN_MAI" and need_promo and _check_active_promo(promo_cache.get(sku, []), effective, active_promo_status):
                reason = ex
                promo_hits.append(sku)
                break
            if ex == "KHONG_GIAM_GIA_BAN" and calc_price <= prod["price"]:
                reason = ex
                break

        reasons_by_sku[sku] = reason or "DOI_GIA"
        if reason == "NGUNG_KINH_DOANH":
            targets[sku] = dict(prod)
            giu.append({"ma_hang": sku, "ma_ly_do": reason})
        elif reason is not None:
            targets[sku] = {**prod, "cost": new_cost, "price": prod["price"]}
            giu.append({"ma_hang": sku, "ma_ly_do": reason})
        else:
            targets[sku] = {**prod, "cost": new_cost, "price": calc_price}
            da_doi.append(sku)

    if not price_items:
        errors.append("Empty price_items. Pass None for parsed data or supply PNG rows.")
    if unmatched:
        errors.append(f"Unmatched items: {unmatched}")

    answer = {"da_doi_gia_ban": da_doi, "giu_gia_ban": giu}
    plan = {
        "family": "d1.cap-nhat-gia-hang-loat",
        "skin": skin,
        "base_url": base_url,
        "answer_keys": snap.get("answer_keys", []),
        "files_before_hashes": snap.get("files_before_hashes", {}),
        "before_catalog": catalog,
        "targets": targets,
        "answer": answer,
    }
    ok = not errors and bool(matched_pairs)
    if ok:
        d1_tools.write_json_checked(plan_path, plan)

    preview = [
        {
            "sku": sku,
            "old": [catalog[sku]["cost"], catalog[sku]["price"]],
            "new": [t["cost"], t["price"]],
            "reason": reasons_by_sku.get(sku, "DOI_GIA"),
        }
        for sku, t in list(targets.items())[:25]
    ]
    return {
        "ok": ok,
        "plan_path": str(plan_path) if ok else None,
        "matched_count": len(matched_pairs),
        "unmatched": unmatched,
        "preview": preview,
        "targets_preview": preview,
        "promo_checked": promo_checked,
        "promo_hits": promo_hits,
        "answer": answer,
        "errors": errors,
    }


def _resolution_error(*errors: str) -> dict:
    return {"ok": False, "plan_path": None, "errors": list(errors)}


def _document_count(instruction: str, item: str) -> int | None:
    text = d1_tools._norm_key(instruction.split("```")[0])
    matches = {int(n) for n in re.findall(rf"\b(\d+)\s+(?:{item})\b", text)}
    if len(matches) > 1:
        raise ValueError(f"Conflicting count in instruction: {sorted(matches)}")
    return next(iter(matches), None)


def _count_from_evidence(*counts: int | None) -> int | None:
    present = [n for n in counts if n is not None]
    if any(type(n) is not int or not 0 < n <= 10000 for n in present) or len(set(present)) > 1:
        raise ValueError(f"Conflicting or invalid document counts: {present}")
    return present[0] if present else None


def _parse_loss_rates(policy: str, categories: set[str]) -> dict[str, Decimal]:
    """Read only category-specific percentages whose label and value are unambiguous."""
    lines = [d1_tools._norm_key(line) for line in policy.splitlines()]
    rates = {}
    for category in categories - {""}:
        found = set()
        for i, line in enumerate(lines):
            if not re.search(rf"(?<!\w){re.escape(category)}(?!\w)", line):
                continue
            values = re.findall(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*%", line)
            if not values and i + 1 < len(lines):
                values = re.findall(r"^(\d+(?:[.,]\d+)?)\s*%\.?$", lines[i + 1])
            if len(values) == 1 and sum(
                bool(re.search(rf"(?<!\w){re.escape(other)}(?!\w)", line))
                for other in categories - {""}
            ) == 1:
                found.add(Decimal(values[0].replace(",", ".")))
        if len(found) == 1:
            rates[category] = found.pop()
    return rates


def _closed_rate_table(policy: str) -> bool:
    match = re.search(r"(?ms)^nhom hang dinh muc hao hut\s*\n(.*?)^muc hao hut cho phep",
                      "\n".join(d1_tools._norm_key(line) for line in policy.splitlines()))
    return bool(match and match[1].splitlines() and all(
        re.fullmatch(r".+?\s+\d+(?:[.,]\d+)?\s*%", line) for line in match[1].splitlines()
    ) and "nhom khong co dinh muc" in d1_tools._norm_key(policy))


def _stocktake_count(snap: dict, params: dict, rows: list | None) -> int | None:
    count = _document_count(snap.get("instruction", ""), r"dong (?:hang|du lieu|kiem ke)")
    sources = snap.get("stocktake_sources", [])
    image_count = None
    if sources:
        # Read page boundaries from each original image separately from the row transcription.
        ranges = params.get("page_ranges")
        counts = snap.get("stocktake_image_counts", {})
        if ranges is None and all(counts.get(source) for source in sources):
            ranges = {}
            first = 1
            for source in sources:
                ranges[source] = [first, first + counts[source] - 1]
                first += counts[source]
        if not isinstance(ranges, dict) or set(ranges) != set(sources):
            raise ValueError(f"Supply page_ranges {{source: [first_STT, last_STT]}} for {sources}")
        next_stt = 1
        for source in sources:
            span = ranges[source]
            if (not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span)
                    or span[0] != next_stt or not span[0] <= span[1] <= 10000):
                raise ValueError(f"Missing or overlapping STT span for {source}")
            _count_from_evidence(counts.get(source), span[1] - span[0] + 1)
            next_stt = span[1] + 1
        image_count = next_stt - 1
        by_source = defaultdict(list)
        for row in rows or []:
            if isinstance(row, dict):
                by_source[row.get("source")].append(row)
            else:
                raise ValueError("PNG rows must include the source filename")
        if set(by_source) != set(sources):
            raise ValueError(f"PNG row source coverage mismatch: {list(by_source)}")
        for source, (first, last) in ranges.items():
            numbers = [d1_tools.parse_vnd_int(row.get("stt")) for row in by_source[source]]
            if numbers != list(range(first, last + 1)):
                raise ValueError(f"Check missing, duplicate or misplaced STT in {source}: expected {first}..{last}")
    return _count_from_evidence(count, image_count, snap.get("stocktake_row_count"), params.get("expected_count"))


def _delivery_policy(text: str, params: dict) -> dict:
    """Prefer explicit codes/conditions in the source. Leave unclear conditions for review."""
    flat = d1_tools._norm_key(text)
    codes = set(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", text))
    supplier = params.get("check_supplier_mismatch")
    mismatch_code = params.get("supplier_mismatch_code")
    if "SAI_NCC" in codes:
        if supplier is False or mismatch_code not in (None, "SAI_NCC"):
            raise ValueError("SAI_NCC parameters conflict with the policy PDF")
        supplier, mismatch_code = True, "SAI_NCC"
    else:
        rejection_section = re.search(r"\bkiem tra phieu giao\.(.+?)(?=\b\d+\. kho nhap\b)", flat)
        has_supplier_criterion = re.search(r"\b(?:nha cung cap|ben giao|ma so thue|mst)\b",
                                          rejection_section[1] if rejection_section else flat)
        if rejection_section and not has_supplier_criterion:
            if supplier is True:
                raise ValueError("Supplier rejection was requested but no supplier rule was found in the policy PDF")
            supplier = False
    # The affirmative clause can include a later reminder not to close other orders.
    no_close = bool(re.search(r"thu kho khong dong (?:hay sua )?don mua", flat))
    close = params.get("allow_close_order")
    if close is True and no_close:
        raise ValueError("allow_close_order conflicts with the policy PDF")
    if no_close:
        close = False
    for name, value in (("check_supplier_mismatch", supplier), ("allow_close_order", close)):
        if value is not None and type(value) is not bool:
            raise ValueError(f"{name} must be a boolean")
    close_clause = re.search(r"(?:dong don(?: mua)?.{0,130}(?:lan cuoi|khong giao tiep)|(?:lan cuoi|khong giao tiep).{0,130}dong don)", flat)
    if close_clause and not no_close and not re.search(r"(?:khong|khong duoc) dong don", flat):
        if close is False:
            raise ValueError("allow_close_order conflicts with the final-delivery clause")
        close = True
    statuses = params.get("invalid_order_statuses")
    if statuses is None:
        statuses = [label for label in ("Đã hủy", "Đã đóng") if d1_tools._norm_key(label) in flat]
    discrepancy = params.get("discrepancy_codes")
    detected = codes & {"GIAO_THUA", "GIAO_THIEU"}
    if re.search(r"(?m)^\s*HONG\s*:", text):
        detected.add("HONG")
    if discrepancy is None:
        discrepancy = detected
    elif not detected.issubset(discrepancy):
        raise ValueError("discrepancy_codes omit codes from the policy PDF")
    return dict(supplier=supplier, mismatch_code=mismatch_code, close=close,
                invalid_code=("DON_MUA_KHONG_HOP_LE" if "DON_MUA_KHONG_HOP_LE" in codes
                              else params.get("invalid_order_code")),
                statuses={d1_tools._norm_key(status) for status in statuses}, discrepancy=set(discrepancy))


def resolve_stocktake(
    snapshot_or_path: dict | str | Path,
    count_rows: list | None,
    policy_params: dict,
    *,
    plan_path: str | Path = DEFAULT_PLAN_PATH,
) -> dict:
    """Dry-run resolver for ``d1.dieu-chinh-ton-kho`` parameterized by LLM-read policy."""
    snap = _load_obj(snapshot_or_path)
    stock: dict[str, dict] = snap["inventory"]
    movements: dict[str, int] = snap.get("movements_after_cutoff") or {}
    prior: dict[str, int] = snap.get("prior_adjustments") or {}
    warehouse = str(policy_params.get("warehouse") or snap.get("warehouse") or "")
    count_ref = str(policy_params.get("count_ref") or snap.get("count_ref") or "")
    cutoff = _parse_date(policy_params.get("cutoff_date") or snap["cutoff_date"]).isoformat()

    for key, value in (("warehouse", warehouse), ("count_ref", count_ref), ("cutoff_date", cutoff)):
        if snap.get(key) and snap[key] != value:
            raise ValueError(f"policy_params.{key} conflicts with snapshot. Use discovery value {snap[key]!r}.")
    pdf_rows = snap.get("stocktake_pdf_rows", [])
    review = snap.get("review", [])
    if count_rows is not None and pdf_rows:
        return _resolution_error("Use parsed PDF rows and supply only disputed STTs in review_rows")
    if count_rows is None:
        count_rows = pdf_rows
        if review:
            corrections = policy_params.get("review_rows", [])
            if (not isinstance(corrections, list)
                    or any(not isinstance(row, list) or len(row) != 4 or type(row[0]) is not int for row in corrections)
                    or Counter(r[0] for r in corrections) != Counter(r["stt"] for r in review)):
                return {"ok": False, "plan_path": None, "errors": [
                    f"Supply policy_params.review_rows as [stt,sku,qty,note] for each issue: {review}"]}
            count_rows = sorted(count_rows + corrections)
        if not count_rows:
            raise ValueError("count_rows required for PNG. Read VIEW_IMAGES and supply [stt,sku,qty,note] rows.")
    try:
        expected_count = _stocktake_count(snap, policy_params, count_rows)
    except ValueError as exc:
        return _resolution_error(str(exc))
    cleaned = d1_tools.clean_count_rows(count_rows, expected_count=expected_count)
    if not cleaned["valid"]:
        return {
            "ok": False,
            "plan_path": None,
            "dropped_headers": cleaned["dropped_headers"],
            "warnings": cleaned["warnings"],
            "errors": cleaned["errors"],
        }

    rates_raw = policy_params.get("loss_rates") or {}
    if not isinstance(rates_raw, dict):
        raise ValueError("policy_params.loss_rates must map category to percent, e.g. {'Group': '0.5'}")
    rates = _parse_loss_rates(snap.get("policy_digest", ""), {d1_tools._norm_key(x["category"]) for x in stock.values()})
    try:
        for label, value in rates_raw.items():
            key = d1_tools._norm_key(label)
            rate = Decimal(str(value).replace(",", "."))
            if not key or not rate.is_finite() or not 0 <= rate <= 100:
                raise ValueError(f"Invalid loss rate for {label}: {value}")
            if key in rates and rates[key] != rate:
                raise ValueError(f"Conflicting loss rate for {label}: policy says {rates[key]}%")
            rates[key] = rate
    except (InvalidOperation, ValueError) as exc:
        return _resolution_error(str(exc))
    closed_table = _closed_rate_table(snap.get("policy_digest", ""))
    within_code = str(policy_params.get("within_limit_code") or "TRONG_DINH_MUC")
    pending_code = str(policy_params.get("pending_review_code") or "CHO_XU_LY")
    keys = snap.get("answer_keys") or d1_tools.answer_keys("d1.dieu-chinh-ton-kho", snap.get("instruction", ""))
    extended = "loai_khoi_bien_ban" in keys if keys else bool(policy_params.get("extended_schema", False))
    invalid_codes = policy_params.get("invalid_row_codes") or {}
    not_in_wh_code = str(invalid_codes.get("not_in_warehouse") or "KHONG_THUOC_KHO")
    consign_code = str(invalid_codes.get("consignment") or "HANG_GIU_HO")
    consign_keywords = [d1_tools._norm_key(k) for k in (policy_params.get("consignment_keywords") or ["giữ hộ", "giu ho"])]

    errors: list[str] = []
    counted_by_sku: Counter[str] = Counter()
    rejected: list[dict] = []
    for row in cleaned["rows"]:
        sku = row["sku"]
        note_norm = d1_tools._norm_key(row["note"])
        reason = None
        if sku not in stock:
            reason = not_in_wh_code
        elif any(kw and kw in note_norm for kw in consign_keywords):
            reason = consign_code
        if reason is not None:
            if not extended:
                errors.append(f"Row {row['stt']} ({sku}) flagged {reason} but extended_schema=False")
                continue
            rejected.append({"dong": row["stt"], "ma_ly_do": reason})
        else:
            counted_by_sku[sku] += row["qty"]

    adjustments: list[dict] = []
    target_deltas: dict[str, int] = {}
    total_value = 0
    for sku, counted in counted_by_sku.items():
        info = stock[sku]
        current = int(info["quantity"])
        book = current - int(movements.get(sku, 0)) - int(prior.get(sku, 0))
        delta = counted - book
        if delta != 0:
            rate = rates.get(d1_tools._norm_key(info["category"]))
            if delta < 0 and book > 0 and rate is None and not closed_table:
                errors.append(f"Missing loss rate for {info['category']} (SKU {sku}); supply explicit 0 if the policy says 0%")
                continue
            allowed = 0
            if delta < 0 and book > 0 and rate is not None:
                allowed = int((Decimal(book) * rate / Decimal(100)).to_integral_value(rounding=ROUND_FLOOR))
            kind = within_code if delta < 0 and -delta <= allowed else pending_code
            adjustments.append({"ma_hang": sku, "so_luong": delta, "phan_loai": kind})
            target_deltas[sku] = delta
            total_value += delta * int(info.get("unit_cost") or 0)

    # Guard against conflicting pre-existing adjustments for the same BBKK.
    for sku, prev_qty in prior.items():
        if target_deltas.get(sku) != prev_qty:
            errors.append(f"Conflicting prior adjustment for {sku}: existing={prev_qty}, computed={target_deltas.get(sku)}")

    answer: dict = {"dieu_chinh": adjustments}
    if extended:
        answer["loai_khoi_bien_ban"] = rejected
        answer["tong_gia_tri_chenh_lech"] = total_value

    expected_inventory = {
        sku: int(info["quantity"]) + target_deltas.get(sku, 0) - int(prior.get(sku, 0))
        for sku, info in stock.items()
    }
    plan = {
        "family": "d1.dieu-chinh-ton-kho",
        "skin": snap["skin"],
        "base_url": snap["base_url"],
        "warehouse": warehouse,
        "count_ref": count_ref,
        "cutoff_date": cutoff,
        "answer_keys": keys,
        "files_before_hashes": snap.get("files_before_hashes", {}),
        "before_inventory": stock,
        "prior_adjustments": prior,
        "target_deltas": target_deltas,
        "expected_inventory": expected_inventory,
        "answer": answer,
    }
    errors.extend(d1_tools.validate_d1_answer(plan["family"], answer, instruction=snap.get("instruction", ""))["errors"])
    ok = not errors
    if ok:
        d1_tools.write_json_checked(plan_path, plan)

    preview = [
        {
            "sku": adj["ma_hang"],
            "book": int(stock[adj["ma_hang"]]["quantity"]) - int(movements.get(adj["ma_hang"], 0)) - int(prior.get(adj["ma_hang"], 0)),
            "counted": int(counted_by_sku[adj["ma_hang"]]),
            "delta": adj["so_luong"],
            "phan_loai": adj["phan_loai"],
        }
        for adj in adjustments[:25]
    ]
    return {
        "ok": ok,
        "plan_path": str(plan_path) if ok else None,
        "dropped_headers": cleaned["dropped_headers"],
        "warnings": cleaned["warnings"],
        "preview": preview,
        "answer": answer,
        "adjustment_count": len(adjustments),
        "errors": errors,
    }


def resolve_delivery_notes(
    snapshot_or_path: dict | str | Path,
    raw_notes,
    policy_params: dict,
    *,
    plan_path: str | Path = DEFAULT_PLAN_PATH,
    cookie_file: str | Path = "/app/.session",
) -> dict:
    """Dry-run resolver for ``d1.nhap-kho-theo-giao-hang`` parameterized by LLM-read policy."""
    snap = _load_obj(snapshot_or_path)
    skin: str = snap["skin"]
    base_url: str = snap["base_url"]
    orders_cache: dict[str, dict | None] = deepcopy(snap.get("orders") or {})

    sources = snap.get("delivery_sources", {})
    try:
        count = _count_from_evidence(
            snap.get("counts", {}).get("delivery_files"),
            _document_count(snap.get("instruction", ""), r"phieu giao hang"),
            len(sources) if sources else None,
            policy_params.get("expected_count"),
        )
        policy = _delivery_policy(snap.get("policy_digest", ""), policy_params)
    except ValueError as exc:
        return _resolution_error(str(exc))

    disputed = set(snap.get("review", []))
    trusted = [n for n in snap.get("delivery_pdf_notes", []) if n.get("source") not in disputed]
    if raw_notes is None:
        if disputed:
            return _resolution_error(f"Review only delivery files {sorted(disputed)}")
        normalized = d1_tools.normalize_delivery_notes(trusted, strict=bool(sources))
    else:
        normalized = d1_tools.normalize_delivery_notes(raw_notes, strict=bool(sources))
        if normalized["valid"] and sources and trusted:
            normalized = d1_tools.normalize_delivery_notes(trusted + normalized["notes"], strict=True)
    if not normalized["valid"]:
        return _resolution_error(*normalized["errors"])

    notes = normalized["notes"]
    if count is not None and len(notes) != count:
        return _resolution_error(f"Delivery file count mismatch: got {len(notes)}, expected {count}")
    if sources:
        by_source = Counter(note.get("source") for note in notes)
        if by_source != Counter(sources.keys()):
            return _resolution_error(f"Each delivery file needs exactly one note. Expected {list(sources)}, got {list(by_source)}")
        row_counts = policy_params.get("source_row_counts", {})
        for note in notes:
            name = note["source"]
            file_data = sources[name]
            if file_data.get("ref") and name not in disputed and note["ref"] != file_data["ref"]:
                return _resolution_error(f"{name}: reference conflicts with the PDF")
            try:
                expected = _count_from_evidence(file_data.get("row_count") or None, row_counts.get(name))
            except ValueError as exc:
                return _resolution_error(f"{name}: {exc}")
            if expected is None or len(note["lines"]) != expected:
                return _resolution_error(f"{name}: check table STT and source_row_counts (got {len(note['lines'])} rows, expected {expected})")
        # Preserve file order for cumulative receipts. Use an explicit read order only when
        # the documents unambiguously establish a different order.
        sequence = policy_params.get("source_order", list(sources))
        if not isinstance(sequence, list) or Counter(sequence) != Counter(sources.keys()):
            return _resolution_error("source_order must list every delivery source exactly once")
        positions = {source: pos for pos, source in enumerate(sequence)}
        notes.sort(key=lambda note: positions[note["source"]])

    needed_orders = sorted({line["order"] for note in notes for line in note["lines"]})
    missing_orders = [c for c in needed_orders if c not in orders_cache]
    if missing_orders:
        if not isinstance(snapshot_or_path, dict):
            fetched = fetch_purchase_orders(base_url, missing_orders, cookie_file=cookie_file, skin=skin,
                                            snapshot_path=snapshot_or_path)
        else:
            fetched = fetch_purchase_orders(base_url, missing_orders, cookie_file=cookie_file, skin=skin)
        orders_cache.update(fetched)

    keys = snap.get("answer_keys") or d1_tools.answer_keys("d1.nhap-kho-theo-giao-hang", snap.get("instruction", ""))
    include_total = "tong_gia_tri_nhap" in keys if keys else bool(policy_params.get("include_total_value", False))

    working_orders = deepcopy(orders_cache)
    errors: list[str] = []
    discrepancies: list[dict] = []
    rejected: list[dict] = []
    operations: list[dict] = []
    total_value = 0

    for note in notes:
        ref = note["ref"]
        groups: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
        for line in note["lines"]:
            if line["sku"] in groups[line["order"]]:
                errors.append(f"Duplicate SKU {line['sku']} on {ref}/{line['order']}. Review raw_notes.")
            groups[line["order"]][line["sku"]] = (int(line["actual"]), int(line["broken"]))

        reason = None
        existing = [working_orders[c] for c in groups if working_orders.get(c)]
        statuses = {d1_tools._norm_key(order["status"]) for order in existing}
        if len(existing) != len(groups) or statuses & policy["statuses"]:
            reason = policy["invalid_code"]
            if not reason:
                errors.append(f"{ref}: supply policy invalid_order_code")
                continue
        elif statuses & {"da huy", "da dong"}:
            errors.append(f"{ref}: review policy invalid_order_statuses for {sorted(statuses)}")
            continue
        elif any((" ".join(order["vendor"].casefold().split()), order["tax"]) !=
                 (" ".join(note["vendor"].casefold().split()), note["tax"]) for order in existing):
            if policy["supplier"] is None:
                errors.append(f"{ref}: supplier/MST differs; check the header and supply check_supplier_mismatch from policy")
                continue
            if policy["supplier"]:
                reason = policy["mismatch_code"]
                if not reason:
                    errors.append(f"{ref}: supply policy supplier_mismatch_code")
                    continue

        if reason is not None:
            rejected.append({"phieu_giao": ref, "ma_ly_do": reason})
            continue

        for code, items in groups.items():
            order = working_orders[code]
            if ref in order["receipts"]:
                errors.append(f"Delivery note {ref} already posted on {code}")
                continue
            before_recv = {sku: int(ln["received"]) for sku, ln in order["lines"].items()}
            accepted: dict[str, int] = {}
            for sku, (actual, broken) in items.items():
                if sku not in order["lines"]:
                    errors.append(f"SKU {sku} not found on order {code} ({ref})")
                    continue
                line_info = order["lines"][sku]
                ordered = int(line_info["ordered"])
                received = int(line_info["received"])
                unit_price = int(line_info["unit_price"])
                remaining = ordered - received
                if min(remaining, unit_price, received) < 0:
                    errors.append(f"Invalid order balance or price on {code}/{sku}")
                    continue
                good = actual - broken
                qty = min(good, remaining)
                if qty > 0:
                    accepted[sku] = qty
                    total_value += qty * unit_price
                    line_info["received"] = received + qty
                for kind, cnt in (("HONG", broken), ("GIAO_THUA", good - qty), ("GIAO_THIEU", remaining - qty)):
                    if cnt > 0:
                        if kind not in policy["discrepancy"]:
                            errors.append(f"Discrepancy {kind} occurred on {ref}/{sku} but not in policy discrepancy_codes")
                            continue
                        discrepancies.append({"phieu_giao": ref, "ma_hang": sku, "loai": kind, "so_luong": cnt})
            has_balance = any(int(ln["ordered"]) > int(ln["received"]) for ln in order["lines"].values())
            if note["final"] and has_balance and policy["close"] is None:
                errors.append(f"{ref}/{code}: review the policy for allow_close_order")
            close = bool(note["final"] and has_balance and policy["close"])
            if close:
                order["status"] = "Đã đóng"
            operations.append(
                {
                    "code": code,
                    "ref": ref,
                    "warehouse": order["warehouse"],
                    "before": before_recv,
                    "unit_prices": {k: int(order["lines"][k]["unit_price"]) for k in accepted},
                    "quantities": accepted,
                    "close": close,
                }
            )

    answer: dict = {"chenh_lech": discrepancies, "tu_choi": rejected}
    if include_total:
        answer["tong_gia_tri_nhap"] = total_value

    plan = {
        "family": "d1.nhap-kho-theo-giao-hang",
        "skin": skin,
        "base_url": base_url,
        "answer_keys": keys,
        "files_before_hashes": snap.get("files_before_hashes", {}),
        "operations": operations,
        "document_refs": [note["ref"] for note in notes],
        "answer": answer,
    }
    errors.extend(d1_tools.validate_d1_answer(plan["family"], answer, instruction=snap.get("instruction", ""))["errors"])
    ok = not errors
    if ok:
        d1_tools.write_json_checked(plan_path, plan)

    preview = [
        {
            "ref": op["ref"],
            "order": op["code"],
            "warehouse": op["warehouse"],
            "quantities": op["quantities"],
            "close": op["close"],
        }
        for op in operations[:25]
    ]
    return {
        "ok": ok,
        "plan_path": str(plan_path) if ok else None,
        "operations_count": len(operations),
        "warnings": normalized["warnings"],
        "preview": preview,
        "answer": answer,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Commit, Post-Write Verification & Output Validation
# ---------------------------------------------------------------------------

def _commit_price_updates(client: d1_tools.ErpClient, plan: dict, *, verify_only: bool) -> dict:
    skin = plan["skin"]
    before = plan["before_catalog"]
    targets = plan["targets"]
    current, _ = _fetch_catalog(client, skin)

    if set(current) != set(before):
        raise RuntimeError("Catalog membership changed before commit")
    for sku, prod in current.items():
        if prod != before[sku] and prod != targets.get(sku):
            raise RuntimeError(f"Unexpected pre-commit change on {sku}")

    pending = {sku: t for sku, t in targets.items() if current[sku] != t}
    if verify_only and pending:
        raise RuntimeError("Recovery stopped: app state incomplete. Check original plan before resuming.")
    writes = 0
    if skin == "/erp":
        if pending:
            fields = {"m": "hang-hoa"}
            for sku, item in pending.items():
                fields[f"GN[{sku}]"] = str(item["cost"])
                fields[f"GB[{sku}]"] = str(item["price"])
            client.submit_form("/erp", fields, auto_confirm=True)
            writes = 1
    elif skin == "/quan-ly":
        for sku, item in pending.items():
            client.submit_form(
                "/quan-ly/hang-hoa/doi-gia",
                {"ma": sku, "gia_nhap": str(item["cost"]), "gia_ban": str(item["price"])},
                auto_confirm=True,
            )
            writes += 1
    else:  # "/"
        for sku, item in pending.items():
            client.post_json(
                f"/api/v1/products/{sku}/price",
                {"cost": str(item["cost"]), "price": str(item["price"])},
            )
            writes += 1

    after = _fetch_catalog(client, skin)[0] if writes else current
    expected = {**before, **targets}
    if set(after) != set(expected):
        raise RuntimeError("Post-write verification failed: catalog membership changed")
    mismatches = [sku for sku, exp in expected.items() if after[sku] != exp]
    if mismatches:
        raise RuntimeError(f"Post-write price/metadata mismatch on SKUs: {mismatches[:10]}")
    return {"writes": writes, "verified_products": len(after), "pending_applied": len(pending)}


def _commit_stocktake(client: d1_tools.ErpClient, plan: dict, *, verify_only: bool) -> dict:
    skin = plan["skin"]
    wh = plan["warehouse"]
    ref = plan["count_ref"]
    cutoff = _parse_date(plan["cutoff_date"])
    target = {k: int(v) for k, v in plan["target_deltas"].items()}
    expected_inv = {k: int(v) for k, v in plan["expected_inventory"].items()}

    _, prior, _, _ = _fetch_stock_ledger(client, skin, wh, cutoff, count_ref=ref)
    if any(target.get(k) != v for k, v in prior.items()):
        raise RuntimeError(f"Conflicting ledger for count_ref={ref}. Reconcile before retry.")
    current, _ = _fetch_inventory(client, skin, wh)
    expected_now = {k: v - target.get(k, 0) + prior.get(k, 0) for k, v in expected_inv.items()}
    if ({k: v["quantity"] for k, v in current.items()} != expected_now
            or any((v["category"], v["unit_cost"]) != (plan["before_inventory"][k]["category"],
                                                       plan["before_inventory"][k]["unit_cost"])
                   for k, v in current.items())):
        raise RuntimeError("Inventory drift before commit. Check count_ref and ledger. No adjustments submitted.")
    if verify_only and prior != target:
        raise RuntimeError("Recovery stopped: app state incomplete. Check original plan before resuming.")
    erp_fields: dict[str, str] = {"m": "ton-kho", "MOI[SO_BB]": ref}
    writes = 0
    for sku, qty in target.items():
        if sku in prior:
            continue
        if skin == "/erp":
            erp_fields[f"DC[{wh}/{sku}]"] = str(qty)
        elif skin == "/admin":
            client.submit_form("/admin/kho/kiem-ke", {"warehouse_id": wh, "sku": sku, "qty": qty, "count_ref": ref}, auto_confirm=True)
            writes += 1
        elif skin == "/quan-ly":
            client.submit_form(
                "/quan-ly/chung-tu-kho/dieu-chinh-kiem-ke",
                {"ma_kho": wh, "ma_hang": sku, "so_luong": qty, "so_bien_ban": ref},
                auto_confirm=True,
            )
            writes += 1
        else:
            client.post_json(
                "/api/v1/inventory/adjustments",
                {"warehouseId": wh, "sku": sku, "quantity": str(qty), "countRef": ref, "note": ""},
            )
            writes += 1
    if len(erp_fields) > 2:
        client.submit_form("/erp", erp_fields, auto_confirm=True)
        writes += 1

    if not writes:
        return {"writes": 0, "verified_skus": len(current), "verified_adjustments": len(prior)}
    after_stock, _ = _fetch_inventory(client, skin, wh)
    if {k: int(v["quantity"]) for k, v in after_stock.items()} != expected_inv:
        raise RuntimeError("Post-write inventory verification mismatch")
    _, after_prior, _, _ = _fetch_stock_ledger(client, skin, wh, cutoff, count_ref=ref)
    if after_prior != target:
        raise RuntimeError(f"Post-write adjustment ledger mismatch: got {after_prior}, expected {target}")
    return {"writes": writes, "verified_skus": len(after_stock), "verified_adjustments": len(after_prior)}


def _submit_po_action(client: d1_tools.ErpClient, skin: str, op: dict, close: bool) -> None:
    code, ref, wh, quantities = op["code"], op["ref"], op["warehouse"], op["quantities"]
    reason = f"Bên bán giao lần cuối, không giao tiếp phần còn thiếu theo {ref}"
    if skin == "/":
        base = f"/api/v1/purchase-orders/{code}"
        if close:
            client.post_json(f"{base}/close", {"reason": reason})
        else:
            client.post_json(
                f"{base}/receipts",
                {
                    "deliveryNote": ref,
                    "warehouseId": wh,
                    "note": "",
                    "lines": [{"sku": k, "quantity": str(v)} for k, v in quantities.items()],
                },
            )
    elif skin == "/erp":
        data = (
            {f"TT[{code}]": "DO", f"LYDO[{code}]": reason}
            if close
            else {"MOI[SO_PG]": ref, "MOI[KHO]": wh, **{f"NHAP[{k}]": v for k, v in quantities.items()}}
        )
        client.submit_form("/erp", {"m": "don-mua", "id": code, **data}, auto_confirm=True)
    elif skin == "/admin":
        data = (
            {"reason": reason}
            if close
            else {"delivery_ref": ref, "warehouse_id": wh, **{f"qty_{k}": v for k, v in quantities.items()}}
        )
        client.submit_form(f"/admin/don-mua/{code}" + ("/dong" if close else "/nhap-kho"), data, auto_confirm=True)
    else:  # /quan-ly
        data = (
            {"ly_do_dong": reason}
            if close
            else {"so_phieu_giao": ref, "kho_nhap": wh, **{f"nhap_{k}": v for k, v in quantities.items()}}
        )
        client.submit_form("/quan-ly/don-mua/" + ("dong" if close else "nhap-kho"), {"ma": code, **data}, auto_confirm=True)


def _received(order: dict) -> dict:
    return {sku: int(line["received"]) for sku, line in order["lines"].items()}


def _after_receipt(op: dict) -> dict:
    return {sku: qty + op["quantities"].get(sku, 0) for sku, qty in op["before"].items()}


def _commit_delivery_notes(client: d1_tools.ErpClient, plan: dict, *, verify_only: bool) -> dict:
    skin = plan["skin"]
    writes = 0
    groups = defaultdict(list)
    for op in plan["operations"]:
        groups[op["code"]].append(op)

    pending = []
    for code, ops in groups.items():
        order = _read_single_order(client, skin, code)
        if not order or order["warehouse"] != ops[0]["warehouse"]:
            raise RuntimeError(f"Order or receiving warehouse changed on {code}")
        if any(order["lines"].get(sku, {}).get("unit_price") != price
               for op in ops for sku, price in op["unit_prices"].items()):
            raise RuntimeError(f"Purchase order unit price changed on {code}")
        # Only a prefix of the original receipt sequence may already have succeeded.
        expected = ops[0]["before"]
        missing = False
        for op in ops:
            copies = order["receipts"].count(op["ref"])
            if copies > 1 or (copies and (missing or not op["quantities"])):
                raise RuntimeError(f"Unexpected receipt history for {code}/{op['ref']}")
            if copies:
                expected = _after_receipt(op)
            elif op["quantities"]:
                missing = True
                pending.append((op, False))
            if op["close"] and order["status"] != "Đã đóng":
                pending.append((op, True))
        if _received(order) != expected or (missing and order["status"] in ("Đã đóng", "Đã hủy")):
            raise RuntimeError(f"Receipt state changed on {code}. Check quantities/status before retry.")
    if verify_only and pending:
        raise RuntimeError("Recovery stopped: app state incomplete. Check original plan before resuming.")
    for op, close in pending:
        _submit_po_action(client, skin, op, close)
        writes += 1
        order = _read_single_order(client, skin, op["code"])
        if (not order or _received(order) != _after_receipt(op)
                or any(order["lines"].get(sku, {}).get("unit_price") != price
                       for sku, price in op["unit_prices"].items())
                or (op["quantities"] and order["receipts"].count(op["ref"]) != 1)
                or (close and order["status"] != "Đã đóng")):
            raise RuntimeError(f"Post-write verification failed on {op['code']}/{op['ref']}")
    return {"writes": writes, "verified_operations": len(plan["operations"])}


def _check_plan(plan: dict) -> None:
    answer = plan["answer"]
    if plan.get("answer_keys") and set(answer) != set(plan["answer_keys"]):
        raise ValueError(f"Rebuild plan with original output keys {plan['answer_keys']}")
    if plan["skin"] not in _VALID_SKINS or _normalize_skin(plan["base_url"])[1] != plan["skin"]:
        raise ValueError("Check base_url and skin against discovery")
    if plan["family"] == "d1.dieu-chinh-ton-kho":
        stock, target = plan["before_inventory"], plan["target_deltas"]
        prior = plan.get("prior_adjustments", {})
        if not plan["count_ref"] or not plan["warehouse"] or not stock:
            raise ValueError("Provide count_ref, warehouse and populated inventory at discovery")
        if ({r["ma_hang"]: r["so_luong"] for r in answer["dieu_chinh"]} != target
                or set(target) - set(stock) or any(type(v) is not int for v in target.values())):
            raise ValueError("target_deltas must match dieu_chinh and inventory")
        expected = {k: v["quantity"] + target.get(k, 0) - prior.get(k, 0) for k, v in stock.items()}
        if expected != plan["expected_inventory"]:
            raise ValueError("expected_inventory inconsistent with target_deltas")
        if "tong_gia_tri_chenh_lech" in answer:
            total = sum(v * stock[k]["unit_cost"] for k, v in target.items())
            if total != answer["tong_gia_tri_chenh_lech"]:
                raise ValueError("Recalculate tong_gia_tri_chenh_lech from unit_cost and signed deltas")
    elif plan["family"] == "d1.cap-nhat-gia-hang-loat":
        targets = plan["targets"]
        kept = {r["ma_hang"] for r in answer["giu_gia_ban"]}
        if not targets or set(targets) != kept | set(answer["da_doi_gia_ban"]):
            raise ValueError("targets must match price report SKUs")
        for sku, item in targets.items():
            before = plan["before_catalog"].get(sku)
            if (not before or any(type(item[k]) is not int or item[k] < 0 for k in ("cost", "price"))
                    or item != {**before, "cost": item["cost"], "price": item["price"]}
                    or (sku in kept and item["price"] != before["price"])):
                raise ValueError(f"Check targets[{sku}] prices and metadata")
    elif plan["family"] == "d1.nhap-kho-theo-giao-hang":
        rejected = {r["phieu_giao"] for r in answer["tu_choi"]}
        seen, last = set(), {}
        total = 0
        for op in plan["operations"]:
            code, ref = op["code"], op["ref"]
            prev = last.get(code)
            if (not code or not ref or not op["warehouse"] or ref in rejected or (code, ref) in seen
                    or set(op["unit_prices"]) != set(op["quantities"])
                    or any(type(v) is not int or v < 0 for v in op["unit_prices"].values())
                    or type(op["close"]) is not bool
                    or (prev and (prev["close"] or prev["warehouse"] != op["warehouse"]
                                  or _after_receipt(prev) != op["before"]))
                    or any(k not in op["before"] or type(v) is not int or v <= 0
                           for k, v in op["quantities"].items())):
                raise ValueError(f"Check receipt sequence, quantities and rejection for {code}/{ref}")
            seen.add((code, ref))
            last[code] = op
            if "tong_gia_tri_nhap" in answer:
                total += sum(v * op["unit_prices"][k] for k, v in op["quantities"].items())
        refs = {ref for _, ref in seen}
        docs = plan.get("document_refs")
        discrepancy_refs = {row["phieu_giao"] for row in answer["chenh_lech"]}
        if docs is not None and (len(docs) != len(set(docs)) or set(docs) != refs | rejected):
            raise ValueError("Receipt and rejection plans must cover all delivery notes")
        if not discrepancy_refs <= refs:
            raise ValueError("Discrepancies must belong to planned receipts")
        if total != answer.get("tong_gia_tri_nhap", 0):
            raise ValueError("Recalculate tong_gia_tri_nhap from accepted quantities")
    else:
        raise ValueError("Use a Web ERP family")


def commit_and_verify_web_task(
    plan_or_path: dict | str | Path = DEFAULT_PLAN_PATH,
    *,
    cookie_file: str | Path = "/app/.session",
    answer_path: str | Path = "/app/output/answer.json",
    files_dir: str | Path = "/app/files",
    instruction: str = "",
    verify_only: bool = False,
) -> dict:
    """Check plan, reconcile live state and publish answer.json. verify_only forbids ERP mutations."""
    plan = _load_obj(plan_or_path)
    family = plan["family"]
    base_url = plan["base_url"]
    before_hashes = plan.get("files_before_hashes")

    check_args = dict(instruction=instruction, files_dir=files_dir, before_hashes=before_hashes)
    preflight = d1_tools.validate_d1_answer(family, plan["answer"], **check_args)
    if not preflight["valid"]:
        raise ValueError(f"Before commit: {preflight['errors']}. Fix parameters and rerun resolve.")
    _check_plan(plan)

    with d1_tools.erp_client(base_url, cookie_file) as client:
        if family == "d1.cap-nhat-gia-hang-loat":
            verify_meta = _commit_price_updates(client, plan, verify_only=verify_only)
        elif family == "d1.dieu-chinh-ton-kho":
            verify_meta = _commit_stocktake(client, plan, verify_only=verify_only)
        elif family == "d1.nhap-kho-theo-giao-hang":
            verify_meta = _commit_delivery_notes(client, plan, verify_only=verify_only)
        else:
            raise ValueError(f"Unsupported plan family: {family!r}")

    try:
        d1_tools.write_json_checked(answer_path, plan["answer"])
        check = d1_tools.validate_d1_output(family, answer_path, **check_args)
        if not check["valid"]:
            raise ValueError(check["errors"])
    except (OSError, ValueError, RuntimeError) as exc:
        raise RuntimeError(
            f"ERP verified. Fix output error ({exc}), retry commit_and_verify_web_task "
            "with the SAME plan and verify_only=True. Do not rediscover."
        ) from exc

    return {
        "ok": True,
        "family": family,
        "answer_path": str(answer_path),
        "verify": verify_meta,
        "validation": check,
        "answer": plan["answer"],
    }

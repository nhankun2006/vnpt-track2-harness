"""Reusable deterministic utilities for D1 ERP web, document/image and desktop GUI tasks.

All top-level imports are Python standard library modules. Optional bundled
dependencies (`requests`, `bs4`, `pypdf`, `PIL`) are imported lazily inside the
functions that require them. This module intentionally contains no task-specific
`solve()` entry points, seed branches, or hardcoded answers: the LLM inspects
task instructions, policies and images, decides business rules and parameters,
and composes these building blocks inside Code Mode (`execute`).
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

D1_FAMILIES = (
    "d1.cap-nhat-gia-hang-loat",
    "d1.dieu-chinh-ton-kho",
    "d1.nhap-kho-theo-giao-hang",
    "d1.duyet-phieu-chi-gui",
)
MAX_SHEET_DIM = 4096
MAX_SHEET_BYTES = int(7.5 * 1024 * 1024)
DESKTOP_WIDTH = 1280
DESKTOP_HEIGHT = 720
ALLOWED_GUI_ACTIONS = frozenset(
    {"click", "double_click", "drag", "type", "key", "scroll", "wait"}
)
_CONFIRM_WORDS = ("xác nhận thao tác", "xac nhan thao tac", "xác nhận lưu", "xác nhận")
_LOGIN_ERROR_WORDS = ("chưa đăng nhập", "vui lòng đăng nhập")
_HTML_ERROR_SELECTORS = (
    ".error",
    ".err",
    ".alert-danger",
    ".alert-error",
    ".thong-bao-loi",
    ".msg-err",
    ".loi",
    "[role='alert']",
)
_HEADER_TOKENS = frozenset(
    {
        "stt",
        "so thu tu",
        "no",
        "#",
        "ma hang",
        "sku",
        "ten hang",
        "so luong",
        "so dem",
        "ghi chu",
    }
)
_BLANK_NUM_TOKENS = frozenset({"", "-", "—", "–", "none", "null", "n/a"})
_TRUTHY_CONFIRM_VALUES = frozenset({"1", "true", "yes"})
_GUARD_FILENAME = "gui_guard_state.json"


def _strip_accents(text: str) -> str:
    normalized = "".join(
        ch for ch in unicodedata.normalize("NFKD", str(text))
        if not unicodedata.combining(ch)
    )
    return normalized.replace("đ", "d").replace("Đ", "D")


def _norm_key(text: str) -> str:
    return " ".join(_strip_accents(text).casefold().split())


def _clip(text: str, limit: int = 400) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit - 3] + "..."


# ---------------------------------------------------------------------------
# 1. Web ERP Session, HTML Parsing & 2-Step Confirmation Helper (#51)
# ---------------------------------------------------------------------------

def parse_vnd_int(value: int | str) -> int:
    """Parse a signed or unsigned VND integer (e.g. '46.000 đ', '-15', 46000).

    Rejects booleans and malformed strings with ``ValueError``.
    """
    if type(value) is bool or value is None:
        raise ValueError(f"Expected integer VND amount, got {type(value).__name__}")
    if type(value) is int:
        return value
    raw = str(value).strip()
    raw = re.sub(r"\s*(?:vnđ|vnd|đ|₫)\s*$", "", raw, flags=re.I).strip()
    raw = raw.replace("−", "-").replace("–", "-")
    if not raw:
        raise ValueError("Empty numeric value")
    sign = ""
    if raw[0] in ("+", "-"):
        sign, raw = ("-" if raw[0] == "-" else ""), raw[1:].strip()
    if re.fullmatch(r"\d+", raw):
        return int(sign + raw)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        return int(sign + raw.replace(".", ""))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", raw):
        return int(sign + raw.replace(",", ""))
    if re.fullmatch(r"\d{1,3}(?:\s+\d{3})+", raw):
        return int(sign + re.sub(r"\s+", "", raw))
    raise ValueError(f"Invalid integer amount: {value!r}")


def detect_confirm_form(html_text: str, page_url: str = "") -> dict | None:
    """Detect a 2-step confirmation page (e.g. /quan-ly 'Xác nhận thao tác').

    Returns ``{action, hidden_fields, title, summary}`` when a POST confirmation
    form is found, otherwise ``None``.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text or "", "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    heading_parts = [title]
    for tag in soup.find_all(["h1", "h2"]):
        heading_parts.append(tag.get_text(" ", strip=True))
    heading_blob = " ".join(heading_parts).casefold()
    title_signals_confirm = any(word in heading_blob for word in _CONFIRM_WORDS)

    for form in soup.find_all("form"):
        method = (form.get("method") or "get").strip().lower()
        if method != "post":
            continue
        hidden_fields: dict[str, str] = {}
        has_explicit_confirm = False
        for inp in form.find_all("input"):
            name = (inp.get("name") or "").strip()
            if not name:
                continue
            inp_type = (inp.get("type") or "text").strip().lower()
            value = inp.get("value")
            if value is None:
                value = ""
            if inp_type == "hidden":
                hidden_fields[name] = str(value)
                if name.casefold() in ("xac_nhan", "confirm") and str(value).strip().casefold() in _TRUTHY_CONFIRM_VALUES:
                    has_explicit_confirm = True
            elif inp_type == "submit" and name.casefold() in ("xac_nhan", "confirm"):
                hidden_fields[name] = str(value or "1")
                if hidden_fields[name].strip().casefold() in _TRUTHY_CONFIRM_VALUES:
                    has_explicit_confirm = True
        for btn in form.find_all("button"):
            bname = (btn.get("name") or "").strip()
            btype = (btn.get("type") or "submit").strip().lower()
            if bname and btype == "submit" and bname.casefold() in ("xac_nhan", "confirm"):
                bval = str(btn.get("value") or "1")
                hidden_fields.setdefault(bname, bval)
                if bval.strip().casefold() in _TRUTHY_CONFIRM_VALUES:
                    has_explicit_confirm = True

        if has_explicit_confirm or (title_signals_confirm and hidden_fields):
            raw_action = (form.get("action") or "").strip()
            action = urljoin(page_url, raw_action) if page_url else raw_action
            if not action:
                action = page_url
            summary = _clip(form.find_parent().get_text(" ", strip=True) if form.find_parent() else form.get_text(" ", strip=True), 400)
            return {
                "action": action,
                "hidden_fields": hidden_fields,
                "title": _clip(title or heading_parts[1] if len(heading_parts) > 1 else title, 160),
                "summary": summary,
            }
    return None


def detect_html_errors(html_text: str) -> list[str]:
    """Extract login-expiration and common validation/error banners from HTML."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text or "", "html.parser")
    errors: list[str] = []
    seen: set[str] = set()

    def _add(msg: str) -> None:
        cleaned = _clip(msg, 240)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            errors.append(cleaned)

    page_text = soup.get_text(" ", strip=True)
    page_lower = page_text.casefold()
    for marker in _LOGIN_ERROR_WORDS:
        if marker in page_lower:
            _add(f"Session/auth error: {marker}")

    for selector in _HTML_ERROR_SELECTORS:
        for node in soup.select(selector):
            text = node.get_text(" ", strip=True)
            if not text:
                continue
            if selector == "[role='alert']":
                low = _norm_key(text)
                if not any(tok in low for tok in ("loi", "error", "khong hop le", "that bai", "tu choi", "invalid", "fail")):
                    continue
            _add(text)
    return errors


def _cell_payload(cell, base_url: str) -> dict:
    links = []
    for a in cell.find_all("a", href=True):
        href = a["href"].strip()
        links.append(urljoin(base_url, href) if base_url else href)
    inputs = []
    for inp in cell.find_all("input"):
        inputs.append(
            {
                "name": (inp.get("name") or "").strip(),
                "value": "" if inp.get("value") is None else str(inp.get("value")),
                "type": (inp.get("type") or "text").strip().lower(),
            }
        )
    titles = []
    if cell.get("title"):
        titles.append(str(cell.get("title")).strip())
    for titled in cell.find_all(attrs={"title": True}):
        tval = str(titled.get("title")).strip()
        if tval:
            titles.append(tval)
    return {
        "text": cell.get_text(" ", strip=True),
        "links": links,
        "inputs": inputs,
        "titles": titles,
    }


def parse_html_tables(html_text: str, *, base_url: str = "") -> list[dict]:
    """Parse HTML tables into structured dicts preserving links, inputs and title attributes."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text or "", "html.parser")
    result: list[dict] = []
    for idx, table in enumerate(soup.find_all("table")):
        trs = table.find_all("tr")
        headers: list[str] = []
        data_trs = trs
        if trs:
            first_cells = trs[0].find_all(["th", "td"])
            if first_cells and all(c.name == "th" for c in first_cells):
                headers = [c.get_text(" ", strip=True) for c in first_cells]
                data_trs = trs[1:]
        raw_rows: list[list[dict]] = []
        rows: list[dict[str, str]] = []
        unique_keys = [
            h if h and headers.count(h) == 1 else f"col_{i}"
            for i, h in enumerate(headers)
        ]
        for tr in data_trs:
            cells = tr.find_all("td")
            if not cells:
                continue
            payloads = [_cell_payload(td, base_url) for td in cells]
            raw_rows.append(payloads)
            if unique_keys and len(payloads) == len(unique_keys):
                rows.append({k: p["text"] for k, p in zip(unique_keys, payloads)})
            else:
                rows.append({f"col_{i}": p["text"] for i, p in enumerate(payloads)})
        result.append(
            {
                "index": idx,
                "headers": headers,
                "row_count": len(rows),
                "rows": rows,
                "raw_rows": raw_rows,
            }
        )
    return result


def parse_html_forms(html_text: str, *, base_url: str = "") -> list[dict]:
    """Extract all HTML forms with resolved action URLs, methods and field descriptors."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text or "", "html.parser")
    forms: list[dict] = []
    for form in soup.find_all("form"):
        raw_action = (form.get("action") or "").strip()
        action = urljoin(base_url, raw_action) if base_url else raw_action
        method = (form.get("method") or "get").strip().lower()
        fields: list[dict] = []
        for el in form.find_all(["input", "select", "textarea"]):
            name = (el.get("name") or "").strip()
            if not name:
                continue
            tag = el.name
            if tag == "select":
                options = []
                selected = ""
                for opt in el.find_all("option"):
                    oval = opt.get("value")
                    oval_str = opt.get_text(strip=True) if oval is None else str(oval)
                    is_sel = opt.has_attr("selected")
                    if is_sel:
                        selected = oval_str
                    options.append({"value": oval_str, "label": opt.get_text(" ", strip=True), "selected": is_sel})
                fields.append({"name": name, "type": "select", "value": selected, "options": options})
            elif tag == "textarea":
                fields.append({"name": name, "type": "textarea", "value": el.get_text()})
            else:
                fields.append(
                    {
                        "name": name,
                        "type": (el.get("type") or "text").strip().lower(),
                        "value": "" if el.get("value") is None else str(el.get("value")),
                    }
                )
        forms.append({"action": action or base_url, "method": method, "fields": fields})
    return forms


def extract_pagination_links(html_text: str, current_url: str) -> list[str]:
    """Return distinct same-origin pagination links preserving non-page query params.

    - Rejects links whose non-pagination query parameters differ from ``current_url``
      (e.g. prevents following unrelated ``/erp?m=ncc`` while paginating ``/erp?m=hang-hoa``).
    - If numeric page links have gaps (e.g. ``1, 2, ..., 10``), synthesizes intermediate
      pages ``2..max_page`` preserving all non-pagination query parameters.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text or "", "html.parser")
    cur = urlsplit(current_url)
    cur_origin = (cur.scheme, cur.netloc)
    cur_qs = parse_qs(cur.query, keep_blank_values=False)
    page_keys = ("trang", "page", "p")
    cur_base_qs = {k: sorted(v) for k, v in cur_qs.items() if k not in page_keys}
    cur_has_page = any(key in cur_qs for key in page_keys)
    found: dict[int, str] = {}
    fallback: list[str] = []
    seen: set[str] = {current_url.split("#", 1)[0]}
    detected_page_key: str | None = next((k for k in page_keys if k in cur_qs), None)
    max_page = 0

    candidates = soup.select(".trang a[href]")
    if not candidates:
        candidates = soup.select("a[href]")

    for a in candidates:
        href = (a.get("href") or "").strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        full = urljoin(current_url, href).split("#", 1)[0]
        parts = urlsplit(full)
        if (parts.scheme, parts.netloc) != cur_origin or parts.path != cur.path:
            continue
        qs = parse_qs(parts.query, keep_blank_values=False)
        link_base_qs = {k: sorted(v) for k, v in qs.items() if k not in page_keys}
        if link_base_qs != cur_base_qs:
            continue
        if full in seen:
            continue
        page_num = None
        for key in page_keys:
            if key in qs and qs[key] and qs[key][0].isdigit():
                page_num = int(qs[key][0])
                detected_page_key = detected_page_key or key
                break
        label = a.get_text(strip=True)
        if page_num is None and label.isdigit():
            page_num = int(label)
        if page_num is not None:
            max_page = max(max_page, page_num)
        if page_num == 1 and not cur_has_page:
            seen.add(full)
            continue
        if page_num is not None:
            found.setdefault(page_num, full)
            seen.add(full)
        elif a.find_parent(class_="trang") is not None:
            fallback.append(full)
            seen.add(full)

    # Synthesize intermediate pages when pagination bar renders ellipsis gaps (e.g. 1, 2, ..., 10).
    if detected_page_key and max_page > 1:
        base_pairs = [(k, val) for k, vals in cur_qs.items() if k not in page_keys for val in vals]
        for pnum in range(1, max_page + 1):
            if pnum == 1 and not cur_has_page:
                continue
            if pnum not in found:
                query = urlencode([*base_pairs, (detected_page_key, str(pnum))])
                synth = urlunsplit((cur.scheme, cur.netloc, cur.path, query, ""))
                if synth not in seen:
                    found[pnum] = synth
                    seen.add(synth)

    return [found[n] for n in sorted(found)] + fallback


class ErpClient:
    """Authenticated HTTP client for ERP web skins with automatic 2-step confirmation handling."""

    def __init__(
        self,
        base_url: str,
        cookie_file: str | Path = "/app/.session",
        *,
        timeout: float = 10.0,
    ) -> None:
        import requests

        parts = urlsplit(str(base_url).strip())
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"Invalid ERP base URL: {base_url!r}")
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.entry = parts.path.rstrip("/") or "/"
        self.timeout = float(timeout)
        cookie = Path(cookie_file).read_text(encoding="utf-8").strip()
        if not cookie:
            raise ValueError(f"Cookie file is empty: {cookie_file}")
        self._session = requests.Session()
        self._session.trust_env = False
        self._session.headers["Cookie"] = cookie

    def __repr__(self) -> str:
        return f"ErpClient(origin={self.origin!r}, entry={self.entry!r})"

    def __enter__(self) -> ErpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    def _resolve(self, path_or_url: str) -> str:
        raw = str(path_or_url).strip()
        full = urljoin(self.origin + "/", raw) if not raw.startswith(("http://", "https://")) else raw
        parts = urlsplit(full)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin != self.origin:
            raise ValueError(f"Refusing cross-origin request to {origin} (expected {self.origin})")
        return full

    def _is_auth_redirect(self, location: str) -> bool:
        loc_path = urlsplit(urljoin(self.origin + "/", location or "")).path.lower()
        return any(loc_path.startswith(prefix) for prefix in ("/auth", "/login", "/dang-nhap"))

    def get(
        self,
        path_or_url: str,
        *,
        allow_redirects: bool = False,
        optional: bool = False,
    ) -> dict | None:
        url = self._resolve(path_or_url)
        res = self._session.get(url, allow_redirects=allow_redirects, timeout=self.timeout)
        if optional and res.status_code == 404:
            return None
        if res.status_code in (301, 302, 303, 307, 308):
            loc = res.headers.get("Location", "")
            if self._is_auth_redirect(loc):
                raise RuntimeError(f"Session expired: redirected to {loc}")
            raise RuntimeError(f"Unexpected redirect ({res.status_code}) for GET {url} -> {loc}")
        if res.status_code != 200:
            raise RuntimeError(f"GET {url} failed with HTTP {res.status_code}")

        ctype = (res.headers.get("Content-Type") or "").lower()
        text = res.content.decode(res.encoding or "utf-8", errors="replace")
        result: dict = {
            "status_code": res.status_code,
            "url": url,
            "content_type": ctype,
            "text": text,
            "json": None,
            "tables": [],
            "forms": [],
        }
        if "json" in ctype or text.lstrip().startswith(("{", "[")):
            try:
                result["json"] = res.json()
                return result
            except ValueError:
                pass
        if any(marker in text.casefold() for marker in _LOGIN_ERROR_WORDS):
            raise RuntimeError(f"Session expired while reading {url}")
        result["tables"] = parse_html_tables(text, base_url=url)
        result["forms"] = parse_html_forms(text, base_url=url)
        return result

    def get_json_paginated(
        self,
        path: str,
        *,
        items_key: str = "items",
        offset_param: str = "offset",
    ) -> list[dict]:
        items: list[dict] = []
        offset = 0
        self.last_page_count = 0
        sep = "&" if "?" in path else "?"
        while True:
            page = self.get(f"{path}{sep}{offset_param}={offset}")
            data = page["json"] if page else None
            if not isinstance(data, dict) or items_key not in data:
                raise RuntimeError(f"Expected JSON object with key {items_key!r} at {path}")
            self.last_page_count += 1
            batch = data[items_key]
            if not isinstance(batch, list):
                raise RuntimeError(f"Expected list at {items_key!r} for {path}")
            items.extend(batch)
            offset += len(batch)
            next_offset = data.get("nextOffset")
            if next_offset is None:
                total = data.get("total")
                if total is not None and offset != int(total):
                    raise RuntimeError(f"Incomplete pagination at {path}: got {offset}, expected {total}")
                return items
            if not batch or int(next_offset) != offset:
                raise RuntimeError(f"Unexpected pagination cursor at {path}: offset={offset}, nextOffset={next_offset}")

    def get_html_paginated(self, path: str, *, max_pages: int = 200) -> list[dict]:
        """Follow pagination links via BFS so multi-window paginators fetch 100% of pages."""
        start_url = self._resolve(path).split("#", 1)[0]
        start_parts = urlsplit(start_url)
        start_qs = parse_qs(start_parts.query, keep_blank_values=False)
        page_keys = ("trang", "page", "p")
        start_base_qs = {k: sorted(v) for k, v in start_qs.items() if k not in page_keys}
        start_is_page1 = not any(k in start_qs for k in page_keys)

        def _is_canonical_page1(url: str) -> bool:
            if not start_is_page1:
                return False
            parts = urlsplit(url)
            if (parts.scheme, parts.netloc, parts.path) != (start_parts.scheme, start_parts.netloc, start_parts.path):
                return False
            qs = parse_qs(parts.query, keep_blank_values=False)
            base_qs = {k: sorted(v) for k, v in qs.items() if k not in page_keys}
            if base_qs != start_base_qs:
                return False
            pvals = [qs[k][0] for k in page_keys if k in qs and qs[k]]
            return pvals == ["1"]

        queue: list[str] = [start_url]
        visited: set[str] = {start_url}
        pages: list[dict] = []
        while queue:
            if len(pages) >= max_pages:
                raise RuntimeError(f"Exceeded max_pages ({max_pages}) while paginating {path}")
            url = queue.pop(0)
            page = self.get(url)
            pages.append(page)
            for next_url in extract_pagination_links(page["text"], url):
                clean = next_url.split("#", 1)[0]
                if clean in visited or _is_canonical_page1(clean):
                    continue
                visited.add(clean)
                queue.append(clean)
        return pages

    def post_json(
        self,
        path: str,
        payload: dict,
        *,
        raise_on_error: bool = True,
    ) -> dict:
        url = self._resolve(path)
        res = self._session.post(url, json=payload, allow_redirects=False, timeout=self.timeout)
        body_text = res.content.decode(res.encoding or "utf-8", errors="replace") if res.content else ""
        parsed_json = None
        if body_text.strip():
            try:
                parsed_json = res.json()
            except ValueError:
                parsed_json = None
        ok = res.status_code in (200, 201, 204, 302, 303)
        errors = [] if ok else [f"HTTP {res.status_code}: {_clip(body_text, 240)}"]
        if not ok and raise_on_error:
            raise RuntimeError(f"POST JSON {url} rejected: {errors[0]}")
        return {
            "ok": ok,
            "committed": ok,
            "status_code": res.status_code,
            "url": url,
            "location": res.headers.get("Location", ""),
            "json": parsed_json,
            "errors": errors,
        }

    def submit_form(
        self,
        path: str,
        data: dict,
        *,
        auto_confirm: bool = True,
        max_confirm_steps: int = 2,
        raise_on_error: bool = True,
    ) -> dict:
        """POST an HTML form and automatically complete 2-step confirmation pages.

        Detects responses such as /quan-ly's HTTP 200 'Xác nhận thao tác' page
        containing hidden `xac_nhan=1`, re-submits the exact hidden fields to the
        confirmation action, and distinguishes real commits/redirects from stuck
        confirmation pages or validation error banners.
        """
        current_url = self._resolve(path)
        payload = {str(k): "" if v is None else str(v) for k, v in data.items()}
        confirm_steps = 0

        for _ in range(max_confirm_steps + 1):
            res = self._session.post(
                current_url,
                data=payload,
                allow_redirects=False,
                timeout=self.timeout,
            )
            status = res.status_code
            location = res.headers.get("Location", "")

            if status in (301, 302, 303, 307, 308):
                if self._is_auth_redirect(location):
                    raise RuntimeError(f"Session expired during POST {current_url} -> {location}")
                return {
                    "ok": True,
                    "committed": True,
                    "confirmed": confirm_steps > 0,
                    "confirm_steps": confirm_steps,
                    "status_code": status,
                    "location": location,
                    "url": current_url,
                    "errors": [],
                }

            if status in (201, 204):
                return {
                    "ok": True,
                    "committed": True,
                    "confirmed": confirm_steps > 0,
                    "confirm_steps": confirm_steps,
                    "status_code": status,
                    "location": location,
                    "url": current_url,
                    "errors": [],
                }

            if status == 200:
                html_text = res.content.decode(res.encoding or "utf-8", errors="replace")
                confirm = detect_confirm_form(html_text, current_url)
                if confirm is not None:
                    if auto_confirm and confirm_steps < max_confirm_steps:
                        current_url = self._resolve(confirm["action"] or current_url)
                        payload = dict(confirm["hidden_fields"])
                        confirm_steps += 1
                        continue
                    msg = f"Confirmation required or stuck on confirmation page: {confirm['title']}"
                    if raise_on_error:
                        raise RuntimeError(msg)
                    return {
                        "ok": False,
                        "committed": False,
                        "confirmed": confirm_steps > 0,
                        "confirm_required": True,
                        "confirm_steps": confirm_steps,
                        "confirm_form": confirm,
                        "status_code": 200,
                        "location": location,
                        "url": current_url,
                        "errors": [msg],
                    }

                errors = detect_html_errors(html_text)
                if errors:
                    if raise_on_error:
                        raise RuntimeError(f"Form validation/server error at {current_url}: {errors}")
                    return {
                        "ok": False,
                        "committed": False,
                        "confirmed": confirm_steps > 0,
                        "confirm_steps": confirm_steps,
                        "status_code": 200,
                        "location": location,
                        "url": current_url,
                        "errors": errors,
                    }

                return {
                    "ok": True,
                    "committed": True,
                    "confirmed": confirm_steps > 0,
                    "confirm_steps": confirm_steps,
                    "status_code": 200,
                    "location": "",
                    "url": current_url,
                    "errors": [],
                    "note": "HTTP 200 without redirect; verify post-state via GET",
                }

            body_text = res.content.decode(res.encoding or "utf-8", errors="replace") if res.content else ""
            msg = f"POST {current_url} rejected with HTTP {status}: {_clip(body_text, 240)}"
            if raise_on_error:
                raise RuntimeError(msg)
            return {
                "ok": False,
                "committed": False,
                "confirmed": confirm_steps > 0,
                "confirm_steps": confirm_steps,
                "status_code": status,
                "location": location,
                "url": current_url,
                "errors": [msg],
            }

        raise RuntimeError(f"Exceeded max_confirm_steps ({max_confirm_steps}) at {current_url}")


def erp_client(
    base_url: str,
    cookie_file: str | Path = "/app/.session",
    *,
    timeout: float = 10.0,
) -> ErpClient:
    """Create an authenticated ``ErpClient`` for a shop ERP base URL."""
    return ErpClient(base_url, cookie_file=cookie_file, timeout=timeout)


# ---------------------------------------------------------------------------
# 2. Document, PDF & Image Inspection + Safe Table Normalizers (#52, #53)
# ---------------------------------------------------------------------------

def _load_font(size: int = 20):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _save_png_bounded(
    image,
    target: Path,
    *,
    max_dim: int = MAX_SHEET_DIM,
    max_bytes: int = MAX_SHEET_BYTES,
) -> list[int]:
    from PIL import Image

    current = image.convert("RGB")
    longest = max(current.width, current.height)
    if longest > max_dim:
        scale = max_dim / longest
        current = current.resize(
            (max(1, round(current.width * scale)), max(1, round(current.height * scale))),
            Image.Resampling.LANCZOS,
        )
    target.parent.mkdir(parents=True, exist_ok=True)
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


def read_pdf_text(path: str | Path, *, layout: bool = True) -> dict:
    """Extract text from every page of a PDF preserving table layout when supported."""
    from pypdf import PdfReader

    file_path = Path(path)
    reader = PdfReader(file_path)
    pages: list[str] = []
    for page in reader.pages:
        text = ""
        if layout:
            try:
                text = page.extract_text(extraction_mode="layout") or ""
            except TypeError:
                text = page.extract_text() or ""
        else:
            text = page.extract_text() or ""
        pages.append(text.rstrip())
    full = "\n\n".join(pages).strip()
    return {
        "path": str(file_path),
        "page_count": len(pages),
        "has_text": bool(full),
        "pages": pages,
        "text": full,
    }


def read_pdf_chunk(
    path: str | Path,
    *,
    start: int = 0,
    length: int = 2400,
    layout: bool = False,
) -> dict:
    """Read a bounded slice of PDF text guaranteed to fit under Code Mode stdout limits."""
    if type(start) is not int or start < 0:
        raise ValueError("start must be an integer >= 0")
    if type(length) is not int or not (100 <= length <= 2600):
        raise ValueError("length must be an integer between 100 and 2600")
    parsed = read_pdf_text(path, layout=layout)
    text = parsed["text"]
    total = len(text)
    end = min(total, start + length)
    return {
        "path": parsed["path"],
        "total_chars": total,
        "start": start,
        "end": end,
        "has_more": end < total,
        "next_start": end if end < total else None,
        "text": text[start:end],
    }


def crop_image_regions(
    image_path: str | Path,
    regions: dict[str, tuple[float, float, float, float]],
    out_dir: str | Path,
    *,
    scale: float = 1.5,
    prefix: str = "crop",
) -> dict[str, dict]:
    """Crop normalized ``(x0, y0, x1, y1)`` boxes in ``[0, 1]`` and upscale for clear visual inspection."""
    from PIL import Image

    if scale <= 0:
        raise ValueError("scale must be > 0")
    src = Path(image_path)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}
    with Image.open(src) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        for name, box in regions.items():
            x0, y0, x1, y1 = box
            if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
                raise ValueError(f"Invalid normalized region {name!r}: {box}")
            px_box = (
                int(round(x0 * w)),
                int(round(y0 * h)),
                max(int(round(x0 * w)) + 1, int(round(x1 * w))),
                max(int(round(y0 * h)) + 1, int(round(y1 * h))),
            )
            crop = rgb.crop(px_box)
            if abs(scale - 1.0) > 1e-6:
                crop = crop.resize(
                    (max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                    Image.Resampling.LANCZOS,
                )
            safe_name = re.sub(r"[^\w-]+", "_", name)
            out_path = target_dir / f"{prefix}_{safe_name}.png"
            size = _save_png_bounded(crop, out_path, max_dim=MAX_SHEET_DIM)
            results[name] = {
                "path": str(out_path),
                "size": size,
                "box": [x0, y0, x1, y1],
            }
    return results


_VIEW_PRESETS: dict[str, dict[str, tuple[float, float, float, float]]] = {
    "full": {"full": (0.0, 0.0, 1.0, 1.0)},
    "table_bands": {
        "top": (0.0, 0.0, 1.0, 0.55),
        "bottom": (0.0, 0.45, 1.0, 1.0),
    },
    "stocktake": {
        "header": (0.0, 0.0, 1.0, 0.28),
        "table_top": (0.02, 0.22, 0.98, 0.62),
        "table_bottom": (0.02, 0.56, 0.98, 0.94),
        "qty_notes": (0.55, 0.22, 0.98, 0.92),
    },
    "delivery_note": {
        "header": (0.0, 0.0, 1.0, 0.44),
        "table": (0.02, 0.36, 0.98, 0.86),
        "footer": (0.0, 0.68, 1.0, 1.0),
    },
}


def prepare_document_views(
    paths: list[str | Path],
    out_dir: str | Path,
    *,
    preset: str = "full",
    scale: float = 1.5,
) -> list[dict]:
    """Generate geometric zoom crops for one or more document PNG/JPEG images."""
    if preset not in _VIEW_PRESETS:
        raise ValueError(f"Unknown preset {preset!r}. Expected one of {sorted(_VIEW_PRESETS)}")
    regions = _VIEW_PRESETS[preset]
    views: list[dict] = []
    for idx, path in enumerate(paths, start=1):
        p = Path(path)
        prefix = f"{idx:02d}_{re.sub(r'[^\\w-]+', '_', p.stem)}"
        crops = crop_image_regions(p, regions, out_dir, scale=scale, prefix=prefix)
        views.append({"source": str(p), "preset": preset, "crops": crops})
    return views


def build_image_zoom_sheets(
    image_paths: list[str | Path],
    out_dir: str | Path,
    *,
    prefix: str = "sheet",
    items_per_sheet: int = 2,
    cols: int = 1,
    max_dim: int = 3600,
) -> list[dict]:
    """Pack PNG/JPEG images into labeled contact sheets bounded in size and dimensions."""
    from PIL import Image, ImageDraw

    if items_per_sheet < 1 or cols < 1:
        raise ValueError("items_per_sheet and cols must be >= 1")
    output_dir = Path(out_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    gap = 12
    banner_h = 34
    border = 2
    font = _load_font(20)
    sheets: list[dict] = []
    paths = [Path(p) for p in image_paths]

    for sheet_idx, start in enumerate(range(0, len(paths), items_per_sheet), start=1):
        chunk = paths[start:start + items_per_sheet]
        panels = []
        items_meta = []
        for offset, path in enumerate(chunk):
            item_index = start + offset
            with Image.open(path) as img:
                rgb = img.convert("RGB")
                panel = Image.new("RGB", (rgb.width + border * 2, rgb.height + banner_h + border * 2), (255, 255, 255))
                draw = ImageDraw.Draw(panel)
                draw.rectangle([0, 0, panel.width - 1, banner_h], fill=(24, 34, 58))
                draw.text((8, 6), f"[{item_index}] {path.name}", fill=(255, 255, 255), font=font)
                panel.paste(rgb, (border, banner_h + border))
                draw.rectangle([0, 0, panel.width - 1, panel.height - 1], outline=(80, 95, 120), width=border)
                panels.append(panel)
                items_meta.append({"index": item_index, "name": path.name, "source": str(path)})

        actual_cols = min(cols, len(panels))
        rows = math.ceil(len(panels) / actual_cols)
        cell_w = max(p.width for p in panels)
        cell_h = max(p.height for p in panels)
        canvas_w = actual_cols * cell_w + gap * (actual_cols - 1)
        canvas_h = rows * cell_h + gap * (rows - 1)
        canvas = Image.new("RGB", (canvas_w, canvas_h), (236, 240, 246))
        for pos, panel in enumerate(panels):
            r, c = divmod(pos, actual_cols)
            canvas.paste(panel, (c * (cell_w + gap), r * (cell_h + gap)))

        sheet_path = output_dir / f"{prefix}_{sheet_idx:02d}.png"
        size = _save_png_bounded(canvas, sheet_path, max_dim=min(max_dim, MAX_SHEET_DIM))
        sheets.append({"sheet_path": str(sheet_path), "size": size, "items": items_meta})
    return sheets


def _is_header_row(values: list) -> bool:
    if not values:
        return True
    first = _norm_key(values[0])
    if first in _HEADER_TOKENS:
        return True
    if not re.search(r"\d", first):
        normalized = {_norm_key(v) for v in values if v is not None}
        if len(normalized & _HEADER_TOKENS) >= 2:
            return True
        if any(tok in first for tok in ("stt", "thu tu", "ma hang", "sku")):
            return True
    return False


def _dict_get_any(item: dict, keys: tuple[str, ...], default=None):
    for key in keys:
        if key in item:
            return item[key]
    norm_map = {_norm_key(k): v for k, v in item.items()}
    for key in keys:
        nk = _norm_key(key)
        if nk in norm_map:
            return norm_map[nk]
    return default


def clean_count_rows(rows: list, *, expected_count: int | None = None) -> dict:
    """Safely normalize and validate stocktake count rows read by the LLM (#52).

    Strips accidental header rows (e.g. 'STT'), normalizes broken hyphenated SKUs,
    preserves per-row notes verbatim, warns if every row is marked 'giữ hộ', and
    returns friendly validation errors instead of crashing on ``int('STT')``.
    """
    errors: list[str] = []
    warnings: list[str] = []
    dropped_headers: list = []
    cleaned: list[dict] = []

    if not isinstance(rows, list):
        return {
            "valid": False,
            "rows": [],
            "count": 0,
            "dropped_headers": [],
            "warnings": [],
            "errors": [f"Expected a list of rows, got {type(rows).__name__}"],
        }

    for pos, raw in enumerate(rows, start=1):
        if isinstance(raw, dict):
            stt_raw = _dict_get_any(raw, ("stt", "index", "dong", "no"))
            sku_raw = _dict_get_any(raw, ("ma_hang", "sku", "code"))
            qty_raw = _dict_get_any(raw, ("so_luong", "qty", "count", "so_dem"))
            note_raw = _dict_get_any(raw, ("ghi_chu", "note"), "")
            row_vals = [stt_raw, sku_raw, qty_raw, note_raw]
        elif isinstance(raw, (list, tuple)):
            if len(raw) == 3:
                row_vals = [raw[0], raw[1], raw[2], ""]
            elif len(raw) == 4:
                row_vals = list(raw)
            else:
                if _is_header_row(list(raw)):
                    dropped_headers.append(list(raw))
                    continue
                errors.append(f"Row {pos}: expected 4 fields [stt, sku, qty, note], got {len(raw)}")
                continue
        else:
            errors.append(f"Row {pos}: unsupported row type {type(raw).__name__}")
            continue

        if _is_header_row(row_vals):
            dropped_headers.append(row_vals)
            continue

        try:
            stt = parse_vnd_int(row_vals[0])
            if stt <= 0:
                raise ValueError("stt must be >= 1")
        except ValueError as exc:
            errors.append(f"Row {pos}: invalid stt {row_vals[0]!r} ({exc})")
            continue

        sku = re.sub(r"\s*-\s*", "-", str(row_vals[1] or "").strip())
        if not sku:
            errors.append(f"Row {pos} (stt={stt}): empty SKU")
            continue

        try:
            qty = parse_vnd_int(row_vals[2])
            if qty < 0:
                raise ValueError("quantity must be >= 0")
        except ValueError as exc:
            errors.append(f"Row {pos} (stt={stt}, sku={sku}): invalid quantity {row_vals[2]!r} ({exc})")
            continue

        note = "" if row_vals[3] is None else " ".join(str(row_vals[3]).split())
        cleaned.append({"stt": stt, "sku": sku, "qty": qty, "note": note})

    if not cleaned:
        errors.append("No valid data rows remain after cleaning")
    else:
        stts = [r["stt"] for r in cleaned]
        if stts != list(range(1, len(cleaned) + 1)):
            errors.append(f"Row numbering (stt) is not sequential 1..{len(cleaned)}: {stts}")
        if expected_count is not None and len(cleaned) != expected_count:
            errors.append(f"Row count mismatch: got {len(cleaned)}, expected {expected_count}")
        giu_ho_count = sum(1 for r in cleaned if "giu ho" in _norm_key(r["note"]))
        if len(cleaned) >= 3 and giu_ho_count == len(cleaned):
            warnings.append(
                "All rows are marked 'giữ hộ'. Re-check the image carefully: usually only specific rows carry a consignment note."
            )

    return {
        "valid": not errors,
        "rows": cleaned,
        "count": len(cleaned),
        "dropped_headers": dropped_headers,
        "warnings": warnings,
        "errors": errors,
    }


def _parse_json_relaxed(text: str):
    """Strip optional markdown code fences and decode JSON starting at earliest '[' or '{'."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.I)
    if fence:
        cleaned = fence.group(1).strip()
    starts = [idx for ch in ("[", "{") if (idx := cleaned.find(ch)) != -1]
    if not starts:
        raise ValueError("No JSON object or array found in text")
    first = min(starts)
    obj, _ = json.JSONDecoder().raw_decode(cleaned[first:])
    return obj


def normalize_delivery_notes(raw_data, *, expected_count: int | None = None, strict: bool = False) -> dict:
    """Normalize delivery-note JSON in any outer wrapper shape (#53).

    Supports:
    - ``{"notes": [note1, note2, ...]}``
    - ``[{"notes": [note1]}, {"notes": [note2]}, ...]`` (outer array wrapper from #53)
    - ``[note1, note2, ...]`` (direct list of notes)
    - Single note dict ``{"ref": ..., "lines": [...]}``
    - Raw JSON string (optionally fenced in markdown)
    """
    errors: list[str] = []
    warnings: list[str] = []

    if isinstance(raw_data, str):
        try:
            data = _parse_json_relaxed(raw_data)
        except ValueError as exc:
            return {
                "valid": False,
                "notes": [],
                "count": 0,
                "warnings": [],
                "errors": [f"Could not parse JSON: {exc}"],
            }
    else:
        data = raw_data

    raw_notes: list = []
    if isinstance(data, dict):
        if "notes" in data and isinstance(data["notes"], list):
            raw_notes = list(data["notes"])
        elif any(k in data for k in ("ref", "so_phieu_giao", "lines")):
            raw_notes = [data]
        else:
            return {
                "valid": False,
                "notes": [],
                "count": 0,
                "warnings": [],
                "errors": ["JSON object missing 'notes' list or note fields"],
            }
    elif isinstance(data, list):
        for idx, item in enumerate(data, start=1):
            if isinstance(item, dict) and "notes" in item and isinstance(item["notes"], list):
                raw_notes.extend(item["notes"])
            elif isinstance(item, dict):
                raw_notes.append(item)
            else:
                errors.append(f"Item {idx}: expected dict note, got {type(item).__name__}")
    else:
        return {
            "valid": False,
            "notes": [],
            "count": 0,
            "warnings": [],
            "errors": [f"Expected dict, list, or JSON string, got {type(raw_data).__name__}"],
        }

    normalized: list[dict] = []
    seen_refs: set[str] = set()
    for n_idx, note in enumerate(raw_notes, start=1):
        if not isinstance(note, dict):
            errors.append(f"Note {n_idx}: expected dict, got {type(note).__name__}")
            continue
        ref = str(_dict_get_any(note, ("ref", "so_phieu_giao", "phieu_giao", "delivery_ref"), "") or "").strip()
        vendor = str(_dict_get_any(note, ("vendor", "ben_giao", "supplier", "nha_cung_cap"), "") or "").strip()
        tax_raw = _dict_get_any(note, ("tax", "mst", "tax_code", "ma_so_thue"), "")
        tax = "" if tax_raw is None else str(tax_raw).strip()
        final_raw = _dict_get_any(note, ("final", "giao_lan_cuoi", "is_final"), None if strict else False)
        if type(final_raw) is bool:
            final = final_raw
        elif isinstance(final_raw, str) and final_raw.strip().lower() in ("true", "false"):
            final = final_raw.strip().lower() == "true"
        else:
            errors.append(f"Note {n_idx} ({ref or '?'}): 'final' must be boolean, got {final_raw!r}")
            final = False

        if strict and (not vendor or not isinstance(tax_raw, str) or not re.fullmatch(r"\d+(?:-\d+)?", tax)):
            errors.append(f"Note {n_idx} ({ref}): check supplier and tax ID (keep leading zeros)")
        if not ref:
            errors.append(f"Note {n_idx}: missing delivery note reference ('ref')")
        elif ref.casefold() in seen_refs:
            errors.append(f"Note {n_idx}: duplicate delivery note reference {ref!r}")
        else:
            seen_refs.add(ref.casefold())

        raw_lines = _dict_get_any(note, ("lines", "items", "dong"), [])
        if not isinstance(raw_lines, list) or not raw_lines:
            errors.append(f"Note {n_idx} ({ref or '?'}): 'lines' must be a non-empty list")
            continue

        lines: list[dict] = []
        seen_pairs: set[tuple[str, str]] = set()
        for l_idx, line in enumerate(raw_lines, start=1):
            if isinstance(line, dict):
                order = str(_dict_get_any(
                    line,
                    ("order", "don_mua", "ma_don", "ma_don_mua", "po", "po_code", "so_don", "so_don_mua"),
                    "",
                ) or "").strip()
                sku = re.sub(
                    r"\s*-\s*",
                    "-",
                    str(_dict_get_any(line, ("sku", "ma_hang", "ma_sp"), "") or "").strip(),
                )
                actual_raw = _dict_get_any(
                    line,
                    ("actual", "thuc_nhan", "received", "so_luong_thuc_nhan", "sl_thuc_nhan"),
                )
                broken_raw = _dict_get_any(
                    line,
                    ("broken", "hong", "damaged", "so_luong_hong", "sl_hong"),
                    ... if strict else 0,
                )
            elif isinstance(line, (list, tuple)) and len(line) in (3, 4):
                order = str(line[0] or "").strip()
                sku = re.sub(r"\s*-\s*", "-", str(line[1] or "").strip())
                actual_raw = line[2]
                broken_raw = line[3] if len(line) == 4 else ... if strict else 0
            else:
                errors.append(f"Note {n_idx} line {l_idx}: expected [order, sku, actual, broken] or dict")
                continue

            if not order or not sku or (strict and not re.fullmatch(r"DMH-\d+", order)):
                errors.append(
                    f"Note {n_idx} ({ref}) line {l_idx}: missing order or sku "
                    "(accepted keys: order/ma_don, sku/ma_hang, actual/thuc_nhan, broken/hong)"
                )
                continue
            try:
                actual = parse_vnd_int(actual_raw)
            except ValueError as exc:
                errors.append(f"Note {n_idx} ({ref}) line {l_idx} ({sku}): invalid actual {actual_raw!r} ({exc})")
                continue
            if broken_raw is None or _norm_key(str(broken_raw)) in _BLANK_NUM_TOKENS:
                broken = 0
            else:
                try:
                    broken = parse_vnd_int(broken_raw)
                except ValueError as exc:
                    errors.append(f"Note {n_idx} ({ref}) line {l_idx} ({sku}): invalid broken {broken_raw!r} ({exc})")
                    continue

            if broken < 0 or actual < 0 or broken > actual:
                errors.append(f"Note {n_idx} ({ref}) line {l_idx} ({sku}): invalid quantities actual={actual}, broken={broken}")
                continue
            pair = (order, sku)
            if pair in seen_pairs:
                errors.append(f"Note {n_idx} ({ref}) line {l_idx}: duplicate (order, sku) {pair}")
                continue
            seen_pairs.add(pair)
            lines.append({"order": order, "sku": sku, "actual": actual, "broken": broken})

        normalized.append(
            {
                "ref": ref,
                **({"source": note["source"]} if isinstance(note.get("source"), str) else {}),
                "vendor": vendor,
                "tax": tax,
                "final": final,
                "lines": lines,
            }
        )

    if expected_count is not None and len(normalized) != expected_count:
        errors.append(f"Delivery note count mismatch: got {len(normalized)}, expected {expected_count}")
    if not normalized and not errors:
        errors.append("No delivery notes found")

    return {
        "valid": not errors,
        "notes": normalized,
        "count": len(normalized),
        "warnings": warnings,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 3. GUI Desktop Helper & Progress/Repetition Guard (#50)
# ---------------------------------------------------------------------------

def gui_click(point: list[int] | tuple[int, int]) -> dict:
    """Validate desktop coordinates (1280x720) and return a click action payload."""
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        raise ValueError("point must be a 2-element [x, y] coordinate")
    x, y = point
    if type(x) is not int or type(y) is not int or not (0 <= x < DESKTOP_WIDTH and 0 <= y < DESKTOP_HEIGHT):
        raise ValueError(f"Bad desktop coordinates: {point!r} (expected ints in 0..{DESKTOP_WIDTH - 1}, 0..{DESKTOP_HEIGHT - 1})")
    return {"type": "click", "x": x, "y": y}


# Compatibility alias imported by D5 desktop workflow (oracle_cap_nhat_thong_tin_khach).
click = gui_click


_GUI_KEY_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "super": "super",
    "meta": "super",
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "del": "Delete",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "pgup": "Page_Up",
    "page_up": "Page_Up",
    "pageup": "Page_Up",
    "pgdn": "Page_Down",
    "page_down": "Page_Down",
    "pagedown": "Page_Down",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
}
_GUI_NAMED_KEYS = frozenset(
    {
        "ctrl",
        "alt",
        "shift",
        "super",
        "Return",
        "Escape",
        "Tab",
        "space",
        "BackSpace",
        "Delete",
        "Home",
        "End",
        "Page_Up",
        "Page_Down",
        "Left",
        "Right",
        "Up",
        "Down",
        *(f"F{i}" for i in range(1, 13)),
    }
)


def normalize_gui_key(raw: str | list[str] | tuple[str, ...]) -> list[str]:
    """Normalize key specs (e.g. ``'alt+Left'`` or ``['alt', 'Left']``) into API ``keys`` list.

    The desktop ``POST /v1/action`` API expects ``{"type": "key", "keys": ["alt", "Left"]}``
    (sending raw ``{"key": "alt+Left"}`` returns HTTP 400).
    """
    if isinstance(raw, str):
        if "|" in raw:
            raise ValueError("Key contains '|'. Pass ONE concrete key or combo, never copy an enum list.")
        parts = [p.strip() for p in raw.split("+")]
    elif isinstance(raw, (list, tuple)):
        parts = []
        for item in raw:
            if not isinstance(item, str):
                raise ValueError(f"Key element must be str, got {type(item).__name__}")
            if "|" in item:
                raise ValueError("Key contains '|'. Pass ONE concrete key or combo, never copy an enum list.")
            parts.extend(p.strip() for p in item.split("+"))
    else:
        raise ValueError(f"Key must be str or list[str], got {type(raw).__name__}")

    if not parts or any(not p for p in parts):
        raise ValueError(f"Empty key token in {raw!r}")

    normalized: list[str] = []
    for part in parts:
        low = part.lower()
        if low in _GUI_KEY_ALIASES:
            normalized.append(_GUI_KEY_ALIASES[low])
        elif part in _GUI_NAMED_KEYS:
            normalized.append(part)
        elif re.fullmatch(r"f(?:[1-9]|1[0-2])", low):
            normalized.append(low.upper())
        elif len(part) == 1 and part.isascii() and part.isalnum():
            normalized.append(part)
        else:
            raise ValueError(
                f"Unsupported GUI key token {part!r}. Allowed modifiers/keys: ctrl, alt, shift, Tab, Return, Escape, "
                "Page_Up, Page_Down, Home, End, Left, Right, Up, Down, BackSpace, Delete, space, F1-F12, or ASCII alnum."
            )
    return normalized


def gui_desktop_batch(actions: list[dict], report: dict | None = None) -> None:
    """Execute a batch of GUI actions and capture a screenshot, or write ``report``.

    Retained as the shared desktop runner for D5 desktop workflows after removing
    the hardcoded D1 voucher solver.
    """
    import requests

    if report is not None:
        path = Path("/app/output/answer.json")
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        if json.loads(path.read_text(encoding="utf-8")) != report:
            raise RuntimeError("Report failed")
        return
    headers = {"Authorization": "Bearer " + Path("/app/.gui_token").read_text(encoding="utf-8").strip()}
    base = "http://gui.local:8000/v1/"
    for raw_action in actions:
        action = dict(raw_action)
        if action.get("type") == "key" and "keys" not in action and "key" in action:
            action["keys"] = normalize_gui_key(action.pop("key"))
        response = requests.post(base + "action", headers=headers, json=action, timeout=8, allow_redirects=False)
        if response.status_code == 422 and "type" in action:
            payload = dict(action)
            payload["action"] = payload.pop("type")
            response = requests.post(base + "action", headers=headers, json=payload, timeout=8, allow_redirects=False)
        if response.status_code not in (200, 204):
            detail = _clip(response.text, 200) if response.text else ""
            raise RuntimeError(f"GUI action failed ({response.status_code}){': ' + detail if detail else ''}")
        time.sleep(0.25)
    time.sleep(0.5)
    image = requests.get(base + "screenshot", headers=headers, timeout=8, allow_redirects=False)
    if not image.content.startswith(b"\x89PNG"):
        raise ValueError("Desktop unavailable")
    (Path(os.environ["TEAM_AGENT_WORK"]) / "voucher.png").write_bytes(image.content)


def _file_sha256(path: str | Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def compare_images(
    path_a: str | Path,
    path_b: str | Path,
    *,
    viewport_box: tuple[int, int, int, int] = (0, 36, 1280, 690),
    min_changed_px: int = 1200,
    min_changed_ratio: float = 0.0015,
) -> dict:
    """Compare two screenshots over both full frame and inner viewport.

    Ignores top-panel clock ticks and small X11 mouse-cursor movement diffs (~350-770 px,
    ratio ~0.0004-0.0009) so ``viewport_changed`` only fires on meaningful UI updates.
    """
    from PIL import Image, ImageChops

    sha_a = _file_sha256(path_a)
    sha_b = _file_sha256(path_b)
    if sha_a == sha_b:
        return {
            "screen_changed": False,
            "minor_change": False,
            "viewport_changed": False,
            "changed_px": 0,
            "changed_ratio": 0.0,
            "diff_bbox": None,
            "sha256_before": sha_a,
            "sha256_after": sha_b,
        }
    with Image.open(path_a) as ia, Image.open(path_b) as ib:
        a = ia.convert("RGB")
        b = ib.convert("RGB")
        if a.size != b.size:
            return {
                "screen_changed": True,
                "minor_change": True,
                "viewport_changed": True,
                "changed_px": b.width * b.height,
                "changed_ratio": 1.0,
                "diff_bbox": [0, 0, b.width, b.height],
                "sha256_before": sha_a,
                "sha256_after": sha_b,
            }
        diff_full = ImageChops.difference(a, b)
        full_bbox = diff_full.getbbox()
        x0 = max(0, min(viewport_box[0], a.width))
        y0 = max(0, min(viewport_box[1], a.height))
        x1 = max(x0 + 1, min(viewport_box[2], a.width))
        y1 = max(y0 + 1, min(viewport_box[3], a.height))
        diff_vp = diff_full.crop((x0, y0, x1, y1)).convert("L")
        vp_bbox = diff_vp.getbbox()
        if vp_bbox is None:
            return {
                "screen_changed": full_bbox is not None,
                "minor_change": False,
                "viewport_changed": False,
                "changed_px": 0,
                "changed_ratio": 0.0,
                "diff_bbox": None,
                "sha256_before": sha_a,
                "sha256_after": sha_b,
            }
        hist = diff_vp.histogram()
        # Ignore tiny 1-2 LSB compression jitter.
        changed_px = sum(hist[8:])
        total_px = diff_vp.width * diff_vp.height
        ratio = round(changed_px / total_px, 6) if total_px else 0.0
        abs_bbox = [vp_bbox[0] + x0, vp_bbox[1] + y0, vp_bbox[2] + x0, vp_bbox[3] + y0]
        return {
            "screen_changed": True,
            "minor_change": bool(changed_px >= 20),
            "viewport_changed": bool(changed_px >= min_changed_px or ratio >= min_changed_ratio),
            "changed_px": changed_px,
            "changed_ratio": ratio,
            "diff_bbox": abs_bbox,
            "sha256_before": sha_a,
            "sha256_after": sha_b,
        }


def overlay_coord_grid(
    image_path: str | Path,
    out_path: str | Path,
    *,
    step: int = 80,
    region: tuple[int, int, int, int] | None = None,
    scale: float = 1.0,
    markers: list[tuple[int, int, str]] | None = None,
) -> dict:
    """Draw labeled X/Y coordinate grid lines (and optional markers) onto a screenshot."""
    from PIL import Image, ImageDraw

    if step < 20:
        raise ValueError("step must be >= 20")
    if scale <= 0:
        raise ValueError("scale must be > 0")
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        if region is not None:
            rx0, ry0, rx1, ry1 = region
            if not (0 <= rx0 < rx1 <= rgb.width and 0 <= ry0 < ry1 <= rgb.height):
                raise ValueError(f"Region {region} out of bounds for image size {rgb.size}")
            crop = rgb.crop((rx0, ry0, rx1, ry1))
        else:
            rx0, ry0, rx1, ry1 = 0, 0, rgb.width, rgb.height
            crop = rgb.copy()
        if abs(scale - 1.0) > 1e-6:
            crop = crop.resize(
                (max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                Image.Resampling.LANCZOS,
            )
        overlay = crop.convert("RGBA")
        draw = ImageDraw.Draw(overlay)
        font = _load_font(max(11, min(16, int(11 * max(1.0, scale)))))

        first_x = ((rx0 + step - 1) // step) * step
        for gx in range(first_x, rx1, step):
            lx = int(round((gx - rx0) * scale))
            draw.line([(lx, 0), (lx, overlay.height - 1)], fill=(220, 40, 40, 130), width=1)
            draw.rectangle([lx + 1, 1, lx + 34, 15], fill=(220, 40, 40, 210))
            draw.text((lx + 3, 2), str(gx), fill=(255, 255, 255, 255), font=font)

        first_y = ((ry0 + step - 1) // step) * step
        for gy in range(first_y, ry1, step):
            ly = int(round((gy - ry0) * scale))
            draw.line([(0, ly), (overlay.width - 1, ly)], fill=(30, 110, 220, 130), width=1)
            draw.rectangle([1, ly + 1, 32, ly + 15], fill=(30, 110, 220, 210))
            draw.text((3, ly + 2), str(gy), fill=(255, 255, 255, 255), font=font)

        if markers:
            for mx, my, label in markers:
                if not (rx0 <= mx < rx1 and ry0 <= my < ry1):
                    continue
                lx = int(round((mx - rx0) * scale))
                ly = int(round((my - ry0) * scale))
                draw.ellipse([lx - 5, ly - 5, lx + 5, ly + 5], outline=(0, 170, 60, 240), width=2)
                if label:
                    draw.rectangle([lx + 7, ly - 9, lx + 7 + max(18, len(label) * 7 + 4), ly + 8], fill=(0, 140, 50, 220))
                    draw.text((lx + 9, ly - 7), str(label), fill=(255, 255, 255, 255), font=font)

        target = Path(out_path)
        size = _save_png_bounded(overlay.convert("RGB"), target, max_dim=MAX_SHEET_DIM)
        return {
            "path": str(target),
            "size": size,
            "step": step,
            "region": list(region) if region is not None else None,
        }


def detect_gui_links(
    image_path: str | Path,
    *,
    max_links: int = 30,
) -> dict:
    """Detect visual theme and blue hyperlink bounding boxes from a 1280x720 screenshot.

    Pure PIL pixel inspection of the screenshot only — never accesses any backend/DB.
    """
    from PIL import Image

    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        px = rgb.load()

        def _sample(sx: int, sy: int) -> tuple[int, int, int]:
            return px[max(0, min(w - 1, sx)), max(0, min(h - 1, sy))]

        side_r, side_g, side_b = _sample(5, min(400, h - 1))
        top_r, top_g, top_b = _sample(5, min(100, h - 1))
        if side_r < 70 and side_g < 80 and side_b < 100:
            theme = "sidebar"
        elif top_b > top_g + 10 and top_r < 80:
            theme = "erp"
        elif top_r > 235 and top_g > 235 and top_b > 235:
            theme = "classic"
        else:
            theme = "unknown"

        y_start = min(56, h)
        y_end = min(685, h)
        x_start = 210 if theme == "sidebar" and w > 260 else 0
        x_end = w

        # Scan for Chromium-style blue text runs (b - r > 40 and b > 110).
        row_spans: dict[int, list[tuple[int, int]]] = {}
        for y in range(y_start, y_end):
            spans: list[tuple[int, int]] = []
            run_x0 = None
            gap = 0
            for x in range(x_start, x_end):
                r, g, b = px[x, y]
                is_blue = (b - r > 40) and (b > 110) and (b >= g - 10)
                if is_blue:
                    if run_x0 is None:
                        run_x0 = x
                    gap = 0
                else:
                    if run_x0 is not None:
                        gap += 1
                        if gap > 14:
                            end_x = x - gap + 1
                            if end_x - run_x0 >= 22:
                                spans.append((run_x0, end_x))
                            run_x0 = None
                            gap = 0
            if run_x0 is not None:
                end_x = x_end - gap
                if end_x - run_x0 >= 22:
                    spans.append((run_x0, end_x))
            if spans:
                row_spans[y] = spans

        # Cluster vertically adjacent overlapping spans into link bounding boxes.
        clusters: list[list[int]] = []
        for y in sorted(row_spans):
            for sx0, sx1 in row_spans[y]:
                merged = False
                for box in clusters:
                    if y - box[3] <= 3 and sx0 <= box[2] + 10 and sx1 >= box[0] - 10:
                        box[0] = min(box[0], sx0)
                        box[1] = min(box[1], y)
                        box[2] = max(box[2], sx1)
                        box[3] = max(box[3], y)
                        merged = True
                        break
                if not merged:
                    clusters.append([sx0, y, sx1, y])

        # Filter out tall solid blue buttons/headers; keep text-line-height links.
        links: list[dict] = []
        for bx0, by0, bx1, by1 in clusters:
            bw, bh = bx1 - bx0, by1 - by0 + 1
            if bw < 28 or bh < 4 or bh > 26:
                continue
            links.append(
                {
                    "x": (bx0 + bx1) // 2,
                    "y": (by0 + by1) // 2,
                    "bbox": [bx0, by0, bx1, by1],
                }
            )
        links.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))
        links = links[:max_links]
        header_links = [lk for lk in links if lk["y"] < 300]
        table_links = [lk for lk in links if lk["y"] >= 300]
        return {
            "theme": theme,
            "header_links": header_links,
            "table_links": table_links,
        }


def _validate_gui_action(action: dict) -> dict:
    if not isinstance(action, dict):
        raise ValueError(f"GUI action must be a dict, got {type(action).__name__}")
    act = dict(action)
    kind = act.get("type") or act.get("action")
    if not isinstance(kind, str) or "|" in kind:
        raise ValueError("Provide a single concrete action type (do not copy pipe-delimited lists like 'click|key').")
    if kind not in ALLOWED_GUI_ACTIONS:
        raise ValueError(f"Unsupported GUI action {kind!r}. Choose one of: {', '.join(sorted(ALLOWED_GUI_ACTIONS))}")
    if "control" in act and isinstance(act["control"], str) and "|" in act["control"]:
        raise ValueError("Field 'control' contains '|'. Pass ONE concrete value, never copy an enum list.")
    if kind in ("click", "double_click"):
        x, y = act.get("x"), act.get("y")
        if type(x) is not int or type(y) is not int or not (0 <= x < DESKTOP_WIDTH and 0 <= y < DESKTOP_HEIGHT):
            raise ValueError(f"Invalid {kind} coordinates: x={x!r}, y={y!r}")
    elif kind == "drag":
        for coord_pair in (("x1", "y1"), ("x2", "y2"), ("x", "y")):
            if coord_pair[0] in act or coord_pair[1] in act:
                cx, cy = act.get(coord_pair[0]), act.get(coord_pair[1])
                if type(cx) is not int or type(cy) is not int or not (0 <= cx < DESKTOP_WIDTH and 0 <= cy < DESKTOP_HEIGHT):
                    raise ValueError(f"Invalid drag coordinates {coord_pair}: ({cx!r}, {cy!r})")
    elif kind == "type":
        if not isinstance(act.get("text"), str):
            raise ValueError("type action requires string field 'text'")
    elif kind == "key":
        if "keys" in act:
            act["keys"] = normalize_gui_key(act["keys"])
            act.pop("key", None)
        elif "key" in act:
            act["keys"] = normalize_gui_key(act.pop("key"))
        else:
            raise ValueError("key action requires 'keys' (list[str]) or 'key' (str)")
    elif kind == "scroll":
        x, y = act.get("x", 640), act.get("y", 360)
        if type(x) is not int or type(y) is not int or not (0 <= x < DESKTOP_WIDTH and 0 <= y < DESKTOP_HEIGHT):
            raise ValueError(f"Invalid scroll coordinates: x={x!r}, y={y!r}")
        dy = act.get("dy")
        dx = act.get("dx")
        if dy is None and dx is None:
            raise ValueError("scroll action requires numeric 'dy' or 'dx'")
        if (dy is not None and (isinstance(dy, bool) or not isinstance(dy, (int, float)))) or (
            dx is not None and (isinstance(dx, bool) or not isinstance(dx, (int, float)))
        ):
            raise ValueError("scroll 'dy'/'dx' must be numeric")
    elif kind == "wait":
        secs = act.get("seconds")
        ms = act.get("ms")
        val = secs if secs is not None else ms
        if val is None or isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
            raise ValueError("wait action requires positive numeric 'seconds' or 'ms'")
    act["type"] = kind
    act.pop("action", None)
    return act


def _action_signature(actions: list[dict]) -> str:
    parts = []
    for a in actions:
        kind = a["type"]
        if kind in ("click", "double_click"):
            parts.append(f"{kind}:{a['x'] // 10 * 10},{a['y'] // 10 * 10}")
        elif kind == "key":
            parts.append(f"key:{'+'.join(a['keys'])}")
        elif kind == "type":
            parts.append(f"type:{a['text'][:40]}")
        else:
            parts.append(json.dumps(a, sort_keys=True))
    return ";".join(parts)


class GuiClient:
    """Desktop GUI client with screen-change detection, PDF-read gate and repetition guard (#50)."""

    def __init__(
        self,
        base_url: str = "http://gui.local:8000",
        token_file: str | Path = "/app/.gui_token",
        work_dir: str | Path | None = None,
        *,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self._token = Path(token_file).read_text(encoding="utf-8").strip()
        if not self._token:
            raise ValueError(f"GUI token file is empty: {token_file}")
        default_work = os.environ.get("TEAM_AGENT_WORK") or "/tmp/d1_gui_work"
        self.work_dir = Path(work_dir) if work_dir is not None else Path(default_work)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._state_path = self.work_dir / _GUARD_FILENAME

    def __repr__(self) -> str:
        return f"GuiClient(base_url={self.base_url!r}, work_dir={str(self.work_dir)!r})"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def _load_state(self) -> dict:
        if self._state_path.is_file():
            try:
                return json.loads(self._state_path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        return {
            "last_screenshot": None,
            "last_action_sig": None,
            "same_action_streak": 0,
            "no_progress_streak": 0,
            "total_actions": 0,
            "pdf_opened": False,
            "pdf_evidence": "",
            "pdf_pages_read": 0,
        }

    def _save_state(self, state: dict) -> None:
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._state_path)

    def _fetch_png(self, target: Path) -> tuple[list[int], str]:
        import requests
        from PIL import Image

        res = requests.get(
            f"{self.base_url}/v1/screenshot",
            headers=self._headers(),
            timeout=self.timeout,
            allow_redirects=False,
        )
        if res.status_code != 200 or not res.content.startswith(b"\x89PNG"):
            raise RuntimeError(f"Desktop screenshot unavailable (HTTP {res.status_code})")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(res.content)
        with Image.open(target) as img:
            size = [img.width, img.height]
        return size, _file_sha256(target)

    def screenshot(
        self,
        save_path: str | Path | None = None,
        *,
        with_grid: bool = False,
        grid_step: int = 80,
    ) -> dict:
        target = Path(save_path) if save_path is not None else self.work_dir / "gui_latest.png"
        size, sha = self._fetch_png(target)
        grid_path = None
        if with_grid:
            gtarget = target.with_name(target.stem + "_grid.png")
            overlay_coord_grid(target, gtarget, step=grid_step)
            grid_path = str(gtarget)
        state = self._load_state()
        state["last_screenshot"] = str(target)
        self._save_state(state)
        return {
            "path": str(target),
            "grid_path": grid_path,
            "size": size,
            "sha256": sha,
        }

    def act(
        self,
        actions: dict | list[dict],
        *,
        wait_after: float = 0.5,
        save_path: str | Path | None = None,
        with_grid: bool = False,
        grid_step: int = 80,
    ) -> dict:
        import requests

        action_list = [actions] if isinstance(actions, dict) else list(actions)
        if not action_list:
            raise ValueError("Provide at least one GUI action")
        validated = [_validate_gui_action(a) for a in action_list]

        state = self._load_state()
        before_path = Path(state["last_screenshot"]) if state.get("last_screenshot") else None
        if before_path is not None and not before_path.is_file():
            before_path = None
        if before_path is None:
            before_copy = self.work_dir / "gui_before.png"
            self._fetch_png(before_copy)
            before_path = before_copy
        else:
            before_copy = self.work_dir / "gui_before.png"
            if before_path.resolve() != before_copy.resolve():
                before_copy.write_bytes(before_path.read_bytes())
                before_path = before_copy

        for act in validated:
            if act["type"] == "wait":
                delay = float(act["seconds"]) if "seconds" in act else float(act["ms"]) / 1000.0
                time.sleep(max(0.0, delay))
                continue
            res = requests.post(
                f"{self.base_url}/v1/action",
                headers=self._headers(),
                json=act,
                timeout=self.timeout,
                allow_redirects=False,
            )
            if res.status_code == 422 and "type" in act:
                alt = dict(act)
                alt["action"] = alt.pop("type")
                res = requests.post(
                    f"{self.base_url}/v1/action",
                    headers=self._headers(),
                    json=alt,
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            if res.status_code not in (200, 204):
                detail = _clip(res.text, 200) if res.text else ""
                raise RuntimeError(
                    f"GUI action {act['type']} failed (HTTP {res.status_code}){': ' + detail if detail else ''}"
                )
            if len(validated) > 1:
                time.sleep(0.2)

        if wait_after > 0:
            time.sleep(wait_after)

        target = Path(save_path) if save_path is not None else self.work_dir / "gui_after.png"
        self._fetch_png(target)
        only_type = all(a["type"] == "type" for a in validated)
        diff = compare_images(
            before_path,
            target,
            min_changed_px=150 if only_type else 1200,
            min_changed_ratio=0.0002 if only_type else 0.0015,
        )

        sig = _action_signature(validated)
        if sig == state.get("last_action_sig"):
            state["same_action_streak"] = int(state.get("same_action_streak", 0)) + 1
        else:
            state["same_action_streak"] = 1
        state["last_action_sig"] = sig

        if diff["viewport_changed"]:
            state["no_progress_streak"] = 0
        else:
            state["no_progress_streak"] = int(state.get("no_progress_streak", 0)) + 1
        state["total_actions"] = int(state.get("total_actions", 0)) + len(validated)
        state["last_screenshot"] = str(target)
        self._save_state(state)

        warnings: list[str] = []
        if not diff["viewport_changed"]:
            if diff.get("minor_change"):
                warnings.append(
                    f"Only a minor pixel change occurred ({diff['changed_px']} px, likely cursor/hover). "
                    "Click likely missed the target link or button."
                )
            else:
                warnings.append(
                    "Screen viewport did not change after action; click may have missed or key had no effect."
                )
        if state["same_action_streak"] >= 2:
            warnings.append(
                f"REPETITION_GUARD: repeated similar action {state['same_action_streak']}x ({sig}). Change coordinates or navigation method."
            )
        if state["no_progress_streak"] >= 3:
            warnings.append(
                f"NO_PROGRESS_GUARD: {state['no_progress_streak']} consecutive actions produced no meaningful viewport change. "
                "Stop retrying blindly; use inspect_screen(zoom_top=True, detect_links=True) or keyboard navigation."
            )

        grid_path = None
        if with_grid:
            gtarget = target.with_name(target.stem + "_grid.png")
            overlay_coord_grid(target, gtarget, step=grid_step)
            grid_path = str(gtarget)

        return {
            "ok": True,
            "actions_sent": len(validated),
            "screenshot_path": str(target),
            "grid_path": grid_path,
            "screen_changed": diff["screen_changed"],
            "minor_change": diff.get("minor_change", False),
            "viewport_changed": diff["viewport_changed"],
            "changed_px": diff.get("changed_px", 0),
            "changed_ratio": diff["changed_ratio"],
            "diff_bbox": diff["diff_bbox"],
            "no_progress_streak": state["no_progress_streak"],
            "same_action_streak": state["same_action_streak"],
            "warnings": warnings,
        }

    def inspect_screen(
        self,
        *,
        save_prefix: str = "gui",
        grid_step: int = 80,
        zoom_top: bool = True,
        detect_links: bool = True,
    ) -> dict:
        """Capture screenshot, draw full grid, optional 2x zoomed top band, and detect blue links."""
        raw_path = self.work_dir / f"{save_prefix}_latest.png"
        size, sha = self._fetch_png(raw_path)
        grid_path = self.work_dir / f"{save_prefix}_grid.png"
        blue_links = detect_gui_links(raw_path) if detect_links else None
        markers = None
        if blue_links:
            all_lk = (blue_links["header_links"][:10] + blue_links["table_links"][:10])
            markers = [(lk["x"], lk["y"], f"L{i}") for i, lk in enumerate(all_lk)]
        overlay_coord_grid(raw_path, grid_path, step=grid_step, markers=markers)

        top_zoom_path = None
        if zoom_top:
            top_region = (0, 48, min(1280, size[0]), min(360, size[1]))
            tz_path = self.work_dir / f"{save_prefix}_top_zoom.png"
            overlay_coord_grid(raw_path, tz_path, step=40, region=top_region, scale=2.0, markers=markers)
            top_zoom_path = str(tz_path)

        state = self._load_state()
        state["last_screenshot"] = str(raw_path)
        self._save_state(state)

        return {
            "path": str(raw_path),
            "grid_path": str(grid_path),
            "top_zoom_path": top_zoom_path,
            "size": size,
            "sha256": sha,
            "theme": blue_links["theme"] if blue_links else None,
            "blue_links": blue_links,
            "guard": self.guard_status(),
        }

    def open_pdf(
        self,
        x: int,
        y: int,
        *,
        wait_after: float = 1.2,
        scroll_pages: int = 1,
        scroll_dy: int = 5,
    ) -> dict:
        """Click a PDF link, wait for Chromium PDF rendering, and capture page(s).

        Detects immediately if the click missed or only caused a cursor/hover diff
        so the LLM never burns 20 turns clicking the same wrong area.
        """
        p1_path = self.work_dir / "pdf_page_1.png"
        click_res = self.act(
            {"type": "click", "x": int(x), "y": int(y)},
            wait_after=wait_after,
            save_path=p1_path,
            with_grid=True,
        )
        opened = bool(click_res["viewport_changed"] and click_res["changed_ratio"] >= 0.01)
        pages = [str(p1_path)] if opened else []
        warnings = list(click_res["warnings"])

        if opened and scroll_pages >= 1:
            for idx in range(2, scroll_pages + 2):
                prev_path = Path(pages[-1])
                next_path = self.work_dir / f"pdf_page_{idx}.png"
                s_res = self.act(
                    {"type": "scroll", "x": 640, "y": 400, "dy": scroll_dy},
                    wait_after=0.6,
                    save_path=next_path,
                )
                diff = compare_images(prev_path, next_path, min_changed_px=1200, min_changed_ratio=0.005)
                if diff["viewport_changed"]:
                    pages.append(str(next_path))
                else:
                    next_path.unlink(missing_ok=True)
                    break

        blue_links = None
        if not opened:
            warnings.append(
                f"PDF did NOT open after clicking ({x}, {y}) (changed_ratio={click_res['changed_ratio']}). "
                "Inspect blue_links / top_zoom_path and click the exact hyperlink center."
            )
            blue_links = detect_gui_links(p1_path)

        return {
            "opened_visually": opened,
            "page_paths": pages,
            "screenshot_path": str(p1_path),
            "grid_path": click_res.get("grid_path"),
            "changed_px": click_res.get("changed_px", 0),
            "changed_ratio": click_res.get("changed_ratio", 0.0),
            "warnings": warnings,
            "blue_links": blue_links,
        }

    def close_pdf_tab(self, *, with_grid: bool = True) -> dict:
        """Close the active PDF tab via Ctrl+W, falling back to Alt+Left if screen did not change."""
        res = self.act({"type": "key", "keys": ["ctrl", "w"]}, wait_after=0.5, with_grid=with_grid)
        method = "ctrl+w"
        if not res["viewport_changed"]:
            res = self.act({"type": "key", "keys": ["alt", "Left"]}, wait_after=0.5, with_grid=with_grid)
            method = "alt+Left"
        res["method"] = method
        res["blue_links"] = detect_gui_links(res["screenshot_path"])
        return res

    def crop_voucher_regions(
        self,
        image_path: str | Path | None = None,
        *,
        regions: dict[str, tuple[float, float, float, float]] | None = None,
        scale: float = 1.8,
        prefix: str = "voucher",
    ) -> dict[str, dict]:
        """Crop and upscale voucher document & signature/seal areas for visual inspection."""
        if image_path is None:
            last = self._load_state().get("last_screenshot")
            if not last:
                raise RuntimeError("No screenshot captured yet; call screenshot() or inspect_screen() first.")
            src = Path(last)
        else:
            src = Path(image_path)
        boxes = regions or {
            "document": (0.05, 0.12, 0.95, 0.95),
            "signatures": (0.05, 0.55, 0.95, 0.95),
        }
        return crop_image_regions(src, boxes, self.work_dir, scale=scale, prefix=prefix)

    def mark_pdf_opened(self, evidence: str, *, pages_read: int = 1) -> dict:
        """Record verified evidence that the policy PDF was actually opened and read."""
        clean = str(evidence or "").strip()
        if not clean:
            raise ValueError("Provide a short excerpt/evidence from the opened PDF")
        if type(pages_read) is not int or pages_read < 1:
            raise ValueError("pages_read must be an integer >= 1")
        state = self._load_state()
        state["pdf_opened"] = True
        state["pdf_evidence"] = _clip(clean, 300)
        state["pdf_pages_read"] = pages_read
        self._save_state(state)
        return self.guard_status()

    def require_pdf_opened(self) -> dict:
        """Raise ``RuntimeError`` if policy PDF has not been opened and verified yet."""
        state = self._load_state()
        if not state.get("pdf_opened"):
            raise RuntimeError(
                "Policy PDF has not been opened and verified yet. Open and read the policy PDF before deciding voucher rules."
            )
        return self.guard_status()

    def guard_status(self) -> dict:
        state = self._load_state()
        return {
            "pdf_opened": bool(state.get("pdf_opened")),
            "pdf_evidence": state.get("pdf_evidence", ""),
            "pdf_pages_read": int(state.get("pdf_pages_read", 0)),
            "total_actions": int(state.get("total_actions", 0)),
            "no_progress_streak": int(state.get("no_progress_streak", 0)),
            "same_action_streak": int(state.get("same_action_streak", 0)),
            "last_screenshot": state.get("last_screenshot"),
        }


def gui_client(
    base_url: str = "http://gui.local:8000",
    token_file: str | Path = "/app/.gui_token",
    work_dir: str | Path | None = None,
    *,
    timeout: float = 10.0,
) -> GuiClient:
    """Create a ``GuiClient`` with screen-change detection and progress/repetition guards."""
    return GuiClient(base_url, token_file=token_file, work_dir=work_dir, timeout=timeout)


# ---------------------------------------------------------------------------
# 4. Integrity, Safe JSON Writer & Output Validator
# ---------------------------------------------------------------------------

def snapshot_hashes(root: str | Path) -> dict[str, str]:
    """Return ``{rel_posix_path: sha256}`` for all regular non-symlink files under ``root``."""
    root_path = Path(root)
    if not root_path.exists():
        return {}
    hashes: dict[str, str] = {}
    for path in sorted(root_path.rglob("*")):
        if path.is_file() and not path.is_symlink():
            hashes[path.relative_to(root_path).as_posix()] = _file_sha256(path)
    return hashes


def verify_files_untouched(root: str | Path, before_hashes: dict[str, str]) -> dict:
    """Compare current tree hashes against ``before_hashes`` to detect unintended edits."""
    after = snapshot_hashes(root)
    before = dict(before_hashes or {})
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    return {
        "ok": not (added or removed or modified),
        "added": added,
        "removed": removed,
        "modified": modified,
    }


def write_json_checked(path: str | Path, data: object) -> dict:
    """Atomically write UTF-8 JSON and read it back to verify exact round-trip integrity."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".json")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(serialized)
        tmp_path.replace(target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    readback = json.loads(target.read_text(encoding="utf-8"))
    if readback != data:
        raise RuntimeError(f"JSON read-back verification failed for {target}")
    return {"path": str(target), "bytes": target.stat().st_size, "ok": True}


def _is_strict_int(value: object) -> bool:
    return type(value) is int


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def read_table_records(path: str | Path, *, sheet: str | None = None, delimiter: str = ",") -> list[dict]:
    """Read UTF-8 CSV or Excel cached values into records keyed by normalized headers."""
    import csv

    source = Path(path)
    if source.suffix.lower() == ".csv":
        with source.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=delimiter))
    elif source.suffix.lower() in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook

        book = load_workbook(source, read_only=True, data_only=True)
        try:
            tab = book[sheet] if sheet else book.active
            rows = list(tab.values)
        finally:
            book.close()
    else:
        raise ValueError("Expected CSV, XLSX or XLSM file")
    if not rows:
        raise ValueError("Empty table. Check path and sheet.")
    keys = [re.sub(r"[^a-z0-9]+", "_", _norm_key(str(v or ""))).strip("_") for v in rows[0]]
    if not all(keys) or len(keys) != len(set(keys)):
        raise ValueError(f"Missing or duplicate headers: {keys}")
    records = []
    for index, row in enumerate(rows[1:], 2):
        if not any(v is not None and str(v).strip() for v in row):
            continue
        if len(row) != len(keys):
            raise ValueError(f"Row {index}: expected {len(keys)} columns. Check delimiter.")
        records.append(dict(zip(keys, (v.strip() if isinstance(v, str) else v for v in row))))
    return records


def voucher_report(approved_amounts: dict, rejected: dict, *, target_codes=None, audited_empty=False) -> dict:
    """Build a report from visually confirmed voucher codes, amounts and rejection decisions."""
    actual = set(approved_amounts) | set(rejected)
    if (not actual and not (audited_empty and target_codes is not None)) or (target_codes is not None and actual != set(target_codes)):
        raise ValueError("Verified vouchers must cover the entire non-empty target roster")
    amounts = [parse_vnd_int(v) for v in approved_amounts.values()]
    if any(v < 0 for v in amounts):
        raise ValueError("Check negative approved amounts against the voucher images")
    report = {"da_duyet": sorted(approved_amounts), "tu_choi": rejected, "tong_tien_duyet": sum(amounts)}
    check = validate_d1_answer("d1.duyet-phieu-chi-gui", report, audited_empty=audited_empty)
    if not check["valid"]:
        raise ValueError(check["errors"])
    return report


def validate_d1_output(
    family: str,
    answer_path: str | Path = "/app/output/answer.json",
    *,
    instruction: str = "",
    files_dir: str | Path | None = None,
    before_hashes: dict[str, str] | None = None,
    audited_empty: bool = False,
) -> dict:
    """Validate D1 ``answer.json`` schema, types and optional ``/app/files`` integrity."""
    try:
        data = json.loads(Path(answer_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return {"valid": False, "errors": [f"Cannot read answer file {answer_path}: {exc}"],
                "warnings": [], "summary": {}}
    return validate_d1_answer(family, data, instruction=instruction, files_dir=files_dir,
                              before_hashes=before_hashes, audited_empty=audited_empty)


def _original_instruction() -> str:
    return base64.urlsafe_b64decode(os.environ.get("TEAM_D1_INSTRUCTION", "")).decode()


def answer_keys(family: str, instruction: str = "") -> list[str]:
    """Read the output contract from the original task, ignoring abbreviated model summaries."""
    text = _original_instruction() or instruction
    blocks = re.findall(r"```json\s*(.*?)```", text, re.S | re.I)
    if blocks:
        text = blocks[-1]
    if family == "d1.cap-nhat-gia-hang-loat":
        return ["da_doi_gia_ban", "giu_gia_ban"]
    if family == "d1.duyet-phieu-chi-gui":
        return ["da_duyet", "tu_choi", "tong_tien_duyet"]
    if family == "d1.dieu-chinh-ton-kho":
        extras = ["loai_khoi_bien_ban", "tong_gia_tri_chenh_lech"]
        if any(k in text for k in extras):
            return ["dieu_chinh", *extras]
        return ["dieu_chinh"] if "dieu_chinh" in text else []
    if family == "d1.nhap-kho-theo-giao-hang" and text:
        return ["chenh_lech", "tu_choi"] + (["tong_gia_tri_nhap"] if "tong_gia_tri_nhap" in text else [])
    return []


def validate_d1_answer(family: str, data: object, *, instruction: str = "",
                       files_dir=None, before_hashes=None, audited_empty=False) -> dict:
    """Same checks before mutation and after file readback."""
    errors: list[str] = []
    warnings: list[str] = []
    summary: dict = {}

    if family not in D1_FAMILIES:
        return {
            "valid": False,
            "errors": [f"Unknown D1 family {family!r}. Expected one of {D1_FAMILIES}"],
            "warnings": [],
            "summary": {},
        }

    required = set(answer_keys(family, instruction))
    if isinstance(data, dict) and required and set(data) != required:
        errors.append(f"Expected keys {sorted(required)}, got {sorted(data)}. Rebuild plan from original instruction.")
    if not isinstance(data, dict):
        errors.append(f"answer.json root must be a JSON object, got {type(data).__name__}")
        data = None

    if data is not None:
        if family == "d1.cap-nhat-gia-hang-loat":
            changed = data.get("da_doi_gia_ban")
            kept = data.get("giu_gia_ban")
            if not isinstance(changed, list) or not all(
                isinstance(x, str)
                and bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*\d+", x))
                and not x.upper().startswith("NCC")
                for x in changed
            ):
                errors.append("da_doi_gia_ban must be a list of store SKUs (non-empty alphanumeric ending in digits, not NCC*)")
            if not isinstance(kept, list):
                errors.append("giu_gia_ban must be a list of objects")
            else:
                kept_skus = []
                for idx, item in enumerate(kept, start=1):
                    if not isinstance(item, dict) or set(item) != {"ma_hang", "ma_ly_do"}:
                        errors.append(f"giu_gia_ban[{idx}] must have exact keys ['ma_hang', 'ma_ly_do']")
                        continue
                    if (
                        not isinstance(item["ma_hang"], str)
                        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*\d+", item["ma_hang"])
                        or item["ma_hang"].upper().startswith("NCC")
                    ):
                        errors.append(f"giu_gia_ban[{idx}].ma_hang must be a store SKU (not NCC*)")
                    if not _is_nonempty_str(item["ma_ly_do"]) or "|" in item["ma_ly_do"]:
                        errors.append(f"giu_gia_ban[{idx}].ma_ly_do must be a single non-empty code")
                    kept_skus.append(item["ma_hang"])
                if isinstance(changed, list) and all(isinstance(k, str) for k in changed + kept_skus):
                    overlap = sorted(set(changed) & set(kept_skus))
                    if overlap:
                        errors.append(f"SKUs appear in both da_doi_gia_ban and giu_gia_ban: {overlap}")
                    if len(changed) != len(set(changed)) or len(kept_skus) != len(set(kept_skus)):
                        errors.append("Duplicate SKUs found in price report")
                    summary = {"da_doi_gia_ban": len(changed), "giu_gia_ban": len(kept_skus)}

        elif family == "d1.dieu-chinh-ton-kho":
            if not required:
                allowed = {"dieu_chinh", "loai_khoi_bien_ban", "tong_gia_tri_chenh_lech"}
                if "dieu_chinh" not in data or set(data) - allowed:
                    errors.append(f"Unexpected keys for stocktake report: {sorted(data)}")
                if ("loai_khoi_bien_ban" in data) != ("tong_gia_tri_chenh_lech" in data):
                    errors.append("loai_khoi_bien_ban and tong_gia_tri_chenh_lech must appear together")

            adjs = data.get("dieu_chinh")
            if not isinstance(adjs, list):
                errors.append("dieu_chinh must be a list")
            else:
                seen_skus = set()
                for idx, item in enumerate(adjs, start=1):
                    if not isinstance(item, dict) or set(item) != {"ma_hang", "so_luong", "phan_loai"}:
                        errors.append(f"dieu_chinh[{idx}] must have exact keys ['ma_hang', 'phan_loai', 'so_luong']")
                        continue
                    if not _is_nonempty_str(item["ma_hang"]):
                        errors.append(f"dieu_chinh[{idx}].ma_hang must be non-empty string")
                    elif item["ma_hang"] in seen_skus:
                        errors.append(f"Duplicate SKU in dieu_chinh: {item['ma_hang']}")
                    else:
                        seen_skus.add(item["ma_hang"])
                    if not _is_strict_int(item["so_luong"]) or item["so_luong"] == 0:
                        errors.append(f"dieu_chinh[{idx}].so_luong must be a non-zero integer")
                    if not _is_nonempty_str(item["phan_loai"]) or "|" in item["phan_loai"]:
                        errors.append(f"dieu_chinh[{idx}].phan_loai must be a single non-empty code")

            if "loai_khoi_bien_ban" in data:
                rej = data.get("loai_khoi_bien_ban")
                if not isinstance(rej, list):
                    errors.append("loai_khoi_bien_ban must be a list")
                else:
                    seen_rows = set()
                    for idx, item in enumerate(rej, start=1):
                        if not isinstance(item, dict) or set(item) != {"dong", "ma_ly_do"}:
                            errors.append(f"loai_khoi_bien_ban[{idx}] must have exact keys ['dong', 'ma_ly_do']")
                            continue
                        if not _is_strict_int(item["dong"]) or item["dong"] <= 0:
                            errors.append(f"loai_khoi_bien_ban[{idx}].dong must be a positive integer")
                        elif item["dong"] in seen_rows:
                            errors.append(f"Duplicate loai_khoi_bien_ban.dong: {item['dong']}")
                        else:
                            seen_rows.add(item["dong"])
                        if not _is_nonempty_str(item["ma_ly_do"]) or "|" in item["ma_ly_do"]:
                            errors.append(f"loai_khoi_bien_ban[{idx}].ma_ly_do must be a single non-empty code")
            if "tong_gia_tri_chenh_lech" in data and not _is_strict_int(data["tong_gia_tri_chenh_lech"]):
                errors.append("tong_gia_tri_chenh_lech must be an integer (signed allowed, not bool)")
            summary = {
                "dieu_chinh": len(adjs) if isinstance(adjs, list) else None,
                "loai_khoi_bien_ban": len(data["loai_khoi_bien_ban"]) if isinstance(data.get("loai_khoi_bien_ban"), list) else None,
            }

        elif family == "d1.nhap-kho-theo-giao-hang":
            if not required:
                allowed = {"chenh_lech", "tu_choi", "tong_gia_tri_nhap"}
                if not {"chenh_lech", "tu_choi"}.issubset(data) or set(data) - allowed:
                    errors.append(f"Unexpected keys for delivery report: {sorted(data)}")

            disc = data.get("chenh_lech")
            rej = data.get("tu_choi")
            disc_refs: set[str] = set()
            rej_refs: set[str] = set()
            if not isinstance(disc, list):
                errors.append("chenh_lech must be a list")
            else:
                for idx, item in enumerate(disc, start=1):
                    if not isinstance(item, dict) or set(item) != {"phieu_giao", "ma_hang", "loai", "so_luong"}:
                        errors.append(f"chenh_lech[{idx}] must have exact keys ['loai', 'ma_hang', 'phieu_giao', 'so_luong']")
                        continue
                    if not all(_is_nonempty_str(item[k]) for k in ("phieu_giao", "ma_hang", "loai")):
                        errors.append(f"chenh_lech[{idx}] string fields must be non-empty")
                    elif "|" in item["loai"]:
                        errors.append(f"chenh_lech[{idx}].loai must not contain '|'")
                    if not _is_strict_int(item["so_luong"]) or item["so_luong"] <= 0:
                        errors.append(f"chenh_lech[{idx}].so_luong must be a positive integer")
                    disc_refs.add(str(item["phieu_giao"]))

            if not isinstance(rej, list):
                errors.append("tu_choi must be a list")
            else:
                for idx, item in enumerate(rej, start=1):
                    if not isinstance(item, dict) or set(item) != {"phieu_giao", "ma_ly_do"}:
                        errors.append(f"tu_choi[{idx}] must have exact keys ['ma_ly_do', 'phieu_giao']")
                        continue
                    if not _is_nonempty_str(item["phieu_giao"]) or not _is_nonempty_str(item["ma_ly_do"]):
                        errors.append(f"tu_choi[{idx}] fields must be non-empty strings")
                    elif "|" in item["ma_ly_do"]:
                        errors.append(f"tu_choi[{idx}].ma_ly_do must not contain '|'")
                    ref = str(item["phieu_giao"])
                    if ref in rej_refs:
                        errors.append(f"Duplicate rejected delivery note: {ref}")
                    rej_refs.add(ref)

            overlap = sorted(disc_refs & rej_refs)
            if overlap:
                errors.append(f"Rejected delivery notes must not appear in chenh_lech: {overlap}")
            if "tong_gia_tri_nhap" in data and (
                not _is_strict_int(data["tong_gia_tri_nhap"]) or data["tong_gia_tri_nhap"] < 0
            ):
                errors.append("tong_gia_tri_nhap must be a non-negative integer (not bool)")
            summary = {
                "chenh_lech": len(disc) if isinstance(disc, list) else None,
                "tu_choi": len(rej) if isinstance(rej, list) else None,
            }

        elif family == "d1.duyet-phieu-chi-gui":
            approved = data.get("da_duyet")
            rejected = data.get("tu_choi")
            total = data.get("tong_tien_duyet")
            if not isinstance(approved, list) or not all(
                isinstance(x, str) and re.fullmatch(r"[A-Za-z]{2,6}[-_]?\d+", x) for x in approved
            ):
                errors.append("da_duyet must be a list of voucher codes (e.g. PC-101)")
            if not isinstance(rejected, dict):
                errors.append("tu_choi must be an object mapping voucher code to reason code")
            else:
                for code, reason in rejected.items():
                    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z]{2,6}[-_]?\d+", code):
                        errors.append(f"Invalid voucher code in tu_choi: {code!r}")
                    if not _is_nonempty_str(reason) or "|" in reason:
                        errors.append(f"Invalid reason code for {code!r}: {reason!r} (must be single code without '|')")
            if isinstance(approved, list) and all(isinstance(x, str) for x in approved) and isinstance(rejected, dict):
                overlap = sorted(set(approved) & set(rejected))
                if not approved and not rejected and not audited_empty:
                    errors.append("Voucher report must cover a non-empty target roster")
                if not approved and total != 0:
                    errors.append("tong_tien_duyet must be zero when no vouchers were approved")
                if overlap:
                    errors.append(f"Vouchers appear in both da_duyet and tu_choi: {overlap}")
                if len(approved) != len(set(approved)):
                    errors.append("Duplicate voucher codes in da_duyet")
            if not _is_strict_int(total) or total < 0:
                errors.append("tong_tien_duyet must be a non-negative integer (not bool)")
            summary = {
                "da_duyet": len(approved) if isinstance(approved, list) else None,
                "tu_choi": len(rejected) if isinstance(rejected, dict) else None,
                "tong_tien_duyet": total if _is_strict_int(total) else None,
            }

    if files_dir is not None and before_hashes is not None:
        integrity = verify_files_untouched(files_dir, before_hashes)
        if not integrity["ok"]:
            errors.append(f"Input files were modified under {files_dir}: {integrity}")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }


# Optional re-export of Hybrid resolvers so callers may use either
# `d1_tools.discover_web_task(...)` or `d1_resolvers.discover_web_task(...)`.
try:
    if __package__:
        from .d1_resolvers import (  # noqa: F401
            commit_and_verify_web_task,
            discover_web_task,
            fetch_purchase_orders,
            format_discovery_summary,
            format_plan_summary,
            resolve_delivery_notes,
            resolve_price_updates,
            resolve_stocktake,
        )
    else:
        from d1_resolvers import (  # noqa: F401
            commit_and_verify_web_task,
            discover_web_task,
            fetch_purchase_orders,
            format_discovery_summary,
            format_plan_summary,
            resolve_delivery_notes,
            resolve_price_updates,
            resolve_stocktake,
        )
except ImportError:
    pass

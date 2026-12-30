"""Screenshot-only D1 voucher workflow. Visual annotations are supplied by the reader."""
from __future__ import annotations

from collections import Counter
from functools import wraps
import fcntl
import json
from pathlib import Path
import re
from time import monotonic

if __package__:
    from . import d1_tools as tools, d1_visual as visual
else:
    import d1_tools as tools
    import d1_visual as visual


FAMILY = "d1.duyet-phieu-chi-gui"
DEFAULT_WORK_DIR = "/tmp/d1_gui"
_CODE = re.compile(r"[A-Za-z]{2,6}[-_]?\d+")
_REASON = re.compile(r"[A-Z][A-Z0-9_]*")
_STATUS_CANDIDATES = {
    "approved": ("Đã duyệt", "Da duyet", "Approved"),
    "rejected": ("Từ chối", "Tu choi", "Rejected"),
    "pending": ("Chờ duyệt", "Cho duyet", "Pending"),
}
_STATUS_ALIASES = {
    "approved": "approved",
    "da duyet": "approved",
    "rejected": "rejected",
    "tu choi": "rejected",
    "pending": "pending",
    "cho duyet": "pending",
}


def _session(fn):
    @wraps(fn)
    def run(*args, work_dir=DEFAULT_WORK_DIR, **kwargs):
        root = Path(work_dir)
        root.mkdir(parents=True, exist_ok=True)
        with (root / "voucher.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return fn(*args, work_dir=root, **kwargs)
    return run


def _load(root):
    path = root / "voucher.json"
    if not path.exists():
        raise ValueError("Start with discover_gui_task()")
    return json.loads(path.read_text(encoding="utf-8"))


def _save(root, state):
    tools.write_json_checked(root / "voucher.json", state)


def _capture(gc, root, label):
    return gc.screenshot(root / f"{label}.png", with_grid=True)


def _click(point):
    return {"type": "click", "x": point[0], "y": point[1]}


def _back(gc, actions):
    return gc.act(actions, wait_after=0.2, with_grid=True)


def _target_department(instruction):
    match = re.search(r"tất cả phiếu chi của\s+\*{0,2}([^*\n]+?)\*{0,2}\s+đang chờ duyệt", instruction, re.I)
    return match[1].strip() if match else ""


@_session
def discover_gui_task(*, policy_link=None, policy_evidence=None, pages_read=None, scroll_pages=1,
                      policy_scroll=None, pdf_back=None, list_navigation=None, instruction="", work_dir=DEFAULT_WORK_DIR):
    """Capture list, open policy, or acknowledge its saved pages and return to the list.

    Supply a fresh list_navigation batch for read-only filtering/paging when needed.
    policy_link is a click point on the saved grid, not a fixed coordinate.
    """
    gc = tools.gui_client(work_dir=work_dir)
    path = work_dir / "voucher.json"
    if path.exists():
        state = _load(work_dir)
    else:
        state = dict(target={"department": _target_department(tools._original_instruction() or instruction),
                             "rows": {}},
                     pending=[], inspected={}, decided={}, committed={}, verified={},
                     pages=[], policy_read=False, list_screens=[], list_layouts=[], inflight=None,
                     audit=None, amount_evidence={})
    if policy_evidence is not None and not state["policy_read"]:
        if not state["pages"] or pages_read != len(state["pages"]):
            raise ValueError("Read and confirm every saved policy page before returning")
        gc.mark_pdf_opened(policy_evidence, pages_read=pages_read)
        result = _back(gc, pdf_back) if pdf_back else gc.close_pdf_tab()
        if not result["viewport_changed"]:
            raise RuntimeError("Policy tab did not close; inspect the screen")
        state["policy_read"] = True
        _save(work_dir, state)
    elif policy_evidence is not None and state["policy_read"] and not list_navigation and state["list_screens"]:
        idx = len(state["list_screens"]) - 1
        screen_path = state["list_screens"][idx]
        grid_path = work_dir / f"list_{idx}_grid.png"
        marked_path = work_dir / f"list_{idx}_candidates.png"
        layout_map = state["list_layouts"][idx] if idx < len(state.get("list_layouts", [])) else {}
        return {"screen": screen_path,
                "grid": str(grid_path) if grid_path.is_file() else screen_path,
                "list_index": idx,
                "marked": str(marked_path) if marked_path.is_file() else screen_path,
                "policy_links": list(state.get("policy_links", {})),
                "rows": {rid: list(cols) for rid, cols in layout_map.items()},
                "department": state["target"]["department"]}
    if policy_link is not None and not state["policy_read"]:
        if not state["pages"]:
            if isinstance(policy_link, str):
                saved = state.get("policy_links", {}).get(policy_link)
                if not saved:
                    raise ValueError("Select a policy link candidate from the latest list screenshot")
                live = _capture(gc, work_dir, "policy_live")["path"]
                box = saved["box"]
                policy_link = (_box_center(box) if (visual.crop(live, box) == visual.crop(saved["screen"], box)).all()
                               else _control_on_screen(live, saved["screen"], box, identity=True))
            result = gc.open_pdf(*policy_link, scroll_pages=scroll_pages)
            state["pages"] = result["page_paths"]
            _save(work_dir, state)
            if not result["opened_visually"]:
                return {"grid": result["grid_path"], "warnings": result["warnings"]}
        return {"policy_pages": state["pages"], "department": state["target"]["department"]}
    if state["pages"] and not state["policy_read"]:
        if policy_scroll is not None:
            action = tools._validate_gui_action(policy_scroll)
            if action["type"] != "scroll":
                raise ValueError("policy_scroll must be a scroll action on the current policy image")
            path = work_dir / f"policy_extra_{len(state['pages'])}.png"
            result = gc.act(action, wait_after=0.4, save_path=path)
            if result["viewport_changed"]:
                state["pages"].append(str(path))
                _save(work_dir, state)
        return {"policy_pages": state["pages"], "department": state["target"]["department"]}
    if list_navigation:
        if state["target"]["rows"]:
            raise ValueError("Roster is locked; use the saved navigation or recovery")
        _back(gc, list_navigation)
    idx = len(state["list_screens"])
    shot = _capture(gc, work_dir, f"list_{idx}")
    layout = _layout(work_dir, shot["path"], f"list_{idx}", listing=True)
    if state["policy_read"]:
        state["list_screens"].append(shot["path"])
        state.setdefault("list_layouts", []).append(layout["candidates"])
    else:
        links = _links(shot["path"])
        state["policy_links"] = {f"L{i}": {"screen": shot["path"], "box": box}
                                 for i, box in enumerate(links, 1)}
        if links:
            layout["marked"] = visual.annotate(layout["marked"], work_dir / "list_and_policy.png",
                                                {key: data["box"] for key, data in state["policy_links"].items()})
    _save(work_dir, state)
    return {"screen": shot["path"], "grid": shot["grid_path"], "list_index": idx,
            "marked": layout["marked"], "policy_links": list(state.get("policy_links", {})),
            "rows": {rid: list(cols) for rid, cols in layout["candidates"].items()},
            "department": state["target"]["department"]}


def _find_text(path, sample, box, *, roi=None, approximate=False):
    return visual.find(path, sample, box, roi=roi, approximate=approximate)


def _same_text(path, sample, box, dx, dy, *, minimum=0.83):
    return max(visual.similarity(path, sample, box, dx + x, dy + y)
               for x, y in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1))) >= minimum


def _links(path):
    detected = tools.detect_gui_links(path)
    h, w = visual.pixels(path).shape
    return [[max(0, x - 2), max(0, y - 2), min(w, right + 3), min(h, bottom + 3)]
            for link in detected["header_links"] + detected["table_links"]
            for x, y, right, bottom in [link["bbox"]]]


def _layout(root, path, label, *, listing=False):
    links = [] if listing else _links(path)
    layout = visual.detect_layout(path, listing=listing, links=links)
    marked = visual.annotate(path, root / f"{label}_candidates.png", layout, listing=listing)
    return {"candidates": layout, "marked": marked}


def _select(mapping, layout):
    return {key: layout[value] if isinstance(value, str) else value for key, value in mapping.items()}


def _read_actions(actions, *, name):
    """Only trusted navigation supplied from the screenshot; accept no typing or writes here."""
    if not isinstance(actions, list) or any(
        a.get("type") != "key" or tools.normalize_gui_key(a.get("keys", [])) not in
        (["alt", "Left"], ["ctrl", "w"], ["Home"], ["End"], ["Page_Up"], ["Page_Down"], ["Escape"])
        for a in actions
    ):
        raise ValueError(f"{name} must contain only navigation keys")
    return actions


def _roster(state, roster):
    department = roster["department"].strip()
    if not department or (state["target"]["department"] and
                          tools._norm_key(department) != tools._norm_key(state["target"]["department"])):
        raise ValueError("Roster department disagrees with the original task")
    rows = roster["rows"]
    if roster.get("complete") is not True:
        raise ValueError("Inspect every list page and supply all visible pending target vouchers")
    page_counts = roster.get("page_counts")
    default_index = len(state["list_screens"]) - 1 if state["list_screens"] else 0
    actual_counts = Counter(row.get("list_index", default_index) for row in rows)
    if page_counts is not None and (
        not isinstance(page_counts, list) or len(page_counts) != len(state["list_screens"])
        or any(type(n) is not int or n < 0 or actual_counts[i] != n for i, n in enumerate(page_counts))
    ):
        raise ValueError("Roster counts and annotations disagree")
    codes = [row["code"] for row in rows]
    if any(not _CODE.fullmatch(code) for code in codes) or len({c.casefold() for c in codes}) != len(codes):
        raise ValueError("Roster has invalid or duplicate voucher codes")
    target = {}
    links_cache: dict[str, list[list[int]]] = {}
    for entry in rows:
        row = dict(entry)
        code = row["code"]
        if row.get("status", "pending") != "pending" or tools._norm_key(row.get("department", department)) != tools._norm_key(department):
            raise ValueError(f"{code} is outside the target pending department")
        index = row.get("list_index", default_index)
        row["list_index"] = index
        if type(index) is not int or not 0 <= index < len(state["list_screens"]):
            last_page = max(0, len(state["list_screens"]) - 1)
            raise ValueError(
                f"{code}: invalid list screenshot index {index!r} "
                f"(list_index is the screenshot PAGE index 0..{last_page}, NOT the row number; "
                "use list_index=0 for all rows on list_0.png)"
            )
        sample = state["list_screens"][index]
        if "row_id" in row:
            available = state["list_layouts"][index]
            if row["row_id"] not in available:
                raise ValueError(
                    f"{code}: unknown row_id {row['row_id']!r}; "
                    f"available rows on list_index={index}: {list(available)}"
                )
            layout = available[row["row_id"]]
            row = {**row, **_select({**roster.get("columns", {}), **row.get("columns", {})}, layout)}
        for key in ("code_box", "department_box", "pending_box"):
            visual.template(sample, row[key])
        reference = next(iter(state["target"]["rows"].values()), None) or next(iter(target.values()), None)
        if reference:
            for key in ("department_box", "pending_box"):
                x, y, right, bottom = row[key]
                if not visual.find(sample, reference["sample"], reference[key],
                                   roi=(x - 6, y - 6, right + 6, bottom + 6),
                                   expand=False, approximate=True):
                    raise ValueError(f"{code}: {key} does not match the learned pending target row")
        if "link_box" in row:
            link_box = row["link_box"]
        else:
            code_box = row["code_box"]
            if sample not in links_cache:
                links_cache[sample] = _links(sample)
            sample_links = links_cache[sample]
            code_is_link = any(
                code_box[0] < b[2] and b[0] < code_box[2] and code_box[1] < b[3] and b[1] < code_box[3]
                for b in sample_links
            )
            link_box = code_box
            if not code_is_link:
                code_cy = (code_box[1] + code_box[3]) / 2
                same_row = [
                    b for b in sample_links
                    if abs(((b[1] + b[3]) / 2) - code_cy) <= 18 and abs(b[1] - code_box[1]) <= 20
                ]
                for cand in sorted(same_row, key=lambda b: b[2], reverse=True):
                    try:
                        visual.template(sample, cand)
                    except ValueError:
                        continue
                    row["link_box"] = cand
                    link_box = cand
                    break
        visual.template(sample, link_box)
        row["click"] = center = row.get("click", [(link_box[0] + link_box[2]) // 2, (link_box[1] + link_box[3]) // 2])
        if (len(center) != 2 or any(type(n) is not int for n in center)
                or not link_box[0] <= center[0] < link_box[2] or not link_box[1] <= center[1] < link_box[3]):
            raise ValueError(f"{code}: click must be inside the annotated detail link")
        y = row["code_box"][1]
        if any(abs(top - y) > 20 for top in (row["department_box"][1], row["pending_box"][1], link_box[1])):
            raise ValueError(f"{code}: annotations must describe one visible row")
        if not _find_text(sample, sample, row["code_box"]):
            raise ValueError(f"{code}: annotate the entire unique voucher code")
        target[code] = {**row, "sample": sample}
    if len({(row["sample"], tuple(row["code_box"])) for row in target.values()}) != len(target):
        raise ValueError("A screenshot code box cannot identify two vouchers")
    return {"department": department, "rows": target}


def _locate_row(path, row, *, require_pending=True):
    box = row["code_box"]
    height, _ = visual.pixels(path).shape
    pos = _find_text(path, row["sample"], box, roi=(box[0] - 32, 0, box[2] + 32, height))
    if pos is None:
        return None
    dx, dy = pos[0] - box[0], pos[1] - box[1]
    if not _same_text(path, row["sample"], row["department_box"], dx, dy):
        return None
    if require_pending and not _same_text(path, row["sample"], row["pending_box"], dx, dy):
        return None
    if "link_box" in row and not _same_text(path, row["sample"], row["link_box"], dx, dy):
        return None
    x, y = row["click"]
    return [x + dx, y + dy]


def _locate(gc, path, row, navigation, deadline):
    point = _locate_row(path, row)
    for action in navigation:
        if point is not None or monotonic() >= deadline:
            break
        path = gc.act(action, wait_after=0.18, with_grid=True)["screenshot_path"]
        point = _locate_row(path, row)
    return path, point


def _sheets(root, paths, name):
    if not paths:
        return []
    per_sheet, cols = (4, 2) if len(paths) >= 4 else (2, 1)
    return [item["sheet_path"] for item in tools.build_image_zoom_sheets(
        paths, root, prefix=name, items_per_sheet=per_sheet, cols=cols)]


@_session
def collect_voucher_evidence(roster=None, *, back_actions=None, seek_actions=None, regions=None,
                             audit_actions=None,
                             work_dir=DEFAULT_WORK_DIR):
    """Lock the annotated pending roster, open target rows, and batch the evidence screenshots."""
    state = _load(work_dir)
    gc = tools.gui_client(work_dir=work_dir)
    if not state["policy_read"]:
        if state["pages"]:
            raise ValueError(
                f"Policy PDF not confirmed yet. Do NOT call g.mark_pdf_opened(); "
                f"call g.discover_gui_task(policy_evidence='<short policy quote>', pages_read={len(state['pages'])}) first."
            )
        raise ValueError("Confirm policy with discover_gui_task before collecting evidence")
    gc.require_pdf_opened()
    if roster is not None:
        if roster.get("audit_id") is not None:
            audit = state.get("audit")
            if not audit or audit["id"] != roster["audit_id"] or not audit["found"] or state["inflight"]:
                raise ValueError("Adding vouchers requires fresh audit evidence of pending targets")
            source = {**state, "list_screens": [page["screen"] for page in audit["pages"]],
                      "list_layouts": [page["candidates"] for page in audit["pages"]]}
            additional = _roster(source, roster)
            known = state["target"]["rows"]
            if not additional["rows"] or {c.casefold() for c in known} & {
                c.casefold() for c in additional["rows"]
            }:
                raise ValueError("Audit recovery can only add new vouchers; check any known pending voucher separately")
            known.update(additional["rows"])
            state["audit"] = None
        else:
            target = _roster(state, roster)
            if state["target"]["rows"] and state["target"] != target:
                raise ValueError("Cannot change the locked target roster")
            state["target"] = target
        state["pending"] = [code for code in state["target"]["rows"] if code not in state["verified"]]
    if roster is None and not state.get("roster_registered"):
        raise ValueError("Provide a complete screenshot-annotated roster")
    if roster is not None:
        state["roster_registered"] = True
    # Browser back is the default. These are read-only keys, with no fixed coordinates.
    if back_actions is not None or "back" not in state:
        state["back"] = _read_actions(back_actions or [{"type": "key", "keys": ["alt", "Left"]}], name="back_actions")
    if seek_actions is not None or "seek" not in state:
        state["seek"] = _read_actions(seek_actions or [], name="seek_actions")
        if len(state["seek"]) > 8:
            raise ValueError("Use at most eight seeking keys per voucher")
    if audit_actions is not None:
        state["audit_actions"] = _read_actions(audit_actions, name="audit_actions")
        for action in state["audit_actions"]:
            if tools.normalize_gui_key(action["keys"]) not in (["Home"], ["End"], ["Page_Up"], ["Page_Down"]):
                raise ValueError("Audit batch navigation only accepts list scrolling keys")
        if len(state["audit_actions"]) > 12:
            raise ValueError("Use at most 12 audit navigation actions per pass")
    _save(work_dir, state)
    screen = _capture(gc, work_dir, "collect_current")
    path = screen["path"]
    deadline = monotonic() + 30
    for code, row in state["target"]["rows"].items():
        if code in state["inspected"]:
            continue
        if monotonic() >= deadline:
            return {"resume_collection": True, "inspected": list(state["inspected"])}
        path, point = _locate(gc, path, row, state["seek"], deadline)
        if point is None:
            return {"missing_row": code, "screen": path, "inspected": list(state["inspected"])}
        detail = gc.act(_click(point), wait_after=0.24, with_grid=True, save_path=work_dir / f"{code}_detail.png")
        if not detail["viewport_changed"]:
            return {"missing_detail": code, "grid": detail["grid_path"]}
        if _locate_row(detail["screenshot_path"], row) is not None:
            return {
                "missing_detail": code,
                "reason": "Click stayed on the list view; supply link_box for the clickable detail link/button column on this row",
                "grid": detail["grid_path"],
            }
        crops = gc.crop_voucher_regions(detail["screenshot_path"], regions=regions or {
            "amount": (0.04, 0.10, 0.96, 0.52),
            "signatures_and_seal": (0.04, 0.44, 0.96, 0.96),
        }, prefix=code, scale=1.35)
        layout = _layout(work_dir, detail["screenshot_path"], code)
        path = _back(gc, state["back"])["screenshot_path"]
        state["inspected"][code] = {"screen": detail["screenshot_path"], "grid": detail["grid_path"],
                                     **layout, "crops": {name: item["path"] for name, item in crops.items()}}
        _save(work_dir, state)
    evidence = {code: item for code, item in state["inspected"].items() if code not in state["committed"]}
    return {"contact_sheets": _sheets(work_dir, [item["marked"] for item in evidence.values()], "details"),
            "crops": {code: item["crops"] for code, item in evidence.items()}}


def _control_on_screen(path, sample, box, *, identity=False):
    # Match the label rather than the fill and prefer its learned location.
    if path == sample and not identity:
        visual.template(path, box)
        return _box_center(box)
    roi = None if identity else (box[0] - 32, box[1] - 32, box[2] + 32, box[3] + 32)
    pos = _find_text(path, sample, box, roi=roi, approximate=not identity)
    if pos is None:
        raise ValueError(f"Control or identity anchor missing or ambiguous: {box}")
    return pos[0] + (box[2] - box[0]) // 2, pos[1] + (box[3] - box[1]) // 2


def _amount_challenge(root, state, phase, code, path, box, readings):
    import hashlib

    pixels = visual.crop(path, box)
    digest = hashlib.sha256(code.encode() + pixels.tobytes()).hexdigest()[:16]
    key = f"{phase}-{digest}"
    entry = state.setdefault("amount_evidence", {}).get(key)
    if entry is None:
        output = visual.amount_crop(path, box, root / f"{key}.png")
        entry = {"image": output, "code": code, "phase": phase, "box": box}
        state["amount_evidence"][key] = entry
        return None, (key, output)
    if key not in readings:
        return None, (key, entry["image"])
    if entry["code"] != code or entry["box"] != box:
        raise ValueError("Amount evidence must correspond to the requested voucher and crop")
    return tools.parse_vnd_int(readings[key]), None


def _amount_requests(root, requests):
    return {"amount_ids": [key for key, _ in requests],
            "amount_sheets": _sheets(root, [image for _, image in requests], "amounts")}


def _view_box(path, sample, box, *, identity=False):
    if path == sample:
        return box
    # Prefer the same field when multiple labels show the same amount or department.
    roi = (box[0] - 24, box[1] - 24, box[2] + 24, box[3] + 24)
    pos = visual.find(path, sample, box, roi=roi, approximate=not identity)
    if pos is None:
        raise ValueError(f"Could not locate the {'identity' if identity else 'field'} in the fresh screenshot")
    return [*pos, pos[0] + box[2] - box[0], pos[1] + box[3] - box[1]]


def _same_amount_image(path, box, sample, prior_box):
    before, _ = visual.ink(visual.crop(sample, prior_box))
    after, _ = visual.ink(visual.crop(path, box))
    return before.shape == after.shape and (before == after).all()


def verify_voucher_amount(path, box):
    """Read the amount from a raw screenshot crop, or return None if visually uncertain."""
    return visual.read_amount(path, box, tools.parse_vnd_int)


def verify_voucher_status(path, box, *, pending_sample=None, pending_box=None, learned_templates=None):
    """Verify approved/rejected/pending status independently from the raw screenshot."""
    reject_tpl = [("pending", pending_sample, pending_box)] if (pending_sample and pending_box) else ()
    return visual.match_text_candidates(
        path,
        box,
        _STATUS_CANDIDATES,
        reject_templates=reject_tpl,
        learned_templates=learned_templates,
        max_error=0.20,
        strong_reject_error=0.28,
        min_margin=0.028,
    )


def verify_voucher_reason(path, box, reason_codes, *, learned_templates=None):
    """Verify a rejection reason strictly within the policy ``reason_codes`` set."""
    codes = [c for c in (reason_codes or []) if isinstance(c, str) and c.strip()]
    if not codes:
        return {"status": "uncertain", "value": None, "reason": "no_reason_codes", "source": "uncertain"}
    return visual.match_text_candidates(
        path,
        box,
        {code: (code,) for code in codes},
        learned_templates=learned_templates,
        max_error=0.17,
        strong_reject_error=0.24,
        min_margin=0.030,
    )


def _normalize_status_reading(raw):
    if not isinstance(raw, str):
        return ""
    return _STATUS_ALIASES.get(tools._norm_key(raw), "")


def _field_challenge(root, state, kind, code, path, box, readings):
    import hashlib

    pixels = visual.crop(path, box)
    digest = hashlib.sha256(f"{kind}:{code}:".encode() + pixels.tobytes()).hexdigest()[:16]
    key = f"{kind}-{digest}"
    entry = state.setdefault("field_evidence", {}).get(key)
    if entry is None:
        output = visual.text_crop(path, box, root / f"{key}.png")
        entry = {"image": output, "code": code, "kind": kind, "box": box}
        state["field_evidence"][key] = entry
        return None, (key, kind, output)
    if key not in readings:
        return None, (key, kind, entry["image"])
    if entry["code"] != code or entry["kind"] != kind or entry["box"] != box:
        raise ValueError("Field evidence must correspond to the requested voucher, kind, and crop")
    return str(readings[key] or "").strip(), None


def _field_requests(root, requests):
    return {
        "field_ids": [key for key, _, _ in requests],
        "field_kinds": {key: kind for key, kind, _ in requests},
        "field_sheets": _sheets(root, [image for _, _, image in requests], "fields"),
    }


def _record_mismatch(root, state, code, field, expected, observed, screenshot, *, source, detail=None):
    info = {
        "code": code,
        "field": field,
        "expected": expected,
        "observed": observed,
        "source": source,
        "evidence": str(screenshot),
    }
    if detail:
        info["detail"] = detail
    state.setdefault("mismatches", {})[code] = info
    state.pop("field_readback", None)
    _save(root, state)
    return {
        "ok": False,
        "error": "readback_mismatch",
        "mismatch": info,
        "evidence": str(screenshot),
    }


def _confirm_shared_layout(item, shared, reference, decision):
    """Reuse shared candidate IDs only when their geometry agrees across details."""
    anchor = item["identity_box"]
    manual = set(item.get("fields", {}))
    for key in shared.keys() - manual:
        if key not in item or not isinstance(shared[key], str):
            continue
        box = item[key]
        label = f"{decision}:{key}" if key == "submit_box" else key
        cache_key = f"{label}:{shared[key]}"
        relative = [box[0] - anchor[0], box[1] - anchor[1]]
        previous = reference.setdefault(cache_key, relative)
        if abs(relative[0] - previous[0]) > 26 or abs(relative[1] - previous[1]) > 12:
            raise ValueError(f"{item['code']}: layout moved for {key}; choose its current candidate ID")


@_session
def resolve_vouchers(decisions, *, reason_codes, layout_fields=None, amount_readings=None,
                     work_dir=DEFAULT_WORK_DIR):
    """Check decisions and independently read amounts before allowing desktop writes."""
    state = _load(work_dir)
    roster = state["target"]["rows"]
    expected = set(roster) - set(state["committed"])
    if (not state.get("roster_registered") or set(roster) != set(state["inspected"])
            or not isinstance(decisions, list) or not all(isinstance(d, dict) for d in decisions)
            or Counter(d.get("code") for d in decisions) != Counter(expected)):
        raise ValueError("Decisions must cover every inspected, uncommitted target voucher once")
    if not isinstance(reason_codes, (list, tuple)) or any(
        not isinstance(code, str) or not _REASON.fullmatch(code) for code in reason_codes
    ):
        raise ValueError("Supply single rejection codes read from the policy")
    plan = {code: state["decided"][code] for code in state["committed"]}
    requests = []
    layout_fields = layout_fields or {}
    reference = dict(state.get("confirmed_layout", {}))
    for entry in decisions:
        code = entry["code"]
        inspected = state["inspected"][code]
        decision = entry["decision"]
        shared = {key: val for key, val in layout_fields.items()
                  if key != "reject_box" and (decision == "reject" or key != "reason_box")}
        if decision == "reject" and "reject_box" in layout_fields:
            shared["submit_box"] = layout_fields["reject_box"]
        try:
            item = {**_select({**shared, **entry.get("fields", {})}, inspected["candidates"]), **entry}
        except KeyError as exc:
            raise ValueError(f"{code}: candidate IDs changed, select fields on its current contact sheet") from exc
        amount = tools.parse_vnd_int(item["amount"]) if "amount" in item else None
        reason = item.get("reason", "")
        dept = state["target"]["department"]
        if (tools._norm_key(item.get("department", dept)) != tools._norm_key(dept)
                or item.get("status", "pending") != "pending" or decision not in ("approve", "reject")
                or (decision == "reject" and reason not in reason_codes) or (decision == "approve" and reason)):
            raise ValueError(f"{code}: check department, pending status, decision and policy reason")
        sample = inspected["screen"]
        for key in ("identity_box", "department_box", "pending_box", "amount_box", "submit_box"):
            if key not in item:
                raise ValueError(f"{code}: select {key} from candidate IDs or provide its box")
            _control_on_screen(sample, sample, item[key], identity=key == "identity_box")
        if len({tuple(item[key]) for key in ("identity_box", "department_box", "pending_box",
                                             "amount_box", "submit_box")}) != 5:
            raise ValueError(f"{code}: identify separate fields on the detail screenshot")
        _confirm_shared_layout(item, {k: v for k, v in shared.items() if k not in entry}, reference, decision)
        if decision == "reject":
            _control_on_screen(sample, sample, item["reason_box"])
            if "reason_offset" in item and (not isinstance(item["reason_offset"], list)
                    or len(item["reason_offset"]) != 2 or any(type(n) is not int for n in item["reason_offset"])):
                raise ValueError(f"{code}: reason_offset must be [dx,dy] from the label to the input")
        actual = verify_voucher_amount(sample, item["amount_box"])
        source = "digit_templates"
        if actual is None:
            source = "blind_crop"
            actual, request = _amount_challenge(work_dir, state, "before", code, sample, item["amount_box"],
                                                amount_readings or {})
            if request:
                requests.append(request)
                continue
        if actual <= 0 or (amount is not None and amount != actual):
            raise ValueError(f"{code}: decision amount disagrees with independent screenshot evidence")
        plan[code] = {**item, "amount": actual, "amount_source": source, "reason": reason}
    if requests:
        _save(work_dir, state)
        return _amount_requests(work_dir, requests)
    if state["inflight"] and state["decided"] != plan:
        raise ValueError("Decision plan is locked during an unresolved write")
    state["decided"] = plan
    state["reason_codes"] = list(reason_codes)
    state["confirmed_layout"] = reference
    _save(work_dir, state)
    return {"ok": True, "decided": len(plan)}

def _record_result(result, root, state, code):
    import shutil

    source = result.get("screenshot_path") or result["path"]
    path = root / f"{code}_result.png"
    shutil.copyfile(source, path)
    tools.overlay_coord_grid(path, path.with_name(f"{code}_result_grid.png"))
    state["committed"][code] = str(path)
    state.setdefault("result_layouts", {})[code] = _layout(root, path, f"{code}_result")
    state["audit"] = None
    state["inflight"] = None
    _save(root, state)


def _submit(gc, root, state, code, path):
    decision = state["decided"][code]
    sample = state["inspected"][code]["screen"]
    identity = _view_box(path, sample, decision["identity_box"], identity=True)
    shift_x = identity[0] - decision["identity_box"][0]
    shift_y = identity[1] - decision["identity_box"][1]
    for key in ("department_box", "pending_box"):
        if not _same_text(path, sample, decision[key], shift_x, shift_y):
            raise ValueError(f"{code}: live {key} does not match the inspected voucher")
    try:
        amount_box = _view_box(path, sample, decision["amount_box"])
    except ValueError as exc:
        raise ValueError(f"{code}: amount anchor changed on the live voucher") from exc
    actual_amount = verify_voucher_amount(path, amount_box)
    if actual_amount != decision["amount"] and (actual_amount is not None
            or not _same_amount_image(path, amount_box, sample, decision["amount_box"])):
        raise ValueError(f"{code}: live amount differs from verified evidence")
    point = _control_on_screen(path, sample, decision["submit_box"])
    actions = []
    if decision["decision"] == "reject":
        x, y = _control_on_screen(path, sample, decision["reason_box"])
        dx, dy = decision.get("reason_offset", [0, 0])
        actions.extend([_click((x + dx, y + dy)), {"type": "type", "text": decision["reason"]}])
    # Persist before the first potentially mutating click. A timeout is an ambiguous write.
    state["inflight"] = code
    state["audit"] = None
    _save(root, state)
    result = gc.act([*actions, _click(point)], with_grid=True, wait_after=0.28)
    if not result["viewport_changed"]:
        raise RuntimeError(f"{code}: no visible save result; inspect recovery screenshot before retry")
    return result


def _apply_readback(root, state, readback, amount_readings=None, field_readings=None):
    if not isinstance(readback, list) or not all(isinstance(item, dict) for item in readback):
        raise ValueError("Readback must be a list of visible voucher results")
    evidence, seen, amount_reqs, field_reqs = {}, set(), [], []
    policy_reasons = state.get("reason_codes") or []
    for entry in readback:
        code = entry["code"]
        if code in seen or code not in state["committed"]:
            raise ValueError(f"Unexpected or duplicate readback for {code}")
        seen.add(code)
        decision = state["decided"][code]
        expected_status = "approved" if decision["decision"] == "approve" else "rejected"
        dept = state["target"]["department"]
        if (entry.get("status") != expected_status or entry.get("reason", "") != decision["reason"]
                or tools._norm_key(entry.get("department", dept)) != tools._norm_key(dept)
                or ("amount" in entry and tools.parse_vnd_int(entry["amount"]) != decision["amount"])):
            raise ValueError(f"{code}: saved status, reason, department or amount disagrees with plan")
        screenshot = state["committed"][code]
        sample = state["inspected"][code]["screen"]
        layout = state.get("result_layouts", {}).get(code, {}).get("candidates", {})
        item = {**_select(entry.get("fields", {}), layout), **entry}
        for name in ("identity_box", "department_box", "amount_box"):
            located = _view_box(screenshot, sample, decision[name], identity=name == "identity_box")
            if name in item:
                supplied = item[name]
                # Regions may have different margins, but must contain the located field.
                if not all(abs(a - b) <= 5 for a, b in zip(supplied, located)):
                    raise ValueError(f"{code}: result {name} does not match the inspected voucher")
            item[name] = located
        for key in ("status_box", "reason_box") if expected_status == "rejected" else ("status_box",):
            if key not in item:
                raise ValueError(f"{code}: mark {key} on the saved result screenshot")
            _control_on_screen(screenshot, screenshot, item[key])
        fields = [tuple(value) for key, value in item.items() if key.endswith("_box")]
        if len(set(fields)) != len(fields):
            raise ValueError(f"{code}: mark separate regions for the result fields")

        # Independent visual verification of status (live pending anchor + candidate templates).
        status_check = verify_voucher_status(
            screenshot,
            item["status_box"],
            pending_sample=sample,
            pending_box=decision["pending_box"],
        )
        status_source = status_check.get("source", "visual_templates")
        if status_check["status"] == "matched":
            if status_check["value"] != expected_status:
                return None, [], _record_mismatch(
                    root, state, code, "status", expected_status, status_check["value"],
                    screenshot, source=status_source, detail=status_check,
                )
        elif status_check["status"] == "unknown":
            return None, [], _record_mismatch(
                root, state, code, "status", expected_status, "UNKNOWN",
                screenshot, source=status_source, detail=status_check,
            )
        else:
            raw_reading, req = _field_challenge(
                root, state, "status", code, screenshot, item["status_box"], field_readings or {}
            )
            if req:
                field_reqs.append(req)
                continue
            observed = _normalize_status_reading(raw_reading)
            if observed != expected_status:
                return None, [], _record_mismatch(
                    root, state, code, "status", expected_status, observed or (raw_reading or "UNKNOWN"),
                    screenshot, source="blind_crop", detail=status_check,
                )
            expected_score = visual.score_expected_candidate(
                screenshot, item["status_box"], _STATUS_CANDIDATES[expected_status]
            )
            if expected_score["contradicted"]:
                return None, [], _record_mismatch(
                    root, state, code, "status", expected_status, "UNKNOWN",
                    screenshot, source="blind_crop_contradicted", detail=expected_score,
                )
            status_source = "blind_crop"

        # Independent visual verification of rejection reason against finite policy reason_codes.
        reason_source = None
        if expected_status == "rejected":
            allowed_codes = policy_reasons or [decision["reason"]]
            reason_check = verify_voucher_reason(screenshot, item["reason_box"], allowed_codes)
            reason_source = reason_check.get("source", "visual_templates")
            if reason_check["status"] == "matched":
                if reason_check["value"] != decision["reason"]:
                    return None, [], _record_mismatch(
                        root, state, code, "reason", decision["reason"], reason_check["value"],
                        screenshot, source=reason_source, detail=reason_check,
                    )
            elif reason_check["status"] == "unknown":
                return None, [], _record_mismatch(
                    root, state, code, "reason", decision["reason"], "UNKNOWN",
                    screenshot, source=reason_source, detail=reason_check,
                )
            else:
                raw_reading, req = _field_challenge(
                    root, state, "reason", code, screenshot, item["reason_box"], field_readings or {}
                )
                if req:
                    field_reqs.append(req)
                    continue
                if raw_reading != decision["reason"] or raw_reading not in allowed_codes:
                    return None, [], _record_mismatch(
                        root, state, code, "reason", decision["reason"], raw_reading or "UNKNOWN",
                        screenshot, source="blind_crop", detail=reason_check,
                    )
                expected_score = visual.score_expected_candidate(
                    screenshot, item["reason_box"], (decision["reason"],)
                )
                if expected_score["contradicted"]:
                    return None, [], _record_mismatch(
                        root, state, code, "reason", decision["reason"], "UNKNOWN",
                        screenshot, source="blind_crop_contradicted", detail=expected_score,
                    )
                reason_source = "blind_crop"

        amount_box = item["amount_box"]
        actual = verify_voucher_amount(screenshot, amount_box)
        source = "digit_templates"
        if actual is None:
            if not _same_amount_image(screenshot, amount_box, sample, decision["amount_box"]):
                return None, [], _record_mismatch(
                    root, state, code, "amount", decision["amount"], "GLYPH_CHANGED",
                    screenshot, source="glyph_compare",
                )
            if decision["amount_source"] == "digit_templates":
                actual, source = decision["amount"], "verified_glyphs"
            else:
                actual, request = _amount_challenge(root, state, "after", code, screenshot, amount_box,
                                                    amount_readings or {})
                source = "blind_crop_and_glyphs"
                if request:
                    amount_reqs.append(request)
                    continue
        if actual != decision["amount"]:
            raise ValueError(f"{code}: saved amount disagrees with independent screenshot evidence")
        verified_entry = {
            **item,
            "amount": actual,
            "amount_source": source,
            "status_source": status_source,
        }
        if reason_source is not None:
            verified_entry["reason_source"] = reason_source
        evidence[code] = verified_entry
        if "mismatches" in state:
            state["mismatches"].pop(code, None)

    state["verified"].update(evidence)
    state["pending"] = [code for code in state["target"]["rows"] if code not in state["verified"]]
    pending_entries = [item for item in readback if item["code"] not in evidence]
    if amount_reqs:
        state["amount_readback"] = pending_entries
    else:
        state.pop("amount_readback", None)
    if field_reqs:
        state["field_readback"] = pending_entries
    else:
        state.pop("field_readback", None)
    _save(root, state)
    return amount_reqs, field_reqs, None


def _box_center(box):
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


def _detect_footer_pager(path, visible_rows):
    gray = visual.pixels(path)
    if visible_rows:
        bottom = max(box[3] for row in visible_rows for box in row)
    else:
        bottom = int(gray.shape[0] * 0.80)
    footer = gray[min(bottom + 10, gray.shape[0]):]
    return bool(footer.size and visual.ink(footer)[0].sum() > 120)


def _audit_page(path, state, layout):
    """Pair repeated pending and department glyphs anywhere in the screenshot."""
    rows = state["target"]["rows"]
    if not rows:
        has_pager = _detect_footer_pager(path, [])
        return [], False, has_pager
    ref = next(iter(rows.values()))
    sample = ref["sample"]
    dept_box, pending_box = ref["department_box"], ref["pending_box"]
    offset = pending_box[0] - dept_box[0]
    dy = pending_box[1] - dept_box[1]
    departments = visual.matches(path, sample, dept_box, approximate=True)
    pending = visual.matches(path, sample, pending_box, approximate=True)
    flagged = [(x, y) for _, x, y in departments if any(
        abs(px - x - offset) <= max(17, abs(offset) // 6) and abs(py - y - dy) <= 8
        for _, px, py in pending
    )]
    known = []
    for code, row in rows.items():
        pos = _find_text(path, row["sample"], row["code_box"])
        if pos is not None and _locate_row(path, row, require_pending=False):
            known.append((code, pos))
    if not layout:
        return flagged, False, _detect_footer_pager(path, [])
    row_ref = rows[known[0][0]] if known else ref
    shift = (known[0][1][0] - row_ref["code_box"][0]) if known else 0
    columns = [row_ref[key][0] + shift for key in ("code_box", "department_box", "pending_box")]
    visible_rows = []
    for fields in layout.values():
        if not all(any(abs(box[0] - x) <= 14 for box in fields.values()) for x in columns):
            continue
        boxes = [min(fields.values(), key=lambda box: abs(box[0] - x)) for x in columns]
        visible_rows.append(boxes)
    has_pager = _detect_footer_pager(path, visible_rows)
    if not known or not departments or not visible_rows:
        return flagged, False, has_pager
    for _, x, y in departments:
        if not any(abs(y - pos[1]) <= 11 for _, pos in known):
            return flagged, False, has_pager
    for _, department, status in visible_rows:
        dept_similarity = visual.similarity(path, sample, dept_box, department[0] - dept_box[0],
                                            department[1] - dept_box[1])
        status_similarity = visual.similarity(path, sample, pending_box, status[0] - pending_box[0],
                                              status[1] - pending_box[1])
        if 0.56 <= dept_similarity < 0.83 or (dept_similarity >= 0.83 and status_similarity >= 0.60):
            return flagged, False, has_pager
    if has_pager:
        return flagged, False, True
    return flagged, True, False


def _same_view(before, after):
    import numpy as np

    a, b = visual.pixels(before), visual.pixels(after)
    return a.shape == b.shape and np.count_nonzero(np.abs(a.astype(np.int16) - b) > 32) <= 120


def _audit_passes(audit):
    return bool(
        audit
        and audit.get("pages")
        and not audit.get("pending_detected")
        and not audit.get("found")
        and not audit.get("navigation_interrupted")
        and audit.get("reached_end")
        and audit.get("all_known_pages_visited")
        and not audit.get("has_unresolved_pager")
        and not audit.get("unresolved_views")
    )


def _audit_coverage(audit):
    return {
        "reached_end": bool(audit.get("reached_end")),
        "all_known_pages_visited": bool(audit.get("all_known_pages_visited")),
        "has_unresolved_pager": bool(audit.get("has_unresolved_pager")),
        "navigation_interrupted": bool(audit.get("navigation_interrupted")),
        "unresolved_views": list(audit.get("unresolved_views", [])),
        "pending_detected": bool(audit.get("pending_detected") or audit.get("found")),
    }


def _audit_output(audit):
    result = {
        "audit_id": audit["id"],
        "audit_screens": [page["marked"] for page in audit["pages"]],
        "coverage": _audit_coverage(audit),
    }
    if audit.get("pending_detected") or audit.get("found"):
        result["pending_detected"] = True
    if audit.get("has_unresolved_pager"):
        result["has_unresolved_pager"] = True
    if audit.get("navigation_interrupted"):
        result["resume_audit"] = True
    return result


def _audit(root, state, *, retry=False, next_page=None, deadline_sec=22):
    gc = tools.gui_client(work_dir=root)
    previous = state.get("audit")
    resuming = bool(previous and previous.get("navigation_interrupted") and next_page is None and not retry)
    if previous and next_page is None and not retry and not resuming:
        return previous
    if next_page is not None and (not previous or not previous["pages"]):
        raise ValueError("Capture an audit screenshot before navigating to another list page")
    serial = state.get("audit_serial", 0) + 1
    state["audit_serial"] = serial
    current = _capture(gc, root, f"audit_{serial}_current")["path"]
    pages = [dict(p) for p in previous["pages"]] if (next_page is not None or resuming) else []
    reached_end = False
    navigation_interrupted = False
    next_page_noop = False
    if next_page is not None:
        # Bind the pager click to visible text outside the voucher rows on the
        # latest annotated view. Never replay a row/voucher action during audit.
        prior = pages[-1]
        box = next_page["box"]
        visual.template(prior["screen"], box)
        if any(abs(_box_center(fields[next(iter(fields))])[1] - _box_center(box)[1]) <= 15
               for fields in prior["candidates"].values()):
            raise ValueError("Pager anchor must be outside the voucher rows")
        if not _same_view(current, prior["screen"]):
            raise ValueError("Pager screenshot is stale; capture the current list before clicking")
        pos = _control_on_screen(current, prior["screen"], box, identity=True)
        gc.act(_click(pos), wait_after=0.20, with_grid=False)
        pages[-1]["pager_resolved"] = True
        after_click = _capture(gc, root, f"audit_{serial}_after_next")["path"]
        if _same_view(after_click, prior["screen"]):
            next_page_noop = True
            reached_end = True
            pages[-1]["has_pager"] = False
    elif not resuming:
        if state["committed"]:
            last = next(reversed(state["committed"]))
            decision = state["decided"][last]
            sample = state["inspected"][last]["screen"]
            is_list = any(_locate_row(current, row, require_pending=False)
                          for row in state["target"]["rows"].values())
            if not is_list and _find_text(current, sample, decision["identity_box"]):
                _back(gc, state["back"])
        _back(gc, [{"type": "key", "keys": ["Home"]}])
    paths = []
    if not next_page_noop:
        started = _capture(gc, root, f"audit_{serial}_0")["path"]
        paths = [started]
        nav = state.get("audit_actions") or [{"type": "key", "keys": ["Page_Down"]}] * 7
        deadline = monotonic() + max(0.0, float(deadline_sec))
        for idx, key in enumerate(nav, 1):
            if monotonic() >= deadline:
                navigation_interrupted = True
                break
            result = gc.act(key, wait_after=0.13, with_grid=False, save_path=root / f"audit_{serial}_{idx}.png")
            path = result["screenshot_path"]
            if all(not _same_view(path, seen) for seen in paths):
                paths.append(path)
            elif "audit_actions" not in state:
                reached_end = True
                break
            elif idx == len(nav):
                reached_end = True
        else:
            if not navigation_interrupted and "audit_actions" not in state:
                navigation_interrupted = True
    for path in paths:
        if any(_same_view(path, page["screen"]) for page in pages):
            continue
        layout = _layout(root, path, Path(path).stem, listing=True)
        flags, comparable, has_pager = _audit_page(path, state, layout["candidates"])
        pages.append({
            "screen": path,
            **layout,
            "found": bool(flags),
            "comparable": comparable,
            "has_pager": has_pager,
            "pager_resolved": False,
            "confirmed": False,
        })
    has_unresolved_pager = any(page.get("has_pager") and not page.get("pager_resolved") for page in pages)
    if has_unresolved_pager and not next_page_noop:
        # Unchanged Page_Down cannot prove end-of-list while a pager control remains.
        reached_end = False
    found = any(page["found"] for page in pages)
    unresolved_views = [i for i, page in enumerate(pages) if not page["comparable"] and not page.get("confirmed")]
    all_known_pages_visited = (
        len(pages) >= len(state.get("list_screens", []))
        and not has_unresolved_pager
        and not navigation_interrupted
    )
    audit = {
        "id": f"A{serial}",
        "pages": pages,
        "found": found,
        "pending_detected": found,
        "reached_end": reached_end,
        "all_known_pages_visited": all_known_pages_visited,
        "has_unresolved_pager": has_unresolved_pager,
        "navigation_interrupted": navigation_interrupted,
        "unresolved_views": unresolved_views,
    }
    audit["pass"] = _audit_passes(audit)
    state["audit"] = audit
    _save(root, state)
    return audit


def _apply_audit(root, state, readback):
    audit = state.get("audit")
    if not audit or readback.get("audit_id") != audit["id"]:
        raise ValueError("Audit readback must refer to the fresh audit images")
    pages = readback.get("pages", [])
    if (Counter(p.get("page") for p in pages) != Counter(range(len(audit["pages"])))
            or any(not isinstance(page.get("pending"), list) for page in pages)):
        raise ValueError("Read every audit image independently and list its visible target pending vouchers")
    if any(page["pending"] for page in pages):
        audit["found"] = True
        audit["pending_detected"] = True
        audit["pass"] = False
    else:
        for page in audit["pages"]:
            page["confirmed"] = True
        audit["unresolved_views"] = []
        # Never allow complete=True to override incomplete navigation, unresolved pager,
        # unvisited pages, or detected pending vouchers.
        audit["pass"] = _audit_passes(audit)
    _save(root, state)
    return audit


@_session
def audit_pending_vouchers(*, readback=None, refresh=False, next_page=None, deadline_sec=22, work_dir=DEFAULT_WORK_DIR):
    """Audit fresh list pages. Supply a pager text box only for independent page navigation."""
    state = _load(work_dir)
    if state["inflight"]:
        raise ValueError("Recover the in-flight voucher before starting the list audit")
    if readback is not None:
        audit = _apply_audit(work_dir, state, readback)
    else:
        audit = _audit(work_dir, state, retry=refresh, next_page=next_page, deadline_sec=deadline_sec)
    return {"audit_complete": True} if audit["pass"] else _audit_output(audit)


@_session
def commit_and_verify_vouchers(*, readback=None, recovery=None, verify_only=False,
                               audit_readback=None, amount_readings=None, field_readings=None,
                               answer_path="/app/output/answer.json", work_dir=DEFAULT_WORK_DIR):
    """Write anchored vouchers, reconcile fresh list pages, and validate the observed report."""
    started = monotonic()
    state = _load(work_dir)
    if not state["decided"] and state["target"]["rows"]:
        raise ValueError("Resolve and validate all vouchers before commit")
    if not state.get("roster_registered"):
        raise ValueError("Register the roster before final audit")
    code = state["inflight"]
    if recovery is not None and not code:
        code = recovery.get("code")
        if code not in state["committed"] or code in state["verified"]:
            raise ValueError("Recovery requires an attempted, unverified voucher")
    if code:
        gc = tools.gui_client(work_dir=work_dir)
        shot = _capture(gc, work_dir, "recovery")
        if recovery is None:
            return {"recovery_code": code, "grid": shot["grid_path"]}
        if (recovery.get("code") != code
                or tools._norm_key(recovery.get("department", "")) != tools._norm_key(state["target"]["department"])):
            raise ValueError("Recovery must identify the in-flight voucher and department")
        if recovery.get("status") == "confirmation":
            if verify_only:
                raise ValueError("verify_only cannot click a confirmation control")
            # The reader labels the visible code and confirmation control on this exact viewport.
            decision = state["decided"][code]
            sample = state["inspected"][code]["screen"]
            _control_on_screen(shot["path"], sample, decision["identity_box"])
            _control_on_screen(shot["path"], shot["path"], recovery["identity_box"])
            button = _control_on_screen(shot["path"], shot["path"], recovery["confirm_box"])
            if recovery["identity_box"] == recovery["confirm_box"]:
                raise ValueError("Mark the voucher identity and the confirm control separately")
            state["inflight"] = code
            _save(work_dir, state)
            result = gc.act(_click(button), wait_after=0.28, with_grid=True)
            if not result["viewport_changed"]:
                return {"recovery_code": code, "grid": result["grid_path"]}
            _record_result(result, work_dir, state, code)
            # Returning to the list is a separate verified navigation when a dialog was used.
            return {"recovered": code, "result": state["committed"][code], "grid": result["grid_path"]}
        if recovery.get("status") == "pending":
            if _locate_row(shot["path"], state["target"]["rows"][code]) is None:
                raise ValueError("Return to the pending list and recheck the original row before retry")
            state["inflight"] = None
            state["committed"].pop(code, None)
            _save(work_dir, state)
        else:
            decision = state["decided"][code]
            expected = "approved" if decision["decision"] == "approve" else "rejected"
            if recovery.get("status") != expected or recovery.get("reason", "") != decision["reason"]:
                raise ValueError("Recovery must show the exact planned saved result")
            sample = state["inspected"][code]["screen"]
            _view_box(shot["path"], sample, decision["identity_box"], identity=True)
            _view_box(shot["path"], sample, decision["department_box"])
            if _find_text(shot["path"], sample, decision["pending_box"]):
                raise ValueError("Recovery screenshot still shows the pending status")
            _record_result(shot, work_dir, state, code)
    if readback is None and amount_readings:
        readback = state.get("amount_readback")
    if readback is None and field_readings:
        readback = state.get("field_readback")
    if readback is not None:
        amount_reqs, field_reqs, mismatch = _apply_readback(
            work_dir, state, readback, amount_readings, field_readings
        )
        if mismatch is not None:
            return mismatch
        if amount_reqs or field_reqs:
            output = {}
            if amount_reqs:
                output.update(_amount_requests(work_dir, amount_reqs))
            if field_reqs:
                output.update(_field_requests(work_dir, field_reqs))
            return output
    if state.get("mismatches"):
        return {
            "ok": False,
            "error": "readback_mismatch",
            "mismatches": state["mismatches"],
        }
    remaining = [code for code in state["decided"] if code not in state["committed"]]
    if remaining and not verify_only:
        gc = tools.gui_client(work_dir=work_dir)
        gc.require_pdf_opened()
        path = _capture(gc, work_dir, "commit_current")["path"]
        if state["committed"]:
            last = next(reversed(state["committed"]))
            previous = state["decided"][last]
            if _find_text(path, state["inspected"][last]["screen"], previous["identity_box"]):
                path = _back(gc, state["back"])["screenshot_path"]
        deadline = monotonic() + 28
        for code in remaining:
            if monotonic() >= deadline:
                return {"resume_commit": True, "committed": list(state["committed"])}
            row = state["target"]["rows"][code]
            path, point = _locate(gc, path, row, state["seek"], deadline)
            if point is None:
                return {"missing_pending_row": code, "screen": path, "committed": list(state["committed"])}
            detail = gc.act(_click(point), wait_after=0.24, with_grid=True)
            try:
                result = _submit(gc, work_dir, state, code, detail["screenshot_path"])
            except (ValueError, RuntimeError) as exc:
                return {"check": str(exc), "code": code, "grid": detail["grid_path"]}
            path = result["screenshot_path"]
            sample = state["inspected"][code]["screen"]
            decision = state["decided"][code]
            row_visible = _locate_row(path, row, require_pending=False)
            if row_visible and not _locate_row(path, row):
                # Reopen the saved voucher read-only to capture a result including the reason/amount.
                result = gc.act(_click(row_visible), wait_after=0.24, with_grid=True)
                path = result["screenshot_path"]
            if (not all(_find_text(path, sample, decision[key])
                        for key in ("identity_box", "department_box", "amount_box"))
                    or _find_text(path, sample, decision["pending_box"])
                    or _find_text(path, sample, decision["submit_box"])):
                return {"recovery_code": code, "grid": result["grid_path"]}
            _record_result(result, work_dir, state, code)
            if any(c not in state["committed"] for c in remaining):
                path = _back(gc, state["back"])["screenshot_path"]
    if audit_readback is not None:
        audit = _apply_audit(work_dir, state, audit_readback)
    remaining = set(state["target"]["rows"]) - set(state["committed"])
    if audit_readback is None:
        audit = None
    if not remaining and audit_readback is None:
        if state.get("audit") is None and monotonic() - started > 27:
            return {"resume_audit": True, "pending_verification": state["pending"]}
        audit = _audit(work_dir, state)
    if state["pending"] or not audit or not audit["pass"]:
        paths = [state["result_layouts"][code]["marked"]
                 for code in state["pending"] if code in state["committed"]]
        output = {"pending_verification": state["pending"], "result_sheets": _sheets(work_dir, paths, "results")}
        if audit and not audit["pass"]:
            output.update(_audit_output(audit))
        return output
    approved = {code: item["amount"] for code, item in state["verified"].items()
                if item["status"] == "approved"}
    rejected = {code: item["reason"] for code, item in state["verified"].items() if item["status"] == "rejected"}
    empty = not state["target"]["rows"]
    report = tools.voucher_report(approved, rejected, target_codes=state["target"]["rows"], audited_empty=empty)
    tools.write_json_checked(answer_path, report)
    check = tools.validate_d1_output(FAMILY, answer_path, audited_empty=empty)
    if not check["valid"]:
        raise RuntimeError(check["errors"])
    return {"ok": True, "verified": len(state["verified"]), "total": report["tong_tien_duyet"]}


# ---------------------------------------------------------------------------
# Fast container helpers for Vision-JSON runner (d1_gui_runner.py)
# ---------------------------------------------------------------------------

def _make_gui_client(work_dir, base_url=None, token_file=None):
    kwargs = {"work_dir": work_dir}
    if base_url:
        kwargs["base_url"] = base_url
    if token_file:
        kwargs["token_file"] = token_file
    return tools.gui_client(**kwargs)


def _normalize_runner_actions(actions):
    normalized = []
    for raw in actions:
        action = dict(raw)
        if action.get("type") == "key" and "keys" not in action and "key" in action:
            action["keys"] = tools.normalize_gui_key(action.pop("key"))
        normalized.append(action)
    return normalized


def _detect_doc_red_ink(image_path):
    """Count stroke-like red ink pixels inside a cropped voucher attachment image."""
    import numpy as np
    from PIL import Image

    with Image.open(image_path) as img:
        arr = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w = arr.shape[:2]
    y0, y1 = int(h * 0.05), max(int(h * 0.05) + 1, int(h * 0.95))
    x0, x1 = int(w * 0.05), max(int(w * 0.05) + 1, int(w * 0.95))
    inner = arr[y0:y1, x0:x1]
    r = inner[:, :, 0]
    g = inner[:, :, 1]
    b = inner[:, :, 2]
    mask = (r > 145) & (g < 105) & (b < 105) & ((r - np.maximum(g, b)) > 45)
    # Exclude solid-filled red buttons using a sliding 20x20 density filter (> 0.72)
    # dilated across the button perimeter so grid-misaligned edges are also removed.
    win = 20
    mh, mw = mask.shape
    if mh >= win and mw >= win:
        integral = np.pad(mask.astype(np.int32), ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)
        win_sums = (
            integral[win:, win:]
            - integral[:-win, win:]
            - integral[win:, :-win]
            + integral[:-win, :-win]
        )
        solid_starts = win_sums > int(win * win * 0.72)
        if solid_starts.any():
            # Mark every pixel covered by any solid 20x20 window plus a 10px edge margin.
            diff = np.zeros((mh + 1, mw + 1), dtype=np.int32)
            ys, xs = np.nonzero(solid_starts)
            y_lo = np.maximum(0, ys - 10)
            y_hi = np.minimum(mh, ys + win + 10)
            x_lo = np.maximum(0, xs - 10)
            x_hi = np.minimum(mw, xs + win + 10)
            np.add.at(diff, (y_lo, x_lo), 1)
            np.add.at(diff, (y_lo, x_hi), -1)
            np.add.at(diff, (y_hi, x_lo), -1)
            np.add.at(diff, (y_hi, x_hi), 1)
            solid_cover = diff.cumsum(axis=0).cumsum(axis=1)[:mh, :mw] > 0
            mask = mask & ~solid_cover
    # Chromium subpixel fringes around black text are typically only one pixel wide.
    # Require neighboring red pixels and suppress long straight frame edges.
    mask[mask.sum(axis=1) > mw * .45, :] = False
    mask[:, mask.sum(axis=0) > mh * .45] = False
    padded = np.pad(mask, 1)
    neighbors = sum(padded[y:y+mh, x:x+mw].astype(np.uint8) for y in range(3) for x in range(3))
    mask &= neighbors >= 5
    red_ink_px = int(mask.sum())
    if red_ink_px >= 250:
        stamp_like = True
    elif red_ink_px < 25:
        stamp_like = False
    else:
        stamp_like = None
    return {"red_ink_px": red_ink_px, "stamp_like": stamp_like}


def _has_browser_chrome(image_path):
    """Detect whether a 1280x720 screenshot includes a Chromium toolbar/address bar."""
    import numpy as np
    from PIL import Image

    with Image.open(image_path) as img:
        arr = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w = arr.shape[:2]
    if h < 200 or w < 800:
        return False
    top_px = arr[10, 10]
    side_px = arr[400, 10]
    differs_from_edge = (
        not np.array_equal(top_px, side_px)
        or abs(int(top_px.mean()) - int(side_px.mean())) > 5
    )
    addr_light = float(arr[50:74, 220:min(1000, w)].mean()) > 190.0
    sep_max = max(
        float(np.abs(arr[y, 50:min(1230, w)] - arr[y - 1, 50:min(1230, w)]).mean())
        for y in range(75, 92)
    )
    return bool(differs_from_edge and addr_light and sep_max > 8.0)


def _dedupe_table_row_links(items):
    """Collapse multi-column blue cells in repeating table rows down to the leftmost cell."""
    if not items:
        return []
    indexed = []
    for idx, item in enumerate(items):
        x0, y0, x1, y1 = item["bbox"]
        cy = (int(y0) + int(y1)) / 2.0
        indexed.append((idx, int(x0), cy, item))

    # Cluster items with cy >= 150 into horizontal rows (|cy - row_cy| <= 10).
    rows = []
    for entry in sorted((e for e in indexed if e[2] >= 150.0), key=lambda e: e[2]):
        _, _, cy, _ = entry
        for row in rows:
            if abs(cy - row["cy"]) <= 10.0:
                row["entries"].append(entry)
                row["cy"] = sum(e[2] for e in row["entries"]) / len(row["entries"])
                break
        else:
            rows.append({"cy": cy, "entries": [entry]})

    if len(rows) < 2:
        return list(items)

    left_xs = [min(row["entries"], key=lambda e: e[1])[1] for row in rows]
    # Any leftmost x0 appearing across >= 2 distinct rows within +-25px marks a repeating table column.
    repeating_cols = []
    for x in left_xs:
        if sum(1 for other in left_xs if abs(other - x) <= 25) >= 2:
            if not any(abs(c - x) <= 25 for c in repeating_cols):
                repeating_cols.append(x)

    if not repeating_cols:
        return list(items)

    drop_indices = set()
    for row in rows:
        leftmost = min(row["entries"], key=lambda e: e[1])
        if any(abs(leftmost[1] - col_x) <= 25 for col_x in repeating_cols):
            for idx, _, _, _ in row["entries"]:
                if idx != leftmost[0]:
                    drop_indices.add(idx)

    return [item for idx, item in enumerate(items) if idx not in drop_indices]


def _annotate_screen(
    raw_path,
    out_path,
    *,
    with_grid=True,
    with_links=True,
    with_controls=False,
    dedupe_rows=False,
    max_links=30,
):
    links_map = {}
    boxes_for_draw = {}
    chrome = (with_links or with_controls) and _has_browser_chrome(raw_path)
    if with_links:
        scan_limit = max(max_links, 90 if dedupe_rows else max_links)
        detected = tools.detect_gui_links(raw_path, max_links=scan_limit)
        h, w = visual.pixels(raw_path).shape
        all_links = list(detected["header_links"]) + list(detected["table_links"])
        if chrome:
            all_links = [
                item for item in all_links
                if (int(item["bbox"][1]) + int(item["bbox"][3])) / 2.0 >= 86.0
            ]
        if dedupe_rows:
            all_links = _dedupe_table_row_links(all_links)
        all_links = all_links[:max_links]
        for i, item in enumerate(all_links, 1):
            x0, y0, x1, y1 = item["bbox"]
            box = [max(0, int(x0) - 2), max(0, int(y0) - 2), min(w, int(x1) + 3), min(h, int(y1) + 3)]
            key = f"L{i}"
            boxes_for_draw[key] = box
            links_map[key] = [(box[0] + box[2]) // 2, (box[1] + box[3]) // 2]
    if with_controls:
        controls = visual.detect_form_controls(raw_path)
        for key, box in controls.items():
            if chrome and (box[1] + box[3]) / 2 < 86:
                continue
            boxes_for_draw[key] = box
            links_map[key] = [(box[0] + box[2]) // 2, (box[1] + box[3]) // 2]
    src_for_links = str(raw_path)
    if with_grid:
        tools.overlay_coord_grid(raw_path, out_path, step=100)
        src_for_links = str(out_path)
    if boxes_for_draw:
        visual.annotate(src_for_links, out_path, boxes_for_draw, listing=False)
    elif not with_grid:
        Path(out_path).write_bytes(Path(raw_path).read_bytes())
    return str(out_path), links_map


def _table_rows(path):
    """Find the repeating underlined voucher column and its seven cell boundaries."""
    from PIL import Image
    import numpy as np

    with Image.open(path) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.int16)
    r, g, b = rgb.transpose(2, 0, 1)
    blue = (b > 120) & (b - r > 28) & (b - g > 36)
    gray = rgb.mean(axis=2)
    rows = []
    for y in range(101, min(len(blue) - 7, 689)):
        for m in re.finditer(rb"\x01{45,75}", blue[y, :450].tobytes()):
            x, end = m.span()
            if blue[y - 1:y + 2:2, x:end].mean() > .15:
                continue
            # Ignore input borders by looking for lines continuing beyond the cell.
            band = gray[y-17:y+7]
            separators = np.where((band < 232).sum(axis=0) >= 22)[0]
            edges = []
            for col in separators:
                if col > end and (not edges or col - edges[-1] >= 40):
                    edges.append(int(col))
            if len(edges) < 6 or edges[0]-end > 45 or edges[4] < 620:
                continue
            rows.append((int((x+end)//2), y-5, edges))
    return gray, blue, rows


def _roster_panel(path, annotated, links):
    """Keep navigation at original coordinates. Present each row once with an unambiguous ID."""
    from PIL import Image, ImageDraw, ImageFont

    gray, _, rows = _table_rows(path)
    if len(rows) < 2:
        return
    with Image.open(path) as original, Image.open(annotated) as marked:
        width, height = original.size
        header = rows[0][1] - 12
        footer = rows[-1][1] + 12
        panel = Image.new("RGB", (width, header + 50*len(rows) + height-footer), "white")
        panel.paste(marked.crop((0, 0, width, header)))
        panel.paste(marked.crop((0, footer, width, height)), (0, header+50*len(rows)))
        draw = ImageDraw.Draw(panel)
        font = ImageFont.load_default(size=24)
        for idx, (x, y, cols) in enumerate(rows, 1):
            key = f"R{idx}"
            links[key] = [x, y]
            top = header + (idx-1)*50
            draw.rectangle((0, top, 82, top+47), fill="#143d62")
            draw.text((8, top+9), key, font=font, fill="white")
            # Code, department, amount, status. No grid lines or labels across text.
            for left, right, target in [(max(0, x-36), cols[0], 90),
                                        (cols[0]+1, cols[1], 292),
                                        (cols[2]+1, cols[3], 795),
                                        (cols[4]+1, cols[5], 1050)]:
                cell = original.crop((left, y-11, right, y+11))
                panel.paste(cell.resize((cell.width*2, 44)), (target, top+2))
            draw.line((83, top+48, width, top+48), fill="#aab8cb")
        panel.save(annotated)
    return _table_key(gray, rows)


def _table_key(gray, rows):
    """Ignore browser animation while retaining scroll position and voucher identity."""
    import hashlib

    key = hashlib.sha256()
    for x, y, edges in rows:
        key.update(f"{x},{y}:".encode())
        key.update((gray[y-10:y+9, max(0, x-35):edges[5]] < 155).tobytes())
    return key.hexdigest()


def _status_ink(gray, row, offset=0):
    _, y, edges = row
    y += offset
    return gray[y-7:y+7, edges[4]+5:edges[4]+46] < 155


def _pager_links(blue, last):
    """Small underlined page numbers below the final voucher, left to right."""
    x, y, _ = last
    links = []
    for line in range(y+18, min(len(blue), 690)):
        for m in re.finditer(rb"\x01{7,22}", blue[line, :x+300].tobytes()):
            start, end = m.span()
            if start < x-50 or blue[line-11:line-1, start:end].sum() < 12:
                continue
            if not blue[line+1, start:end].any():
                center = (start + end) // 2
                if not any(abs(center - prev[0]) < 6 for prev in links):
                    links.append([center, line-5])
    return sorted(links)


def scan_pending_pages(sample, point, *, work_dir, base_url=None, token_file=None):
    """Compare status glyphs to a confirmed pending row. Never mutate a voucher here."""
    import numpy as np

    gray, _, rows = _table_rows(sample)
    source = next((r for r in rows if abs(r[0]-point[0]) < 35 and abs(r[1]-point[1]) < 9), None)
    if not source:
        return {"complete": False}
    status = _status_ink(gray, source)
    if status.shape != (14, 41) or status.sum() < 12:
        return {"complete": False}
    # In compact select cells only a few ink pixels distinguish CD from DD.
    # Use a tighter tolerance than with full status words and colored badges.
    tolerance = .12 if source[2][5] - source[2][4] <= 72 else .38
    # Compare the department separately: the same status may occur in other teams.
    def dept(img, row, shift):
        _, y, cols = row
        return img[y-7+shift:y+7+shift, cols[0]+5:cols[0]+123] < 155

    target = dept(gray, source, 0)
    if target.sum() < 20:
        return {"complete": False}
    root = Path(work_dir)
    gc = _make_gui_client(root, base_url=base_url, token_file=token_file)
    path = root / "audit_start.png"
    gc.screenshot(path, with_grid=False)
    page, scanned = 0, 0
    visited = set()
    previous_scroll = None
    for turn in range(32):
        gray, blue, rows = _table_rows(path)
        if not rows:
            return {"complete": False, "scanned": scanned}
        key = _table_key(gray, rows)
        at_bottom = key == previous_scroll
        if key in visited and not at_bottom:
            return {"complete": False, "scanned": scanned, "navigation_cycle": True}
        visited.add(key)
        if not at_bottom:
            scanned += len(rows)
        for row in rows:
            if any(np.count_nonzero(status ^ _status_ink(gray, row, dy)) < status.sum() * tolerance
                   and np.count_nonzero(target ^ dept(gray, row, dy)) < target.sum() * .40
                   for dy in (0, -1, 1, -2, 2)):
                return {"complete": False, "pending": list(row[:2]), "scanned": scanned}
        if not at_bottom:
            path = root / f"audit_scroll_{turn}.png"
            result = gc.act({"type": "key", "keys": ["Page_Down"]}, wait_after=.32,
                            save_path=path, with_grid=False)
            if result["viewport_changed"]:
                previous_scroll = key
                continue
        previous_scroll = None
        links = _pager_links(blue, rows[-1])
        if page >= len(links):
            return {"complete": True, "pages": page+1, "scanned": scanned}
        x, y = links[page]
        path = root / f"audit_page_{page+2}.png"
        result = gc.act({"type": "click", "x": x, "y": y}, wait_after=.35,
                        save_path=path, with_grid=False)
        if not result["viewport_changed"]:
            return {"complete": False, "scanned": scanned}
        page += 1
    return {"complete": False, "scanned": scanned, "navigation_cycle": True}


def _return_link(path):
    """Resolve a thin blue breadcrumb underline, not the whole breadcrumb text."""
    from PIL import Image
    import numpy as np

    with Image.open(path) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.int16)
    r, g, b = rgb.transpose(2, 0, 1)
    blue = (b > 120) & (b - r > 28) & (b - g > 36)
    points = []
    for y in range(90, min(len(blue) - 1, 290)):
        for line in re.finditer(rb"\x01{35,100}", blue[y].tobytes()):
            x, end = line.span()
            if x >= rgb.shape[1] // 2 or blue[y - 1:y + 2:2, x:end].mean() > .15:
                continue
            points.append([(x + end) // 2, y - 5])
    return points[0] if len(points) == 1 else None


def _unchanged_row(path, previous, point):
    """Reuse the old click only if both the code and its neighboring cells are unchanged."""
    from PIL import Image
    import numpy as np

    x, y = point
    if y < 90 or y > 680:
        return False
    box = (max(0, x - 34), y - 9, min(1280, x + 420), y + 9)
    with Image.open(previous) as old, Image.open(path) as new:
        before = np.asarray(old.crop(box).convert("L")) < 170
        after = np.asarray(new.crop(box).convert("L")) < 170
    return bool(before[:, :60].sum() > 35 and np.array_equal(before, after))


def prepare_gui_screen(
    actions=None,
    *,
    label="screen",
    with_links=True,
    with_controls=False,
    with_grid=True,
    dedupe_rows=False,
    check_scroll=False,
    zoom_doc=False,
    compare_to=None,
    row_reference=None,
    read_selection=False,
    wait_after=0.3,
    max_links=30,
    work_dir="/tmp/d1_gui_v",
    base_url=None,
    token_file=None,
):
    """Capture a desktop screenshot (optionally after GUI actions), overlay grid/links/controls, and crop doc zoom."""
    root = Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    safe_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(label))
    gc = _make_gui_client(root, base_url=base_url, token_file=token_file)
    raw_path = root / f"{safe_label}.png"
    if actions:
        res = gc.act(_normalize_runner_actions(actions), wait_after=wait_after, with_grid=False, save_path=raw_path)
        viewport_changed = bool(res.get("viewport_changed"))
    else:
        gc.screenshot(raw_path, with_grid=False)
        viewport_changed = True
    same_view = None
    if compare_to:
        refs = [compare_to] if isinstance(compare_to, (str, Path)) else list(compare_to)
        existing = [r for r in refs if r and Path(r).is_file()]
        if existing:
            same_view = any(
                not bool(
                    tools.compare_images(
                        ref,
                        raw_path,
                        viewport_box=(0, 92, 1280, 685),
                        min_changed_px=12000,
                        min_changed_ratio=0.015,
                    )["viewport_changed"]
                )
                for ref in existing
            )
    ann_path, links_map = _annotate_screen(
        raw_path,
        root / f"{safe_label}_ann.png",
        with_grid=with_grid,
        with_links=with_links,
        with_controls=with_controls,
        dedupe_rows=dedupe_rows,
        max_links=max_links,
    )
    table_key = _roster_panel(raw_path, ann_path, links_map) if dedupe_rows and with_links else None
    scrolled = False
    bottom_path = None
    bottom_annotated = None
    bottom_links = {}
    doc_source = raw_path
    if check_scroll:
        bottom_raw = root / f"{safe_label}_bottom.png"
        s_res = gc.act({"type": "key", "keys": ["End"]}, wait_after=0.25, with_grid=False, save_path=bottom_raw)
        if s_res.get("viewport_changed"):
            scrolled = True
            bottom_path = str(bottom_raw)
            bottom_annotated, bottom_links = _annotate_screen(
                bottom_raw,
                root / f"{safe_label}_bottom_ann.png",
                with_grid=with_grid,
                with_links=with_links,
                with_controls=with_controls,
                dedupe_rows=dedupe_rows,
                max_links=max_links,
            )
            doc_source = bottom_raw
        else:
            bottom_raw.unlink(missing_ok=True)
    selection = None
    if read_selection:
        from PIL import Image
        controls = bottom_links or links_map
        fields = [(x, y) for key, (x, y) in controls.items() if key.startswith("K") and 100 < y < 680]
        if fields:
            y = max(y for _, y in fields)
            selection = str(root / f"{safe_label}_selection.png")
            with Image.open(doc_source) as im:
                # Exclude the legend below the selected status to avoid reading CD as the value.
                box = im.crop((0, y-54, min(im.width, max(x for x, _ in fields)+200), y+17))
                box.resize((box.width*2, box.height*2)).save(selection)
    doc_zoom = None
    doc_red_ink = None
    if zoom_doc:
        crops = gc.crop_voucher_regions(
            doc_source,
            regions={"doc": (0.05, 0.36, 0.96, 0.96)},
            scale=1.4,
            prefix=safe_label,
        )
        doc_zoom = crops["doc"]["path"]
        doc_red_ink = _detect_doc_red_ink(doc_zoom)
    return {
        "path": str(raw_path),
        "annotated": ann_path,
        "selection": selection,
        "table_key": table_key,
        "row_unchanged": bool(row_reference and _unchanged_row(raw_path, *row_reference)),
        "return_link": _return_link(raw_path) if with_controls else None,
        "sha256": tools._file_sha256(raw_path),
        "viewport_changed": viewport_changed,
        "same_view": same_view,
        "links": links_map,
        "scrolled": scrolled,
        "bottom_path": bottom_path,
        "bottom_annotated": bottom_annotated,
        "bottom_links": bottom_links,
        "doc_zoom": doc_zoom,
        "doc_red_ink": doc_red_ink,
    }


def open_policy_pdf_pages(
    point,
    *,
    scroll_pages=1,
    work_dir="/tmp/d1_gui_v",
    base_url=None,
    token_file=None,
):
    """Click a policy PDF link, capture scrolled pages, and close/return to the list view."""
    root = Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    gc = _make_gui_client(root, base_url=base_url, token_file=token_file)
    res = gc.open_pdf(int(point[0]), int(point[1]), scroll_pages=scroll_pages)
    if res.get("opened_visually"):
        closed = gc.close_pdf_tab(with_grid=False)
        if not closed.get("viewport_changed"):
            gc.act({"type": "key", "keys": ["alt", "Left"]}, wait_after=0.3, with_grid=False)
    return {
        "opened_visually": bool(res.get("opened_visually")),
        "page_paths": list(res.get("page_paths") or []),
        "warnings": list(res.get("warnings") or []),
    }


def finalize_gui_report(
    done_map,
    *,
    answer_path="/app/output/answer.json",
    instruction="",
    work_dir="/tmp/d1_gui_v",
):
    """Write and validate /app/output/answer.json from verified voucher outcomes."""
    approved = {}
    rejected = {}
    for code, entry in done_map.items():
        if entry["decision"] == "approve":
            approved[code] = int(entry["amount"])
        elif entry["decision"] == "reject":
            rejected[code] = str(entry["reason"])
        else:
            raise ValueError(f"Invalid decision for {code}: {entry['decision']!r}")
    empty = not done_map
    report = tools.voucher_report(approved, rejected, target_codes=done_map.keys(), audited_empty=empty)
    tools.write_json_checked(answer_path, report)
    check = tools.validate_d1_output(
        FAMILY,
        answer_path,
        instruction=instruction or tools._original_instruction(),
        audited_empty=empty,
    )
    if not check["valid"]:
        raise RuntimeError(f"GUI output validation failed: {check['errors']}")
    print("D1 GUI verified")
    return {"ok": True, "report": report}

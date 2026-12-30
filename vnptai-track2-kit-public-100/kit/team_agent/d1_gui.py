"""Screenshot-only D1 voucher workflow. Visual annotations are supplied by the reader."""
from __future__ import annotations

from collections import Counter
from functools import wraps
import fcntl
import json
from pathlib import Path
import re

if __package__:
    from . import d1_tools as tools
else:
    import d1_tools as tools


FAMILY = "d1.duyet-phieu-chi-gui"
DEFAULT_WORK_DIR = "/tmp/d1_gui"
_CODE = re.compile(r"[A-Za-z]{2,6}[-_]?\d+")
_REASON = re.compile(r"[A-Z][A-Z0-9_]*")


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
                     pages=[], policy_read=False, list_screens=[], inflight=None)
    if policy_evidence is not None and not state["policy_read"]:
        if not state["pages"] or pages_read != len(state["pages"]):
            raise ValueError("Read and confirm every saved policy page before returning")
        gc.mark_pdf_opened(policy_evidence, pages_read=pages_read)
        result = _back(gc, pdf_back) if pdf_back else gc.close_pdf_tab()
        if not result["viewport_changed"]:
            raise RuntimeError("Policy tab did not close; inspect the screen")
        state["policy_read"] = True
        _save(work_dir, state)
    if policy_link is not None and not state["policy_read"]:
        if not state["pages"]:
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
    if state["policy_read"]:
        state["list_screens"].append(shot["path"])
    _save(work_dir, state)
    return {"screen": shot["path"], "grid": shot["grid_path"], "list_index": idx,
            "department": state["target"]["department"]}


def _crop_box(path, box):
    from PIL import Image

    with Image.open(path) as im:
        if (not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box)
                or not 0 <= box[0] < box[2] <= im.width or not 0 <= box[1] < box[3] <= im.height):
            raise ValueError(f"Invalid screenshot box {box}")
        return im.convert("L").crop(box)


def _text_mask(im, *, light=False):
    import numpy as np

    gray = np.asarray(im, dtype=np.uint8)
    return gray > 195 if light else gray < 170


def _find_text(path, sample, box, *, x_range=None):
    """Find a unique, exact glyph mask from a screenshot, allowing row reordering."""
    import numpy as np
    from PIL import Image

    crop = _crop_box(sample, box)
    light = _text_mask(crop).mean() > 0.55
    template = _text_mask(crop, light=light)
    height, width = template.shape
    ys, xs = np.nonzero(template)
    if len(ys) < 12 or width < 5 or height < 5:
        raise ValueError(f"Text box {box} does not contain a usable visual anchor")
    with Image.open(path) as im:
        screen = _text_mask(im.convert("L"), light=light)
    low, high = (0, screen.shape[1]) if x_range is None else x_range
    low, high = max(0, low), min(screen.shape[1], high)
    if high - low < width or screen.shape[0] < height:
        return None
    candidates = np.ones((screen.shape[0] - height + 1, high - low - width + 1), dtype=bool)
    for idx in np.linspace(0, len(ys) - 1, min(24, len(ys)), dtype=int):
        y, x = int(ys[idx]), int(xs[idx])
        candidates &= screen[y:y + candidates.shape[0], low + x:low + x + candidates.shape[1]]
    positions = [(int(x) + low, int(y)) for y, x in zip(*np.nonzero(candidates))
                 if np.array_equal(screen[y:y + height, x + low:x + low + width], template)]
    return positions[0] if len(positions) == 1 else None


def _same_text(path, sample, box, dx, dy):
    shift = [box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy]
    try:
        return (_text_mask(_crop_box(sample, box)) == _text_mask(_crop_box(path, shift))).all()
    except ValueError:
        return False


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
    if roster.get("complete") is not True or not rows:
        raise ValueError("Inspect every list page and supply all visible pending target vouchers")
    page_counts = roster.get("page_counts")
    actual_counts = Counter(row["list_index"] for row in rows)
    if (not isinstance(page_counts, list) or len(page_counts) != len(state["list_screens"])
            or any(type(n) is not int or n < 0 or actual_counts[i] != n for i, n in enumerate(page_counts))):
        raise ValueError("Read target pending counts from each captured page before annotating individual rows")
    codes = [row["code"] for row in rows]
    if any(not _CODE.fullmatch(code) for code in codes) or len({c.casefold() for c in codes}) != len(codes):
        raise ValueError("Roster has invalid or duplicate voucher codes")
    target = {}
    for row in rows:
        code = row["code"]
        if row["status"] != "pending" or tools._norm_key(row["department"]) != tools._norm_key(department):
            raise ValueError(f"{code} is outside the target pending department")
        index = row["list_index"]
        if type(index) is not int or not 0 <= index < len(state["list_screens"]):
            raise ValueError(f"{code}: invalid list screenshot index")
        sample = state["list_screens"][index]
        for key in ("code_box", "department_box", "pending_box"):
            if _text_mask(_crop_box(sample, row[key])).sum() < 12:
                raise ValueError(f"{code}: {key} must cover visible text")
        link_box = row.get("link_box", row["code_box"])
        if _text_mask(_crop_box(sample, link_box)).sum() < 12:
            raise ValueError(f"{code}: mark the visible detail link text")
        center = row["click"]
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
    pos = _find_text(path, row["sample"], box, x_range=(box[0] - 8, box[2] + 8))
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


def _locate(gc, path, row, navigation):
    point = _locate_row(path, row)
    for action in navigation:
        if point is not None:
            break
        path = gc.act(action, wait_after=0.18, with_grid=True)["screenshot_path"]
        point = _locate_row(path, row)
    return path, point


def _sheets(root, paths, name):
    return [item["sheet_path"] for item in tools.build_image_zoom_sheets(
        paths, root, prefix=name, items_per_sheet=2, cols=1)]


@_session
def collect_voucher_evidence(roster=None, *, back_actions=None, seek_actions=None, regions=None,
                             work_dir=DEFAULT_WORK_DIR):
    """Lock the annotated pending roster, open target rows, and batch the evidence screenshots."""
    state = _load(work_dir)
    gc = tools.gui_client(work_dir=work_dir)
    gc.require_pdf_opened()
    if not state["policy_read"]:
        raise ValueError("Confirm policy with discover_gui_task before collecting evidence")
    if roster is not None:
        target = _roster(state, roster)
        if state["target"]["rows"] and state["target"] != target:
            raise ValueError("Cannot change the locked target roster")
        state["target"] = target
        state["pending"] = [code for code in target["rows"] if code not in state["verified"]]
    if not state["target"]["rows"]:
        raise ValueError("Provide a complete screenshot-annotated roster")
    # Browser back is the default. These are read-only keys, with no fixed coordinates.
    if back_actions is not None or "back" not in state:
        state["back"] = _read_actions(back_actions or [{"type": "key", "keys": ["alt", "Left"]}], name="back_actions")
    if seek_actions is not None or "seek" not in state:
        state["seek"] = _read_actions(seek_actions or [], name="seek_actions")
    _save(work_dir, state)
    screen = _capture(gc, work_dir, "collect_current")
    path = screen["path"]
    for code, row in state["target"]["rows"].items():
        if code in state["inspected"]:
            continue
        path, point = _locate(gc, path, row, state["seek"])
        if point is None:
            return {"missing_row": code, "screen": path, "inspected": list(state["inspected"])}
        detail = gc.act(_click(point), wait_after=0.24, with_grid=True, save_path=work_dir / f"{code}_detail.png")
        if not detail["viewport_changed"]:
            return {"missing_detail": code, "grid": detail["grid_path"]}
        crops = gc.crop_voucher_regions(detail["screenshot_path"], regions=regions or {
            "amount": (0.04, 0.10, 0.96, 0.52),
            "signatures_and_seal": (0.04, 0.44, 0.96, 0.96),
        }, prefix=code, scale=1.35)
        path = _back(gc, state["back"])["screenshot_path"]
        state["inspected"][code] = {"screen": detail["screenshot_path"], "grid": detail["grid_path"],
                                     "crops": {name: item["path"] for name, item in crops.items()}}
        _save(work_dir, state)
    evidence = list(state["inspected"].values())
    return {"contact_sheets": _sheets(work_dir, [item["grid"] for item in evidence], "details"),
            "crops": {code: item["crops"] for code, item in state["inspected"].items()}}


def _control_on_screen(path, sample, box):
    # Require a unique read-only visual match, using the label rather than the button fill.
    pos = _find_text(path, sample, box)
    if pos is None:
        raise ValueError(f"Control or identity anchor missing or ambiguous: {box}")
    return pos[0] + (box[2] - box[0]) // 2, pos[1] + (box[3] - box[1]) // 2


@_session
def resolve_vouchers(decisions, *, reason_codes, work_dir=DEFAULT_WORK_DIR):
    """Validate the visual decision for each target before allowing any GUI writes."""
    state = _load(work_dir)
    roster = state["target"]["rows"]
    if (not roster or set(roster) != set(state["inspected"]) or not isinstance(decisions, list)
            or not all(isinstance(d, dict) for d in decisions) or Counter(d.get("code") for d in decisions) != Counter(roster.keys())):
        raise ValueError("Decisions must cover every inspected target voucher once")
    if not isinstance(reason_codes, (list, tuple)) or any(
        not isinstance(code, str) or not _REASON.fullmatch(code) for code in reason_codes
    ):
        raise ValueError("Supply single rejection codes read from the policy")
    plan = {}
    for item in decisions:
        code = item["code"]
        amount = tools.parse_vnd_int(item["amount"])
        decision = item["decision"]
        reason = item.get("reason", "")
        if (tools._norm_key(item["department"]) != tools._norm_key(state["target"]["department"])
                or item.get("status") != "pending" or amount <= 0 or decision not in ("approve", "reject")
                or (decision == "reject" and reason not in reason_codes) or (decision == "approve" and reason)):
            raise ValueError(f"{code}: check department, pending status, amount, decision and policy reason")
        sample = state["inspected"][code]["screen"]
        for key in ("identity_box", "department_box", "pending_box", "amount_box", "submit_box"):
            _control_on_screen(sample, sample, item[key])
        if decision == "reject":
            _control_on_screen(sample, sample, item["reason_box"])
            if "reason_offset" in item and (not isinstance(item["reason_offset"], list)
                    or len(item["reason_offset"]) != 2 or any(type(n) is not int for n in item["reason_offset"])):
                raise ValueError(f"{code}: reason_offset must be [dx,dy] from the label to the input")
        plan[code] = {**item, "amount": amount, "reason": reason}
    if (state["inflight"] or state["committed"]) and state["decided"] != plan:
        raise ValueError("Decision plan is locked after a write attempt")
    state["decided"] = plan
    _save(work_dir, state)
    return {"ok": True, "decided": len(plan)}


def _record_result(result, root, state, code):
    import shutil

    source = result.get("screenshot_path") or result["path"]
    path = root / f"{code}_result.png"
    shutil.copyfile(source, path)
    tools.overlay_coord_grid(path, path.with_name(f"{code}_result_grid.png"))
    state["committed"][code] = str(path)
    state["inflight"] = None
    _save(root, state)


def _submit(gc, root, state, code, path):
    decision = state["decided"][code]
    sample = state["inspected"][code]["screen"]
    for key in ("identity_box", "department_box", "pending_box", "amount_box"):
        _control_on_screen(path, sample, decision[key])
    point = _control_on_screen(path, sample, decision["submit_box"])
    actions = []
    if decision["decision"] == "reject":
        x, y = _control_on_screen(path, sample, decision["reason_box"])
        dx, dy = decision.get("reason_offset", [0, 0])
        actions.extend([_click((x + dx, y + dy)), {"type": "type", "text": decision["reason"]}])
    # Persist before the first potentially mutating click. A timeout is an ambiguous write.
    state["inflight"] = code
    _save(root, state)
    result = gc.act([*actions, _click(point)], with_grid=True, wait_after=0.28)
    if not result["viewport_changed"]:
        raise RuntimeError(f"{code}: no visible save result; inspect recovery screenshot before retry")
    return result


def _apply_readback(root, state, readback):
    if not isinstance(readback, list) or not all(isinstance(item, dict) for item in readback):
        raise ValueError("Readback must be a list of visible voucher results")
    evidence = {}
    for item in readback:
        code = item["code"]
        if code in evidence or code not in state["committed"]:
            raise ValueError(f"Unexpected or duplicate readback for {code}")
        decision = state["decided"][code]
        expected_status = "approved" if decision["decision"] == "approve" else "rejected"
        if (item.get("status") != expected_status or item.get("reason", "") != decision["reason"]
                or tools._norm_key(item["department"]) != tools._norm_key(state["target"]["department"])
                or ("amount" in item and tools.parse_vnd_int(item["amount"]) != decision["amount"])):
            raise ValueError(f"{code}: saved status, reason, department or amount disagrees with plan")
        if expected_status == "approved" and "amount" not in item:
            raise ValueError(f"{code}: verify approved amount on screenshot")
        screenshot = state["committed"][code]
        fields = ["identity_box", "status_box", "department_box"]
        if expected_status == "rejected":
            fields.append("reason_box")
        if "amount" in item:
            fields.append("amount_box")
        for key in fields:
            if key not in item:
                raise ValueError(f"{code}: mark {key} on the saved result screenshot")
            _control_on_screen(screenshot, screenshot, item[key])
        if len({tuple(item[key]) for key in fields}) != len(fields):
            raise ValueError(f"{code}: mark separate regions for the result fields")
        evidence[code] = item
    state["verified"].update(evidence)
    state["pending"] = [code for code in state["target"]["rows"] if code not in state["verified"]]
    _save(root, state)


@_session
def commit_and_verify_vouchers(*, readback=None, recovery=None, verify_only=False,
                               answer_path="/app/output/answer.json", work_dir=DEFAULT_WORK_DIR):
    """Write only anchored pending vouchers. Finalize only after exact screenshot readback.

    After an ambiguous click, take a screenshot first. Recovery accepts a manually read
    pending or terminal status for the in-flight code and never blindly repeats a write.
    """
    state = _load(work_dir)
    if not state["decided"]:
        raise ValueError("Resolve and validate all vouchers before commit")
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
            _record_result(shot, work_dir, state, code)
    if readback is not None:
        _apply_readback(work_dir, state, readback)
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
        for code in remaining:
            row = state["target"]["rows"][code]
            path, point = _locate(gc, path, row, state["seek"])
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
    if state["pending"]:
        paths = [str(Path(state["committed"][code]).with_name(f"{code}_result_grid.png"))
                 for code in state["pending"] if code in state["committed"]]
        return {"pending_verification": state["pending"], "result_sheets": _sheets(work_dir, paths, "results")}
    approved = {code: state["decided"][code]["amount"] for code, item in state["verified"].items()
                if item["status"] == "approved"}
    rejected = {code: item["reason"] for code, item in state["verified"].items() if item["status"] == "rejected"}
    report = tools.voucher_report(approved, rejected, target_codes=state["target"]["rows"])
    tools.write_json_checked(answer_path, report)
    check = tools.validate_d1_output(FAMILY, answer_path)
    if not check["valid"]:
        raise RuntimeError(check["errors"])
    return {"ok": True, "verified": len(state["verified"]), "total": report["tong_tien_duyet"]}

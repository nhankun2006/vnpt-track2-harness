"""Small deterministic reminders based on observed tool calls, without extra model calls."""
import ast
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


def _arguments(call):
    try:
        args = json.loads(call.get("arguments", "{}"))
    except (ValueError, TypeError):
        return {}
    return args if isinstance(args, dict) else {}


def _error(call):
    text = call.get("result", "")
    if not re.match(r"^(?:exit_code: [1-9]|Invalid tool arguments:|Tool failed)", text):
        return None
    errors = re.findall(r"^(\w+(?:Error|Exception): .+)$", text, re.M)
    return (call["name"], (errors[-1] if errors else text.strip().splitlines()[-1])[:240])


def _pages(call):
    args = _arguments(call)
    if call["name"] == "inspect_html":
        return [args.get("url")]
    if call["name"] != "execute":
        return []
    code = args.get("code")
    if not isinstance(code, str) or len(code) > 12000 or "inspect_html" not in code:
        return []
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return []
    if any(isinstance(node, (ast.For, ast.comprehension)) for node in ast.walk(tree)):
        return []
    return [kw.value.value for node in ast.walk(tree) if isinstance(node, ast.Call)
            and getattr(node.func, "attr", None) == "inspect_html"
            for kw in node.keywords if kw.arg == "url" and isinstance(kw.value, ast.Constant)]


def _repeated_pages(steps):
    groups = {}
    for step in steps[-3:]:
        for call in step.get("tool_calls", []):
            for url in _pages(call):
                if not isinstance(url, str):
                    continue
                try:
                    parts = urlsplit(url)
                except ValueError:
                    continue
                # Distinguish sibling sections (/admin/orders, /admin/refunds)
                # from repeated detail routes (/orders/A12, /orders/A13).
                if not parts.netloc:
                    continue
                route = re.sub(r"\d+", "#", parts.path)
                seen = groups.setdefault((parts.netloc, route), set())
                seen.add((parts.path, parts.query))
                if len(seen) >= 2 and step is steps[-1]:
                    return True
    return False


def _manual_totals(call):
    """Spot repeated arithmetic on literal dictionary keys, e.g. per-product totals."""
    code = _arguments(call).get("code")
    if call["name"] != "execute" or not isinstance(code, str) or len(code) > 12000:
        return False
    try:
        tree = ast.parse(code)
    except (SyntaxError, RecursionError, ValueError):
        return False
    keys = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.BinOp):
            target = statement.targets[0]
        elif isinstance(statement, ast.AugAssign):
            target = statement.target
        else:
            continue
        if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                and isinstance(target.slice, ast.Constant)):
            keys.setdefault(target.value.id, set()).add(target.slice.value)
    return any(len(values) >= 4 for values in keys.values())


def feedback(steps):
    """Return trusted guidance only. Never splice task-controlled text into reminders."""
    current = steps[-1].get("tool_calls", [])
    previous = [c for step in steps[-9:-1] for c in step.get("tool_calls", [])]
    errors = {_error(c) for c in previous}
    for call in current:
        err = _error(call)
        if not err:
            continue
        if err in errors:
            hint = "Same failure again. Compare the producing line with every consumer. "
            if "unpack" in err[1]:
                hint += "Inspect one record's length and fields. Match tuple arity in every loop/comprehension. "
            elif "ModuleNotFoundError" in err[1]:
                hint += "Switch to a verified import or the standard library. Never pip install. "
            return "repeat_error", hint + (
                "Test one small case first. For failed execute code, read_script('failed'), "
                "patch_script then run_script via tools. Check for previous writes before retrying.")
        if call["name"] == "update_plan":
            return "plan_format", 'Use mini_goals=[{"outcome":"...","done_when":"..."}] with concrete strings.'
        if "ModuleNotFoundError" in err[1]:
            return "missing_import", "Use a verified library or built-in tool. For PNG/JPEG call view_image. No installs."
        if "unpack" in err[1]:
            return "record_shape", "Check tuple length where appended against ALL consumers. Patch tools.read_script('failed')."
    if any(_manual_totals(call) for call in current):
        return "manual_totals", ("Multiple hand-coded totals detected. Recompute from stored source rows "
                                 "using a loop or groupby, check coverage and checkpoint verified results.")
    if not any(s.get("guidance") == "batch" for s in steps[-4:-1]) and _repeated_pages(steps):
        if any(s.get("guidance") == "batch" for s in steps[:-1]):
            return "batch", "Reuse the batch_processing guidance. Loop over remaining reads in execute. Checkpoint progress."
        return "batch", (Path(__file__).parent / "skills/batch_processing/SKILL.md").read_text(encoding="utf-8")
    if (current and all(c["name"] == "search" for c in current)
            and previous and previous[-1]["name"] == "search"
            and not any(s.get("guidance") == "discovery" for s in steps[-4:-1])):
        return "discovery", "Use execute directly. Python can read and write task files. Use describe only for an unknown signature."
    return None, None

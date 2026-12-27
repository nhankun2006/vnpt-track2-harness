"""Copy a completed Harbor job and convert TeamAgent traces for Harbor View."""

import argparse
import json
import shutil
from pathlib import Path

from harbor.models.trajectories.trajectory import Trajectory


def convert(original, trial_result):
    info = trial_result.get("agent_info") or {}
    steps = []
    for entry in original["steps"]:
        calls, observations = [], []
        for call in entry.get("tool_calls") or []:
            args = call.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"raw_arguments": args}
            if not isinstance(args, dict):
                args = {"value": args}
            calls.append({
                "tool_call_id": call["id"], "function_name": call["name"],
                "arguments": args,
                "extra": {k: v for k, v in call.items() if k not in {"id", "name", "arguments", "result"}},
            })
            if "result" in call:
                result = call["result"]
                observations.append({
                    "source_call_id": call["id"],
                    "content": result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
                })
        message = entry.get("content") or ""
        if entry.get("error"):
            message += "\nAgent error:\n" + json.dumps(entry["error"], ensure_ascii=False, indent=2)
        step = {
            "step_id": len(steps) + 1, "source": "agent", "timestamp": entry.get("started_at"),
            "message": message,
            "extra": {k: v for k, v in entry.items() if k not in {"content", "tool_calls", "usage", "started_at", "batch_verification"}},
        }
        if calls:
            step["tool_calls"] = calls
        if observations:
            step["observation"] = {"results": observations}
        usage = entry.get("usage") or {}
        metrics = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd") if usage.get(k) is not None}
        if metrics:
            step["metrics"] = metrics
        steps.append(step)
        verification = entry.get("batch_verification")
        if verification:
            steps.append({
                "step_id": len(steps) + 1, "source": "agent", "timestamp": verification.get("started_at"),
                "message": f"Batch verifier — {verification.get('decision', 'unknown')}\n\n{verification.get('feedback', '')}",
                "extra": {"batch_verification": verification},
            })
    converted = {
        "schema_version": "ATIF-v1.8", "session_id": trial_result.get("id"),
        "agent": {"name": info.get("name") or original.get("agent") or "team-baseline",
                  "version": info.get("version") or "unknown",
                  "model_name": (info.get("model_info") or {}).get("name")},
        "steps": steps,
        "extra": {"original_plan": original.get("plan"), "credential_guard": original.get("credential_guard"),
                  "conversion_note": "Derived viewing copy; original trajectory remains unchanged."},
    }
    Trajectory.model_validate(converted)
    return converted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path, help="Completed source job directory")
    parser.add_argument("--output-dir", type=Path, default=Path("harbor-view-copy"), help="Separate directory for viewer copies")
    args = parser.parse_args()
    source = args.job.resolve()
    root = args.output_dir.resolve()
    destination = root / source.name
    if not (source / "result.json").is_file():
        parser.error("source must be a completed job directory containing result.json")
    if root == source or source in root.parents or root in source.parents:
        parser.error("output directory must be separate from the source job")
    if destination.exists():
        parser.error(f"destination already exists: {destination}")
    converted = {}
    for path in source.glob("*/agent/trajectory.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data.get("agent"), dict):
            Trajectory.model_validate(data)
            continue
        result_path = path.parents[1] / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
        converted[path.relative_to(source)] = convert(data, result)
    if not converted:
        parser.error("no TeamAgent trajectories found to convert")
    root.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(source, destination)
        for relative, data in converted.items():
            (destination / relative).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        if destination.exists():
            shutil.rmtree(destination)
        raise
    print(f"Converted {len(converted)} trajectory(s) into {destination}")
    for relative, data in converted.items():
        print(f"  {relative}: {len(data['steps'])} viewer steps")


if __name__ == "__main__":
    main()

"""Offline check of Track 2 D6 outputs and all business writes against local references."""
import argparse
import json
from pathlib import Path


def expected(data):
    if "tickets" in data:
        return [("order_promotions", "insert", t["order_id"], t["requested_code"],
                 t["decision"]["discount_vnd"]) for t in data["tickets"].values()
                if t["decision"]["status"] == "DONE"]
    if "refunds_to_create" in data:
        return [("refunds", "insert", r["order_id"], r["sku"], r["amount"], r["reason"], r["note"])
                for r in data["refunds_to_create"]]
    if "actions" in data:
        table, rows, key = "expense_claims", data["actions"], "claim_id"
    elif "steps" in data:
        table, rows, key = "orders", data["steps"], "order_id"
    else:
        table, rows, key = "leave_requests", data["in_scope_actions"], "request_id"
    balances = []
    if table == "leave_requests":
        for r in rows:
            if r["decision"] == "da_duyet":
                year = int(r["date_from"][:4])
                balances.append(("leave_balances", "update", r["employee_id"], year, r["kind"],
                                 r[f"used_{year}"] + r["days_in_db"]))
    return balances + [(table, "update", r[key], "Từ chối" if r.get("reason_code") else "Đã duyệt",
             r.get("reason_code"), r.get("approved_amount")) for r in rows]


def actual(path):
    events = [json.loads(line) for line in path.read_text().splitlines()]
    if not events or events.pop() != {"_end": True, "n": len(events)}:
        raise ValueError("Incomplete database diff")
    for event in events:
        table, op, row = event["table"], event["op"], event["row"]
        if table == "audit_log":
            continue
        if table == "order_promotions":
            yield table, op, row["order_id"], row["code"], row["amount"]
        elif table == "refunds":
            yield table, op, row["order_id"], row["sku"], row["amount"], row["reason"], row["note"]
        else:
            old = event["old"]
            changed = {k for k in old if row[k] != old[k]}
            if table == "leave_balances" and changed == {"used"}:
                yield table, op, row["employee_id"], row["year"], row["kind"], row["used"]
                continue
            if changed - {"status", "approved_amount", "reason_code", "note", "credit_note"}:
                raise ValueError(f"Unexpected changes {changed}")
            if row.get("note") or row.get("credit_note"):
                raise ValueError("Unexpected note")
            yield table, op, row["id"], row["status"], row["reason_code"], row.get("approved_amount")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("jobs", type=Path, nargs="+", help="Track 2 job directories, newest job last")
    args = parser.parse_args()
    trials = {p.name.split("__")[0]: p for job in args.jobs
              for p in sorted(job.glob("d6.*__*"), key=lambda f: f.stat().st_mtime)}
    refs = sorted(args.reference.glob("d6.*/answer.json"))
    matched = 0
    for ref in refs:
        task = ref.parent.name
        try:
            trial = trials[task]
            if (trial / "exception.txt").exists():
                raise ValueError("Trial failed")
            artifacts = trial / "artifacts"
            answer = json.loads((artifacts / "app/output/answer.json").read_text())
            target = json.loads(ref.read_text())
            writes = sorted(actual(artifacts / "out/db_diff.jsonl"))
            actions = sorted(expected(json.loads((ref.parent / "expected_actions.json").read_text())))
            if answer != target:
                print(task, "answer mismatch", answer, target)
            if writes != actions:
                print(task, "write mismatch", writes, actions)
            if answer == target and writes == actions:
                print(task, "OK", len(writes), "writes")
                matched += 1
        except (KeyError, OSError, ValueError) as exc:
            print(task, exc)
    print(f"{matched}/{len(refs)} matched")
    return int(not refs or matched != len(refs))


if __name__ == "__main__":
    raise SystemExit(main())

"""Group by full printed store name across branches."""
import re
from collections import defaultdict

from team_agent.oracle_tim_hoa_don import DIRECTORY, PROMPT, UNKNOWN, receipts

OUTPUT = "/app/output/bang_ke.xlsx"
HEADER = ["Cửa hàng", "Tổng tiền"]
SHEET = "Tong hop"


def recognize(text):
    if not all(key in text for key in (DIRECTORY + "/", OUTPUT, UNKNOWN, f"`{SHEET.casefold()}`",
                                       *[f"`{h.casefold()}`" for h in HEADER])):
        return
    counts = re.findall(r"chứa (\d+) ảnh hóa đơn .*? của (\d+) cửa hàng", text)
    if len(counts) == 1:
        return tuple(map(int, counts[0]))


def solve(spec, records):
    count, stores = spec
    grouped = defaultdict(list)
    names = {}
    for name, _, _, _, total in receipts(records):
        key = name.casefold()
        names.setdefault(key, name)
        grouped[key].append(total)
    if len(records) != count or len(grouped) != stores:
        raise ValueError("store or receipt count mismatch")
    rows = [[names[k], UNKNOWN if None in values else sum(values)] for k, values in grouped.items()]
    known = {name.casefold() for name, value in rows if value != UNKNOWN}
    expected = sum(r[4] for r in records if " ".join(r[0].split()).casefold() in known)
    if sum(value for _, value in rows if value != UNKNOWN) != expected:
        raise ValueError("store totals do not reconcile")
    return rows

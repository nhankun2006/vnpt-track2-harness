"""Batch repricing from approved store prices or a supplier notice."""
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import re
import unicodedata

if __package__:
    from .price_shop import Product, Shop, money
else:  # Code Mode loads the helpers from the same task-side directory.
    from price_shop import Product, Shop, money

POLICY = "/app/files/quy_che_dinh_gia_ban.pdf"
VISION_PROMPT = """Chép bảng thông báo giá trong ảnh. Chỉ trả một JSON dạng
{"count": số thứ tự cuối, "rows": [[STT, "Mã hàng", "Giá mới hoặc Mức điều chỉnh"], ...]}.
Chép đủ từng dòng theo STT, giữ số 0 đầu mã. Cột cuối lấy đúng ô có dữ liệu:
số tiền đồng hoặc chuỗi "Tăng N%" / "Giảm N%". Không tự tính hay suy đoán giá."""
STOP, PROMO, FLOOR = "NGUNG_KINH_DOANH", "DANG_KHUYEN_MAI", "KHONG_GIAM_GIA_BAN"


@dataclass(frozen=True)
class Task:
    entry: str
    supplier: str
    effective: str
    notice: str | None


def recognize(instruction):
    required = (POLICY, "/app/.session", "/app/output/answer.json", "da_doi_gia_ban",
                "giu_gia_ban", "Chỉ sửa giá nhập và giá bán")
    if not all(k in instruction for k in required):
        return None
    urls = re.findall(r"http://shop\.local:8080(/(?:erp|quan-ly)?)(?=,|\s)", instruction)
    vendor = re.search(r"Nhà cung cấp (.+?) (?:vừa gửi thông báo )?điều chỉnh giá nhập", instruction)
    date = re.search(r"từ ngày (\d{2}/\d{2}/\d{4})", instruction)
    notices = re.findall(r"/app/files/thong_bao_gia/[\w-]+\.(?:pdf|png)\b", instruction)
    table = "| Mã hàng | Tên hàng | Giá nhập mới | Giá bán mới |" in instruction
    if len(urls) != 1 or not vendor or not date or len(notices) + int(table) != 1:
        return None
    return Task(urls[0], vendor[1], date[1], notices[0] if notices else None)


def pdf(path):
    from pypdf import PdfReader
    return "\n".join(p.extract_text() for p in PdfReader(path).pages)


@dataclass(frozen=True)
class Policy:
    margins: dict
    rounding: int
    reasons: tuple


def policy(text, approved):
    flat = " ".join(text.split())
    if approved:
        if "không tính lại" not in flat or "cập nhật đủ cả hai giá" not in flat:
            raise ValueError("Missing approved-price rule")
        return Policy({}, 1, ())
    match = re.search(r"làm tròn lên tới bội số gần nhất của ([\d.]+) đồng", flat)
    if not match or "Mã hàng NCC" not in flat or "giá nhập mới × (100 + biên lợi nhuận" not in flat:
        raise ValueError("Unknown supplier pricing policy")
    categories = re.findall(r"(?m)^([^\n%]+?)\s+(\d+)%\s*$", text)
    margins = {name.strip(): int(rate) for name, rate in categories}
    reasons = tuple(re.findall(r"(?m)^\s*\d+\. ([A-Z_]+):", text))
    if not margins or len(margins) != len(categories) or not reasons or set(reasons) - {STOP, PROMO, FLOOR}:
        raise ValueError("Incomplete pricing policy")
    return Policy(margins, money(match[1]), reasons)


@dataclass(frozen=True)
class Change:
    code: str
    cost: int | None = None
    rate: int | None = None
    price: int | None = None


def approved_prices(text):
    rows = [line.strip("| ").split("|") for line in text.splitlines() if line.startswith("|")]
    if len(rows) < 3 or not re.fullmatch(r"[\s|:-]+", "|".join(rows[1])):
        raise ValueError("Incomplete approved table")
    changes = []
    for code, name, cost, price in rows[2:]:
        if not re.fullmatch(r"SP\d+", code.strip()) or not name.strip():
            raise ValueError("Invalid approved SKU")
        changes.append(Change(code.strip(), cost=money(cost), price=money(price)))
    return changes


def notice_rows(rows, count):
    if not rows or len(rows) != int(count):
        raise ValueError("Missing notification rows")
    result = []
    for index, (number, code, value) in enumerate(rows, 1):
        if int(number) != index or not re.fullmatch(r"[\w-]+", code):
            raise ValueError("Invalid notice row")
        pct = re.fullmatch(r"(Tăng|Giảm|[+−-])\s*(\d+)\s*%", str(value).strip(), re.I)
        if pct:
            sign = 1 if pct[1].casefold() in ("tăng", "+") else -1
            result.append(Change(code, rate=sign * int(pct[2])))
        else:
            result.append(Change(code, cost=money(value)))
    return result


def image_changes(text):
    obj, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
    return notice_rows(obj["rows"], obj["count"])


def pdf_changes(text, task):
    flat = " ".join(text.split())
    if task.supplier not in flat or f"giao từ ngày {task.effective}" not in flat:
        raise ValueError("Wrong supplier or effective date")
    table = text.split("STT Mã hàng", 1)[1].split("Mọi thắc mắc", 1)[0].splitlines()[1:]
    rows = []
    for line in table:
        if line.strip():
            row = re.fullmatch(r"(\d+)\s+([\w-]+)\s+.+?\s+((?:Tăng|Giảm)\s*\d+%|[\d.]+)", line.strip())
            if not row:
                raise ValueError("Unreadable supplier row")
            rows.append(row.groups())
    return notice_rows(rows, len(rows))


def calculate(product, change, rules, effective, promoted):
    if change.price is not None:
        return replace(product, cost=change.cost, price=change.price), None
    cost = change.cost
    if change.rate is not None:
        cost, remainder = divmod(product.cost * (100 + change.rate), 100)
        if remainder:
            raise ValueError("Non-integral adjusted cost")
    if cost <= 0:
        raise ValueError("Invalid adjusted cost")
    gross = cost * (100 + rules.margins[product.category])
    unit = rules.rounding
    price = -(-gross // (100 * unit)) * unit
    for reason in rules.reasons:
        if reason == STOP and product.status == "Ngừng kinh doanh":
            return product, reason
        if ((reason == PROMO and promoted(product.sku, effective))
                or (reason == FLOOR and price <= product.price)):
            return replace(product, cost=cost), reason
    return replace(product, cost=cost, price=price), None


def solve(task, rules, changes, catalog, promoted):
    effective = datetime.strptime(task.effective, "%d/%m/%Y").date()
    targets = {}
    answer = {"da_doi_gia_ban": [], "giu_gia_ban": []}
    for change in changes:
        if task.notice:
            matches = [p for p in catalog.values()
                       if p.supplier == task.supplier and p.supplier_sku == change.code]
        else:
            matches = [catalog[change.code]]
        if len(matches) != 1 or matches[0].sku in targets:
            raise ValueError("Missing or ambiguous SKU")
        product = matches[0]
        updated, reason = calculate(product, change, rules, effective, promoted)
        if min(updated.price, updated.cost) <= 0:
            raise ValueError("Non-positive price")
        targets[product.sku] = updated
        if reason:
            answer["giu_gia_ban"].append({"ma_hang": product.sku, "ma_ly_do": reason})
        else:
            answer["da_doi_gia_ban"].append(product.sku)
    return targets, answer


def verify(before, targets, after):
    expected = before | targets
    if expected.keys() != after.keys():
        raise RuntimeError("Catalog membership changed")
    for sku, product in expected.items():
        if product != after[sku]:
            raise RuntimeError(f"Price or metadata mismatch for {sku}")


def apply(shop, task, rules, changes, checkpoint):
    # Keep original costs across interrupted attempts so percentages never compound.
    current = shop.catalog()
    spec = [asdict(task), rules.margins, rules.rounding, list(rules.reasons), [asdict(c) for c in changes]]
    if checkpoint.exists():
        saved = json.loads(checkpoint.read_text())
        if saved["spec"] != spec:
            raise RuntimeError("Different pending price request")
        before = {k: Product(**v) for k, v in saved["before"].items()}
    else:
        before = current
    targets, answer = solve(task, rules, changes, before, shop.promoted)
    if current.keys() != before.keys() or any(
            item != before[sku] and item != targets.get(sku) for sku, item in current.items()):
        raise RuntimeError("Unexpected catalog change before retry")
    pending = {k: v for k, v in targets.items() if current[k] != v}
    shop.prepare(pending)
    if not checkpoint.exists():
        tmp = checkpoint.with_suffix(".tmp")
        tmp.write_text(json.dumps({"spec": spec, "before": {k: asdict(v) for k, v in before.items()}}))
        tmp.replace(checkpoint)
    shop.save(pending)
    verify(before, targets, shop.catalog())
    return answer


def run(instruction, transcription="", root=Path("/app")):
    instruction = unicodedata.normalize("NFC", instruction)
    task = recognize(instruction)
    state = Path(os.environ["TEAM_AGENT_WORK"]) / "price-request.json"
    try:
        if not task:
            raise ValueError("Unrecognized request")
        rules = policy(pdf(root / POLICY.removeprefix("/app/")), not task.notice)
        if not task.notice:
            changes = approved_prices(instruction)
        elif task.notice.endswith(".pdf"):
            changes = pdf_changes(pdf(root / task.notice.removeprefix("/app/")), task)
        else:
            changes = image_changes(transcription)
        from requests import ConnectionError, Timeout
        shop = Shop(task.entry, (root / ".session").read_text())
        try:
            try:
                answer = apply(shop, task, rules, changes, state)
            except (Timeout, ConnectionError):
                # Reread the shop before deciding which writes still need sending.
                answer = apply(shop, task, rules, changes, state)
        finally:
            shop.session.close()
    except Exception as exc:
        if state.exists():
            raise
        # Safe to use the general agent only if no update could have started.
        print(f"Pricing preflight declined: {type(exc).__name__}")
        return
    output = root / "output/answer.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    if json.loads(output.read_text(encoding="utf-8")) != answer:
        raise RuntimeError("Could not verify price report")
    print(f"Prices verified: {len(changes)} products, {len(answer['giu_gia_ban'])} exceptions")

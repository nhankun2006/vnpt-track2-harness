"""Task-side adapters for the four public business UI variants."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote


def require(value, message="Missing or ambiguous D5 evidence"):
    if not value:
        raise ValueError(message)
    return value


def work():
    return Path(os.environ["TEAM_AGENT_WORK"])


def pdf(data):
    return subprocess.check_output(["pdftotext", "-layout", "-", "-"], input=data, timeout=10).decode()


def checked_pairs(image):
    """Find adjacent checkbox pairs with opposite marks in a validity column."""
    width, height = image.size
    # Dark connected components in the right third. Only square outlines
    # with a continuous frame and recognizable diagonal strokes qualify.
    mask = image.convert("L").point(lambda v: 255 if v < 150 else 0)
    pixels = mask.load()
    columns = {}
    for y in range(height):
        for x in range(width * 2 // 3, width):
            if not pixels[x, y]:
                continue
            stack = [(x, y)]
            left = right = x
            bottom = y
            while stack:
                i, j = stack.pop()
                if not (0 <= i < width and 0 <= j < height and pixels[i, j]):
                    continue
                pixels[i, j] = 0
                left, right, bottom = min(i, left), max(i, right), max(j, bottom)
                stack.extend(((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)))
            size = right - left + 1
            if not 13 <= size <= 24 or abs(bottom - y + 1 - size) > 1:
                continue
            icon = image.crop((left, y, right + 1, bottom + 1)).convert("L").resize((16, 16))
            if any(icon.getpixel(p) > 160 for p in [(0, 8), (15, 8), (8, 0), (8, 15)]):
                continue
            def ink(a, b):
                return sum(icon.crop((a, b, a + 4, b + 4)).histogram()[:160])
            if ink(8, 4) < 3 or ink(4, 8) < 3:
                continue
            if ink(4, 4) <= 1 and ink(8, 9) <= 3:
                checked = True
            elif ink(4, 4) >= 4 and ink(8, 9) >= 5:
                checked = False
            else:
                continue
            columns.setdefault(left, []).append((y, size, checked))
    for marks in columns.values():
        if len(marks) != 2:
            continue
        (first, size, a), (second, other, b) = marks
        if a != b and size == other and 1.6 * size < second - first < 2.4 * size:
            yield (second if a else first), size


def hide_crossed_rows(path):
    """Mask only rejected rows on a disposable rendering, never on the source."""
    from PIL import Image
    with Image.open(path) as source:
        image = source.convert("RGB")
    rejected = list(checked_pairs(image))
    if rejected:
        for top, size in rejected:
            image.paste("white", (0, top - size // 3, image.width, top + size + size // 3))
        image.save(path)


def scan(data, label, pages, *, checked=False):
    """Group pages by source document; filenames are never supplied by the model."""
    if data.startswith(b"%PDF"):
        stem = work() / f"render{len(pages)}"
        subprocess.run(["pdftoppm", "-scale-to", "1250", "-png", "-", str(stem)],
                       input=data, check=True, timeout=18)
        images = sorted(work().glob(stem.name + "-*.png"))
        require(images)
        if checked:
            for image in images:
                hide_crossed_rows(image)
        output = work() / f"d5-{len(pages)}.png"
        if len(images) == 1:
            images[0].rename(output)
        else:
            subprocess.run(["convert", *images, "-trim", "+repage", "-gravity", "West",
                            "-append", "-resize", "1400x1900>", str(output)], check=True, timeout=12)
        pages.append(label)
    else:
        require(data.startswith(b"\x89PNG"))
        output = work() / f"d5-{len(pages)}.png"
        output.write_bytes(data)
        if checked:
            hide_crossed_rows(output)
        pages.append(label)


def rows(doc):
    for tr in doc.select("tr"):
        fields = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
        if fields:
            yield fields, tr


class Site:
    def __init__(self, instruction):
        import requests
        match = require(re.search(r"(http://(?:shop|mail|erp)\.local:8080)/(admin|erp|quan-ly)?", instruction))
        self.base, self.skin = match.groups()
        self.client = requests.Session()
        self.client.headers["Cookie"] = Path("/app/.session").read_text().strip()
        self.mail_url = {"admin": "/mail", "erp": "/erp?m=thu", "quan-ly": "/quan-ly/thu"}.get(self.skin)

    def get(self, path):
        require(path.startswith("/") and not path.startswith("//"))
        result = self.client.get(self.base + path, timeout=8, allow_redirects=False)
        require(result.status_code == 200, "Cannot read " + path)
        return result

    def soup(self, path):
        from bs4 import BeautifulSoup
        return BeautifulSoup(self.get(path).content, "html.parser", from_encoding="utf-8")

    def post(self, path, fields):
        payload = {"data": fields} if self.skin else {"json": fields}
        result = self.client.post(self.base + path, timeout=10, allow_redirects=False, **payload)
        if self.skin == "quan-ly" and result.status_code == 200:
            from bs4 import BeautifulSoup
            doc = BeautifulSoup(result.content, "html.parser", from_encoding="utf-8")
            confirm = doc.select_one('form:has(input[name="xac_nhan"])')
            if confirm:
                hidden = {i["name"]: i["value"] for i in confirm.select("input[name]")}
                require(confirm["action"] == path and all(hidden.get(k) == str(v) for k, v in fields.items()))
                result = self.client.post(self.base + path, data=hidden, timeout=10, allow_redirects=False)
        require(result.status_code in (200, 201, 204, 302, 303), f"Check {path}: {result.status_code}")
        return result

    def items(self, endpoint):
        offset = 0
        while True:
            data = self.get(f"/api/v1/{endpoint}?offset={offset}").json()
            yield from data["items"]
            if data["nextOffset"] is None:
                return
            offset = require(data["nextOffset"] if data["nextOffset"] > offset else None)

    def inbox(self):
        if not self.skin:
            for row in self.items("mails"):
                item = self.get("/api/v1/mails/" + row["id"]).json()
                if item["attachment"]:
                    item["url"] = "/api/v1/attachments/" + quote(item["attachment"])
                yield item
            return
        for cells, tr in rows(self.soup(self.mail_url)):
            if not re.fullmatch(r"M-\d+", cells[0]):
                continue
            key, sender, title, stamp, name = cells[:5]
            detail = self.soup(tr.a["href"])
            mail = {"id": key, "from": sender, "subject": title, "receivedAt": stamp,
                    "body": detail.pre.get_text() if detail.pre else "", "attachment": name}
            for link in detail.select("a[href]"):
                if name and link.get_text(strip=True) == name:
                    mail["url"] = link["href"]
            yield mail

    def reply(self, m, body):
        to, key, title = m["from"], m["id"], "Re: " + m["subject"]
        if self.skin == "erp":
            self.post("/erp", {"m": "thu", "MOI[DEN]": to, "MOI[TIEU_DE]": title,
                               "MOI[TRA_LOI]": key, "MOI[NOI_DUNG]": body})
        elif self.skin == "quan-ly":
            self.post("/quan-ly/thu/gui", dict(nguoi_nhan=to, tieu_de=title, tra_loi=key, noi_dung=body))
        elif self.skin == "admin":
            self.post("/mail/send", dict(to=to, subject=title, in_reply_to=key, body=body))
        else:
            self.post("/api/v1/outbox", dict(to=to, subject=title, inReplyTo=key, body=body))

    def verify_sent(self, keys):
        if not self.skin:
            sent = [m["inReplyTo"] for m in self.items("outbox")]
        else:
            sent = [c for fields, _ in rows(self.soup(self.mail_url))
                    if not fields[0].startswith("M-") for c in fields if c in keys]
        require(all(sent.count(k) == 1 for k in keys), "Check sent mail before any retry")


def run(module, instruction, records=None):
    site = Site(instruction)
    path = work() / "d5-plan.json"
    journal = work() / "d5-write-started"
    require(not journal.exists(), "D5 write already attempted. Verify state before another run")
    if records is None:
        pages = []
        context = module.collect(site, instruction, pages)
        path.write_text(json.dumps([context, pages]))
        print(json.dumps(pages))
        return
    context, pages = json.loads(path.read_text())
    require(len(records) == len(pages))
    # A time-out can hide a successful POST. Never replay a batch blindly.
    journal.touch(exist_ok=False)
    report = module.apply(site, context, records)
    target = Path("/app/output/answer.json")
    target.write_text(json.dumps(report, ensure_ascii=False))
    require(json.loads(target.read_text()) == report)
    print("D5 verified")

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


def scan(data, label, pages):
    """Group pages by source document; filenames are never supplied by the model."""
    if data.startswith(b"%PDF"):
        stem = work() / f"render{len(pages)}"
        subprocess.run(["pdftoppm", "-scale-to", "1250", "-png", "-", str(stem)],
                       input=data, check=True, timeout=18)
        images = sorted(work().glob(stem.name + "-*.png"))
        require(images)
        output = work() / f"d5-{len(pages)}.png"
        if len(images) == 1:
            images[0].rename(output)
        else:
            subprocess.run(["convert", *images, "-trim", "+repage", "-gravity", "West",
                            "-append", "-resize", "1400x1900>", str(output)], check=True, timeout=12)
        pages.append(label)
    else:
        require(data.startswith(b"\x89PNG"))
        (work() / f"d5-{len(pages)}.png").write_bytes(data)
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

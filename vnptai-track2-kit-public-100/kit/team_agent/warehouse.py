"""Task-side access to warehouse documents, limited to the shop in the request."""
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


def pdf(path):
    from pypdf import PdfReader
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def number(text):
    return int(re.sub(r"[.,\s₫đ]", "", str(text)))


def rows(table):
    for tr in table.select("tr"):
        cells = tr.find_all("td")
        if cells:
            yield [td.get_text(" ", strip=True) for td in cells]


class Shop:
    def __init__(self, instruction):
        import requests
        entry, = re.findall(r"http://shop\.local:8080(/[-\w]*)", instruction)
        if entry not in ("/", "/admin", "/erp", "/quan-ly"):
            raise ValueError("Unknown shop")
        self.entry = entry
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Cookie"] = Path("/app/.session").read_text().strip()

    def get(self, path, optional=False):
        from bs4 import BeautifulSoup
        res = self.session.get("http://shop.local:8080" + path, timeout=6, allow_redirects=False)
        if optional and res.status_code == 404:
            return None
        if res.status_code != 200:
            raise ValueError("Shop read failed")
        if self.entry == "/":
            return res.json()
        page = BeautifulSoup(res.content.decode(), "html.parser")
        if "Chưa đăng nhập" in page.text:
            raise ValueError("Session expired")
        return page

    def pages(self, path):
        if self.entry == "/":
            offset = 0
            while True:
                page = self.get(f"{path}&offset={offset}")
                yield from page["items"]
                offset += len(page["items"])
                if page["nextOffset"] is None:
                    if offset != page["total"]:
                        raise ValueError("Incomplete listing")
                    return
                if not page["items"] or offset != page["nextOffset"]:
                    raise ValueError("Invalid pagination")
        else:
            first = self.get(path)
            yield first
            for link in first.select(".trang a[href]"):
                href = link["href"]
                if link.text.isdigit() and urlsplit(href).path == urlsplit(path).path:
                    yield self.get(href)

    def post(self, path, data):
        kwargs = {"json" if self.entry == "/" else "data": data}
        res = self.session.post("http://shop.local:8080" + path, timeout=8, allow_redirects=False, **kwargs)
        if res.status_code not in (200, 201, 302, 303):
            raise RuntimeError("Warehouse update rejected")


def run(module, instruction, vision):
    shop = Shop(instruction)
    state = Path(os.environ["TEAM_AGENT_WORK"]) / (module.__name__ + ".json")
    try:
        if state.exists():
            saved = json.loads(state.read_text())
            if saved["instruction"] != instruction or saved["vision"] != vision:
                raise RuntimeError("Inconsistent retry")
            plan = saved["plan"]
        else:
            plan = module.prepare(shop, instruction, vision)
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(instruction=instruction, vision=vision, plan=plan)))
            tmp.replace(state)
        module.commit(shop, plan)
        target = Path("/app/output/answer.json")
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(plan["answer"], ensure_ascii=False))
        if json.loads(target.read_text()) != plan["answer"]:
            raise RuntimeError("Invalid report")
        print("Warehouse verified")
    except Exception as exc:
        if state.exists():
            raise
        print("Warehouse preflight declined:", type(exc).__name__, str(exc)[:160])
    finally:
        shop.session.close()

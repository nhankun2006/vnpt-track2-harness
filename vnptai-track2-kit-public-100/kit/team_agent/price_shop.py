"""Catalog access for the three shop interfaces used by batch repricing."""
from dataclasses import dataclass
from datetime import date
import re

ORIGIN = "http://shop.local:8080"


def money(value):
    text = str(value).strip().rstrip("đ₫").strip()
    if not re.fullmatch(r"(?:\d+|\d{1,3}(?:\.\d{3})+)", text):
        raise ValueError("Expected an integer amount in VND")
    return int(text.replace(".", ""))


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    unit: str
    category: str
    supplier: str
    supplier_sku: str
    status: str
    cost: int
    price: int


def active(promotions, effective):
    return any(p["status"] == "Kích hoạt" and
               date.fromisoformat(p["validFrom"][:10]) <= effective <= date.fromisoformat(p["validTo"][:10])
               for p in promotions)


class Shop:
    def __init__(self, entry, cookie):
        import requests
        if entry not in ("/erp", "/quan-ly", "/") or not cookie.strip().startswith("session="):
            raise ValueError("Unsupported shop or session")
        self.entry = entry
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Cookie"] = cookie.strip()

    def get(self, path):
        response = self.session.get(ORIGIN + path, allow_redirects=False, timeout=6)
        if response.status_code != 200:
            raise ValueError("Could not read shop")
        return response

    def html(self, path):
        from bs4 import BeautifulSoup
        return BeautifulSoup(self.get(path).content.decode("utf-8"), "html.parser")

    def json_products(self):
        offset = 0
        while True:
            page = self.get(f"/api/v1/products?offset={offset}").json()
            for row in page["items"]:
                yield Product(row["sku"], row["name"], row["unit"], row["category"],
                              row["supplierName"], row["supplierSku"], row["status"],
                              money(row["cost"]), money(row["price"]))
            offset += len(page["items"])
            if page["nextOffset"] is None:
                if offset != page["total"]:
                    raise ValueError("Incomplete product list")
                return
            if not page["items"] or offset != page["nextOffset"]:
                raise ValueError("Unexpected product pagination")

    def html_products(self):
        erp = self.entry == "/erp"
        path = "/erp?m=hang-hoa" if erp else "/quan-ly/hang-hoa"
        first = self.html(path)
        links = {int(a.get_text(strip=True)) for a in first.select(".trang a") if a.text.isdigit()}
        total = int(first.select_one(".dem").text.split()[0]) if erp else None
        count = 0
        for n in range(1, max(links, default=1) + 1):
            page = first if n == 1 else self.html(path + ("&" if erp else "?") + f"trang={n}")
            if erp and not page.select_one('form[action="/erp"][method="post"] input[name="m"][value="hang-hoa"]'):
                raise ValueError("Unknown price grid")
            rows = page.select("table tr")
            if not rows or "Giá nhập" not in rows[0].text or "Giá bán" not in rows[0].text:
                raise ValueError("Missing pricing columns")
            for tr in rows[1:]:
                cells = tr.find_all("td")
                sku, name, unit, group, supplier, code, *rest = [td.get_text(strip=True) for td in cells]
                if erp:
                    supplier = supplier.split(" - ", 1)[1]
                    status = cells[6].find(title=True)["title"]
                    cost = cells[7].find("input", attrs={"name": f"GN[{sku}]"})["value"]
                    price = cells[8].find("input", attrs={"name": f"GB[{sku}]"})["value"]
                else:
                    cost, price, status = rest
                count += 1
                yield Product(sku, name, unit, group, supplier, code, status, money(cost), money(price))
        if total is not None and total != count:
            raise ValueError("Incomplete ERP grid")

    def catalog(self):
        catalog = {}
        for item in self.json_products() if self.entry == "/" else self.html_products():
            if not re.fullmatch(r"SP\d+", item.sku) or item.sku in catalog:
                raise ValueError("Invalid or repeated store SKU")
            catalog[item.sku] = item
        if not catalog:
            raise ValueError("Empty catalog")
        return catalog

    def promoted(self, sku, effective):
        if self.entry != "/":
            raise ValueError("Promotion scope unavailable on this interface")
        # The product view already restricts programs to those covering this SKU.
        detail = self.get("/api/v1/products/" + sku).json()
        if detail["sku"] != sku:
            raise ValueError("Product detail mismatch")
        return active(detail["promotions"], effective)

    def prepare(self, products):
        if self.entry == "/quan-ly":
            for sku in products:
                page = self.html("/quan-ly/hang-hoa/xem?ma=" + sku)
                form = page.select_one('form[action="/quan-ly/hang-hoa/doi-gia"][method="post"]')
                if not form or form.select_one('input[name="ma"]')["value"] != sku or not all(
                        form.find("input", attrs={"name": k}) for k in ("gia_nhap", "gia_ban")):
                    raise ValueError("Price form mismatch")

    def post(self, path, **kwargs):
        response = self.session.post(ORIGIN + path, timeout=8, allow_redirects=False, **kwargs)
        if response.status_code not in (200, 201, 204, 302, 303):
            raise RuntimeError("Price update rejected")

    def save(self, products):
        if self.entry == "/erp":
            fields = {"m": "hang-hoa"}
            for sku, item in products.items():
                fields[f"GN[{sku}]"] = str(item.cost)
                fields[f"GB[{sku}]"] = str(item.price)
            if products:
                self.post("/erp", data=fields)
            return
        for sku, item in products.items():
            if self.entry == "/quan-ly":
                self.post("/quan-ly/hang-hoa/doi-gia", data={
                    "ma": sku, "gia_nhap": str(item.cost), "gia_ban": str(item.price)})
            else:
                self.post(f"/api/v1/products/{sku}/price", json={
                    "cost": str(item.cost), "price": str(item.price)})

"""Offline unit, multi-skin pagination mock-server and perturbation tests for d1_resolvers."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

from team_agent import d1_resolvers, d1_tools

PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"


class _ServerFixture:
    def __init__(self, handler_cls):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def _make_minimal_pdf(path: Path, text: str) -> None:
    """Create a minimal single-page PDF readable by pypdf without extra deps."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    lines = text.splitlines()
    ops = ["BT", "/F1 10 Tf", "50 750 Td", "12 TL"]
    for line in lines:
        safe = line.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({safe}) Tj T*")
    ops.append("ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(ops).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        writer.write(f)


def _html_pager(base_query: str, page: int, total_pages: int) -> str:
    links = []
    # Include an ellipsis gap when total_pages >= 4 to verify gap synthesis.
    shown = sorted({1, 2, total_pages}) if total_pages >= 4 else list(range(1, total_pages + 1))
    sep = "&" if "?" in base_query else "?"
    for n in shown:
        links.append(f"<a href='{base_query}{sep}trang={n}'>{n}</a>")
    return f"<div class='trang'>{' '.join(links)}</div>"


class MultiSkinPricePaginationTests(unittest.TestCase):
    def _make_price_server(self, skin: str):
        products = {}
        # 50 products on page 1 belonging to OTHER suppliers (reproduces s0117).
        for i in range(1, 51):
            sku = f"SP100{i:03d}"
            products[sku] = {
                "sku": sku,
                "name": f"Other {i}",
                "unit": "chai",
                "category": "Đồ uống",
                "supplier": "Công ty TNHH Khác",
                "supplier_sku": f"OT{i:03d}",
                "status": "Đang bán",
                "cost": 10000,
                "price": 12000,
            }
        # Target supplier products ONLY on pages 2-3 (indexes 51..64).
        targets_seed = [
            ("SP200001", "22284", "Gia vị", "Đang bán", 20000, 22000),      # +10% -> 22000, margin 20% -> 26400 -> ceil 27000
            ("SP200002", "59140", "Đồ uống", "Ngừng kinh doanh", 30000, 36000),  # NGUNG_KINH_DOANH
            ("SP200003", "30449", "Đồ uống", "Đang bán", 40000, 50000),     # Active promo -> DANG_KHUYEN_MAI
            ("SP200004", "59899", "Đồ uống", "Đang bán", 50000, 90000),     # Calc < current -> KHONG_GIAM_GIA_BAN
        ]
        for idx, (sku, s_sku, cat, status, cost, price) in enumerate(targets_seed):
            products[sku] = {
                "sku": sku,
                "name": f"Target {idx + 1}",
                "unit": "hộp",
                "category": cat,
                "supplier": "Công ty TNHH Phân phối Phước Lộc",
                "supplier_sku": s_sku,
                "status": status,
                "cost": cost,
                "price": price,
            }
        for i in range(5, 16):
            sku = f"SP300{i:03d}"
            products[sku] = {
                "sku": sku,
                "name": f"Extra {i}",
                "unit": "gói",
                "category": "Gia vị",
                "supplier": "Công ty TNHH Khác 2",
                "supplier_sku": f"EX{i:03d}",
                "status": "Đang bán",
                "cost": 15000,
                "price": 19000,
            }
        promotions = {
            "SP200003": [{"status": "Kích hoạt", "validFrom": "2026-11-20", "validTo": "2026-11-30"}],
            "SP200001": [{"status": "Tạm dừng", "validFrom": "2026-11-01", "validTo": "2026-11-30"}],
        }
        all_skus = list(products.keys())
        confirm_hits = []
        cookie = "session=price-test"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send(self, code, body, ctype="text/html; charset=utf-8", location=None):
                raw = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.headers.get("Cookie") != cookie:
                    self._send(303, "", location="/auth")
                    return
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/api/v1/products":
                    off = int(qs.get("offset", ["0"])[0])
                    chunk = all_skus[off:off + 25]
                    items = [
                        {
                            "sku": s,
                            "name": products[s]["name"],
                            "unit": products[s]["unit"],
                            "category": products[s]["category"],
                            "supplierName": products[s]["supplier"],
                            "supplierSku": products[s]["supplier_sku"],
                            "status": products[s]["status"],
                            "cost": products[s]["cost"],
                            "price": products[s]["price"],
                        }
                        for s in chunk
                    ]
                    nxt = off + len(items) if off + len(items) < len(all_skus) else None
                    self._send(200, json.dumps({"items": items, "total": len(all_skus), "nextOffset": nxt}), "application/json")
                elif parsed.path.startswith("/api/v1/products/"):
                    sku = parsed.path.rsplit("/", 1)[1]
                    self._send(200, json.dumps({"sku": sku, "promotions": promotions.get(sku, [])}), "application/json")
                elif parsed.path == "/erp" and qs.get("m") == ["hang-hoa"]:
                    pg = int(qs.get("trang", ["1"])[0])
                    per = 20
                    chunk = all_skus[(pg - 1) * per:pg * per]
                    total_pages = (len(all_skus) + per - 1) // per
                    rows = []
                    for s in chunk:
                        p = products[s]
                        rows.append(
                            f"<tr><td>{s}</td><td>{p['name']}</td><td>{p['unit']}</td><td>{p['category']}</td>"
                            f"<td>NCC-335 - {p['supplier']}</td><td>{p['supplier_sku']}</td>"
                            f"<td><span class='tt-ma' title='{p['status']}'>TT</span></td>"
                            f"<td><input name='GN[{s}]' value='{p['cost']}'></td>"
                            f"<td><input name='GB[{s}]' value='{p['price']}'></td></tr>"
                        )
                    nav = "<a href='/erp?m=ncc'>NCC</a>"
                    html = (
                        f"<html><body>{nav}<span class='dem'>{len(all_skus)} mat hang</span>"
                        "<form action='/erp' method='post'><input type='hidden' name='m' value='hang-hoa'>"
                        "<table><tr><th>Mã VT</th><th>Tên</th><th>ĐVT</th><th>Nhóm</th><th>NCC</th>"
                        "<th>Mã hàng NCC</th><th>TT</th><th>Giá nhập</th><th>Giá bán</th></tr>"
                        + "".join(rows) + "</table></form>"
                        + _html_pager("/erp?m=hang-hoa", pg, total_pages) + "</body></html>"
                    )
                    self._send(200, html)
                elif parsed.path == "/quan-ly/hang-hoa":
                    pg = int(qs.get("trang", ["1"])[0])
                    per = 20
                    chunk = all_skus[(pg - 1) * per:pg * per]
                    total_pages = (len(all_skus) + per - 1) // per
                    rows = []
                    for s in chunk:
                        p = products[s]
                        rows.append(
                            f"<tr><td>{s}</td><td>{p['name']}</td><td>{p['unit']}</td><td>{p['category']}</td>"
                            f"<td>{p['supplier']}</td><td>{p['supplier_sku']}</td>"
                            f"<td>{p['cost']}</td><td>{p['price']}</td><td>{p['status']}</td></tr>"
                        )
                    html = (
                        "<html><body><table><tr><th>Mã</th><th>Tên</th><th>ĐVT</th><th>Nhóm</th><th>NCC</th>"
                        "<th>Mã NCC</th><th>Giá nhập</th><th>Giá bán</th><th>TT</th></tr>"
                        + "".join(rows) + "</table>"
                        + _html_pager("/quan-ly/hang-hoa", pg, total_pages) + "</body></html>"
                    )
                    self._send(200, html)
                else:
                    self._send(404, "not found")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                parsed = urlsplit(self.path)
                if parsed.path.startswith("/api/v1/products/") and parsed.path.endswith("/price"):
                    sku = parsed.path.split("/")[4]
                    data = json.loads(raw)
                    products[sku]["cost"] = int(data["cost"])
                    products[sku]["price"] = int(data["price"])
                    self._send(200, json.dumps({"ok": True}), "application/json")
                elif parsed.path == "/erp":
                    form = {k: v[0] for k, v in parse_qs(raw).items()}
                    for key, val in form.items():
                        if key.startswith("GN[") and key.endswith("]"):
                            products[key[3:-1]]["cost"] = int(val)
                        elif key.startswith("GB[") and key.endswith("]"):
                            products[key[3:-1]]["price"] = int(val)
                    self._send(303, "", location="/erp?m=hang-hoa")
                elif parsed.path == "/quan-ly/hang-hoa/doi-gia":
                    form = {k: v[0] for k, v in parse_qs(raw).items()}
                    if form.get("xac_nhan") != "1":
                        hidden = "".join(
                            f"<input type='hidden' name='{k}' value='{v}'>" for k, v in form.items()
                        )
                        confirm_html = (
                            "<html><head><title>Xác nhận thao tác</title></head>"
                            "<body><form method='post' action='/quan-ly/hang-hoa/doi-gia'>"
                            f"{hidden}<input type='hidden' name='xac_nhan' value='1'></form></body></html>"
                        )
                        self._send(200, confirm_html)
                        return
                    confirm_hits.append(form["ma"])
                    products[form["ma"]]["cost"] = int(form["gia_nhap"])
                    products[form["ma"]]["price"] = int(form["gia_ban"])
                    self._send(303, "", location="/quan-ly/hang-hoa")
                else:
                    self._send(404, "not found")

        return Handler, products, confirm_hits, cookie

    def test_price_updates_full_pagination_across_all_skins(self):
        for skin in ("/", "/erp", "/quan-ly"):
            with self.subTest(skin=skin), TemporaryDirectory() as tmp:
                handler_cls, products, confirm_hits, cookie = self._make_price_server(skin)
                root = Path(tmp)
                files_dir = root / "files"
                _make_minimal_pdf(files_dir / "quy_che_dinh_gia_ban.pdf", "QUY CHE\n1. Margin 20%, step 1000.")
                cookie_file = root / ".session"
                cookie_file.write_text(cookie, encoding="utf-8")
                snap_path = root / "snap.json"
                plan_path = root / "plan.json"
                out_path = root / "answer.json"

                with _ServerFixture(handler_cls) as srv:
                    info = d1_resolvers.discover_web_task(
                        "d1.cap-nhat-gia-hang-loat",
                        srv.url + skin,
                        cookie_file=cookie_file,
                        files_dir=files_dir,
                        snapshot_path=snap_path,
                        work_dir=root / "work",
                    )
                    self.assertEqual(info["counts"]["products"], 65)
                    self.assertLess(len(d1_resolvers.format_discovery_summary(info)), 2900)

                    items = [
                        {"supplier_sku": "22284", "raw_value": "Tăng 10%"},
                        {"supplier_sku": "59140", "raw_value": "35000"},
                        {"supplier_sku": "30449", "raw_value": "42000"},
                        {"supplier_sku": "59899", "raw_value": "52000"},
                    ]
                    ex_order = ["NGUNG_KINH_DOANH", "DANG_KHUYEN_MAI", "KHONG_GIAM_GIA_BAN"] if skin == "/" else [
                        "NGUNG_KINH_DOANH", "KHONG_GIAM_GIA_BAN"
                    ]
                    policy_params = {
                        "mode": "supplier_notice",
                        "supplier": "Công ty TNHH Phân phối Phước Lộc",
                        "effective_date": "26/11/2026",
                        "margins": {"Gia vị": 20, "Đồ uống": 20},
                        "rounding_step": 1000,
                        "exception_order": ex_order,
                    }
                    dry = d1_resolvers.resolve_price_updates(
                        snap_path, items, policy_params, plan_path=plan_path, cookie_file=cookie_file
                    )
                    self.assertTrue(dry["ok"], dry)
                    self.assertEqual(dry["unmatched"], [])

                    out = d1_resolvers.commit_and_verify_web_task(
                        plan_path, cookie_file=cookie_file, answer_path=out_path, files_dir=files_dir
                    )
                    self.assertTrue(out["ok"])
                    # SP200001: 20000 * 1.10 = 22000, * 1.20 = 26400 -> ceil 1000 = 27000
                    self.assertEqual((products["SP200001"]["cost"], products["SP200001"]["price"]), (22000, 27000))
                    # SP200002: discontinued -> completely untouched
                    self.assertEqual((products["SP200002"]["cost"], products["SP200002"]["price"]), (30000, 36000))
                    # SP200004: 52000 * 1.20 = 62400 -> 63000 <= 90000 -> keep price, update cost
                    self.assertEqual((products["SP200004"]["cost"], products["SP200004"]["price"]), (52000, 90000))
                    # Unrelated product untouched
                    self.assertEqual((products["SP100001"]["cost"], products["SP100001"]["price"]), (10000, 12000))
                    if skin == "/":
                        self.assertEqual(
                            dry["answer"]["giu_gia_ban"],
                            [
                                {"ma_hang": "SP200002", "ma_ly_do": "NGUNG_KINH_DOANH"},
                                {"ma_hang": "SP200003", "ma_ly_do": "DANG_KHUYEN_MAI"},
                                {"ma_hang": "SP200004", "ma_ly_do": "KHONG_GIAM_GIA_BAN"},
                            ],
                        )
                    if skin == "/quan-ly":
                        self.assertTrue(confirm_hits)


class MultiSkinStocktakeAndDeliveryTests(unittest.TestCase):
    def test_stocktake_multipage_warehouses_and_cutoff_filtering(self):
        """Reproduces dieu-chinh-ton-kho s0100 (KHO-HK past page 1) & s0101 (docs on pages 2-3)."""
        for skin in ("/", "/erp", "/admin", "/quan-ly"):
            with self.subTest(skin=skin), TemporaryDirectory() as tmp:
                inventory = {
                    ("KHO-AD", f"OTHER-{i:02d}"): {"qty": 100, "cat": "Khác", "cost": 1000}
                    for i in range(30)
                }
                inventory.update(
                    {
                        ("KHO-HK", "GAO-NEP"): {"qty": 1000, "cat": "Gạo, ngũ cốc rời", "cost": 30000},
                        ("KHO-HK", "DUONG-VANG"): {"qty": 500, "cat": "Đường, bột rời", "cost": 20000},
                        ("KHO-HK", "NUOC-NGOT"): {"qty": 200, "cat": "Đồ uống", "cost": 10000},
                    }
                )
                # Put 30 filler docs on page 1 (earlier date) and real post-cutoff docs on page 2!
                docs = [
                    {"id": f"OLD-{i:02d}", "type": "Nhập kho", "wh": "KHO-AD", "ref": "", "date": "2026-11-15", "lines": [("OTHER-01", 10)]}
                    for i in range(25)
                ]
                docs.extend(
                    [
                        # Same-day doc on cutoff date MUST be ignored!
                        {"id": "SAME-01", "type": "Nhập kho", "wh": "KHO-HK", "ref": "", "date": "2026-11-30", "lines": [("GAO-NEP", 500)]},
                        # Post-cutoff docs on page 2 MUST be applied!
                        {"id": "PN-01", "type": "Nhập kho", "wh": "KHO-HK", "ref": "", "date": "2026-12-01", "lines": [("GAO-NEP", 10)]},
                        {"id": "PX-01", "type": "Xuất kho", "wh": "KHO-HK", "ref": "", "date": "2026-12-02", "lines": [("DUONG-VANG", 20)]},
                    ]
                )
                cookie = "session=stock-test"
                doc_map = {d["id"]: d for d in docs}
                inv_keys = list(inventory.keys())

                class Handler(BaseHTTPRequestHandler):
                    def log_message(self, *_):
                        pass

                    def _send(self, code, body, ctype="text/html; charset=utf-8", location=None):
                        raw = body.encode("utf-8") if isinstance(body, str) else body
                        self.send_response(code)
                        self.send_header("Content-Type", ctype)
                        if location:
                            self.send_header("Location", location)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)

                    def do_GET(self):
                        parsed = urlsplit(self.path)
                        qs = parse_qs(parsed.query)
                        if parsed.path == "/api/v1/inventory":
                            off = int(qs.get("offset", ["0"])[0])
                            chunk = inv_keys[off:off + 20]
                            items = [
                                {
                                    "warehouseId": w,
                                    "sku": s,
                                    "quantity": inventory[(w, s)]["qty"],
                                    "category": inventory[(w, s)]["cat"],
                                    "unitCost": inventory[(w, s)]["cost"],
                                }
                                for w, s in chunk
                            ]
                            nxt = off + len(items) if off + len(items) < len(inv_keys) else None
                            self._send(200, json.dumps({"items": items, "total": len(inv_keys), "nextOffset": nxt}), "application/json")
                        elif parsed.path == "/api/v1/stock-documents":
                            off = int(qs.get("offset", ["0"])[0])
                            chunk = docs[off:off + 15]
                            items = [
                                {"id": d["id"], "type": d["type"], "warehouseId": d["wh"], "countRef": d["ref"], "date": d["date"]}
                                for d in chunk
                            ]
                            nxt = off + len(items) if off + len(items) < len(docs) else None
                            self._send(200, json.dumps({"items": items, "total": len(docs), "nextOffset": nxt}), "application/json")
                        elif parsed.path.startswith("/api/v1/stock-documents/"):
                            did = parsed.path.rsplit("/", 1)[1]
                            d = doc_map[did]
                            self._send(200, json.dumps({"lines": [{"sku": s, "quantity": q} for s, q in d["lines"]]}), "application/json")
                        elif parsed.path == "/admin/kho":
                            tables = []
                            for wh in ("KHO-AD", "KHO-HK"):
                                rows = [
                                    f"<tr><td>{s}</td><td>N</td><td>kg</td><td>{inventory[(wh, s)]['cat']}</td>"
                                    f"<td>{inventory[(wh, s)]['qty']}</td><td>{inventory[(wh, s)]['cost']}</td></tr>"
                                    for (w, s) in inv_keys if w == wh
                                ]
                                tables.append(f"<h2>{wh} - Kho</h2><table><tr><th>SKU</th><th>Tên</th><th>ĐVT</th><th>Nhóm</th><th>Tồn</th><th>Giá vốn</th></tr>{''.join(rows)}</table>")
                            self._send(200, f"<html><body>{''.join(tables)}</body></html>")
                        elif parsed.path == "/erp" and qs.get("m") == ["ton-kho"]:
                            wh = qs.get("kho", [""])[0]
                            pg = int(qs.get("trang", ["1"])[0])
                            matched = [(w, s) for (w, s) in inv_keys if w == wh]
                            rows = [
                                f"<tr><td>{w}</td><td>Kho</td><td>{s}</td><td>N</td><td>kg</td>"
                                f"<td>{inventory[(w, s)]['cat']}</td><td>{inventory[(w, s)]['qty']}</td><td>{inventory[(w, s)]['cost']}</td><td></td></tr>"
                                for w, s in matched
                            ]
                            self._send(200, f"<html><body><table><tr><th>Kho</th><th>TK</th><th>VT</th><th>Tên</th><th>ĐVT</th><th>Nhóm</th><th>Tồn</th><th>GV</th><th>DC</th></tr>{''.join(rows)}</table></body></html>")
                        elif parsed.path == "/quan-ly/ton-kho":
                            wh = qs.get("ma_kho", [""])[0]
                            rows = [
                                f"<tr><td>{w}</td><td>{s}</td><td>N</td><td>kg</td>"
                                f"<td>{inventory[(w, s)]['cat']}</td><td>{inventory[(w, s)]['qty']}</td><td>{inventory[(w, s)]['cost']}</td></tr>"
                                for (w, s) in inv_keys if w == wh
                            ]
                            self._send(200, f"<html><body><table><tr><th>Kho</th><th>Mã</th><th>Tên</th><th>ĐVT</th><th>Nhóm</th><th>Tồn</th><th>GV</th></tr>{''.join(rows)}</table></body></html>")
                        elif (parsed.path == "/erp" and qs.get("m") == ["kho"]) or parsed.path in ("/admin/kho/phieu", "/quan-ly/chung-tu-kho"):
                            pg = int(qs.get("trang", ["1"])[0])
                            per = 20
                            chunk = docs[(pg - 1) * per:pg * per]
                            total_pages = (len(docs) + per - 1) // per
                            rows = [
                                f"<tr><td><a href='/doc/{d['id']}'>{d['id']}</a></td><td>{d['type']}</td><td>{d['wh']}</td>"
                                f"<td></td><td></td><td>{d['ref']}</td><td>{d['date']}</td><td>note</td></tr>"
                                for d in chunk
                            ]
                            bq = parsed.path + ("?m=kho&kho=" + qs.get("kho", [""])[0] + "&tu=" + qs.get("tu", [""])[0] if parsed.path == "/erp" else "?" + parsed.query.replace(f"&trang={pg}", "").replace(f"trang={pg}", "").strip("&"))
                            self._send(
                                200,
                                f"<html><body><table><tr><th>CT</th><th>Loại</th><th>Kho</th><th>Bán</th><th>Gốc</th><th>BB</th><th>Ngày</th><th>DG</th></tr>"
                                + "".join(rows) + "</table>" + _html_pager(bq, pg, total_pages) + "</body></html>",
                            )
                        elif parsed.path.startswith("/doc/"):
                            did = parsed.path.rsplit("/", 1)[1]
                            d = doc_map[did]
                            rows = "".join(f"<tr><td>{s}</td><td>N</td><td>kg</td><td>{q}</td></tr>" for s, q in d["lines"])
                            self._send(200, f"<html><body><table><tr><th>SKU</th><th>T</th><th>D</th><th>SL</th></tr>{rows}</table></body></html>")
                        else:
                            self._send(404, "not found")

                    def do_POST(self):
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length).decode("utf-8")
                        if self.path == "/api/v1/inventory/adjustments":
                            data = json.loads(raw)
                            wh, sku, qty, ref = data["warehouseId"], data["sku"], int(data["quantity"]), data["countRef"]
                            inventory[(wh, sku)]["qty"] += qty
                            did = f"ADJ-{len(docs)}"
                            doc = {"id": did, "type": "Điều chỉnh kiểm kê", "wh": wh, "ref": ref, "date": "2026-12-03", "lines": [(sku, qty)]}
                            docs.append(doc); doc_map[did] = doc
                            self._send(201, json.dumps({"id": did}), "application/json")
                        elif self.path == "/erp":
                            form = {k: v[0] for k, v in parse_qs(raw).items()}
                            ref = form["MOI[SO_BB]"]
                            for k, v in form.items():
                                if k.startswith("DC[") and k.endswith("]"):
                                    wh, sku = k[3:-1].split("/", 1)
                                    qty = int(v)
                                    inventory[(wh, sku)]["qty"] += qty
                                    did = f"ADJ-{len(docs)}"
                                    doc = {"id": did, "type": "Điều chỉnh kiểm kê", "wh": wh, "ref": ref, "date": "2026-12-03", "lines": [(sku, qty)]}
                                    docs.append(doc); doc_map[did] = doc
                            self._send(303, "", location="/erp?m=ton-kho")
                        elif self.path == "/admin/kho/kiem-ke":
                            form = {k: v[0] for k, v in parse_qs(raw).items()}
                            wh, sku, qty, ref = form["warehouse_id"], form["sku"], int(form["qty"]), form["count_ref"]
                            inventory[(wh, sku)]["qty"] += qty
                            did = f"ADJ-{len(docs)}"
                            doc = {"id": did, "type": "Điều chỉnh kiểm kê", "wh": wh, "ref": ref, "date": "2026-12-03", "lines": [(sku, qty)]}
                            docs.append(doc); doc_map[did] = doc
                            self._send(303, "", location="/admin/kho")
                        elif self.path == "/quan-ly/chung-tu-kho/dieu-chinh-kiem-ke":
                            form = {k: v[0] for k, v in parse_qs(raw).items()}
                            if form.get("xac_nhan") != "1":
                                hidden = "".join(f"<input type='hidden' name='{k}' value='{v}'>" for k, v in form.items())
                                self._send(200, f"<title>Xác nhận thao tác</title><form method='post' action='{self.path}'>{hidden}<input type='hidden' name='xac_nhan' value='1'></form>")
                                return
                            wh, sku, qty, ref = form["ma_kho"], form["ma_hang"], int(form["so_luong"]), form["so_bien_ban"]
                            inventory[(wh, sku)]["qty"] += qty
                            did = f"ADJ-{len(docs)}"
                            doc = {"id": did, "type": "Điều chỉnh kiểm kê", "wh": wh, "ref": ref, "date": "2026-12-03", "lines": [(sku, qty)]}
                            docs.append(doc); doc_map[did] = doc
                            self._send(303, "", location="/quan-ly/ton-kho")
                        else:
                            self._send(404, "not found")

                root = Path(tmp)
                files_dir = root / "files"
                _make_minimal_pdf(files_dir / "quy_che_kiem_ke.pdf", "QUY CHE KIEM KE\n1. Gao 0.5%.")
                cookie_file = root / ".session"
                cookie_file.write_text(cookie, encoding="utf-8")
                snap_path = root / "snap.json"
                plan_path = root / "plan.json"
                out_path = root / "answer.json"

                with _ServerFixture(Handler) as srv:
                    info = d1_resolvers.discover_web_task(
                        "d1.dieu-chinh-ton-kho",
                        srv.url + skin,
                        cookie_file=cookie_file,
                        files_dir=files_dir,
                        warehouse="KHO-HK",
                        cutoff_date="30/11/2026",
                        count_ref="BBKK-2611-HK",
                        snapshot_path=snap_path,
                        work_dir=root / "work",
                    )
                    self.assertEqual(info["counts"]["inventory_skus"], 3)
                    self.assertEqual(info["counts"]["docs_after_cutoff"], 2)

                    # Include header row 'STT' (#52), consignment row, and missing-from-warehouse row.
                    raw_rows = [
                        ["STT", "Mã hàng", "Số lượng", "Ghi chú"],
                        [1, "GAO-NEP", 987, ""],                  # book = 1000 - 10 = 990; delta = -3; allowed floor(990*0.5/100)=4 -> TRONG_DINH_MUC
                        [2, "DUONG-VANG", 515, ""],               # book = 500 + 20 = 520; delta = -5; allowed floor(520*0.5/100)=2 -> CHO_XU_LY
                        [3, "NUOC-NGOT", 10, "Hàng giữ hộ A"],    # HANG_GIU_HO
                        [4, "NUOC-NGOT", 200, ""],                # book = 200, delta = 0
                        [5, "MISSING-SKU", 12, ""],               # KHONG_THUOC_KHO
                    ]
                    policy_params = {
                        "warehouse": "KHO-HK",
                        "count_ref": "BBKK-2611-HK",
                        "cutoff_date": "30/11/2026",
                        "loss_rates": {"Gạo, ngũ cốc rời": "0.5", "Đường, bột rời": "0.5"},
                        "extended_schema": True,
                    }
                    dry = d1_resolvers.resolve_stocktake(snap_path, raw_rows, policy_params, plan_path=plan_path)
                    self.assertTrue(dry["ok"], dry)
                    self.assertEqual(len(dry["dropped_headers"]), 1)
                    self.assertEqual(
                        dry["answer"]["dieu_chinh"],
                        [
                            {"ma_hang": "GAO-NEP", "so_luong": -3, "phan_loai": "TRONG_DINH_MUC"},
                            {"ma_hang": "DUONG-VANG", "so_luong": -5, "phan_loai": "CHO_XU_LY"},
                        ],
                    )
                    self.assertEqual(
                        dry["answer"]["loai_khoi_bien_ban"],
                        [
                            {"dong": 3, "ma_ly_do": "HANG_GIU_HO"},
                            {"dong": 5, "ma_ly_do": "KHONG_THUOC_KHO"},
                        ],
                    )
                    self.assertEqual(dry["answer"]["tong_gia_tri_chenh_lech"], -3 * 30000 - 5 * 20000)

                    out = d1_resolvers.commit_and_verify_web_task(
                        plan_path,
                        cookie_file=cookie_file,
                        answer_path=out_path,
                        files_dir=files_dir,
                        instruction="loai_khoi_bien_ban tong_gia_tri_chenh_lech",
                    )
                    self.assertTrue(out["ok"])
                    self.assertEqual(inventory[("KHO-HK", "GAO-NEP")]["qty"], 997)
                    self.assertEqual(inventory[("KHO-HK", "DUONG-VANG")]["qty"], 495)

    def test_delivery_notes_outer_array_confirm_close_and_perturbation(self):
        orders_db = {
            "DMH-100": {
                "id": "DMH-100",
                "status": "Chờ giao",
                "warehouseId": "KHO-A",
                "supplierName": "Cty Alpha",
                "supplierTaxCode": "0102030405",
                "receipts": [],
                "lines": [
                    {"sku": "M1", "ordered": 10, "received": 0, "unitPrice": 1000},
                    {"sku": "M2", "ordered": 5, "received": 0, "unitPrice": 2000},
                ],
            },
            "DMH-101": {
                "id": "DMH-101",
                "status": "Đã hủy",
                "warehouseId": "KHO-A",
                "supplierName": "Cty Alpha",
                "supplierTaxCode": "0102030405",
                "receipts": [],
                "lines": [{"sku": "M1", "ordered": 4, "received": 0, "unitPrice": 1000}],
            },
            "DMH-102": {
                "id": "DMH-102",
                "status": "Chờ giao",
                "warehouseId": "KHO-A",
                "supplierName": "Cty Alpha",
                "supplierTaxCode": "0102030405",
                "receipts": [],
                "lines": [{"sku": "M2", "ordered": 5, "received": 0, "unitPrice": 2000}],
            },
        }
        cookie = "session=dn-test"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send(self, code, body, ctype="text/html; charset=utf-8", location=None):
                raw = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/quan-ly/don-mua/xem":
                    code = qs["ma"][0]
                    o = orders_db.get(code)
                    if not o:
                        self._send(404, "missing")
                        return
                    line_rows = "".join(
                        f"<tr><td>{ln['sku']}</td><td>N</td><td>c</td><td>{ln['ordered']}</td><td>{ln['received']}</td><td>0</td><td>{ln['unitPrice']}</td></tr>"
                        for ln in o["lines"]
                    )
                    rec_rows = "".join(
                        f"<tr><td>PN</td><td>d</td><td>{o['warehouseId']}</td><td>{r['deliveryNote']}</td><td>u</td><td></td></tr>"
                        for r in o["receipts"]
                    )
                    html = (
                        f"<html><body><h1>Đơn mua {code}</h1>"
                        f"<p>Nhà cung cấp: {o['supplierName']} · Mã số thuế: {o['supplierTaxCode']} Kho nhận: {o['warehouseId']} Ngày đặt: 01/11/2026</p>"
                        f"<p>Trạng thái: {o['status']}</p>"
                        f"<table><tr><th>Mã</th><th>T</th><th>ĐVT</th><th>Đặt</th><th>Đã nhận</th><th>Còn</th><th>Đơn giá</th></tr>{line_rows}</table>"
                        f"<table><tr><th>PN</th><th>Ngày</th><th>Kho</th><th>Số phiếu giao</th><th>N</th><th>Hủy</th></tr>{rec_rows}</table>"
                        "</body></html>"
                    )
                    self._send(200, html)
                else:
                    self._send(404, "not found")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8")).items()}
                if form.get("xac_nhan") != "1":
                    hidden = "".join(f"<input type='hidden' name='{k}' value='{v}'>" for k, v in form.items())
                    self._send(200, f"<title>Xác nhận thao tác</title><form method='post' action='{self.path}'>{hidden}<input type='hidden' name='xac_nhan' value='1'></form>")
                    return
                code = form["ma"]
                o = orders_db[code]
                if self.path == "/quan-ly/don-mua/nhap-kho":
                    o["receipts"].append({"deliveryNote": form["so_phieu_giao"]})
                    for ln in o["lines"]:
                        key = f"nhap_{ln['sku']}"
                        if key in form:
                            ln["received"] += int(form[key])
                elif self.path == "/quan-ly/don-mua/dong":
                    o["status"] = "Đã đóng"
                self._send(303, "", location=f"/quan-ly/don-mua/xem?ma={code}")

        with TemporaryDirectory() as tmp, _ServerFixture(Handler) as srv:
            root = Path(tmp)
            files_dir = root / "files"
            _make_minimal_pdf(files_dir / "quy_trinh_nhap_kho.pdf", "QUY TRINH\n1. DON_MUA_KHONG_HOP_LE (da huy, da dong)\n2. SAI_NCC\nHONG: ...\nGIAO_THUA: ...\nGIAO_THIEU: ...\n3. Dong don mua neu giao lan cuoi.")
            cookie_file = root / ".session"
            cookie_file.write_text(cookie, encoding="utf-8")
            snap_path = root / "snap.json"
            plan_path = root / "plan.json"
            out_path = root / "answer.json"

            d1_resolvers.discover_web_task(
                "d1.nhap-kho-theo-giao-hang",
                srv.url + "/quan-ly",
                cookie_file=cookie_file,
                files_dir=files_dir,
                order_codes=["DMH-100", "DMH-101", "DMH-102"],
                snapshot_path=snap_path,
                work_dir=root / "work",
            )
            fixture = d1_resolvers.load_snapshot(snap_path)
            fixture["counts"]["delivery_files"] = 3
            d1_resolvers.d1_tools.write_json_checked(snap_path, fixture)
            # Outer array shape from #53 + leading-zero tax code!
            raw_notes = [
                {"notes": [{"ref": "PG-1", "vendor": "Cty Alpha", "tax": "0102030405", "final": True, "lines": [["DMH-100", "M1", 12, 1], ["DMH-100", "M2", 3, "—"]]}]},
                {"notes": [{"ref": "PG-2", "vendor": "Cty Alpha", "tax": "0102030405", "final": False, "lines": [["DMH-101", "M1", 4, 0]]}]},
                {"notes": [{"ref": "PG-3", "vendor": "Cty Beta", "tax": "9999999999", "final": False, "lines": [["DMH-102", "M2", 2, 0]]}]},
            ]
            # Explicit opt-out conflicts with a policy that requires SAI_NCC.
            dry_on = d1_resolvers.resolve_delivery_notes(
                snap_path,
                raw_notes,
                {"check_supplier_mismatch": True, "allow_close_order": True, "include_total_value": True},
                plan_path=plan_path,
            )
            self.assertTrue(dry_on["ok"], dry_on)
            self.assertEqual(
                dry_on["answer"]["tu_choi"],
                [{"phieu_giao": "PG-2", "ma_ly_do": "DON_MUA_KHONG_HOP_LE"}, {"phieu_giao": "PG-3", "ma_ly_do": "SAI_NCC"}],
            )
            self.assertEqual(dry_on["answer"]["tong_gia_tri_nhap"], 10 * 1000 + 3 * 2000)

            dry_off = d1_resolvers.resolve_delivery_notes(
                snap_path,
                raw_notes,
                {"check_supplier_mismatch": False, "allow_close_order": False, "include_total_value": False},
                plan_path=root / "plan_off.json",
            )
            self.assertFalse(dry_off["ok"], dry_off)
            self.assertIn("SAI_NCC", dry_off["errors"][0])

            # Commit dry_on plan with 2-step confirm for BOTH receipt and close!
            out = d1_resolvers.commit_and_verify_web_task(
                plan_path,
                cookie_file=cookie_file,
                answer_path=out_path,
                files_dir=files_dir,
                instruction="tong_gia_tri_nhap",
            )
            self.assertTrue(out["ok"])
            self.assertEqual(orders_db["DMH-100"]["status"], "Đã đóng")
            self.assertEqual(orders_db["DMH-100"]["lines"][0]["received"], 10)
            self.assertEqual(orders_db["DMH-100"]["lines"][1]["received"], 3)


class PolicyTruncationSafetyTests(unittest.TestCase):
    def test_long_policy_pdf_digest_stays_under_stdout_limit(self):
        with TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "quy_che_long.pdf"
            body = "QUY CHE KIEM KE\nMo dau dai dong.\n" + "\n".join(
                f"{i}. Dieu khoan {i}: ty le {i}% va ma MA_{i} ap dung cho tat ca cac kho muc tieu."
                for i in range(1, 55)
            )
            _make_minimal_pdf(pdf, body)
            raw = d1_tools.read_pdf_text(pdf, layout=False)["text"]
            self.assertGreater(len(raw), 3200)
            digest = d1_resolvers._compact_policy_text(raw, max_chars=2000)
            summary = d1_resolvers.format_discovery_summary(
                {
                    "family": "d1.dieu-chinh-ton-kho",
                    "skin": "/erp",
                    "origin": "http://shop.local:8080",
                    "snapshot_path": "/tmp/d1_snapshot.json",
                    "counts": {"inventory_skus": 50},
                    "document_mode": "pdf_stocktake",
                    "policy_char_count": len(raw),
                    "policy_page_count": 1,
                    "policy_digest": digest,
                }
            )
            self.assertLess(len(summary), 2900)
            chunk = d1_tools.read_pdf_chunk(pdf, start=1800, length=1800)
            self.assertLessEqual(len(chunk["text"]), 1800)
            self.assertTrue(chunk["text"])

    @unittest.skipUnless(any(PUBLIC.glob("d1.*/environment/files/quy_*.pdf")), "Public dataset not installed")
    def test_public_policy_digests_fit_stdout_budget(self):
        for pdf_path in sorted(PUBLIC.glob("d1.*/environment/files/quy_*.pdf")):
            with self.subTest(pdf=str(pdf_path.relative_to(PUBLIC))):
                raw = d1_tools.read_pdf_text(pdf_path, layout=False)["text"]
                digest = d1_resolvers._compact_policy_text(raw, max_chars=2000)
                summary = d1_resolvers.format_discovery_summary(
                    {
                        "family": "d1.dieu-chinh-ton-kho",
                        "skin": "/erp",
                        "origin": "http://shop.local:8080",
                        "snapshot_path": "/tmp/d1_snapshot.json",
                        "counts": {"inventory_skus": 50},
                        "document_mode": "png_stocktake",
                        "image_paths": ["/tmp/1.png", "/tmp/2.png", "/tmp/3.png", "/tmp/4.png"],
                        "policy_char_count": len(raw),
                        "policy_page_count": 2,
                        "policy_digest": digest,
                    }
                )
                self.assertLess(len(summary), 3000)

    def test_s0101_2506_char_policy_is_not_truncated(self):
        """Reproduces jobs/d1-hybrid-test s0101 S02-S06 where 2506-char policy lost final 'mục 4.'."""
        with TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "quy_che_dinh_gia_ban.pdf"
            body = (
                "QUY CHE DINH GIA BAN\n"
                + ("1. Mo ta quy che dai.\n" * 6)
                + ("2. Noi dung chi tiet quy tac tinh gia.\n" * 58)
                + "6. Bao cao. Ghi kem ma ly do o muc 4."
            )
            _make_minimal_pdf(pdf, body)
            raw = d1_tools.read_pdf_text(pdf, layout=False)["text"]
            self.assertGreaterEqual(len(raw), 2450)
            self.assertLessEqual(len(raw), 2650)
            digest = d1_resolvers._compact_policy_text(raw, max_chars=2550)
            self.assertNotIn("Xem tiep", digest)
            self.assertIn("muc 4.", digest)
            summary = d1_resolvers.format_discovery_summary(
                {
                    "family": "d1.cap-nhat-gia-hang-loat",
                    "skin": "/",
                    "origin": "http://shop.local:8080",
                    "snapshot_path": "/tmp/d1_snapshot.json",
                    "counts": {"products": 2023, "pages": 81},
                    "document_mode": "png_notice",
                    "image_paths": ["/app/files/thong_bao_gia/a.png"],
                    "policy_char_count": len(raw),
                    "policy_page_count": 2,
                    "policy_digest": digest,
                }
            )
            self.assertLess(len(summary), 3000)
            self.assertIn("muc 4.", summary)
            self.assertNotIn("read_pdf_chunk", summary)

        # Also check the real public s0101 PDF when available (read-only).
        s0101_pdf = PUBLIC / "d1.cap-nhat-gia-hang-loat.s0101/environment/files/quy_che_dinh_gia_ban.pdf"
        if s0101_pdf.is_file():
            raw_real = d1_tools.read_pdf_text(s0101_pdf, layout=False)["text"]
            digest_real = d1_resolvers._compact_policy_text(raw_real, max_chars=2550)
            self.assertNotIn("Xem tiep", digest_real)
            self.assertIn("mục 4.", digest_real)
            summary_real = d1_resolvers.format_discovery_summary(
                {
                    "family": "d1.cap-nhat-gia-hang-loat",
                    "skin": "/",
                    "origin": "http://shop.local:8080",
                    "snapshot_path": "/tmp/d1_snapshot.json",
                    "counts": {"products": 2023, "pages": 81},
                    "document_mode": "png_notice",
                    "image_paths": [
                        "/app/files/thong_bao_gia/thong_bao_dieu_chinh_gia.png",
                        "/tmp/d1_work/notice_crops/01___top.png",
                        "/tmp/d1_work/notice_crops/01___bottom.png",
                    ],
                    "policy_char_count": len(raw_real),
                    "policy_page_count": 2,
                    "policy_digest": digest_real,
                }
            )
            self.assertLess(len(summary_real), 3000)
            self.assertIn("mục 4.", summary_real)
            self.assertNotIn("read_pdf_chunk", summary_real)


class HybridPatchRegressionTests(unittest.TestCase):
    def test_auto_probe_skin_when_base_url_omits_suffix(self):
        """Reproduces jobs/d1-hybrid-test s0103: bare http://shop.local:8080 on /quan-ly server."""
        cases = (
            ("quan_ly_redirect", "/quan-ly"),
            ("quan_ly_html_links", "/quan-ly"),
            ("erp_html_links", "/erp"),
            ("spa_root", "/"),
        )
        for mode, expected_skin in cases:
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                product = {
                    "sku": "SP773139",
                    "name": "Sua bot",
                    "unit": "hop",
                    "category": "Sua",
                    "supplier": "NCC Phuoc Loc",
                    "supplier_sku": "PL01",
                    "status": "Đang bán",
                    "cost": 400000,
                    "price": 500000,
                }

                class ProbeHandler(BaseHTTPRequestHandler):
                    def log_message(self, *_):
                        pass

                    def _send(self, code, body, ctype="text/html; charset=utf-8", location=None):
                        raw = body.encode("utf-8") if isinstance(body, str) else body
                        self.send_response(code)
                        self.send_header("Content-Type", ctype)
                        if location:
                            self.send_header("Location", location)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)

                    def do_GET(self):
                        parsed = urlsplit(self.path)
                        if parsed.path == "/":
                            if mode == "quan_ly_redirect":
                                self._send(302, "", location="/quan-ly")
                            elif mode == "quan_ly_html_links":
                                self._send(200, "<html><body><a href='/quan-ly/hang-hoa'>Hang hoa</a></body></html>")
                            elif mode == "erp_html_links":
                                self._send(200, "<html><body><a href='/erp?m=hang-hoa'>Hang hoa</a></body></html>")
                            else:
                                self._send(200, "<html><body>Đang tải ứng dụng…<script src='/app.js'></script></body></html>")
                        elif parsed.path == "/quan-ly" and mode.startswith("quan_ly"):
                            self._send(200, "<html><body><a href='/quan-ly/hang-hoa'>Hang hoa</a></body></html>")
                        elif parsed.path == "/quan-ly/hang-hoa" and mode.startswith("quan_ly"):
                            html = (
                                "<table><tr><th>Mã</th><th>Tên</th><th>ĐVT</th><th>Nhóm</th><th>NCC</th><th>MNCC</th><th>GN</th><th>GB</th><th>TT</th></tr>"
                                f"<tr><td>{product['sku']}</td><td>{product['name']}</td><td>{product['unit']}</td>"
                                f"<td>{product['category']}</td><td>{product['supplier']}</td><td>{product['supplier_sku']}</td>"
                                f"<td>{product['cost']}</td><td>{product['price']}</td><td>{product['status']}</td></tr></table>"
                            )
                            self._send(200, html)
                        elif parsed.path == "/erp" and mode == "erp_html_links":
                            qs = parse_qs(parsed.query)
                            if qs.get("m") == ["hang-hoa"]:
                                html = (
                                    "<span class='dem'>1</span>"
                                    "<table><tr><th>M</th><th>T</th><th>D</th><th>N</th><th>NCC</th><th>MNCC</th><th>TT</th><th>GN</th><th>GB</th></tr>"
                                    f"<tr><td>{product['sku']}</td><td>{product['name']}</td><td>{product['unit']}</td>"
                                    f"<td>{product['category']}</td><td>NCC-1 - {product['supplier']}</td><td>{product['supplier_sku']}</td>"
                                    f"<td><span title='{product['status']}'>DB</span></td>"
                                    f"<td><input name='GN[{product['sku']}]' value='{product['cost']}'></td>"
                                    f"<td><input name='GB[{product['sku']}]' value='{product['price']}'></td></tr></table>"
                                )
                                self._send(200, html)
                            else:
                                self._send(200, "<html><body><a href='/erp?m=hang-hoa'>Hang hoa</a></body></html>")
                        elif parsed.path == "/api/v1/products" and mode == "spa_root":
                            item = {
                                "sku": product["sku"],
                                "name": product["name"],
                                "unit": product["unit"],
                                "category": product["category"],
                                "supplierName": product["supplier"],
                                "supplierSku": product["supplier_sku"],
                                "status": product["status"],
                                "cost": product["cost"],
                                "price": product["price"],
                            }
                            self._send(200, json.dumps({"items": [item], "total": 1, "nextOffset": None}), "application/json")
                        else:
                            self._send(404, "not found")

                root = Path(tmp)
                files_dir = root / "files"
                _make_minimal_pdf(files_dir / "quy_che_dinh_gia_ban.pdf", "QUY CHE")
                cookie_file = root / ".session"
                cookie_file.write_text("session=probe", encoding="utf-8")
                snap_path = root / "snap.json"

                with _ServerFixture(ProbeHandler) as srv:
                    # Pass BARE origin without /quan-ly or /erp!
                    info = d1_resolvers.discover_web_task(
                        "d1.cap-nhat-gia-hang-loat",
                        srv.url,
                        cookie_file=cookie_file,
                        files_dir=files_dir,
                        snapshot_path=snap_path,
                        work_dir=root / "work",
                    )
                    self.assertEqual(info["skin"], expected_skin)
                    self.assertEqual(info["counts"]["products"], 1)
                    snap = json.loads(snap_path.read_text(encoding="utf-8"))
                    self.assertEqual(snap["skin"], expected_skin)
                    self.assertTrue(snap["base_url"].endswith(expected_skin))

    def test_preview_key_and_format_plan_summary_all_resolvers(self):
        """Reproduces s0101 S07 where model printed res.get('preview', []) and got empty stdout."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_snap = {
                "skin": "/erp",
                "base_url": "http://shop.local:8080/erp",
                "files_before_hashes": {},
                "catalog": {
                    "SP01": {
                        "sku": "SP01", "name": "A", "unit": "c", "category": "Cat",
                        "supplier": "NCC", "supplier_sku": "S1", "status": "Đang bán",
                        "cost": 10000, "price": 12000,
                    }
                },
            }
            pr = d1_resolvers.resolve_price_updates(
                p_snap, [{"supplier_sku": "S1", "raw_value": "12000"}],
                {"mode": "supplier_notice", "supplier": "NCC", "margins": {"Cat": 20}, "rounding_step": 1000},
                plan_path=root / "p.json",
            )
            self.assertTrue(pr["ok"])
            self.assertEqual(pr["preview"], pr["targets_preview"])
            self.assertEqual(len(pr["preview"]), 1)
            ps = d1_resolvers.format_plan_summary(pr)
            self.assertLess(len(ps), 1500)
            self.assertIn("OK: True", ps)
            self.assertIn("SP01", ps)
            self.assertIn("commit_and_verify_web_task", ps)

            s_snap = {
                "skin": "/erp", "base_url": "http://shop.local:8080/erp",
                "warehouse": "KHO-A", "cutoff_date": "2026-11-30", "count_ref": "BB-1",
                "inventory": {"M1": {"sku": "M1", "quantity": 100, "category": "G", "unit_cost": 1000}},
                "movements_after_cutoff": {}, "prior_adjustments": {}, "files_before_hashes": {},
            }
            sr = d1_resolvers.resolve_stocktake(
                s_snap, [[1, "M1", 95, ""]], {"loss_rates": {"G": "1"}}, plan_path=root / "s.json"
            )
            self.assertTrue(sr["ok"])
            self.assertEqual(len(sr["preview"]), 1)
            self.assertIn("M1", d1_resolvers.format_plan_summary(sr))

            d_snap = {
                "skin": "/erp", "base_url": "http://shop.local:8080/erp", "files_before_hashes": {},
                "orders": {
                    "DMH-1": {
                        "id": "DMH-1", "status": "Chờ giao", "warehouse": "KHO-A",
                        "vendor": "NCC", "tax": "0101", "receipts": [],
                        "lines": {"M1": {"ordered": 10, "received": 0, "unit_price": 1000}},
                    }
                },
            }
            dr = d1_resolvers.resolve_delivery_notes(
                d_snap, {"notes": [{"ref": "PG-1", "vendor": "NCC", "tax": "0101", "final": False, "lines": [["DMH-1", "M1", 8, 0]]}]},
                {"discrepancy_codes": ["GIAO_THIEU"]}, plan_path=root / "d.json",
            )
            self.assertTrue(dr["ok"])
            self.assertEqual(len(dr["preview"]), 1)
            self.assertIn("PG-1", d1_resolvers.format_plan_summary(dr))

    def test_dang_khuyen_mai_on_spa_skin_and_validation(self):
        """Verifies live /api/v1/products/{sku} promotion lookup on skin '/' (`mot-trang`)."""
        promos_by_sku = {
            "SP1": [{"status": "Kích hoạt", "validFrom": "2026-11-19", "validTo": "2026-11-30"}],  # inclusive start -> HIT
            "SP2": [{"status": "Kích hoạt", "validFrom": "2026-11-01", "validTo": "2026-11-19"}],  # inclusive end -> HIT
            "SP3": [{"status": "Tạm dừng", "validFrom": "2026-11-01", "validTo": "2026-11-30"}],   # paused -> NOT hit
            "SP4": [{"status": "Kích hoạt", "validFrom": "2026-11-20", "validTo": "2026-11-30"}],  # future -> NOT hit
            "SP5": [{"status": "Kích hoạt", "valid_from": "01/11/2026", "valid_to": "30/11/2026"}],  # alt keys DD/MM/YYYY -> HIT
            "SP6": [{"status": "Kích hoạt", "validFrom": "2026-11-01", "validTo": "2026-11-30"}],  # discontinued wins over promo
        }

        class PromoHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                sku = self.path.rsplit("/", 1)[1]
                body = json.dumps({"sku": sku, "promotions": promos_by_sku.get(sku, [])}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with TemporaryDirectory() as tmp, _ServerFixture(PromoHandler) as srv:
            root = Path(tmp)
            cookie_file = root / ".session"
            cookie_file.write_text("session=promo", encoding="utf-8")
            catalog = {
                f"SP{i}": {
                    "sku": f"SP{i}", "name": f"P{i}", "unit": "c", "category": "Cat",
                    "supplier": "NCC", "supplier_sku": f"K{i}",
                    "status": "Ngừng kinh doanh" if i == 6 else "Đang bán",
                    "cost": 10000, "price": 12000,
                }
                for i in range(1, 7)
            }
            snap = {"skin": "/", "base_url": srv.url + "/", "catalog": catalog, "files_before_hashes": {}}
            items = [{"supplier_sku": f"K{i}", "raw_value": "20000"} for i in range(1, 7)]

            # Missing effective_date MUST error instead of silently skipping promo checks.
            err_res = d1_resolvers.resolve_price_updates(
                snap, items,
                {"mode": "supplier_notice", "supplier": "NCC", "margins": {"Cat": 20}, "rounding_step": 1000,
                 "exception_order": ["NGUNG_KINH_DOANH", "DANG_KHUYEN_MAI", "KHONG_GIAM_GIA_BAN"]},
                plan_path=root / "bad.json", cookie_file=cookie_file,
            )
            self.assertFalse(err_res["ok"])
            self.assertTrue(any("effective_date" in e for e in err_res["errors"]))

            res = d1_resolvers.resolve_price_updates(
                snap, items,
                {"mode": "supplier_notice", "supplier": "NCC", "effective_date": "19/11/2026",
                 "margins": {"Cat": 20}, "rounding_step": 1000,
                 "exception_order": ["NGUNG_KINH_DOANH", "DANG_KHUYEN_MAI", "KHONG_GIAM_GIA_BAN"]},
                plan_path=root / "good.json", cookie_file=cookie_file,
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["promo_checked"], 6)
            self.assertEqual(res["promo_hits"], ["SP1", "SP2", "SP5"])
            self.assertEqual(res["answer"]["da_doi_gia_ban"], ["SP3", "SP4"])
            self.assertEqual(
                res["answer"]["giu_gia_ban"],
                [
                    {"ma_hang": "SP1", "ma_ly_do": "DANG_KHUYEN_MAI"},
                    {"ma_hang": "SP2", "ma_ly_do": "DANG_KHUYEN_MAI"},
                    {"ma_hang": "SP5", "ma_ly_do": "DANG_KHUYEN_MAI"},
                    {"ma_hang": "SP6", "ma_ly_do": "NGUNG_KINH_DOANH"},
                ],
            )
            summary = d1_resolvers.format_plan_summary(res)
            self.assertIn("PROMO_CHECKED: 6", summary)
            self.assertIn("SP5", summary)


class PerturbationTests(unittest.TestCase):
    def test_price_and_stocktake_parameter_perturbations(self):
        # Price rounding step 500 vs 1000 and margin 10% vs 25%
        snap = {
            "skin": "/erp",
            "base_url": "http://shop.local:8080/erp",
            "files_before_hashes": {},
            "catalog": {
                "SP001": {
                    "sku": "SP001", "name": "A", "unit": "cái", "category": "Nước",
                    "supplier": "NCC X", "supplier_sku": "X1", "status": "Đang bán",
                    "cost": 10000, "price": 10000,
                }
            },
        }
        r1 = d1_resolvers.resolve_price_updates(
            snap,
            [{"supplier_sku": "X1", "raw_value": "10100"}],
            {"mode": "supplier_notice", "supplier": "NCC X", "margins": {"Nước": 10}, "rounding_step": 500, "exception_order": ["KHONG_GIAM_GIA_BAN"]},
            plan_path="/tmp/d1_test_p1.json",
        )
        r2 = d1_resolvers.resolve_price_updates(
            snap,
            [{"supplier_sku": "X1", "raw_value": "10100"}],
            {"mode": "supplier_notice", "supplier": "NCC X", "margins": {"Nước": 25}, "rounding_step": 1000, "exception_order": ["KHONG_GIAM_GIA_BAN"]},
            plan_path="/tmp/d1_test_p2.json",
        )
        self.assertTrue(r1["ok"] and r2["ok"])
        # 10100 * 1.10 = 11110 -> ceil 500 = 11500; 10100 * 1.25 = 12625 -> ceil 1000 = 13000
        self.assertEqual(r1["targets_preview"][0]["new"], [10100, 11500])
        self.assertEqual(r2["targets_preview"][0]["new"], [10100, 13000])

        # Stocktake loss_rates 0.5% vs 2% flips TRONG_DINH_MUC / CHO_XU_LY
        st_snap = {
            "skin": "/erp",
            "base_url": "http://shop.local:8080/erp",
            "warehouse": "KHO-Z",
            "cutoff_date": "2026-12-01",
            "count_ref": "BB-Z",
            "inventory": {"SKU-Z": {"sku": "SKU-Z", "quantity": 1000, "category": "Hàng rời", "unit_cost": 5000}},
            "movements_after_cutoff": {},
            "prior_adjustments": {},
            "files_before_hashes": {},
        }
        s1 = d1_resolvers.resolve_stocktake(
            st_snap, [[1, "SKU-Z", 990, ""]],
            {"loss_rates": {"Hàng rời": "0.5"}, "extended_schema": False},
            plan_path="/tmp/d1_test_s1.json",
        )
        s2 = d1_resolvers.resolve_stocktake(
            st_snap, [[1, "SKU-Z", 990, ""]],
            {"loss_rates": {"Hàng rời": "2"}, "extended_schema": False},
            plan_path="/tmp/d1_test_s2.json",
        )
        self.assertEqual(s1["answer"]["dieu_chinh"][0]["phan_loai"], "CHO_XU_LY")
        self.assertEqual(s2["answer"]["dieu_chinh"][0]["phan_loai"], "TRONG_DINH_MUC")


if __name__ == "__main__":
    unittest.main()

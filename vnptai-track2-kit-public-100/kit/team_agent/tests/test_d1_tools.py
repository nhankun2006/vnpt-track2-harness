"""Offline unit & mock-server tests for team_agent.d1_tools (#50, #51, #52, #53)."""
from __future__ import annotations

import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

from team_agent import d1_tools


def _make_png(color=(255, 255, 255), size=(1280, 720), patch_box=None, patch_color=(200, 0, 0)) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, color)
    if patch_box is not None:
        draw = ImageDraw.Draw(img)
        draw.rectangle(patch_box, fill=patch_color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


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


class ErpHelperTests(unittest.TestCase):
    def test_parse_vnd_int_variants(self):
        self.assertEqual(d1_tools.parse_vnd_int(46000), 46000)
        self.assertEqual(d1_tools.parse_vnd_int("46.000"), 46000)
        self.assertEqual(d1_tools.parse_vnd_int("1.234.567 đ"), 1234567)
        self.assertEqual(d1_tools.parse_vnd_int("-15"), -15)
        self.assertEqual(d1_tools.parse_vnd_int("−2.500₫"), -2500)
        self.assertEqual(d1_tools.parse_vnd_int("1,200,000"), 1200000)
        for bad in (True, False, None, "", "STT", "12.34"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    d1_tools.parse_vnd_int(bad)

    def test_quan_ly_two_step_confirmation_commit_and_verify(self):
        """Covers #51: HTTP 200 'Xác nhận thao tác' with hidden xac_nhan=1 must not be treated as saved."""
        db = {"SP370022": {"cost": 40700, "price": 49000}}
        post_log = []
        expected_cookie = "session=secret-token-xyz123"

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
                if self.headers.get("Cookie") != expected_cookie:
                    self._send(200, "<html><body>Chưa đăng nhập</body></html>")
                    return
                parsed = urlsplit(self.path)
                if parsed.path == "/quan-ly/hang-hoa":
                    qs = parse_qs(parsed.query)
                    page = qs.get("trang", ["1"])[0]
                    html = (
                        "<html><body><table><tr><th>Mã</th><th>Giá nhập</th><th>Giá bán</th></tr>"
                        f"<tr><td>SP370022</td><td>{db['SP370022']['cost']}</td><td>{db['SP370022']['price']}</td></tr>"
                        "</table>"
                        f"<div class='trang'><a href='/quan-ly/hang-hoa?trang=1'>1</a>"
                        f"<a href='/quan-ly/hang-hoa?trang=2'>2</a></div><p>Page {page}</p></body></html>"
                    )
                    self._send(200, html)
                elif parsed.path == "/quan-ly/hang-hoa/xem":
                    sku = parse_qs(parsed.query)["ma"][0]
                    item = db[sku]
                    self._send(200, f"<p>{sku}</p><p>{item['cost']}</p><p>{item['price']}</p>")
                elif parsed.path == "/api/v1/products":
                    offset = int(parse_qs(parsed.query).get("offset", ["0"])[0])
                    all_items = [{"sku": "SP1"}, {"sku": "SP2"}, {"sku": "SP3"}]
                    chunk = all_items[offset:offset + 2]
                    next_off = offset + len(chunk) if offset + len(chunk) < len(all_items) else None
                    self._send(
                        200,
                        json.dumps({"items": chunk, "nextOffset": next_off, "total": len(all_items)}),
                        ctype="application/json",
                    )
                else:
                    self._send(404, "not found")

            def do_POST(self):
                if self.headers.get("Cookie") != expected_cookie:
                    self._send(303, "", location="/auth/login")
                    return
                length = int(self.headers.get("Content-Length", "0"))
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8")).items()}
                post_log.append((self.path, form))

                if self.path == "/quan-ly/hang-hoa/doi-gia":
                    if form.get("xac_nhan") != "1":
                        confirm_html = (
                            "<html><head><title>Xác nhận thao tác · Quản trị Phúc An Mart</title></head>"
                            "<body><h1>Xác nhận thao tác</h1>"
                            "<form method='post' action='/quan-ly/hang-hoa/doi-gia'>"
                            f"<input type='hidden' name='ma' value='{form['ma']}'>"
                            f"<input type='hidden' name='gia_nhap' value='{form['gia_nhap']}'>"
                            f"<input type='hidden' name='gia_ban' value='{form['gia_ban']}'>"
                            "<input type='hidden' name='xac_nhan' value='1'>"
                            "<button type='submit'>Xác nhận</button></form></body></html>"
                        )
                        self._send(200, confirm_html)
                        return
                    db[form["ma"]] = {"cost": int(form["gia_nhap"]), "price": int(form["gia_ban"])}
                    self._send(303, "", location=f"/quan-ly/hang-hoa/xem?ma={form['ma']}")
                elif self.path == "/quan-ly/stuck-confirm":
                    confirm_html = (
                        "<html><head><title>Xác nhận thao tác</title></head>"
                        "<body><form method='post' action='/quan-ly/stuck-confirm'>"
                        "<input type='hidden' name='xac_nhan' value='1'></form></body></html>"
                    )
                    self._send(200, confirm_html)
                elif self.path == "/quan-ly/validation-err":
                    self._send(200, "<html><body><div class='alert-danger'>Số lượng không hợp lệ</div></body></html>")
                else:
                    self._send(404, "not found")

        with TemporaryDirectory() as tmp, _ServerFixture(Handler) as srv:
            cookie_file = Path(tmp) / ".session"
            cookie_file.write_text(expected_cookie, encoding="utf-8")

            with d1_tools.erp_client(srv.url + "/quan-ly", cookie_file) as client:
                # Never leak cookie value in repr
                self.assertNotIn("secret-token-xyz123", repr(client))

                # 1. Without auto_confirm, step 1 returns confirm_required and DB is untouched
                res_no_confirm = client.submit_form(
                    "/quan-ly/hang-hoa/doi-gia",
                    {"ma": "SP370022", "gia_nhap": 46000, "gia_ban": 56000},
                    auto_confirm=False,
                    raise_on_error=False,
                )
                self.assertFalse(res_no_confirm["ok"])
                self.assertFalse(res_no_confirm["committed"])
                self.assertTrue(res_no_confirm["confirm_required"])
                self.assertEqual(db["SP370022"], {"cost": 40700, "price": 49000})

                # 2. With auto_confirm=True, step 2 posts xac_nhan=1 and actually mutates DB
                res = client.submit_form(
                    "/quan-ly/hang-hoa/doi-gia",
                    {"ma": "SP370022", "gia_nhap": 46000, "gia_ban": 56000},
                    auto_confirm=True,
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["committed"])
                self.assertTrue(res["confirmed"])
                self.assertEqual(res["confirm_steps"], 1)
                self.assertEqual(db["SP370022"], {"cost": 46000, "price": 56000})
                self.assertEqual(post_log[-1][1]["xac_nhan"], "1")

                # 3. Stuck confirmation page raises RuntimeError instead of pretending success
                with self.assertRaises(RuntimeError) as ctx:
                    client.submit_form("/quan-ly/stuck-confirm", {"ma": "X"}, auto_confirm=True, max_confirm_steps=1)
                self.assertIn("Confirmation required or stuck", str(ctx.exception))

                # 4. HTML validation error raises RuntimeError
                with self.assertRaises(RuntimeError) as ctx2:
                    client.submit_form("/quan-ly/validation-err", {"ma": "X"})
                self.assertIn("Số lượng không hợp lệ", str(ctx2.exception))

                # 5. Paginated HTML and JSON reads (including gap synthesis & ignoring unrelated ?m=ncc links)
                pages = client.get_html_paginated("/quan-ly/hang-hoa")
                self.assertEqual(len(pages), 2)
                self.assertEqual(pages[0]["tables"][0]["rows"][0]["Giá bán"], "56000")
                items = client.get_json_paginated("/api/v1/products")
                self.assertEqual([x["sku"] for x in items], ["SP1", "SP2", "SP3"])

                gap_html = (
                    "<a href='/erp?m=ncc'>NCC</a>"
                    "<div class='trang'><a href='/erp?m=hang-hoa&trang=1'>1</a>"
                    "<a href='/erp?m=hang-hoa&trang=2'>2</a>"
                    "<a href='/erp?m=hang-hoa&trang=4'>4</a></div>"
                )
                links = d1_tools.extract_pagination_links(gap_html, "http://shop.local:8080/erp?m=hang-hoa")
                self.assertEqual(
                    links,
                    [
                        "http://shop.local:8080/erp?m=hang-hoa&trang=2",
                        "http://shop.local:8080/erp?m=hang-hoa&trang=3",
                        "http://shop.local:8080/erp?m=hang-hoa&trang=4",
                    ],
                )

            # 6. Bad cookie triggers session expired error
            bad_cookie = Path(tmp) / ".bad_session"
            bad_cookie.write_text("session=wrong", encoding="utf-8")
            with d1_tools.erp_client(srv.url + "/quan-ly", bad_cookie) as bad_client:
                with self.assertRaises(RuntimeError):
                    bad_client.get("/quan-ly/hang-hoa")

    def test_parse_html_tables_preserves_erp_inputs_and_titles(self):
        html = (
            "<table><tr><th>Mã</th><th>Trạng thái</th><th>Giá nhập</th></tr>"
            "<tr><td>SP01</td><td><span class='tt-ma' title='Ngừng kinh doanh'>NKD</span></td>"
            "<td><input name='GN[SP01]' value='15000'></td></tr></table>"
        )
        tables = d1_tools.parse_html_tables(html, base_url="http://shop.local:8080/erp")
        self.assertEqual(len(tables), 1)
        row_raw = tables[0]["raw_rows"][0]
        self.assertEqual(row_raw[1]["titles"], ["Ngừng kinh doanh"])
        self.assertEqual(row_raw[2]["inputs"], [{"name": "GN[SP01]", "value": "15000", "type": "text"}])


class DocumentAndTableNormalizerTests(unittest.TestCase):
    def test_clean_count_rows_strips_header_and_warns_on_all_giu_ho(self):
        """Covers #52: header 'STT' must not raise int('STT') ValueError; flag all-rows giữ hộ."""
        raw = [
            ["STT", "Mã hàng", "Số lượng theo kiểm kê", "Ghi chú"],
            [1, "DUONG - VANG", "702", ""],
            [2, "NK-MT24", 10, "Hàng giữ hộ Siêu thị mini An Phú"],
            [3, "NK-MT24", 282, ""],
        ]
        res = d1_tools.clean_count_rows(raw, expected_count=3)
        self.assertTrue(res["valid"], res)
        self.assertEqual(len(res["dropped_headers"]), 1)
        self.assertEqual(res["rows"][0]["sku"], "DUONG-VANG")
        self.assertEqual(res["rows"][0]["qty"], 702)
        self.assertEqual(res["rows"][1]["note"], "Hàng giữ hộ Siêu thị mini An Phú")
        self.assertEqual(res["rows"][2]["note"], "")
        self.assertEqual(res["warnings"], [])

        # Simulate s0103 bug: model copies 'hàng giữ hộ' onto every single row
        all_held = [
            [1, "A-1", 10, "hàng giữ hộ"],
            [2, "A-2", 20, "hàng giữ hộ"],
            [3, "A-3", 30, "hàng giữ hộ"],
        ]
        res_held = d1_tools.clean_count_rows(all_held)
        self.assertTrue(res_held["valid"])
        self.assertTrue(any("giữ hộ" in w for w in res_held["warnings"]))

        # Invalid quantity returns friendly error instead of raw crash
        bad = [[1, "A-1", -5, ""], [3, "A-2", "abc", ""]]
        res_bad = d1_tools.clean_count_rows(bad)
        self.assertFalse(res_bad["valid"])
        self.assertTrue(res_bad["errors"])

    def test_normalize_delivery_notes_all_json_shapes(self):
        """Covers #53: handle object, outer array of {notes:[...]}, direct list, and fenced JSON."""
        n1 = {"ref": "PG-01", "vendor": "A", "tax": "0101", "final": False, "lines": [["DMH-1", "M1", 10, ""]]}
        n2 = {"ref": "PG-02", "vendor": "B", "tax": "0202", "final": True, "lines": [["DMH-2", "M2", 5, "—"]]}
        n3 = {"ref": "PG-03", "vendor": "C", "tax": "0303", "final": False, "lines": [["DMH-3", "M3", 8, 2]]}

        for label, payload in (
            ("dict_notes", {"notes": [n1, n2, n3]}),
            ("outer_array_wrapped_notes", [{"notes": [n1]}, {"notes": [n2]}, {"notes": [n3]}]),
            ("direct_list", [n1, n2, n3]),
            ("fenced_prose", "Kết quả:\n```json\n" + json.dumps([{"notes": [n1]}, {"notes": [n2]}, {"notes": [n3]}]) + "\n```"),
        ):
            with self.subTest(shape=label):
                res = d1_tools.normalize_delivery_notes(payload, expected_count=3)
                self.assertTrue(res["valid"], res)
                self.assertEqual([n["ref"] for n in res["notes"]], ["PG-01", "PG-02", "PG-03"])
                self.assertEqual(res["notes"][0]["lines"][0]["broken"], 0)
                self.assertEqual(res["notes"][1]["lines"][0]["broken"], 0)
                self.assertEqual(res["notes"][2]["lines"][0]["broken"], 2)

        # Rejects broken > actual and count mismatch
        bad = {"notes": [{"ref": "PG-1", "vendor": "A", "tax": "01", "final": False, "lines": [["DMH-1", "M1", 3, 5]]}]}
        res_bad = d1_tools.normalize_delivery_notes(bad, expected_count=2)
        self.assertFalse(res_bad["valid"])
        self.assertGreaterEqual(len(res_bad["errors"]), 2)

    def test_prepare_document_views_and_zoom_sheets(self):
        from PIL import Image

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "doc.png"
            src.write_bytes(_make_png(size=(1100, 600)))
            views = d1_tools.prepare_document_views([src], root / "crops", preset="delivery_note", scale=1.5)
            self.assertEqual(len(views), 1)
            self.assertEqual(set(views[0]["crops"]), {"header", "table", "footer"})
            for meta in views[0]["crops"].values():
                with Image.open(meta["path"]) as im:
                    self.assertEqual(list(im.size), meta["size"])

            sheets = d1_tools.build_image_zoom_sheets([src, src], root / "sheets", items_per_sheet=2, cols=1)
            self.assertEqual(len(sheets), 1)
            self.assertTrue(Path(sheets[0]["sheet_path"]).is_file())


class GuiHelperAndGuardTests(unittest.TestCase):
    def test_compare_images_ignores_top_panel_clock_tick(self):
        with TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.png"
            b = Path(tmp) / "b.png"
            c = Path(tmp) / "c.png"
            a.write_bytes(_make_png())
            # Change only top panel area (y < 36)
            b.write_bytes(_make_png(patch_box=(1100, 5, 1250, 25), patch_color=(0, 0, 0)))
            # Change main viewport
            c.write_bytes(_make_png(patch_box=(200, 200, 500, 400), patch_color=(20, 100, 200)))

            ab = d1_tools.compare_images(a, b)
            self.assertTrue(ab["screen_changed"])
            self.assertFalse(ab["viewport_changed"])

            ac = d1_tools.compare_images(a, c)
            self.assertTrue(ac["screen_changed"])
            self.assertTrue(ac["viewport_changed"])
            self.assertGreater(ac["changed_ratio"], 0.01)

    def test_gui_client_guards_pdf_gate_and_grid(self):
        """Covers #50: pipe rejection, no-progress/repetition guard, PDF-open gate, grid overlay."""
        state = {"screen": _make_png(), "actions": []}
        expected_auth = "Bearer gui-secret-token"

        class GuiHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.headers.get("Authorization") != expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path == "/v1/screenshot":
                    raw = state["screen"]
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if self.headers.get("Authorization") != expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                state["actions"].append(payload)
                if payload.get("x") == 500 and payload.get("y") == 500:
                    state["screen"] = _make_png(patch_box=(100, 100, 800, 600), patch_color=(240, 240, 200))
                self.send_response(200)
                self.end_headers()

        with TemporaryDirectory() as tmp, _ServerFixture(GuiHandler) as srv:
            work = Path(tmp) / "work"
            tok = Path(tmp) / ".gui_token"
            tok.write_text("gui-secret-token", encoding="utf-8")

            gc = d1_tools.gui_client(srv.url, tok, work_dir=work)
            self.assertNotIn("gui-secret-token", repr(gc))

            # PDF-open gate blocks decisions before PDF is opened
            with self.assertRaises(RuntimeError):
                gc.require_pdf_opened()

            # Reject pipe-delimited enum strings from #50
            with self.assertRaises(ValueError):
                gc.act({"type": "click", "x": 100, "y": 100, "control": "policy|list|next"})
            with self.assertRaises(ValueError):
                gc.act({"type": "key", "key": "Page_Down|Page_Up"})
            with self.assertRaises(ValueError):
                gc.act({"type": "click|key", "x": 100, "y": 100})

            shot = gc.screenshot(with_grid=True)
            self.assertTrue(Path(shot["path"]).is_file())
            self.assertTrue(Path(shot["grid_path"]).is_file())

            # 3 missed clicks trigger both REPETITION_GUARD and NO_PROGRESS_GUARD
            r1 = gc.act({"type": "click", "x": 100, "y": 100}, wait_after=0)
            self.assertFalse(r1["viewport_changed"])
            self.assertEqual(r1["no_progress_streak"], 1)
            r2 = gc.act({"type": "click", "x": 102, "y": 101}, wait_after=0)
            self.assertTrue(any("REPETITION_GUARD" in w for w in r2["warnings"]))
            r3 = gc.act({"type": "click", "x": 101, "y": 100}, wait_after=0)
            self.assertTrue(any("NO_PROGRESS_GUARD" in w for w in r3["warnings"]))

            # Effective click resets no_progress_streak
            r4 = gc.act({"type": "click", "x": 500, "y": 500}, wait_after=0)
            self.assertTrue(r4["viewport_changed"])
            self.assertEqual(r4["no_progress_streak"], 0)

            # PDF-open state persists across new GuiClient instances
            gc.mark_pdf_opened("Điều 2: Hạn mức duyệt 15.000.000 đồng", pages_read=1)
            gc2 = d1_tools.gui_client(srv.url, tok, work_dir=work)
            status = gc2.require_pdf_opened()
            self.assertTrue(status["pdf_opened"])
            self.assertEqual(status["pdf_pages_read"], 1)

            # Zoomed grid region crop works
            zoom_meta = d1_tools.overlay_coord_grid(shot["path"], work / "zoom.png", step=40, region=(80, 80, 480, 320), scale=2.0)
            self.assertEqual(zoom_meta["size"], [800, 480])

    def test_gui_key_wire_format_cursor_diff_and_hybrid_helpers(self):
        """Covers #50 real failures: HTTP 400 on raw 'key', cursor diff (~400px), inspect/open_pdf/close_pdf_tab."""
        # Build a realistic classic screen with a blue link in the header band (y=220..236).
        base_png = _make_png(color=(255, 255, 255), patch_box=(60, 220, 260, 234), patch_color=(20, 80, 210))
        cursor_png = _make_png(color=(255, 255, 255), patch_box=(60, 220, 260, 234), patch_color=(20, 80, 210))
        # Simulate a ~400px (20x20) X11 cursor shift inside the viewport.
        from PIL import Image, ImageDraw
        import io
        ci = Image.open(io.BytesIO(cursor_png)).convert("RGB")
        ImageDraw.Draw(ci).rectangle((250, 270, 269, 289), fill=(40, 40, 40))
        buf = io.BytesIO(); ci.save(buf, format="PNG")
        cursor_png = buf.getvalue()

        pdf_p1 = _make_png(color=(245, 245, 240), patch_box=(120, 80, 1160, 620), patch_color=(220, 220, 210))
        pdf_p2 = _make_png(color=(245, 245, 240), patch_box=(120, 120, 1160, 650), patch_color=(200, 200, 190))

        state = {"screen": base_png, "actions": [], "page": "list"}
        expected_auth = "Bearer gui-tok"

        class StrictGuiHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.headers.get("Authorization") != expected_auth:
                    self.send_response(401); self.end_headers(); return
                if self.path == "/v1/screenshot":
                    raw = state["screen"]
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_response(404); self.end_headers()

            def do_POST(self):
                if self.headers.get("Authorization") != expected_auth:
                    self.send_response(401); self.end_headers(); return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                # Mirror live gui.local:8000: reject raw string 'key' with HTTP 400!
                if payload.get("type") == "key" and ("key" in payload or not isinstance(payload.get("keys"), list)):
                    self.send_response(400); self.end_headers()
                    self.wfile.write(b'{"error":"keys list required"}')
                    return
                state["actions"].append(payload)
                if payload.get("type") == "click":
                    if 60 <= payload["x"] <= 260 and 215 <= payload["y"] <= 240:
                        state["screen"] = pdf_p1; state["page"] = "pdf1"
                    else:
                        state["screen"] = cursor_png
                elif payload.get("type") == "scroll" and state["page"] == "pdf1":
                    state["screen"] = pdf_p2; state["page"] = "pdf2"
                elif payload.get("type") == "key" and payload["keys"] in (["ctrl", "w"], ["alt", "Left"]):
                    state["screen"] = base_png; state["page"] = "list"
                self.send_response(200); self.end_headers()

        # Verify normalize_gui_key conversions and rejections
        self.assertEqual(d1_tools.normalize_gui_key("alt+Left"), ["alt", "Left"])
        self.assertEqual(d1_tools.normalize_gui_key("ctrl+w"), ["ctrl", "w"])
        self.assertEqual(d1_tools.normalize_gui_key("enter"), ["Return"])
        self.assertEqual(d1_tools.normalize_gui_key(["Shift", "Tab"]), ["shift", "Tab"])
        with self.assertRaises(ValueError):
            d1_tools.normalize_gui_key("Page_Down|Page_Up")
        with self.assertRaises(ValueError):
            d1_tools.normalize_gui_key("BogusKeyName")

        with TemporaryDirectory() as tmp, _ServerFixture(StrictGuiHandler) as srv:
            tok = Path(tmp) / ".gui_token"
            tok.write_text("gui-tok", encoding="utf-8")
            gc = d1_tools.gui_client(srv.url, tok, work_dir=Path(tmp) / "work")

            # 1. inspect_screen detects theme, top zoom, and blue PDF link
            info = gc.inspect_screen(zoom_top=True, detect_links=True)
            self.assertEqual(info["theme"], "classic")
            self.assertTrue(Path(info["top_zoom_path"]).is_file())
            self.assertTrue(info["blue_links"]["header_links"])
            lk = info["blue_links"]["header_links"][0]

            # 2. Cursor-only 400px diff must NOT mark viewport_changed=True
            miss = gc.act({"type": "click", "x": 800, "y": 500}, wait_after=0)
            self.assertTrue(miss["screen_changed"])
            self.assertTrue(miss["minor_change"])
            self.assertFalse(miss["viewport_changed"])
            self.assertEqual(miss["no_progress_streak"], 1)

            # 3. open_pdf misses cleanly when wrong coords given
            bad_pdf = gc.open_pdf(800, 500, wait_after=0, scroll_pages=1)
            self.assertFalse(bad_pdf["opened_visually"])
            self.assertTrue(bad_pdf["warnings"])

            # 4. open_pdf succeeds at detected blue link and captures 2 pages
            good_pdf = gc.open_pdf(lk["x"], lk["y"], wait_after=0, scroll_pages=1)
            self.assertTrue(good_pdf["opened_visually"])
            self.assertEqual(len(good_pdf["page_paths"]), 2)

            # 5. close_pdf_tab sends valid keys=["ctrl","w"] (no HTTP 400!)
            closed = gc.close_pdf_tab()
            self.assertTrue(closed["viewport_changed"])
            self.assertEqual(closed["method"], "ctrl+w")

            # 6. Raw string key='alt+Left' is normalized to keys=['alt','Left'] automatically
            gc.act({"type": "key", "key": "alt+Left"}, wait_after=0)
            self.assertEqual(state["actions"][-1], {"type": "key", "keys": ["alt", "Left"]})

            # 7. crop_voucher_regions produces crisp upscaled crops
            crops = gc.crop_voucher_regions(scale=1.5)
            self.assertEqual(set(crops), {"document", "signatures"})
            self.assertTrue(Path(crops["signatures"]["path"]).is_file())


class ValidatorAndIntegrityTests(unittest.TestCase):
    def test_validate_d1_output_all_families_and_integrity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            files_dir = root / "files"
            files_dir.mkdir()
            (files_dir / "policy.pdf").write_bytes(b"original")
            before = d1_tools.snapshot_hashes(files_dir)

            # 1. cap-nhat-gia-hang-loat
            p = root / "price.json"
            d1_tools.write_json_checked(p, {"da_doi_gia_ban": ["SP123"], "giu_gia_ban": [{"ma_hang": "SP456", "ma_ly_do": "KHONG_GIAM_GIA_BAN"}]})
            self.assertTrue(d1_tools.validate_d1_output("d1.cap-nhat-gia-hang-loat", p, files_dir=files_dir, before_hashes=before)["valid"])
            # Relaxed non-NCC prefix allowed, NCC-* still rejected
            d1_tools.write_json_checked(p, {"da_doi_gia_ban": ["MH101"], "giu_gia_ban": []})
            self.assertTrue(d1_tools.validate_d1_output("d1.cap-nhat-gia-hang-loat", p)["valid"])
            d1_tools.write_json_checked(p, {"da_doi_gia_ban": ["NCC-1"], "giu_gia_ban": []})
            self.assertFalse(d1_tools.validate_d1_output("d1.cap-nhat-gia-hang-loat", p)["valid"])

            # 2. dieu-chinh-ton-kho (basic vs extended)
            s = root / "stock.json"
            d1_tools.write_json_checked(s, {"dieu_chinh": [{"ma_hang": "A-1", "so_luong": -3, "phan_loai": "TRONG_DINH_MUC"}]})
            self.assertTrue(d1_tools.validate_d1_output("d1.dieu-chinh-ton-kho", s, instruction='{"dieu_chinh": []}')["valid"])
            self.assertFalse(d1_tools.validate_d1_output("d1.dieu-chinh-ton-kho", s, instruction="loai_khoi_bien_ban tong_gia_tri_chenh_lech")["valid"])
            d1_tools.write_json_checked(s, {
                "dieu_chinh": [{"ma_hang": "A-1", "so_luong": -3, "phan_loai": "TRONG_DINH_MUC"}],
                "loai_khoi_bien_ban": [{"dong": 6, "ma_ly_do": "HANG_GIU_HO"}],
                "tong_gia_tri_chenh_lech": -150000,
            })
            self.assertTrue(d1_tools.validate_d1_output("d1.dieu-chinh-ton-kho", s, instruction="loai_khoi_bien_ban tong_gia_tri_chenh_lech")["valid"])

            # 3. nhap-kho-theo-giao-hang
            dn = root / "dn.json"
            d1_tools.write_json_checked(dn, {
                "chenh_lech": [{"phieu_giao": "PG-1", "ma_hang": "M1", "loai": "GIAO_THIEU", "so_luong": 2}],
                "tu_choi": [{"phieu_giao": "PG-2", "ma_ly_do": "SAI_NCC"}],
                "tong_gia_tri_nhap": 500000,
            })
            self.assertTrue(d1_tools.validate_d1_output("d1.nhap-kho-theo-giao-hang", dn, instruction="tong_gia_tri_nhap")["valid"])
            self.assertFalse(d1_tools.validate_d1_output("d1.nhap-kho-theo-giao-hang", dn, instruction="no total key")["valid"])
            d1_tools.write_json_checked(dn, {
                "chenh_lech": [{"phieu_giao": "PG-2", "ma_hang": "M1", "loai": "HONG", "so_luong": 1}],
                "tu_choi": [{"phieu_giao": "PG-2", "ma_ly_do": "SAI_NCC"}],
            })
            self.assertFalse(d1_tools.validate_d1_output("d1.nhap-kho-theo-giao-hang", dn)["valid"])

            # 4. duyet-phieu-chi-gui (rejects pipe '|', overlap, bool-as-int; accepts alternate prefix like CHI-01)
            v = root / "voucher.json"
            d1_tools.write_json_checked(v, {"da_duyet": ["PC-101"], "tu_choi": {"PC-102": "THIEU_CHU_KY"}, "tong_tien_duyet": 5000000})
            self.assertTrue(d1_tools.validate_d1_output("d1.duyet-phieu-chi-gui", v)["valid"])
            d1_tools.write_json_checked(v, {"da_duyet": ["CHI-01"], "tu_choi": {"PC102": "VUOT_HAN_MUC"}, "tong_tien_duyet": 1000})
            self.assertTrue(d1_tools.validate_d1_output("d1.duyet-phieu-chi-gui", v)["valid"])
            d1_tools.write_json_checked(v, {"da_duyet": ["PC-101"], "tu_choi": {"PC-102": "THIEU_CHU_KY|VUOT_HAN_MUC"}, "tong_tien_duyet": True})
            self.assertFalse(d1_tools.validate_d1_output("d1.duyet-phieu-chi-gui", v)["valid"])

            # Modifying /app/files fails validation
            (files_dir / "policy.pdf").write_bytes(b"tampered")
            d1_tools.write_json_checked(p, {"da_doi_gia_ban": ["SP123"], "giu_gia_ban": []})
            self.assertFalse(d1_tools.validate_d1_output("d1.cap-nhat-gia-hang-loat", p, files_dir=files_dir, before_hashes=before)["valid"])

    def test_normalize_delivery_notes_vietnamese_aliases(self):
        raw = [
            {
                "source": "phieu_giao_01.png",
                "ref": "1972/26/GH-NS",
                "vendor": "Nam Son",
                "tax": "0465042665",
                "final": False,
                "lines": [
                    {"ma_don": "DMH-6234", "sku": "LED-DL-9", "thuc_nhan": 20, "hong": 0},
                    {"ma_don_mua": "DMH-6234", "ma_hang": "LED-T8-22", "so_luong_thuc_nhan": 100, "so_luong_hong": 2},
                ],
            }
        ]
        res = d1_tools.normalize_delivery_notes(raw, expected_count=1, strict=True)
        self.assertTrue(res["valid"], res)
        lines = res["notes"][0]["lines"]
        self.assertEqual(lines[0], {"order": "DMH-6234", "sku": "LED-DL-9", "actual": 20, "broken": 0})
        self.assertEqual(lines[1], {"order": "DMH-6234", "sku": "LED-T8-22", "actual": 100, "broken": 2})

        bad = [{"ref": "PG-1", "vendor": "A", "tax": "0123", "final": False, "lines": [{"foo": "DMH-1", "sku": "X", "actual": 1}]}]
        res_bad = d1_tools.normalize_delivery_notes(bad)
        self.assertFalse(res_bad["valid"])
        self.assertIn("order/ma_don", res_bad["errors"][0])


if __name__ == "__main__":
    unittest.main()

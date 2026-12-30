"""Offline checks for price computation, shop adapters, routing and recovery."""
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from team_agent import d1_fast, oracle_prices as prices
from team_agent.agent import TeamAgent
from team_agent.oracle_routes import identify
from team_agent.price_shop import Product, Shop, active

DIRECT = """Nhà cung cấp Công ty A điều chỉnh giá nhập từ ngày 10/03/2026.
| Mã hàng | Tên hàng | Giá nhập mới | Giá bán mới |
|---|---|---|---|
| SP32 | Gạo | 25.000 | 28.000 |
| SP12 | Sữa | 32.000 | 37.000 |
Hãy cập nhật giá nhập và giá bán của các mặt hàng này trên trang quản trị tại http://shop.local:8080/erp,
theo /app/files/quy_che_dinh_gia_ban.pdf, cookie /app/.session
Chỉ sửa giá nhập và giá bán. Ghi /app/output/answer.json da_doi_gia_ban giu_gia_ban"""
PNG = DIRECT.split("\n")[0] + " /app/files/thong_bao_gia/notice.png\nHãy " + DIRECT.split("Hãy ")[1]
ITEM = Product("SP12", "Sữa", "hộp", "Sữa", "Công ty A", "0001", "Đang bán", 20000, 24000)
TASK = prices.Task("/", ITEM.supplier, "10/03/2026", "/app/files/thong_bao_gia/notice.png")
RULES = prices.Policy({"Sữa": 20}, 1000, (prices.STOP, prices.PROMO, prices.FLOOR))


class PricingTests(unittest.TestCase):
    def test_decline_similar_request(self):
        self.assertIsNone(identify("Cập nhật giá nhập và giá bán mặt hàng trong báo cáo kho."))
        self.assertIsNone(prices.recognize(DIRECT.replace("Chỉ sửa", "Chỉ kiểm tra")))
        self.assertIsNone(prices.recognize(PNG.replace("notice.png", "notice.csv")))
        self.assertEqual(identify(DIRECT), identify(PNG))

    def test_store_skus_order_and_lower_approved_price(self):
        text = DIRECT.replace("SP12", "SP55").replace("37.000", "23.000")
        task = prices.recognize(text)
        catalog = {"SP55": replace(ITEM, sku="SP55"), "SP32": replace(ITEM, sku="SP32")}
        changes = prices.approved_prices(text)
        for rows in (changes, changes[::-1]):
            targets, answer = prices.solve(task, prices.Policy({}, 1, ()), rows, catalog, None)
            self.assertEqual(targets["SP55"].price, 23000)
            self.assertEqual(targets["SP32"].cost, 25000)
            self.assertCountEqual(answer["da_doi_gia_ban"], catalog)
            self.assertEqual(answer["giu_gia_ban"], [])

    def test_signed_delta_integer_rounding_and_equal_price(self):
        changes = prices.image_changes('{"count":3,"rows":[[1,"0001","Tăng 5%"],'
                                       '[2,"A","Giảm 10%"],[3,"B","25.000"]]}')
        for c, expected in zip(changes, [(21000, 26000), (18000, 24000), (25000, 30000)], strict=True):
            item, _ = prices.calculate(ITEM, c, RULES, None, lambda *_: False)
            self.assertEqual((item.cost, item.price), expected)
        _, reason = prices.calculate(ITEM, prices.Change("0001", cost=20000), RULES, None, lambda *_: False)
        self.assertEqual(reason, prices.FLOOR)
        with self.assertRaises(ValueError):
            prices.image_changes('{"count":2,"rows":[[1,"1","20%"]]}')

    def test_precedence_and_inclusive_promotion_dates(self):
        promos = [{"validFrom": "2026-03-10", "validTo": "2026-03-12", "status": "Kích hoạt"}]
        change = prices.Change("0001", rate=-10)
        for day in (9, 10, 12, 13):
            expected = prices.PROMO if day in (10, 12) else prices.FLOOR
            task = replace(TASK, effective=f"{day:02}/03/2026")
            targets, answer = prices.solve(task, RULES, [change], {ITEM.sku: ITEM},
                                           lambda sku, dt: active(promos, dt))
            self.assertEqual(answer["giu_gia_ban"][0]["ma_ly_do"], expected)
            self.assertEqual(targets[ITEM.sku].cost, 18000)
        promos[0]["status"] = "Tạm dừng"
        self.assertFalse(active(promos, date(2026, 3, 11)))
        stopped = replace(ITEM, status="Ngừng kinh doanh")
        self.assertEqual(prices.calculate(stopped, change, RULES, None, lambda *_: True),
                         (stopped, prices.STOP))

    def test_vendor_collision_duplicate_or_missing_code(self):
        other = replace(ITEM, sku="SP33", supplier="B")
        change = prices.Change("0001", rate=5)
        catalog = {other.sku: other, ITEM.sku: ITEM}
        targets, _ = prices.solve(TASK, RULES, [change], catalog, lambda *_: False)
        self.assertEqual(list(targets), [ITEM.sku])
        for bad in ([change, change], [prices.Change("404", rate=5)]):
            with self.assertRaises(ValueError):
                prices.solve(TASK, RULES, bad, catalog, lambda *_: False)
        catalog["SP33"] = replace(other, supplier=ITEM.supplier)
        with self.assertRaises(ValueError):
            prices.solve(TASK, RULES, [change], catalog, lambda *_: False)

    def test_retry_does_not_compound_percent_or_touch_other_rows(self):
        catalog = {ITEM.sku: ITEM, "SP10": replace(ITEM, sku="SP10", supplier_sku="2")}
        shop = Mock()
        shop.catalog.side_effect = lambda: catalog.copy()
        shop.promoted.return_value = False

        def save(pending):
            catalog.update(pending)
            if pending:
                raise TimeoutError

        shop.save.side_effect = save
        with tempfile.TemporaryDirectory() as tmp:
            args = shop, TASK, RULES, [prices.Change("0001", rate=5)], Path(tmp) / "state.json"
            with self.assertRaises(TimeoutError):
                prices.apply(*args)
            answer = prices.apply(*args)
            shop.save.assert_called_with({})
            self.assertEqual(answer["da_doi_gia_ban"], ["SP12"])
            self.assertEqual(catalog["SP12"].cost, 21000)
            corrupted = catalog | {"SP10": replace(catalog["SP10"], cost=999)}
            with self.assertRaises(RuntimeError):
                prices.verify(catalog, {}, corrupted)
            catalog.update(corrupted)
            with self.assertRaises(RuntimeError):
                prices.apply(*args)


class DocumentTests(unittest.TestCase):
    def test_pdf_rule_order_and_both_notice_formats(self):
        text = """Mã hàng NCC. Giá bán mới = giá nhập mới × (100 + biên lợi nhuận
làm tròn lên tới bội số gần nhất của 500 đồng
Sữa 15%
Trà 30%
1. KHONG_GIAM_GIA_BAN: không giảm
2. DANG_KHUYEN_MAI: ngoại lệ"""
        self.assertEqual(prices.policy(text, False),
                         prices.Policy({"Sữa": 15, "Trà": 30}, 500, (prices.FLOOR, prices.PROMO)))
        notice = """Công ty A giao từ ngày 10/03/2026
STT Mã hàng Tên hàng ĐVT Mức điều chỉnh
1 0001 Sữa hộp Giảm 2%
2 SP20 Trà túi 35.000
Mọi thắc mắc"""
        self.assertEqual(prices.pdf_changes(notice, TASK),
                         [prices.Change("0001", rate=-2), prices.Change("SP20", cost=35000)])
        with self.assertRaises(ValueError):
            prices.pdf_changes(notice, replace(TASK, effective="11/03/2026"))

    def test_full_run_rechecks_store_after_lost_reply(self):
        from requests import Timeout
        catalog = {"SP12": ITEM, "SP32": replace(ITEM, sku="SP32"), "SP44": replace(ITEM, sku="SP44")}
        original = catalog.copy()
        writes = []

        def save(pending):
            for sku, row in pending.items():
                catalog[sku] = row
                writes.append(sku)
                if len(writes) == 1:
                    raise Timeout()

        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", TEAM_AGENT_WORK=tmp), \
                patch.object(prices, "Shop") as factory, redirect_stdout(io.StringIO()) as log, \
                patch.object(prices, "pdf", return_value="không tính lại. cập nhật đủ cả hai giá"):
            shop = factory.return_value
            shop.catalog.side_effect = lambda: catalog.copy()
            shop.save.side_effect = save
            root = Path(tmp)
            (root / ".session").write_text("session=local")
            prices.run(DIRECT, root=root)
            self.assertIn("Prices verified:", log.getvalue())
            answer = json.loads((root / "output/answer.json").read_text())
            self.assertEqual(answer, {"da_doi_gia_ban": ["SP32", "SP12"], "giu_gia_ban": []})
            self.assertEqual(writes, ["SP32", "SP12"])
            self.assertEqual(catalog["SP44"], original["SP44"])
            self.assertEqual((catalog["SP12"].cost, catalog["SP12"].price), (32000, 37000))


class AdapterTests(unittest.TestCase):
    def test_json_pages_detail_and_payload(self):
        shop = Shop("/", " session=fake\n")
        self.assertEqual(shop.session.headers["Cookie"], "session=fake")
        row = dict(sku="SP12", name="Sữa", unit="hộp", category="Sữa", supplierName="Công ty A",
                   supplierSku="0001", status="Đang bán", cost=20000, price=24000)
        shop.session = Mock()
        shop.session.get.side_effect = [Mock(status_code=200, json=Mock(return_value=page)) for page in (
            {"items": [row], "total": 2, "nextOffset": 1},
            {"items": [dict(row, sku="SP13")], "total": 2, "nextOffset": None},
            {"sku": "SP12", "promotions": []})]
        self.assertEqual(shop.catalog(), {"SP12": ITEM, "SP13": replace(ITEM, sku="SP13")})
        self.assertFalse(shop.promoted("SP12", date.today()))
        shop.session.post.return_value.status_code = 200
        shop.save({"SP12": ITEM})
        shop.session.post.assert_called_once_with("http://shop.local:8080/api/v1/products/SP12/price",
                                                 timeout=8, allow_redirects=False,
                                                 json={"cost": "20000", "price": "24000"})

    def test_html_pages_and_restricted_forms(self):
        for entry in ("/erp", "/quan-ly"):
            shop = Shop(entry, "session=fake")
            shop.session = Mock()
            erp = entry == "/erp"

            def page(sku):
                head = ('<form method="post" action="/erp"><input name="m" value="hang-hoa"></form>'
                        '<span class="dem">2 dòng</span>') if erp else ""
                fields = (['NCC-0 - Công ty A', '0001', '<span title="Đang bán">DB</span>',
                           f'<input name="GN[{sku}]" value="20000">', f'<input name="GB[{sku}]" value="24000">']
                          if erp else ["Công ty A", "0001", "20.000 đ", "24.000 đ", "Đang bán"])
                cells = "".join(f"<td>{v}</td>" for v in [sku, "Sữa", "hộp", "Sữa", *fields])
                body = head + '<table><tr><th>Giá nhập</th><th>Giá bán</th></tr><tr>' + cells + (
                    '</tr></table><div class="trang"><a>2</a></div>')
                return Mock(status_code=200, content=body.encode())
            form = ('<form method="post" action="/quan-ly/hang-hoa/doi-gia"><input name="ma" value="SP12">'
                    '<input name="gia_ban"><input name="gia_nhap"></form>')
            shop.session.get.side_effect = [page("SP12"), page("SP13"), Mock(status_code=200, content=form.encode())]
            shop.session.post.return_value.status_code = 303
            self.assertEqual(shop.catalog(), {"SP12": ITEM, "SP13": replace(ITEM, sku="SP13")})
            shop.prepare({"SP12": ITEM})
            shop.save({"SP12": ITEM})
            expected = ({"m": "hang-hoa", "GN[SP12]": "20000", "GB[SP12]": "24000"}
                        if erp else {"ma": "SP12", "gia_nhap": "20000", "gia_ban": "24000"})
            self.assertEqual(shop.session.post.call_args.kwargs["data"], expected)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_is_only_model_turn_and_uncertain_write_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            agent._runtime = SimpleNamespace(bundled=True, libraries=["pypdf", "bs4", "requests"])
            success = ("exit_code: 0\nstdout:\nPrices verified: 1", None)
            agent._tool = AsyncMock(side_effect=[success, ("loaded", "image"), success,
                                                 ("exit_code: 0\nstdout:\nPricing preflight declined: unknown", None),
                                                 ("exit_code: 1", None)])

            async def answer(record, **kwargs):
                record["content"] = '{"count":1,"rows":[[1,"123","10.000"]]}'
            model = AsyncMock(side_effect=answer)

            async def run(text):
                async def tool(name, args):
                    return await agent._tool(name, json.dumps(args), None, 10)

                async def read_images(prompt, images, max_tokens):
                    record = {}
                    await model(record)
                    return record["content"]

                return await d1_fast.run(identify(text).family, text, agent._runtime.libraries, tool, read_images)
            self.assertTrue(await run(DIRECT))
            model.assert_not_awaited()
            self.assertTrue(await run(PNG))
            model.assert_awaited_once()
            code = json.loads(agent._tool.await_args_list[2].args[1])["code"]
            compile(code, "<execute>", "exec")
            self.assertFalse(await run(DIRECT))
            with self.assertRaises(RuntimeError):
                await run(DIRECT)

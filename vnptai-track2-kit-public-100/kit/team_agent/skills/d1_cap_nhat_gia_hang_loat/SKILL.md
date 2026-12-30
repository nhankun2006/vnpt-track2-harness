---
name: d1_cap_nhat_gia_hang_loat
description: Hybrid 3-5 step workflow for bulk ERP repricing (/, /erp, /quan-ly) with full pagination, parameterized policy rules, 2-step confirmation (#51) and post-write verification.
---

# Cập nhật giá hàng loạt — Hybrid (`d1.cap-nhat-gia-hang-loat`)

## Luồng Hybrid bắt buộc (3–5 LLM steps, KHÔNG tự viết `requests`/`BeautifulSoup`/đọc `app.js`)
> `execute` cắt stdout ở **3000 ký tự** — luôn dùng `format_discovery_summary(info)` để đọc trọn gói không bị cắt.

### Bước 1 — Discovery trọn gói (1 lượt `execute`)
```python
import d1_tools, d1_resolvers

info = d1_resolvers.discover_web_task(
    "d1.cap-nhat-gia-hang-loat",
    base_url,  # vd: "http://shop.local:8080/erp" hoặc "/" hoặc "/quan-ly"
    cookie_file="/app/.session",
)
print(d1_resolvers.format_discovery_summary(info))
```
Tự động: nhận diện skin (tự probe server nếu `base_url` thiếu `/quan-ly`, `/erp` hay `/admin`), **phân trang 100%** danh mục sản phẩm (tránh lỗi chỉ đọc 50 dòng trang 1), chụp hash `/app/files`, đọc `quy_che_dinh_gia_ban.pdf`, đọc thông báo giá PDF (hoặc tạo crop `top`/`bottom` trong `VIEW_IMAGES` nếu là PNG), lưu `/tmp/d1_snapshot.json`.

### Bước 2 — Xem ảnh thông báo giá (chỉ khi `DOC_MODE: png_notice`)
Gọi `view_image` **song song** cho các path trong `VIEW_IMAGES`. Dùng dict `{"supplier_sku": "...", "raw_value": "..."}` (giữ số 0 đầu mã; `raw_value` là số tiền đồng hoặc `"Tăng N%"`/`"Giảm N%"`).

PDF hoặc bảng trong đề dùng `price_items=None`. Dùng r.snapshot_summary() với import d1_resolvers as r để xem schema. Không chép lại dữ liệu. Gộp bước 3 và 4 cùng execute khi kết quả hợp lệ và không còn nghi vấn. Schema lấy từ đề gốc. Nếu ERP đã xác minh nhưng lỗi file, gọi lại cùng plan với verify_only=True.

### Bước 3 — Dry-run với tham số quy chế đọc từ PDF (`execute`)
Không hardcode biên lợi nhuận hay bước làm tròn — truyền đúng các quy tắc vừa đọc từ `POLICY`:
```python
import d1_resolvers

policy_params = {
    "mode": "supplier_notice",          # hoặc "approved_table" nếu đề có bảng giá đã chốt
    "supplier": "<tên đầy đủ NCC>",     # bắt buộc với supplier_notice
    "effective_date": "DD/MM/YYYY",     # ngày hiệu lực giá mới
    "margins": {"<tên nhóm>": 20},      # biên lợi nhuận (%) theo từng nhóm từ PDF
    "rounding_step": 1000,              # bước làm tròn lên từ PDF (vd: 500, 1000...)
    "exception_order": [                # đúng thứ tự ưu tiên ghi trong PDF
        "NGUNG_KINH_DOANH",
        "DANG_KHUYEN_MAI",
        "KHONG_GIAM_GIA_BAN",
    ],
    "discontinued_status": "Ngừng kinh doanh",
    "active_promo_status": "Kích hoạt",
}
price_items = None  # PDF hoặc bảng trong đề. Với PNG dùng list[dict] như sau
    # supplier_notice: {"supplier_sku": "...", "raw_value": "Tăng 10%" hoặc "46000"}
    # approved_table:  {"sku": "SP...", "cost": 46000, "price": 56000}
res = d1_resolvers.resolve_price_updates("/tmp/d1_snapshot.json", price_items, policy_params)
print(d1_resolvers.format_plan_summary(res))
assert res["ok"], res["errors"]
```
Dùng `format_plan_summary(res)` (hoặc khóa `"preview"`, cũng có alias `"targets_preview"`). Nếu `res["ok"] == True`, gọi thẳng Bước 4 ngay — không đọc lại `/tmp/d1_snapshot.json` hay viết `requests` tay. Nếu `unmatched` không rỗng, kiểm tra lại tên NCC, mã hàng NCC, hoặc đọc thêm PDF bằng `d1_tools.read_pdf_chunk(policy_path, start=...)`.

### Bước 4 — Commit, tự động `xac_nhan=1` (#51), Verify toàn danh mục & Xuất `answer.json`
```python
import d1_resolvers

out = d1_resolvers.commit_and_verify_web_task(
    "/tmp/d1_plan.json",
    cookie_file="/app/.session",
    answer_path="/app/output/answer.json",
)
print(out["verify"])
```
Tự động: ghi lên đúng skin (`/`, `/erp`, `/quan-ly` với `submit_form(..., auto_confirm=True)` hoàn tất xác nhận 2 tầng `xac_nhan=1`), đọc lại **toàn bộ** danh mục để verify từng mã đổi giá lẫn mã ngoài phạm vi giữ nguyên, ghi `/app/output/answer.json`, chạy `d1_tools.validate_d1_output` + kiểm tra `/app/files` không bị sửa.

## Lưu ý nhanh
- Tuyệt đối không in nội dung `/app/.session`.
- `answer.json` luôn dùng mã cửa hàng (vd `SP...`), không dùng mã hàng NCC.
- Nếu `POLICY` còn bị cắt, gọi `d1_tools.read_pdf_chunk("/app/files/quy_che_dinh_gia_ban.pdf", start=...)` trước khi chạy Bước 3.

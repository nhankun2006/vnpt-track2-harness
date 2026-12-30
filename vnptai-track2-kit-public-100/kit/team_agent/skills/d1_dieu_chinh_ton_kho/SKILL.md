---
name: d1_dieu_chinh_ton_kho
description: Hybrid 3-5 step workflow for blind stocktake reconciliation across /, /erp, /admin, /quan-ly with full pagination, cutoff-date ledger, clean_count_rows (#52) and 2-step confirm (#51).
---

# Điều chỉnh tồn kho — Hybrid (`d1.dieu-chinh-ton-kho`)

## Luồng Hybrid bắt buộc (3–5 LLM steps, KHÔNG tự viết `requests`/`BeautifulSoup`/đọc `app.js`)
> `execute` cắt stdout ở **3000 ký tự** — luôn dùng `format_discovery_summary(info)` để nhận toàn bộ quy chế gọn sạch.

### Bước 1 — Discovery trọn gói (1 lượt `execute`)
```python
import d1_tools, d1_resolvers

info = d1_resolvers.discover_web_task(
    "d1.dieu-chinh-ton-kho",
    base_url,                # vd: "http://shop.local:8080/", "/erp", "/admin", "/quan-ly"
    cookie_file="/app/.session",
    warehouse="KHO-...",     # mã kho kiểm kê trong đề
    cutoff_date="DD/MM/YYYY",# ngày kiểm kê cuối ngày
    count_ref="BBKK-...",    # số biên bản kiểm kê
)
print(d1_resolvers.format_discovery_summary(info))
```
Tự động: nhận diện skin (tự probe server nếu `base_url` thiếu `/quan-ly`, `/erp` hay `/admin`), **phân trang 100%** tồn kho đúng kho mục tiêu + toàn bộ chứng từ kho phát sinh **sau** `cutoff_date` (tự bỏ qua phiếu trùng ngày kiểm kê và các kho khác), chụp hash `/app/files`, đọc `quy_che_kiem_ke.pdf`, đọc biên bản PDF (hoặc tạo sẵn 4 ảnh crop `header`, `table_top`, `table_bottom`, `qty_notes` trong `VIEW_IMAGES` nếu là PNG), lưu `/tmp/d1_snapshot.json`.

### Bước 2 — Xem ảnh biên bản viết tay (chỉ khi `DOC_MODE: png_stocktake`)
Gọi `view_image` **song song** cho 4 path trong `VIEW_IMAGES`. Chép `[stt, sku, qty, note]`:
- Không đưa dòng tiêu đề `STT` vào (và `clean_count_rows` vẫn tự loại phòng hờ — **#52**).
- **CHỈ** ghi chú `"hàng giữ hộ"` ở đúng dòng thực sự có ghi trên ảnh; dòng trống ghi `""`.

### Bước 3 — Dry-run với tham số quy chế đọc từ PDF (`execute`)
Không hardcode định mức hao hụt hay schema — truyền đúng quy chế vừa đọc:
```python
import d1_resolvers

policy_params = {
    "warehouse": "KHO-...",
    "count_ref": "BBKK-...",
    "cutoff_date": "DD/MM/YYYY",
    "loss_rates": {"<tên nhóm>": "0.5"},    # định mức % hao hụt từng nhóm từ PDF
    "within_limit_code": "TRONG_DINH_MUC",
    "pending_review_code": "CHO_XU_LY",
    "extended_schema": True,                # True nếu đề yêu cầu loai_khoi_bien_ban & tong_gia_tri_chenh_lech
    "invalid_row_codes": {
        "not_in_warehouse": "KHONG_THUOC_KHO",
        "consignment": "HANG_GIU_HO",
    },
    "expected_count": None,                 # đặt số dòng trên biên bản nếu biết chắc
}
res = d1_resolvers.resolve_stocktake("/tmp/d1_snapshot.json", count_rows, policy_params)
print(d1_resolvers.format_plan_summary(res))
assert res["ok"], res["errors"]
```
Dùng `format_plan_summary(res)` (khóa chuẩn `"preview"`). Nếu `res["ok"] == True` và không có cảnh báo bất thường, gọi thẳng Bước 4. Nếu `res["warnings"]` cảnh báo mọi dòng đều bị gắn `"giữ hộ"`, kiểm tra lại crop `qty_notes` ngay!

### Bước 4 — Commit, tự động `xac_nhan=1` (#51), Verify tồn kho & Xuất `answer.json`
```python
import d1_resolvers

out = d1_resolvers.commit_and_verify_web_task(
    "/tmp/d1_plan.json",
    cookie_file="/app/.session",
    answer_path="/app/output/answer.json",
    instruction=instruction_text,
)
print(out)
```
Tự động: ghi phiếu điều chỉnh lên đúng skin (`/quan-ly` tự xác nhận 2 tầng `xac_nhan=1`), kiểm tra chống ghi trùng `BBKK`, đọc lại tồn kho + sổ chứng từ sau ghi để xác nhận khớp 100%, ghi `/app/output/answer.json` và chạy `d1_tools.validate_d1_output`.

## Lưu ý nhanh
- Tuyệt đối không in nội dung `/app/.session`.
- Nếu `POLICY` còn đoạn tiếp theo, dùng `d1_tools.read_pdf_chunk("/app/files/quy_che_kiem_ke.pdf", start=...)`.
- Không sửa kho khác, không lập phiếu nhập/xuất.

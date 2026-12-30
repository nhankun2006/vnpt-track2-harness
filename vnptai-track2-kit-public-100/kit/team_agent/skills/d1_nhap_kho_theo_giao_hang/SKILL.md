---
name: d1_nhap_kho_theo_giao_hang
description: Hybrid 3-5 step workflow for receiving supplier delivery notes across /, /erp, /admin, /quan-ly with relaxed JSON parsing (#53), parameterized rules and 2-step confirm (#51).
---

# Nhập kho theo phiếu giao hàng — Hybrid (`d1.nhap-kho-theo-giao-hang`)

## Luồng Hybrid bắt buộc (3–5 LLM steps, KHÔNG tự viết `requests`/`BeautifulSoup`/đọc `app.js`)
> `execute` cắt stdout ở **3000 ký tự** — luôn dùng `format_discovery_summary(info)` để đọc quy chế gọn sạch.

### Bước 1 — Discovery trọn gói (1 lượt `execute`)
```python
import d1_tools, d1_resolvers

info = d1_resolvers.discover_web_task(
    "d1.nhap-kho-theo-giao-hang",
    base_url,  # vd: "http://shop.local:8080/", "/erp", "/admin", "/quan-ly"
    cookie_file="/app/.session",
)
print(d1_resolvers.format_discovery_summary(info))
```
Tự động: nhận diện skin (tự probe server nếu `base_url` thiếu `/quan-ly`, `/erp` hay `/admin`), chụp hash `/app/files`, đọc `quy_trinh_nhap_kho.pdf`, đọc toàn bộ phiếu giao PDF + prefetch các đơn mua `DMH-...` (hoặc tạo sẵn ảnh phóng to 1.5× trong `VIEW_IMAGES` và crop `header`/`table`/`footer` trong `crop_paths` nếu là PNG), lưu `/tmp/d1_snapshot.json`.

### Bước 2 — Xem ảnh phiếu giao (chỉ khi `DOC_MODE: png_delivery`)
Gọi `view_image` **song song** cho các path trong `VIEW_IMAGES` (tối đa 4 ảnh/lượt). Lấy cột viết tay **Thực nhận** và **Hỏng** (không lấy cột in sẵn `Số lượng giao`; ô trống/`—` là `0`). Giữ số 0 đầu MST. Nếu vùng nào mờ, xem thêm path tương ứng trong `crop_paths`.

Phiếu PDF dùng `raw_notes=None`. Với PNG, resolver sẽ tra đơn sau khi bạn đọc mã trên ảnh. Dùng r.snapshot_summary() với import d1_resolvers as r để xem schema. Không chép lại dữ liệu. Gộp bước 3 và 4 cùng execute khi kết quả hợp lệ và không còn nghi vấn. Schema lấy từ đề gốc. Nếu ERP đã xác minh nhưng lỗi file, gọi lại cùng plan với verify_only=True.

### Bước 3 — Dry-run với tham số quy trình đọc từ PDF (`execute`)
`resolve_delivery_notes` tự gọi `normalize_delivery_notes` (**#53** — nhận cả `{"notes":[...]}`, `[{"notes":[...]}]`, `[...]`), tự fetch các đơn mua `DMH-...` còn thiếu trong snapshot:
```python
import d1_resolvers

policy_params = {
    "expected_count": None,                         # số phiếu giao ghi trong đề
    "invalid_order_code": "DON_MUA_KHONG_HOP_LE",
    "invalid_order_statuses": ["Đã hủy", "Đã đóng"],
    "check_supplier_mismatch": True,                # True nếu PDF có kiểm tra SAI_NCC
    "supplier_mismatch_code": "SAI_NCC",
    "discrepancy_codes": ["HONG", "GIAO_THUA", "GIAO_THIEU"],  # theo đúng PDF
    "allow_close_order": True,                      # True nếu PDF có mục đóng đơn mua
}
res = d1_resolvers.resolve_delivery_notes("/tmp/d1_snapshot.json", raw_notes, policy_params)
print(d1_resolvers.format_plan_summary(res))
assert res["ok"], res["errors"]
```
Dùng `format_plan_summary(res)` (khóa chuẩn `"preview"`). Nếu `res["ok"] == True`, gọi thẳng Bước 4 ngay.

### Bước 4 — Commit, tự động `xac_nhan=1` (#51), Verify đơn mua & Xuất `answer.json`
```python
import d1_resolvers

out = d1_resolvers.commit_and_verify_web_task(
    "/tmp/d1_plan.json",
    cookie_file="/app/.session",
    answer_path="/app/output/answer.json",
)
print(out["verify"])
```
Tự động: lập phiếu nhập và đóng đơn (nếu cần) trên đúng skin (`/quan-ly` tự xác nhận 2 tầng `xac_nhan=1`), kiểm tra chống ghi trùng `so_phieu_giao`, đọc lại từng đơn mua để xác nhận số đã nhận & trạng thái `Đã đóng`, ghi `/app/output/answer.json` và chạy `d1_tools.validate_d1_output`.

## Lưu ý nhanh
- Tuyệt đối không in nội dung `/app/.session`.
- Phiếu bị từ chối không nhập dòng nào và không ghi vào `chenh_lech`.
- Nếu `POLICY` còn đoạn tiếp theo, dùng `d1_tools.read_pdf_chunk("/app/files/quy_trinh_nhap_kho.pdf", start=...)`.

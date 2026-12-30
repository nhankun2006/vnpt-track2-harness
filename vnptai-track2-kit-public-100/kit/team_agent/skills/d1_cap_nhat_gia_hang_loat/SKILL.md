---
name: d1_cap_nhat_gia_hang_loat
description: Update bulk supplier cost and selling prices on the ERP web app (/, /erp, /quan-ly) strictly per quy_che_dinh_gia_ban.pdf with 2-step confirmation and post-write verification.
---

# Cập nhật giá hàng loạt (`d1.cap-nhat-gia-hang-loat`)

## Khi nào sử dụng
Khi đề bài yêu cầu cập nhật giá nhập và giá bán hàng loạt trên phần mềm quản trị (`http://shop.local:8080`, `/erp`, `/quan-ly`, cookie tại `/app/.session`) theo `/app/files/quy_che_dinh_gia_ban.pdf` từ bảng đã duyệt trong đề hoặc thông báo giá NCC (`.pdf` hoặc `.png`), và xuất `/app/output/answer.json` gồm `da_doi_gia_ban` và `giu_gia_ban`.

## Đặc điểm input & biến thể
- **Skin web**: `/` (REST JSON `/api/v1/products`), `/erp` (bảng inline `GN[SKU]`/`GB[SKU]`, `.tt-ma[title]`), `/quan-ly` (form riêng từng mã `/quan-ly/hang-hoa/doi-gia` có **trang xác nhận 2 bước** `xac_nhan=1`).
- **Nguồn bảng giá**:
  1. Bảng đã duyệt ngay trong `instruction.md` (ghi sẵn mã hàng cửa hàng `SP...`, giá nhập mới, giá bán mới).
  2. File thông báo PDF (`/app/files/thong_bao_gia/*.pdf`) ghi mã hàng NCC + giá mới hoặc mức tăng/giảm `%`.
  3. File thông báo PNG (`/app/files/thong_bao_gia/*.png`) — cần cắt/phóng to và xem trực quan bằng `view_image`.
- **Quy chế**: Luôn đọc toàn bộ `/app/files/quy_che_dinh_gia_ban.pdf` của **chính task hiện tại** (mỗi bài có biên lợi nhuận, bước làm tròn và thứ tự ngoại lệ khác nhau).

## Quy trình chuẩn (Read-All → Compute → Write Once → Verify)
1. **Batch discovery (`execute`)**: Chụp hash `/app/files`, đọc `quy_che_dinh_gia_ban.pdf` bằng `d1_tools.read_pdf_text`, đọc thông báo PDF (nếu có) hoặc tạo ảnh zoom dải bảng (`prepare_document_views(..., preset="table_bands")`) nếu là PNG. Đồng thời khởi tạo `erp_client(base_url, "/app/.session")`, đọc **toàn bộ** danh mục sản phẩm (qua tất cả các trang!).
2. **Đọc ảnh PNG (nếu có)**: Gọi `view_image` xem song song ảnh gốc + các dải crop `top`/`bottom` để chép chính xác từng dòng (`STT`, `Mã hàng NCC`, `Giá mới` hoặc `Tăng/Giảm N%`, giữ số 0 đầu mã).
3. **Tính toán & đối chiếu chéo (`execute`)**:
   - Ghép đúng mã hàng cửa hàng (`SP...`). Với thông báo NCC: khớp đồng thời `(tên nhà cung cấp, mã hàng NCC)` — không ghép theo tên hàng.
   - Áp dụng đúng quy chế của task hiện tại (có tính lại giá bán hay không, công thức phần trăm, biên lợi nhuận theo nhóm hàng, làm tròn lên bội số quy định).
   - Kiểm tra các mã ngoại lệ theo **đúng thứ tự ưu tiên** trong PDF (ví dụ: trạng thái ngừng kinh doanh, khuyến mãi đang hoạt động vào ngày hiệu lực — chỉ kiểm trên API chi tiết nếu skin hỗ trợ, và quy tắc không giảm giá bán).
   - Checkpoint trạng thái danh mục trước khi ghi (`tools.checkpoint("price_before", ...)`).
4. **Ghi dữ liệu một lần (`execute`)**:
   - Skin `/`: `post_json(f"/api/v1/products/{sku}/price", {"cost": ..., "price": ...})`.
   - Skin `/erp`: gom các trường `GN[SKU]`/`GB[SKU]` gửi `submit_form("/erp", fields)`.
   - Skin `/quan-ly`: dùng `submit_form("/quan-ly/hang-hoa/doi-gia", ..., auto_confirm=True)` để tự động hoàn tất trang xác nhận 2 bước `xac_nhan=1` (bài học **#51**).
   - Tuyệt đối không ghi lên mã hàng ngoài thông báo hoặc sửa trường tên/nhóm/NCC/trạng thái.
5. **Verify sau khi ghi (`execute`)**: Đọc lại **toàn bộ** danh mục từ server và đối chiếu từng mã mục tiêu (cả giá nhập & giá bán) lẫn mọi mã ngoài phạm vi phải giữ nguyên 100%.
6. **Ghi & kiểm tra `answer.json`**: Dùng `write_json_checked` + `validate_d1_output("d1.cap-nhat-gia-hang-loat", ...)` + `verify_files_untouched`.

## Các tool nên sử dụng trong Code Mode
- `import d1_tools` (hoặc `tools.d1`):
  - `erp_client`, `parse_vnd_int`, `parse_html_tables`, `detect_confirm_form`
  - `read_pdf_text`, `prepare_document_views`, `crop_image_regions`
  - `snapshot_hashes`, `verify_files_untouched`, `write_json_checked`, `validate_d1_output`
- `view_image`: xem ảnh thông báo giá PNG và các bản crop.
- `tools.checkpoint` / `tools.restore`: lưu danh mục gốc và hash trước khi ghi.

## Bẫy nghiệp vụ & lỗi cần tránh
- **Lỗi #51 (`/quan-ly` confirm form)**: POST thiếu `xac_nhan=1` trả HTTP 200 trang `"Xác nhận thao tác"` mà **DB không đổi**. Luôn dùng `client.submit_form(..., auto_confirm=True)` và đọc lại giá sau khi lưu!
- **Nhầm mã hàng**: `answer.json` luôn dùng mã cửa hàng `SP...`, không dùng mã hàng NCC.
- **Lệch bảng giá/biên lợi nhuận**: Không đoán định mức hay bước làm tròn; luôn lấy trực tiếp từ PDF của bài hiện tại.
- **Cộng dồn % khi retry**: Luôn tính giá nhập mới từ snapshot `before` đã checkpoint, không tính từ giá đã bị sửa.
- **Không in giá trị `/app/.session`** ra stdout, plan hay context.

## Validate output
```python
import d1_tools

check = d1_tools.validate_d1_output(
    "d1.cap-nhat-gia-hang-loat",
    "/app/output/answer.json",
    files_dir="/app/files",
    before_hashes=tools.restore("files_before"),
)
assert check["valid"], check
```

## Ví dụ Code Mode discovery
```python
import d1_tools

tools.checkpoint("files_before", d1_tools.snapshot_hashes("/app/files"))
policy = d1_tools.read_pdf_text("/app/files/quy_che_dinh_gia_ban.pdf")
print("POLICY:\n", policy["text"])
with d1_tools.erp_client("http://shop.local:8080/quan-ly", "/app/.session") as c:
    pages = c.get_html_paginated("/quan-ly/hang-hoa")
    print("PAGE_COUNT:", len(pages), "ROWS_P1:", pages[0]["tables"][0]["row_count"])
```

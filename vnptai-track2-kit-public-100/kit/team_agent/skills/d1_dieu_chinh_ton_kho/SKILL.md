---
name: d1_dieu_chinh_ton_kho
description: Reconcile blind stocktake counts against cutoff book inventory across /, /erp, /admin and /quan-ly with 2-step confirmation, zoom inspection for handwritten counts (#52), and post-write verification.
---

# Điều chỉnh tồn kho kiểm kê (`d1.dieu-chinh-ton-kho`)

## Khi nào sử dụng
Khi đề bài yêu cầu xử lý biên bản kiểm kê mù (`BBKK-...`, PDF hoặc PNG trong `/app/files/bien_ban_kiem_ke/`) tại kho mục tiêu (`KHO-...`) vào cuối ngày kiểm kê theo `/app/files/quy_che_kiem_ke.pdf`, lập phiếu điều chỉnh kiểm kê trên phần mềm (`/`, `/erp`, `/admin`, `/quan-ly`) và ghi `/app/output/answer.json`.

## Đặc điểm input & biến thể
- **Skin web**: `/` (JSON `/api/v1/inventory`, `/api/v1/stock-documents`), `/admin`, `/erp`, `/quan-ly` (mọi POST mutation ở `/quan-ly` đều có **trang xác nhận 2 bước** `xac_nhan=1`).
- **Biên bản kiểm kê**: PDF có text hoặc ảnh PNG viết tay (`trang_01.png`).
- **Schema `answer.json`**: Có 2 biến thể — kiểm tra trực tiếp `instruction.md`:
  - Cơ bản: `{"dieu_chinh": [...]}`.
  - Mở rộng: thêm `loai_khoi_bien_ban` và `tong_gia_tri_chenh_lech` (số nguyên có dấu).

## Quy trình chuẩn (Read-All → Compute → Write Once → Verify)
1. **Batch discovery (`execute`)**: Chụp hash `/app/files`, đọc toàn bộ `quy_che_kiem_ke.pdf` bằng `d1_tools.read_pdf_text`, đọc tồn kho hiện tại và **toàn bộ phiếu nhập/xuất/điều chỉnh phát sinh sau ngày kiểm kê** của đúng kho mục tiêu. Nếu biên bản là PDF, trích text giữ bố cục (`layout=True`). Nếu là PNG, tạo bộ ảnh cắt phóng to (`prepare_document_views([png], "/tmp/d1_stock", preset="stocktake", scale=1.5)`).
2. **Đọc ảnh viết tay (nếu PNG)**: Gọi `view_image` xem song song `header`, `table_top`, `table_bottom` và `qty_notes`. Ghi rõ từng dòng `[stt, sku, qty, note]`:
   - **KHÔNG** đưa dòng tiêu đề (`STT`, `Mã hàng`, ...) vào danh sách dữ liệu.
   - **CHỈ** ghi chú `"hàng giữ hộ"` ở **đúng dòng** thực sự có chữ ghi giữ hộ trên ảnh; dòng trống ghi chú để `""` (tuyệt đối không suy diễn lan sang dòng khác — bài học **#52**).
   - Chạy `d1_tools.clean_count_rows(rows)` để làm sạch/kiểm tra STT liên tiếp, cảnh báo nếu mọi dòng đều bị gắn giữ hộ.
3. **Tính toán & đối chiếu chéo (`execute`)**:
   - Đọc đúng tỷ lệ định mức hao hụt và quy tắc làm tròn xuống (`floor`) từ PDF của **chính task hiện tại**.
   - Loại bỏ dòng không hợp lệ nếu quy chế mở rộng yêu cầu (mã không tồn tại ở kho mục tiêu, dòng hàng giữ hộ) — không cộng vào số kiểm kê và ghi `loai_khoi_bien_ban` theo `dong` (`STT`) gốc.
   - **Mốc ngày kiểm kê**: Tồn sổ lúc chốt = Tồn hiện tại − Nhập kho (ngày > ngày kiểm kê) + Xuất kho (ngày > ngày kiểm kê) − Điều chỉnh đã lập trùng `BBKK`. **Bỏ qua** phiếu phát sinh đúng ngày kiểm kê hoặc trước đó!
   - Chênh lệch = Số kiểm kê − Tồn sổ lúc chốt. Chỉ lập phiếu cho mã có chênh lệch khác 0.
   - Phân loại theo quy chế (chỉ `TRONG_DINH_MUC` khi thiếu âm, thuộc nhóm có định mức và `abs(delta) <= floor(ton_so * ty_le / 100)`; còn lại `CHO_XU_LY`).
   - Cộng gộp `tong_gia_tri_chenh_lech = sum(delta * gia_von)` (nếu đề yêu cầu).
   - Kiểm tra phiếu điều chỉnh đã tồn tại cùng số `BBKK` trước khi ghi để tránh ghi trùng.
4. **Ghi dữ liệu một lần (`execute`)**:
   - Skin `/quan-ly`: dùng `submit_form(..., auto_confirm=True)` để hoàn tất bước `xac_nhan=1` (bài học **#51**).
   - Skin `/erp`: gom các trường `DC[KHO/SKU]` kèm `MOI[SO_BB]` gửi `submit_form("/erp", ...)`.
   - Skin `/admin`: `submit_form("/admin/kho/kiem-ke", ...)`.
   - Skin `/`: `post_json("/api/v1/inventory/adjustments", ...)`.
   - Không sửa kho khác, không lập phiếu nhập/xuất, không sửa danh mục.
5. **Verify sau khi ghi (`execute`)**: Đọc lại tồn kho hiện tại và danh sách chứng từ điều chỉnh cùng `BBKK` để xác nhận tổng số lượng điều chỉnh khớp từng mã.
6. **Ghi & kiểm tra `answer.json`**: `write_json_checked` + `validate_d1_output("d1.dieu-chinh-ton-kho", ..., instruction=instruction, ...)`.

## Các tool nên sử dụng trong Code Mode
- `import d1_tools` (hoặc `tools.d1`):
  - `erp_client`, `parse_vnd_int`, `parse_html_tables`, `detect_confirm_form`
  - `read_pdf_text`, `prepare_document_views`, `clean_count_rows`
  - `snapshot_hashes`, `verify_files_untouched`, `write_json_checked`, `validate_d1_output`
- `view_image`: xem ảnh cắt `header`, `table_top`, `table_bottom`, `qty_notes`.

## Bẫy nghiệp vụ & lỗi cần tránh
- **Lỗi #52 (header `STT` & lan ghi chú giữ hộ)**: Luôn kiểm tra kết quả `clean_count_rows`: xem `dropped_headers`, `warnings` (đặc biệt cảnh báo mọi dòng đều có giữ hộ), và xác nhận lại từng dòng trên crop `qty_notes`.
- **Lỗi #51 (`/quan-ly` confirm form)**: Không kiểm tra mỗi HTTP 200; luôn dùng `submit_form(..., auto_confirm=True)` và đọc lại chứng từ + tồn kho sau khi ghi.
- **Lọc sai kho hoặc sai ngày**: Một mã hàng có thể có ở kho khác nhưng không có ở kho kiểm kê; phiếu trùng ngày kiểm kê đã nằm trong số đếm cuối ngày nên không được trừ.
- **Cắt bớt số liệu/tiêu đề**: Không đoán số viết tay mờ; phóng to thêm bằng `crop_image_regions` nếu còn nghi ngờ.

## Validate output
```python
import d1_tools

check = d1_tools.validate_d1_output(
    "d1.dieu-chinh-ton-kho",
    "/app/output/answer.json",
    instruction=instruction_text,
    files_dir="/app/files",
    before_hashes=tools.restore("files_before"),
)
assert check["valid"], check
```

## Ví dụ Code Mode discovery
```python
import d1_tools

tools.checkpoint("files_before", d1_tools.snapshot_hashes("/app/files"))
print(d1_tools.read_pdf_text("/app/files/quy_che_kiem_ke.pdf")["text"])
views = d1_tools.prepare_document_views(
    ["/app/files/bien_ban_kiem_ke/trang_01.png"], "/tmp/d1_stock", preset="stocktake", scale=1.5
)
print(views)
```

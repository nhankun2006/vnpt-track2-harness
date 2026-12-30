---
name: d1_nhap_kho_theo_giao_hang
description: Process supplier delivery notes (PDF or handwritten PNG) against purchase orders on /, /erp, /admin and /quan-ly with relaxed JSON normalization (#53), 2-step confirmation (#51), and post-write verification.
---

# Nhập kho theo phiếu giao hàng (`d1.nhap-kho-theo-giao-hang`)

## Khi nào sử dụng
Khi đề bài yêu cầu xử lý các phiếu giao hàng trong `/app/files/phieu_giao/` (bản PDF hoặc bản chụp PNG) đối chiếu với đơn mua (`DMH-...`) trên phần mềm quản trị (`/`, `/erp`, `/admin`, `/quan-ly`) theo `/app/files/quy_trinh_nhap_kho.pdf`, lập phiếu nhập kho, đóng đơn mua (nếu quy trình yêu cầu) và ghi `/app/output/answer.json`.

## Đặc điểm input & biến thể
- **Skin web**: `/` (JSON `/api/v1/purchase-orders/{id}`), `/admin`, `/erp`, `/quan-ly` (POST ở `/quan-ly` yêu cầu **xác nhận 2 bước** `xac_nhan=1`).
- **Phiếu giao**: PDF có text hoặc PNG viết tay (`phieu_giao_01.png`, ...). Một phiếu giao có thể gộp nhiều đơn mua (`DMH-...`).
- **Schema `answer.json`**: Kiểm tra kỹ `instruction.md`:
  - Luôn có `chenh_lech` và `tu_choi`.
  - Có thể có thêm `tong_gia_tri_nhap` (số nguyên không âm) tùy đề.

## Quy trình chuẩn (Read-All → Compute → Write Once → Verify)
1. **Batch discovery (`execute`)**: Chụp hash `/app/files`, đọc toàn bộ `quy_trinh_nhap_kho.pdf` bằng `d1_tools.read_pdf_text`. Liệt kê tất cả file trong `/app/files/phieu_giao/`:
   - Nếu là `.pdf`: đọc text giữ bố cục (`layout=True`).
   - Nếu là `.png`: tạo contact sheet phóng to hoặc crop theo preset `delivery_note` (`prepare_document_views(paths, "/tmp/d1_dn", preset="delivery_note", scale=1.5)` hoặc `build_image_zoom_sheets(paths, "/tmp/d1_dn", items_per_sheet=1, cols=1)`).
2. **Đọc ảnh phiếu giao (nếu PNG)**: Gọi `view_image` xem song song `header` (số phiếu, tên + MST bên giao, số đơn mua), `table` (cột **Thực nhận** và **Hỏng** viết tay — không lấy cột in sẵn `Số lượng giao`), và `footer` (ghi chú giao lần cuối không giao tiếp nữa). Ô `Hỏng` trống hoặc gạch ngang `—`/`-` tính là `0`.
   - Chuẩn hóa dữ liệu đã đọc bằng `d1_tools.normalize_delivery_notes(raw_notes, expected_count=...)` — chấp nhận cả `{"notes": [...]}`, `[{"notes": [...]}, ...]`, hoặc `[...]` (bài học **#53**).
3. **Đọc đơn mua & đối chiếu chéo (`execute`)**:
   - Đọc chi tiết **từng** đơn mua `DMH-...` xuất hiện trên các phiếu giao (không đụng đơn mua khác).
   - Kiểm tra điều kiện từ chối theo **đúng thứ tự** trong PDF:
     1. Đơn mua không tồn tại, `Đã hủy`, hoặc `Đã đóng` → từ chối cả phiếu (`DON_MUA_KHONG_HOP_LE`).
     2. Nếu PDF có quy định `SAI_NCC`: so sánh **cả tên và mã số thuế** bên giao với đơn mua trên phần mềm (giữ số 0 đầu MST!).
   - Phiếu bị từ chối **không** nhập dòng nào và **không** ghi vào `chenh_lech`.
   - Với phiếu hợp lệ: tách theo từng `(đơn mua, kho nhận trên đơn mua)`:
     - `so_dat = thuc_nhan - hong`
     - `con_phai_giao = so_dat_mua - da_nhan`
     - `so_nhap = min(so_dat, con_phai_giao)` (nhập vào kho nhận ghi trên đơn mua).
     - Ghi chênh lệch (`HONG` nếu PDF có, `GIAO_THUA` nếu `so_dat > con_phai_giao`, `GIAO_THIEU` nếu `so_nhap < con_phai_giao`).
     - Tính `tong_gia_tri_nhap` (chỉ đưa vào `answer.json` khi `instruction.md` yêu cầu).
     - Chỉ đóng đơn mua khi PDF có mục đóng đơn, phiếu ghi rõ giao lần cuối không giao tiếp, **và** sau khi nhập vẫn còn dòng chưa nhận đủ.
4. **Ghi dữ liệu một lần (`execute`)**:
   - Kiểm tra trước xem `so_phieu_giao` đã có trong bảng phiếu nhập của đơn mua chưa để tránh ghi trùng.
   - Skin `/quan-ly`: dùng `submit_form(..., auto_confirm=True)` cho cả nhập kho và đóng đơn để tự động hoàn tất bước `xac_nhan=1` (bài học **#51**).
   - Skin `/erp`, `/admin`, `/`: dùng đúng endpoint form/JSON tương ứng của skin.
   - Tuyệt đối không sửa đơn mua không có trên phiếu giao, không sửa số đặt/đơn giá/NCC.
5. **Verify sau khi ghi (`execute`)**: Đọc lại từng đơn mua để xác nhận số đã nhận tăng đúng, `so_phieu_giao` xuất hiện đúng 1 lần và trạng thái `Đã đóng` (nếu có yêu cầu đóng) đã thực sự đổi.
6. **Ghi & kiểm tra `answer.json`**: `write_json_checked` + `validate_d1_output("d1.nhap-kho-theo-giao-hang", ..., instruction=instruction, ...)`.

## Các tool nên sử dụng trong Code Mode
- `import d1_tools` (hoặc `tools.d1`):
  - `erp_client`, `parse_vnd_int`, `parse_html_tables`, `detect_confirm_form`
  - `read_pdf_text`, `prepare_document_views`, `build_image_zoom_sheets`, `normalize_delivery_notes`
  - `snapshot_hashes`, `verify_files_untouched`, `write_json_checked`, `validate_d1_output`
- `view_image`: xem ảnh cắt `header`, `table`, `footer` của từng phiếu giao.

## Bẫy nghiệp vụ & lỗi cần tránh
- **Lỗi #53 (parser JSON cứng bỏ sót mảng ngoài)**: Không viết parser `text.index("{")` tự chế; dùng `normalize_delivery_notes` và kiểm tra kỹ `result["valid"]` cùng `result["errors"]` để sửa ngay nếu thiếu phiếu/sai dòng.
- **Lỗi #51 (`/quan-ly` confirm form)**: Không bỏ qua bước xác nhận 2 tầng ở `/quan-ly`; luôn dùng `submit_form(..., auto_confirm=True)` và đọc lại đơn mua.
- **Lấy nhầm cột `Số lượng giao`**: Trên ảnh chụp có chữ viết tay, luôn ưu tiên cột `Thực nhận` và `Hỏng`.
- **Phiếu gộp nhiều đơn mua**: Nhớ tách phiếu nhập theo từng đơn mua và kho nhận tương ứng trên phần mềm.
- **Schema `tong_gia_tri_nhap`**: Chỉ xuất khóa này nếu đề bài yêu cầu.

## Validate output
```python
import d1_tools

check = d1_tools.validate_d1_output(
    "d1.nhap-kho-theo-giao-hang",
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
from pathlib import Path

tools.checkpoint("files_before", d1_tools.snapshot_hashes("/app/files"))
print(d1_tools.read_pdf_text("/app/files/quy_trinh_nhap_kho.pdf")["text"])
files = sorted(Path("/app/files/phieu_giao").iterdir())
print("DELIVERY_FILES:", [p.name for p in files])
```

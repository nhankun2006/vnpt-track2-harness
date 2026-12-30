---
name: d1_duyet_phieu_chi_gui
description: Safely review and approve/reject pending payment vouchers for the target department on the 1280x720 desktop GUI with screen-change detection, coordinate grid overlays, PDF-open verification and repetition guards (#50).
---

# Duyệt phiếu chi trên Desktop GUI (`d1.duyet-phieu-chi-gui`)

## Khi nào sử dụng
Khi đề bài yêu cầu xử lý **tất cả phiếu chi đang chờ duyệt** của một phòng ban mục tiêu (`Phòng ...`) trên trình duyệt Chromium qua desktop GUI API (`http://gui.local:8000`, token tại `/app/.gui_token`) và ghi báo cáo `/app/output/answer.json` gồm `da_duyet`, `tu_choi`, `tong_tien_duyet`.

## Đặc điểm input & biến thể
- **Giao diện desktop 1280×720**: Có 3 biến thể skin (`/quan-ly/phieu-chi`, `/admin/phieu-chi`, `/erp?m=chi`) nhưng **không được đoán hay truy cập API backend trực tiếp** — chỉ tương tác qua screenshot + GUI action API (`/v1/screenshot`, `/v1/action`).
- **Quy chế PDF**: Nằm ở liên kết trên phần mềm; mỗi bài có hạn mức duyệt, điều kiện chữ ký trưởng bộ phận, chữ ký/con dấu giám đốc và thứ tự ưu tiên mã lý do **khác nhau** (có bài chỉ kiểm hạn mức, có bài kiểm 2 hoặc 3 điều kiện).
- **Chứng từ đính kèm**: Ảnh phiếu đề nghị thanh toán (kiểm tra ô `Trưởng bộ phận` và ô `Giám đốc` gồm cả chữ ký lẫn con dấu nếu quy chế yêu cầu).

## Quy trình chuẩn có kiểm chứng tiến triển (#50)
1. **Chụp màn hình có lưới tọa độ (`execute` + `view_image`)**:
   - Dùng `gc = d1_tools.gui_client(work_dir="/tmp/d1_gui")` và `gc.screenshot(with_grid=True)`.
   - Gọi `view_image` xem ảnh có lưới tọa độ (`grid_path`) để xác định chính xác tâm `[x, y]` của liên kết quy chế PDF, bộ lọc phòng ban và danh sách phiếu.
2. **Mở và đọc ĐỦ quy chế PDF trước khi ra bất kỳ quyết định nào**:
   - Click liên kết PDF bằng `gc.act({"type": "click", "x": ..., "y": ...}, with_grid=True)` và kiểm tra `res["viewport_changed"]`.
   - Nếu `viewport_changed` là `False`, **không click lặp lại tọa độ cũ** — phóng to vùng quanh liên kết bằng `overlay_coord_grid(..., region=..., scale=2.0)` để đọc đúng tọa độ mới, hoặc thử điều hướng bàn phím (`Tab`, `Return`, `Page_Down`).
   - Sau khi thực sự nhìn thấy nội dung PDF và cuộn đọc đủ các trang (`Page_Down`), gọi `gc.mark_pdf_opened("<trích dẫn ngắn hạn mức/điều khoản>", pages_read=...)`.
   - **Tuyệt đối không bịa quy tắc** khi PDF chưa mở!
3. **Quay về danh sách & lọc đúng phòng ban mục tiêu**:
   - Dùng `alt+Left`, `Escape`, `ctrl+w` hoặc click nút quay lại danh sách; xác nhận `viewport_changed`.
   - Lọc/rà soát **tất cả các trang** của danh sách để thu thập đầy đủ mọi phiếu có đúng phòng ban mục tiêu và trạng thái `Chờ duyệt`.
   - **Không chạm** vào phiếu của phòng ban khác!
4. **Kiểm tra & xử lý tuần tự từng phiếu**:
   - Mở chi tiết từng phiếu mục tiêu → xác nhận mã `PC-...`, phòng ban, số tiền nguyên, trạng thái `Chờ duyệt`.
   - Mở ảnh chứng từ đính kèm; cắt/phóng to vùng chữ ký nếu cần (`crop_image_regions`) và xem bằng `view_image` để chắc chắn có/thiếu chữ ký trưởng bộ phận, chữ ký giám đốc và con dấu.
   - Gọi `gc.require_pdf_opened()` trước khi quyết định.
   - Áp dụng **đúng thứ tự ưu tiên** trong PDF đã đọc; chỉ chọn **MỘT** mã lý do cụ thể (tuyệt đối không ghi chuỗi chứa dấu `|`).
   - Thao tác duyệt hoặc nhập mã lý do + từ chối (nếu có bước xác nhận 2 tầng ở `/quan-ly`, hoàn tất xác nhận).
   - Sau mỗi thao tác ghi, chụp lại màn hình và **đọc lại trạng thái thực** (`Đã duyệt` / `Từ chối` + mã lý do) để chắc chắn thao tác đã lưu.
5. **Kiểm tra lại danh sách cuối cùng**:
   - Lọc lại phòng ban mục tiêu + `Chờ duyệt` để xác nhận không còn phiếu nào bị sót.
   - Tổng hợp `da_duyet` (sorted), `tu_choi` (`{ma_phieu: ma_ly_do}`), `tong_tien_duyet` (tổng số tiền nguyên các phiếu đã duyệt).
6. **Ghi & kiểm tra `answer.json`**: Dùng `write_json_checked` + `validate_d1_output("d1.duyet-phieu-chi-gui", ...)`.

## Các tool nên sử dụng trong Code Mode
- `import d1_tools` (hoặc `tools.d1`):
  - `gui_client`, `gui_click`, `compare_images`, `overlay_coord_grid`, `crop_image_regions`
  - `write_json_checked`, `validate_d1_output`
- `view_image`: xem ảnh màn hình `gui_latest.png` / `gui_after_grid.png` và ảnh crop chữ ký.

## Bẫy nghiệp vụ & lỗi cần tránh (bài học từ #50)
- **KHÔNG dùng chuỗi enum có dấu `|`**: Mỗi action và mỗi mã lý do phải là **một giá trị đơn cụ thể** (ví dụ `"type": "click"`, `"ma_ly_do": "THIEU_CHU_KY"`).
- **KHÔNG lặp click mù khi `viewport_changed=False`**: Nếu `REPETITION_GUARD` hoặc `NO_PROGRESS_GUARD` xuất hiện trong `res["warnings"]`, lập tức đổi chiến lược (crop lưới tọa độ phóng to `scale=2.0`, hoặc phím tắt `Tab`/`Page_Down`/`alt+Left`).
- **KHÔNG quyết định duyệt trước khi mở PDF**: Luôn gọi `mark_pdf_opened` sau khi thật sự xem ảnh PDF và `require_pdf_opened` trước khi duyệt/từ chối.
- **Không đoán tọa độ**: Luôn xem ảnh có `with_grid=True` trước khi click link nhỏ.
- **Không in giá trị `/app/.gui_token`** ra stdout, plan hay context.
- **Tránh timeout 600s**: Gộp thao tác liên tiếp chắc chắn (như click ô lý do → type → click nút từ chối) trong 1 lần `gc.act([...])`, nhưng luôn chụp ảnh xác minh ngay sau đó.

## Validate output
```python
import d1_tools

check = d1_tools.validate_d1_output("d1.duyet-phieu-chi-gui", "/app/output/answer.json")
assert check["valid"], check
```

## Ví dụ Code Mode khởi đầu
```python
import d1_tools

gc = d1_tools.gui_client(work_dir="/tmp/d1_gui")
shot = gc.screenshot(with_grid=True, grid_step=80)
print(shot, gc.guard_status())
```

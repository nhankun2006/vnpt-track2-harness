---
name: d1_duyet_phieu_chi_gui
description: Hybrid 8-12 step desktop GUI workflow for reviewing payment vouchers on 1280x720 with valid keys array format, cursor-safe diff guard, blue-link detection, PDF-open gate and batch actions (#50).
---

# Duyệt phiếu chi trên Desktop GUI — Hybrid (`d1.duyet-phieu-chi-gui`)

## Cú pháp API Desktop bắt buộc (sửa lỗi HTTP 400 #50)
- `POST /v1/action` yêu cầu tổ hợp phím dạng **mảng `keys`**:
  - Quay lại trang trước: `{"type": "key", "keys": ["alt", "Left"]}`
  - Đóng tab PDF: `{"type": "key", "keys": ["ctrl", "w"]}`
  - Cuộn/điều hướng: `{"type": "key", "keys": ["Page_Down"]}`, `{"type": "key", "keys": ["Tab"]}`, `{"type": "key", "keys": ["Return"]}`, `{"type": "scroll", "x": 640, "y": 400, "dy": 5}`
- **TUYỆT ĐỐI KHÔNG** gửi raw `{"type": "key", "key": "alt+Left"}` (server trả HTTP 400!). `GuiClient.act` cũng tự chuẩn hóa chuỗi `"alt+Left"` sang `keys: ["alt", "Left"]`.
- **TUYỆT ĐỐI KHÔNG** truy cập backend DB/API trực tiếp — chỉ dùng screenshot + `/v1/action`.

## Luồng Hybrid (8–12 LLM steps)

### Bước 1 — Chụp màn hình, phóng to vùng trên & phát hiện link xanh
```python
import d1_tools

gc = d1_tools.gui_client(work_dir="/tmp/d1_gui")
info = gc.inspect_screen(zoom_top=True, detect_links=True)
print(info["theme"], info["grid_path"], info["top_zoom_path"], info["blue_links"])
```
Gọi `view_image` **song song** trên `grid_path` và `top_zoom_path` để xác định chính xác tâm `(x, y)` của link quy chế PDF (đối chiếu với `blue_links["header_links"]`).

### Bước 2 — Mở và kiểm chứng PDF quy chế
```python
import d1_tools

gc = d1_tools.gui_client(work_dir="/tmp/d1_gui")
pdf_res = gc.open_pdf(x, y, scroll_pages=1)  # chờ 1.2s cho Chromium render PDF
print(pdf_res)
```
- **Kiểm tra `pdf_res["opened_visually"]`**:
  - Nếu `False`: **DỪNG click lặp lại**! Xem `pdf_res["blue_links"]` / `top_zoom_path` để chọn đúng tâm link (diff nhỏ ~400px chỉ là di chuột/hover, `viewport_changed` đã lọc sẵn).
  - Nếu `True`: gọi `view_image` **song song** cho tất cả ảnh trong `pdf_res["page_paths"]` để đọc đủ mọi điều khoản, hạn mức và **thứ tự ưu tiên mã lý do**.

### Bước 3 — Đánh dấu đã đọc PDF & đóng tab về danh sách
```python
import d1_tools

gc = d1_tools.gui_client(work_dir="/tmp/d1_gui")
gc.mark_pdf_opened("<trích dẫn ngắn hạn mức/điều khoản>", pages_read=len(pdf_res["page_paths"]))
back = gc.close_pdf_tab(with_grid=True)  # thử ctrl+w, tự fallback alt+Left
print(back["method"], back["viewport_changed"], back["blue_links"])
```
Xem `back["grid_path"]` để rà soát danh sách (gộp lọc phòng ban + `Chờ duyệt` trong 1 lượt `gc.act([...])` nếu có bộ lọc).

### Bước 4 — Xử lý từng phiếu mục tiêu (gộp thao tác để giảm steps)
- Mở từng phiếu của đúng phòng ban mục tiêu đang `Chờ duyệt` (không chạm phòng khác).
- Gọi `gc.crop_voucher_regions(scale=1.8)` và `view_image` xem vùng chữ ký trưởng bộ phận, chữ ký & con dấu giám đốc (nếu quy chế yêu cầu).
- Gọi `gc.require_pdf_opened()` trước khi quyết định. Chỉ chọn **MỘT** mã lý do đơn (không chứa `|`).
- Gộp chuỗi thao tác chắc chắn vào **1 lần `gc.act([...])`** (vd: click ô lý do → type → click Từ chối; nếu `/quan-ly` có bước xác nhận 2 tầng thì bấm xác nhận ngay).
- Sau mỗi thao tác ghi, xem ảnh xác nhận trạng thái thực (`Đã duyệt` / `Từ chối` + mã lý do).

### Bước 5 — Kiểm tra lại danh sách, ghi & validate `answer.json`
Xác nhận không còn phiếu nào của phòng mục tiêu ở trạng thái `Chờ duyệt`, sau đó:
```python
import d1_tools

# approved_amounts là dict mã phiếu -> số tiền đã xác nhận trên màn hình
report = d1_tools.voucher_report(approved_amounts, rejected_dict)
d1_tools.write_json_checked("/app/output/answer.json", report)
check = d1_tools.validate_d1_output("d1.duyet-phieu-chi-gui", "/app/output/answer.json")
assert check["valid"], check
```

## Lưu ý
- Không in `/app/.gui_token`.
- Nếu `warnings` có `REPETITION_GUARD` hoặc `NO_PROGRESS_GUARD`, đổi ngay chiến lược (xem `top_zoom_path` / `blue_links` hoặc phím `Tab`/`Return`).

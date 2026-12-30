---
name: d1_duyet_phieu_chi_gui
description: Resolver-first, screenshot-only review of payment vouchers with persistent state, batch evidence and verified answer.json.
---

## Duyệt phiếu chi qua Desktop GUI

Dùng `import d1_gui as g` ở mỗi execute. Session mặc định ở `/tmp/d1_gui/voucher.json` lưu danh sách mục tiêu, ảnh quy chế, ảnh phiếu, quyết định, thao tác đang chờ xác nhận và kết quả. Resolver chỉ dùng screenshot và action của `d1_tools.GuiClient`. Tọa độ lấy từ ảnh có grid đang mở. Hộp chữ có dạng `[x0,y0,x1,y1]` và bao vừa đủ chữ, tránh đường viền, nền nút và con trỏ. Điểm click có dạng `[x,y]`.

### 1. Mở và đọc quy chế
```python
import d1_gui as g
print(g.discover_gui_task())
# Sau khi xem grid và xác định link
print(g.discover_gui_task(policy_link=[x,y], scroll_pages=1))
```
Đọc mọi `policy_pages` bằng view_image song song. Dựa vào số trang trên trình xem PDF để lấy đủ ảnh. Nếu còn thiếu, dùng `discover_gui_task(policy_scroll={"type":"scroll","x":x,"y":y,"dy":5})` ở vị trí nhìn thấy trên ảnh. Gọi lại `g.discover_gui_task(policy_evidence=excerpt, pages_read=N)` với N bằng số ảnh đã trả về. Resolver đọc state từ đĩa. Nếu PDF mở cùng tab, truyền `pdf_back=[{"type":"key","keys":["alt","Left"]}]`. Nếu cần trang tiếp theo của danh sách, truyền `list_navigation` là các action đọc/điều hướng từ ảnh hiện tại. Giữ danh sách hiển thị được phiếu sau khi duyệt để Python có thể mở lại xác minh.

### 2. Lập danh sách và lấy ảnh phiếu
Đọc mọi trang danh sách. Đếm số phiếu **đúng phòng ban, đang chờ duyệt** trên từng ảnh `list_index` trước khi định vị từng dòng. `roster={"department": ten_phong, "complete": True, "page_counts": [so_phieu_tung_anh], "rows": [...]}`.
Mỗi dòng gồm `code, department, status="pending", list_index, code_box, department_box, pending_box, click`. `click` phải nằm trong `code_box` nếu mã là link. Nếu link riêng, thêm `link_box` bao chữ link ở cùng hàng và đặt `click` trong hộp này. Đừng thêm phiếu đã xử lý hoặc phòng khác.

```python
import d1_gui as g
print(g.collect_voucher_evidence(roster))
```
Có thể truyền `back_actions` nếu chi tiết mở tab mới, và `seek_actions` để dò lại vị trí khi cuộn hoặc đổi trang. Dùng mảng `keys`, ví dụ `[{"type":"key","keys":["Home"]},{"type":"key","keys":["Page_Down"]}]`. Xem `contact_sheets` song song. Khi chữ ký, dấu hoặc số tiền mờ, chỉ xem các crop liên quan. Tọa độ ghi theo grid từng phiếu trong `inspected` của session, không theo tọa độ contact sheet.

### 3. Quyết định và commit trong cùng execute
`decisions` là list có đúng một dict mỗi phiếu. Điền `code, department, status="pending", amount` theo ảnh và `decision="approve"` hoặc `"reject"` theo quy chế. Đánh dấu `identity_box` quanh mã phiếu chi trong chi tiết, `department_box` quanh phòng ban, `pending_box` quanh trạng thái chờ, `amount_box` quanh số tiền và `submit_box` quanh chữ trên nút cần click. Từ chối cần một `reason` trong danh sách mã theo quy chế, `reason_box` quanh placeholder hoặc nhãn duy nhất của ô lý do. Nếu lấy nhãn ngoài ô, thêm `reason_offset=[dx,dy]` để định vị ô nhập theo nhãn. Duyệt không cần lý do.

```python
import d1_gui as g
g.resolve_vouchers(decisions, reason_codes=codes_from_policy)
print(g.commit_and_verify_vouchers())
```

### 4. Verify từ ảnh sau ghi
Xem `result_sheets` song song. Dùng ảnh grid riêng nếu ô chữ nhỏ. Truyền `readback` là list gồm `code, department, status` ("approved"/"rejected"), `identity_box, department_box, status_box` đọc lại từ ảnh kết quả. Với duyệt, thêm `amount, amount_box`. Với từ chối, thêm `reason, reason_box`. Gọi `g.commit_and_verify_vouchers(readback=readback, verify_only=True)`. Chỉ khi đủ phiếu, mã, phòng ban, lý do và tổng tiền khớp thì resolver ghi `answer.json` rồi chạy `d1_tools.validate_d1_output`.

Nếu cần recovery, gọi `g.commit_and_verify_vouchers()` để chụp ảnh hiện tại. Với modal đúng mã phiếu, truyền `recovery` gồm `code, department, status="confirmation", identity_box, confirm_box`. Nếu lưu thành công, truyền mã, phòng, trạng thái và lý do thấy trên ảnh với `status="approved"` hoặc `"rejected"` rồi verify ảnh kết quả. Nếu chưa lưu, quay về danh sách bằng thao tác đọc, xác nhận đúng phiếu vẫn chờ và truyền `status="pending"`. Một lỗi ghi file sau khi app đã xác minh có thể phục hồi bằng `verify_only=True`.

---
name: d1_duyet_phieu_chi_gui
description: Duyệt phiếu chi qua ảnh desktop với candidate ID, xác minh số tiền và rà soát danh sách sau khi ghi.
---

Mỗi execute dùng `import d1_gui as g`. Session ở `/tmp/d1_gui/voucher.json`. Chỉ dùng screenshot và action GUI được phép. Các ID trên ảnh giúp chọn vùng chữ. Hộp thủ công `[x0,y0,x1,y1]` là phương án khi bộ nhận diện bỏ sót. Dùng ảnh raw/gốc cho đối chiếu pixel.

## 1. Quy chế và danh sách

```python
import d1_gui as g
print(g.discover_gui_task())
```

Xem `marked` một lần để đọc danh sách, phòng ban, trạng thái và link quy chế. Gọi `g.discover_gui_task(policy_link="L1")` với ID của **đúng link quy chế**. Khi thiếu ID, xem `grid` và truyền điểm `[x,y]` trên link. Xem mọi `policy_pages` song song. Nếu còn đoạn PDF chưa thấy, gọi `discover_gui_task(policy_scroll={"type":"scroll","x":x,"y":y,"dy":5})` dựa trên ảnh. Nếu PDF mở cùng tab, dùng `pdf_back=[{"type":"key","keys":["alt","Left"]}]`.

Đếm và xác định mọi phiếu mục tiêu đang chờ duyệt, kể cả khi có trang/cuộn tiếp. Kết quả `discover_gui_task()` trả sẵn `rows` (`R1..Rn` → `C1..Ck`); **không gọi `g.mark_pdf_opened()` trực tiếp**, luôn xác nhận PDF bằng `g.discover_gui_task(policy_evidence=..., pages_read=N)`. `list_index` là chỉ số **trang ảnh danh sách** (`0` cho mọi dòng trên `list_0.png`, không phải số dòng); nếu nút mở chi tiết là cột riêng (`Xem`/`Chi tiết`), truyền thêm `link_box` trong `columns`. Khi danh sách sau khi đóng PDF giống ảnh đầu, gộp xác nhận quy chế và thu thập phiếu cùng execute. Nếu khác, xem danh sách mới, dùng đúng `list_index` và ID mới. Ví dụ cấu trúc danh sách:

```python
import d1_gui as g
g.discover_gui_task(policy_evidence=excerpt, pages_read=N)
roster = dict(department=department, complete=True,
              columns=dict(code_box=code_col, department_box=dept_col, pending_box=status_col),
              rows=[dict(code=voucher_code, row_id=row_id, list_index=0) for voucher_code,row_id in targets])
print(g.collect_voucher_evidence(roster))
```

Dùng `link_box` trong `columns` nếu link mở phiếu ở cột riêng, và `columns` riêng từng dòng nếu đổi bố cục. Khi dùng hộp thủ công có thể truyền `code_box, department_box, pending_box, link_box, click` trực tiếp trên dòng. Nếu cần, dùng `list_navigation` để chụp trang danh sách mới, `seek_actions` để tìm dòng khi cuộn và `back_actions` để quay lại. Tổ hợp phím gửi dạng mảng `keys`. Đọc `contact_sheets` song song theo tên phiếu. Chỉ xem crop riêng nếu số tiền, chữ ký hoặc con dấu khó đọc.

## 2. Quyết định, xác minh tiền và ghi

`decisions` gồm `code, decision="approve"/"reject", amount` đọc từ ảnh. Phiếu từ chối có một `reason` đúng quy chế. Chọn ID cho mã phiếu, phòng ban, trạng thái chờ, số tiền và nút ghi. Chia sẻ cùng `layout_fields` nếu ID có cùng nghĩa trên các ảnh. Nếu bố cục thay đổi, dùng `fields` riêng theo phiếu. Định vị ô nhập lý do bằng placeholder/nhãn trong `reason_box`. Với nhãn ngoài ô, có thể dùng `reason_offset=[dx,dy]` theo ảnh.

```python
import d1_gui as g
fields = dict(identity_box=id_field, department_box=dept_field, pending_box=status_field,
              amount_box=amount_field, submit_box=approve_control, reject_box=reject_control,
              reason_box=reason_control)
res = g.resolve_vouchers(decisions, reason_codes=policy_codes, layout_fields=fields)
print(g.commit_and_verify_vouchers() if res.get("ok") else res)
```

Nếu nhận `amount_ids` và `amount_sheets`, đọc riêng các crop tiền theo ID rồi gọi lại `resolve_vouchers(..., amount_readings={id: value})`. Đọc chữ số trực tiếp trên crop. Nếu giá trị khác số đã dùng để quyết định, kiểm tra lại điều kiện duyệt trước khi gọi commit. Resolver đối chiếu lại mã phiếu, phòng ban và tiền trên ảnh hiện tại trước khi click.

Nếu nhận `recovery_code`, xem ảnh hiện tại. Với modal đúng mã phiếu, dùng `recovery={code,department,status:"confirmation",identity_box,confirm_box}`. Với kết quả đã lưu, dùng `status="approved"/"rejected"` và mã lý do thấy trên ảnh. Nếu chắc chắn chưa lưu, quay về danh sách và truyền `status="pending"` để resolver kiểm tra lại hàng trước khi thử. Nếu nhận `resume_collection`, `resume_commit` hoặc `resume_audit`, gọi tiếp hàm tương ứng để tiếp tục phần chưa làm.

## 3. Verify trạng thái, lý do và rà soát sau ghi

Xem `result_sheets` song song. Mỗi dict `readback` gồm `code, status="approved"/"rejected"` và `fields={"status_box": id}`. Với từ chối, thêm `reason` và ID `fields["reason_box"]`. Resolver kiểm chứng độc lập lại mã phiếu, phòng ban, số tiền, trạng thái (`verify_voucher_status`) và mã lý do trong tập `reason_codes` (`verify_voucher_reason`) từ ảnh gốc rồi ghi `answer.json` qua `d1_tools.validate_d1_output`. Gọi `g.commit_and_verify_vouchers(readback=readback, verify_only=True)`.

- Nếu trả `amount_ids`/`amount_sheets` hoặc `field_ids`/`field_sheets` (crop mù không nhãn cho `status`/`reason` chưa đủ độ tin cậy), đọc trực tiếp từng crop rồi gọi lại `g.commit_and_verify_vouchers(amount_readings={...}, field_readings={...}, verify_only=True)`. Không ghi đè nếu ảnh thực tế khác dự kiến.
- Nếu trả `error="readback_mismatch"`, **không tự bấm ghi lại** và không xuất `answer.json`; giữ nguyên state/ảnh bằng chứng để recovery đúng field sai (`mismatch.code`, `mismatch.field`, `mismatch.observed`).

Resolver tự quay lại danh sách, quét các viewport mới rồi rà mẫu phòng ban và trạng thái chờ trước khi xuất file, theo dõi rõ `coverage` (`reached_end`, `all_known_pages_visited`, `has_unresolved_pager`, `navigation_interrupted`, `unresolved_views`, `pending_detected`). Nếu trả `audit_screens`, đọc lại từng ảnh audit độc lập và gửi `audit_readback={"audit_id": id, "complete": True, "pages": [{"page": index, "pending": [codes]}]}`. **`complete=True` không ghi đè** trạng thái `navigation_interrupted`, `has_unresolved_pager` hay `pending_detected`. Nếu có `has_unresolved_pager=True`, dùng `g.audit_pending_vouchers(next_page={"box": pager_box})` theo ảnh audit mới nhất để đi tiếp sang trang sau; nếu có `resume_audit=True`, gọi `g.audit_pending_vouchers()` để tiếp tục phần chưa quét. Khi phát hiện phiếu thiếu, bổ sung các dòng mới vào `roster` với `audit_id`, `list_index` theo thứ tự ảnh audit, rồi gọi lại collect, resolve và commit. Phiếu đã lưu/xác minh được giữ trong session.

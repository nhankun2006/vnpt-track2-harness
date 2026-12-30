---
name: d1_nhap_kho_theo_giao_hang
description: Resolve delivery notes with file coverage, policy parsing and verified ERP writes.
---

Trong một execute, chạy discovery và in bản tóm tắt dưới giới hạn stdout.
```python
import d1_resolvers as r
info = r.discover_web_task("d1.nhap-kho-theo-giao-hang", base_url)
print(r.format_discovery_summary(info))
```
Đọc POLICY, kể cả phần tiếp theo qua `d1_tools.read_pdf_chunk` nếu cần. Số phiếu từ đề và số file phải khớp. SOURCES liệt kê tên file và số dòng Python đếm từ bảng.

- PDF đọc được thì dùng `raw_notes=None`. Nếu có review, chỉ cung cấp các file PDF bị đánh dấu.
- PNG xem `VIEW_IMAGES` song song. Mỗi phiếu là `dict(source=ten_file, ref=ma_phieu, vendor=ben_giao, tax=mst, final=la_lan_cuoi, lines=[[ma_don, sku, thuc_nhan, hong], ...])`. Giữ MST ở dạng chuỗi, kể cả số 0 đầu. Lấy số viết tay từ hai cột **Thực nhận** và **Hỏng**. Chép đúng mã đơn từng dòng của phiếu gộp. Xem đúng crop header/table/footer trong `r.load_snapshot()["delivery_sources"][ten_file]["crops"]` nếu còn nghi ngờ.
- `policy_params={}` nếu resolver đọc rõ quy chế. Chỉ bổ sung điều kiện/mã mà resolver báo thiếu. Nếu chưa đếm được số dòng từ ảnh, điền `source_row_counts={ten_file: STT_cuoi}` từ vùng bảng của phiếu bị thiếu. Nếu chứng từ xác định thứ tự khác thứ tự file, truyền `source_order` theo chứng từ.

Gộp lập plan, commit và verify trong cùng execute khi không có cảnh báo.
```python
import d1_resolvers as r
res = r.resolve_delivery_notes("/tmp/d1_snapshot.json", raw_notes, policy_params)
print(r.format_plan_summary(res))
if res["ok"] and not res["warnings"]:
    print(r.commit_and_verify_web_task(res["plan_path"])["verify"])
```
Commit đối chiếu số phiếu, tồn đã nhận và trạng thái đơn mua, tự xử lý xác nhận hai bước rồi chạy `d1_tools.validate_d1_output`. Nếu ERP đã xác minh nhưng lỗi file, gọi lại với cùng plan và `verify_only=True`.

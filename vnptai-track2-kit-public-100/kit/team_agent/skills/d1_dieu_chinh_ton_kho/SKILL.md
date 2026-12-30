---
name: d1_dieu_chinh_ton_kho
description: Đối chiếu kiểm kê bằng snapshot ERP, số dòng từ chứng từ và định mức từ quy chế.
---

Trong execute, đặt base_url, warehouse, cutoff_date (DD/MM/YYYY), count_ref theo đề.
```python
import d1_resolvers as r
info = r.discover_web_task("d1.dieu-chinh-ton-kho", base_url, warehouse=warehouse,
                           cutoff_date=cutoff_date, count_ref=count_ref)
print(r.format_discovery_summary(info))
```
Đọc hết POLICY. `r.snapshot_summary()` cho counts, schema, completeness và review. Resolver đọc % theo nhóm từ PDF và kiểm tra mâu thuẫn. Chỉ truyền `loss_rates` cho nhóm thiếu định mức rõ ràng, với giá trị % theo quy chế. 0% phải có căn cứ. Đề gốc quyết định schema.

- PDF dùng `rows=None`. Nếu có review, bổ sung `params["review_rows"]` gồm `[stt,sku,qty,note]` cho từng STT đang bị đánh dấu. Xem `stocktake_pdf_text` trong snapshot cho phần cần kiểm tra.
- PNG xem `VIEW_IMAGES` song song. Mỗi dòng là `dict(source=ten_file, stt=stt, sku=ma_hang, qty=so_dem, note=ghi_chu)`. Chỉ ghi "giữ hộ" cho dòng có ghi chú trên ảnh. So sánh STT với số dòng Python đếm ở SOURCES. Nếu không đọc được đường bảng, bổ sung `params["page_ranges"]={ten_file: [STT_dau,STT_cuoi]}` theo toàn bộ bảng từng ảnh.

```python
import d1_resolvers as r
res = r.resolve_stocktake("/tmp/d1_snapshot.json", rows, params)
print(r.format_plan_summary(res))
if res["ok"] and not res["warnings"]:
    print(r.commit_and_verify_web_task(res["plan_path"])["verify"])
```
Commit kiểm tra tồn kho, chứng từ và chạy `d1_tools.validate_d1_output`. Kể cả với biên bản PDF (`rows=None`), **luôn** chạy `resolve_stocktake` rồi `commit_and_verify_web_task`; tuyệt đối không tự ghi `/app/output/answer.json` khi chưa POST phiếu điều chỉnh lên ERP. Nếu ERP đã xác minh nhưng lỗi file, gọi lại cùng plan với `verify_only=True`.

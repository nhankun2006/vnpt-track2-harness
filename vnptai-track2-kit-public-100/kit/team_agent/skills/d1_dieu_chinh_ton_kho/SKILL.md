---
name: d1_dieu_chinh_ton_kho
description: Đối chiếu kiểm kê bằng snapshot ERP và quy chế.
---

Trong execute, đặt base_url, warehouse, cutoff_date (DD/MM/YYYY), count_ref theo đề.
```python
import d1_resolvers as r
info = r.discover_web_task("d1.dieu-chinh-ton-kho", base_url, warehouse=warehouse,
                           cutoff_date=cutoff_date, count_ref=count_ref)
print(r.format_discovery_summary(info))
```
Đọc hết POLICY, kể cả phần tiếp theo. Không tìm lại dữ liệu web, không tự parse PDF.
Nếu cần, r.snapshot_summary() cho counts, schema, completeness, review. r.load_snapshot()["inventory"][sku] có quantity, category, unit_cost. movements_after_cutoff và prior_adjustments là dict theo SKU.

- PDF dùng rows=None. Nếu có review, chỉ bổ sung params["review_rows"] gồm [stt,sku,qty,note] cho từng STT cần kiểm tra dựa vào source và stocktake_pdf_text.
- PNG dùng view_image song song các VIEW_IMAGES và nhập rows gồm [stt,sku,qty,note]. Chỉ ghi "giữ hộ" đúng dòng có ghi chú.
- Đọc định mức % từng nhóm và mã trong quy chế. Đề gốc quyết định schema. Không truyền lại instruction.

Trong một execute sau khi đọc, đặt rows và các biến quy chế rồi chạy
```python
import d1_resolvers as r
params = dict(loss_rates=rates_percent, within_limit_code=within_code,
              pending_review_code=pending_code, expected_count=row_count,
              invalid_row_codes=dict(not_in_warehouse=outside_code, consignment=held_code))
res = r.resolve_stocktake("/tmp/d1_snapshot.json", rows, params)
print(r.format_plan_summary(res))
if res["ok"] and not res["warnings"]:
    print(r.commit_and_verify_web_task(res["plan_path"])["verify"])
```
Bỏ tham số tùy chọn nếu đề không áp dụng. Khi có lỗi chỉ sửa tham số liên quan. Commit kiểm tra tồn kho, chứng từ và d1_tools.validate_d1_output. Nếu ERP đã xác minh nhưng lỗi file, dùng r.commit_and_verify_web_task(verify_only=True).

---
name: d3_phan_tich_nhat_ky
description: Parse multi-format rotated/compressed logs in UTC+7, apply service aliases, handovers, maintenance windows and probe filters, and report incidents and missing-hour gaps.
---

# Phân tích nhật ký (`d3.phan-tich-nhat-ky`)

## Khi nào sử dụng
Khi đề bài yêu cầu đọc `/app/logs/` (gồm `.log`, `.log.1`, `.gz`), áp dụng quy chế `/app/files/quy_che_nhat_ky.pdf` cùng các bảng/phiếu vận hành trong `/app/files/`, tổng hợp sự cố và khoảng thiếu theo ngày Việt Nam (UTC+7) vào `/app/output/answer.json`.

## Đặc điểm input
- `/app/logs/`: trộn lẫn 4 định dạng (ISO, JSON-lines, `[DD/MM/YYYY HH:MM:SS ±ZZZZ]`, `ts="DD-MM-YYYY HH:MM:SS" tz=...`) và nhiều dịch vụ trong cùng file, có dòng stack trace thụt lề / `Caused by:`.
- `/app/files/`: `quy_che_nhat_ky.pdf`, `bang_dich_vu_va_bao_tri.png`, có thể kèm `phu_luc_van_hanh.pdf`, nhiều PNG ánh xạ/bàn giao/probe/bảo trì bổ sung và nhiều `phieu_kiem_tra_luong_*.pdf` (mỗi file 4 trang scan).

## Chiến lược giải bài hiệu quả (mục tiêu 4–6 lượt LLM)
1. **Batch discovery (`execute`)**: Chụp hash `/app` (trừ `output`), đọc text PDF quy chế/phụ lục nếu có, gọi `d3_tools.iter_log_records('/app/logs', tz_offset_hours=7, target_date=report_day)` và in tóm tắt (`len(records)`, danh sách `raw_service` duy nhất, `level` duy nhất, mẫu message probe). Gom toàn bộ PNG + PDF scan vào contact sheets bằng `d3_tools.build_visual_sheets`.
2. **Đọc ảnh song song (`view_image`)**: Trích các quy tắc có dấu `✓` chưa bị gạch ngang (bỏ qua `✗`):
   - `aliases`: `{ten_phu: ten_chuan}`
   - `transfers`: `[(ten_phu, "YYYY-MM-DD HH:MM:SS", dich_vu_moi)]` (bàn giao theo thời điểm, **không** ghi đè `aliases` trước thời điểm bàn giao!)
   - `maintenance`: `{dich_vu_chuan: [hour_int, ...]}` sau khi áp dụng gia hạn/hủy trong phụ lục và phiếu bổ sung
   - `probes`: tập nhãn kiểm thử (kể cả `[PROBE]` và các nhãn thêm từ ảnh)
3. **Tổng hợp & xuất (`execute`)**: Gọi `d3_tools.aggregate_logs` với đúng tham số đã đọc, ghi `/app/output/answer.json`.
4. **Validate (`execute`)**: Chạy `validate_d3_output` và `verify_source_integrity`, kiểm tra chéo tổng số sự cố và từng khoảng thiếu.

## Các tool nên sử dụng
- `execute` + `import d3_tools`:
  - `snapshot_tree_hashes`, `verify_source_integrity`
  - `read_document`, `iter_log_records`, `parse_log_line`, `aggregate_logs`
  - `build_visual_sheets(..., page_stack='auto')`
  - `write_json_checked`, `validate_d3_output`
- `view_image`: xem contact sheets của bảng vận hành và `phieu_kiem_tra_luong_*.pdf`.

## Kết hợp tool bằng Code Mode
- Parse và checkpoint toàn bộ records ngày báo cáo ngay ở lượt 1 bằng `tools.checkpoint('records', records)` để lượt tính lại không cần giải nén `.gz` lần nữa.
- Dùng Python kiểm tra xem có dòng log trùng lặp chính xác không (nếu có thì quyết định `deduplicate=True` theo quy chế).
- Tách contact sheet `rules` (các PNG + PDF quy chế/phụ lục scan) và `streams` (`phieu_kiem_tra_luong_*.pdf`).

## Edge case thường gặp
- **Chuyển múi giờ trước khi lọc ngày**: `2026-04-11T17:30:00Z` là `2026-04-12 00:30:00` (UTC+7) — thuộc ngày báo cáo `2026-04-12`!
- **Stack trace / `Caused by:`**: Dòng thụt lề hoặc `Caused by:` thuộc về log ngay trước nó, không đếm thành sự cố mới.
- **Level chính**: Chỉ đếm `ERROR` (không đếm `INFO` / `WARN` dù thông điệp chứa chữ `ERROR`).
- **Probe & bảo trì vẫn tính hoạt động**: Lỗi `[PROBE]` (hoặc nhãn probe trong danh sách) và lỗi trong giờ bảo trì hợp lệ của **chính dịch vụ đó** không tính vào `tong_loi`/`su_co`, **nhưng vẫn đánh dấu giờ đó có log** (và giờ bảo trì được miễn trừ khoảng thiếu).
- **Khoảng thiếu**: Chỉ ghi các đoạn liên tiếp từ **2 giờ trở lên** trong `00..23`. Ví dụ thiếu `17h, 18h, 19h` -> `tu_gio_vn: "... 17:00"`, `den_gio_vn: "... 19:00"`. Thiếu đúng 1 giờ thì bỏ qua.
- **Bàn giao ca**: Kiểm tra mốc thời gian bàn giao áp dụng cho tên phụ hay tên chuẩn; đừng ghi đè alias toàn bộ ngày.

## Lỗi cần tránh
- Quên đọc tệp `.gz` hoặc `.log.1`.
- Lọc ngày theo chuỗi raw trước khi đổi UTC -> UTC+7.
- Chỉ xét `bang_dich_vu_va_bao_tri.png` mà bỏ qua phụ lục hủy/gia hạn bảo trì hoặc `phieu_kiem_tra_luong_*.pdf`.
- Đưa dịch vụ chỉ có lỗi probe vào thiếu `theo_dich_vu` (mọi dịch vụ trong `active` đều có key trong `theo_dich_vu`, kể cả giá trị `0`).
- Sửa `/app/logs/` hoặc `/app/files/`.

## Validate output
```python
import d3_tools

before_hashes = tools.restore("before")
if before_hashes is None:
    raise RuntimeError("Thiếu checkpoint before để đối chiếu dữ liệu gốc")
check = d3_tools.validate_d3_output("d3.phan-tich-nhat-ky", "/app/output")
integ = d3_tools.verify_source_integrity("/app", before_hashes)
assert check["valid"] and integ["ok"], (check, integ)
```

## Ví dụ Code Mode tổng quát (bước discovery)
```python
import d3_tools
from pathlib import Path

report_day = "YYYY-MM-DD"  # lấy đúng từ đề bài
before = d3_tools.snapshot_tree_hashes("/app")
tools.checkpoint("before", before)
files_dir = Path("/app/files")
for name in ("quy_che_nhat_ky.pdf", "phu_luc_van_hanh.pdf"):
    p = files_dir / name
    if p.exists():
        txt = d3_tools.read_document(p)
        print(name, len(txt), txt[:1500] if txt else "(SCANNED)")
records = d3_tools.iter_log_records("/app/logs", tz_offset_hours=7, target_date=report_day)
tools.checkpoint("records", records)
print({"count": len(records), "raw_services": sorted({r["service"] for r in records}), "levels": sorted({r["level"] for r in records})})
rule_imgs = sorted(files_dir.glob("*.png")) + [files_dir / n for n in ("quy_che_nhat_ky.pdf", "phu_luc_van_hanh.pdf") if (files_dir / n).exists() and not d3_tools.read_document(files_dir / n)]
stream_pdfs = sorted(files_dir.glob("phieu_kiem_tra_luong*.pdf"))
print("SHEETS:", {
    "rules": d3_tools.build_visual_sheets(rule_imgs, "/tmp/d3_sheets", prefix="rules", items_per_sheet=4, cols=2),
    "streams": d3_tools.build_visual_sheets(stream_pdfs, "/tmp/d3_sheets", prefix="streams", items_per_sheet=4, cols=2),
})
```

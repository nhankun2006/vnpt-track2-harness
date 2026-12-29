---
name: d3_don_thu_muc_chung
description: Classify, deduplicate, filter by release status and cutoff date, and organize shared project documents (/app/chia_se/) into /app/output/da_sap_xep/.
---

# Dọn thư mục chung (`d3.don-thu-muc-chung`)

## Khi nào sử dụng
Khi đề bài yêu cầu sắp xếp tài liệu dự án trong `/app/chia_se/` theo quy chế `/app/files/quy_che_don_dep.pdf` (và phụ lục/danh mục nếu có), sao chép bản hợp lệ mới nhất vào `/app/output/da_sap_xep/` và ghi `trung_lap`, `giu_lai` vào `/app/output/answer.json`.

## Đặc điểm input
- `/app/files/`: `quy_che_don_dep.pdf`, có thể kèm `phu_luc_don_dep.pdf` và `danh_muc_du_an.csv` (`ma_du_an`, `trang_thai`, `ngay_chot`).
- `/app/chia_se/`: cây thư mục con chứa `.txt`, `.docx`, `.pdf` (có thể có chữ hoặc PDF scan nhiều trang) và `.png`. Tên tệp như `final`, `chot`, `nhap` thường gây nhiễu.
- Có thể xuất hiện các tệp trùng byte (SHA-256) nằm ở những thư mục con khác nhau.

## Chiến lược giải bài hiệu quả (mục tiêu 4–6 lượt LLM)
1. **Batch discovery (`execute`)**: Chụp hash toàn bộ `/app/files/` và `/app/chia_se/`, đọc quy chế/phụ lục/danh mục, liệt kê toàn bộ tệp, gom nhóm trùng SHA-256, trích nội dung text của `.txt`/`.docx`/PDF có chữ. Chỉ đưa các bản scan **duy nhất** (dedup theo hash!) vào contact sheet bằng `d3_tools.build_visual_sheets`.
2. **Đọc ảnh song song (`view_image`)**: Mở tất cả các contact sheet trong **cùng một lượt** (tối đa 4 ảnh/nhóm). Đọc cho mỗi `[idx]`: mã dự án `DA-...`, loại (`ke_hoach` / `bao_cao` / `bien_ban` / `thiet_ke`), `Ngày phê duyệt cuối` (hoặc `Ngày tài liệu` nếu chỉ có một mốc), và trạng thái (`ok` / `draft` / `held`).
3. **Tổng hợp & xuất kết quả (`execute`)**: Áp dụng quy chế + mốc `ngay_chot` của dự án `DA_CHOT`, chọn đúng 1 bản mới nhất cho mỗi `(ma_du_an, loai)` hợp lệ, sao chép có kiểm hash sang `/app/output/da_sap_xep/<DA-...>/<loai><đuôi_gốc>`, ghi `/app/output/answer.json`.
4. **Validate (`execute`)**: Chạy `validate_d3_output` và `verify_source_integrity`, đọc lại `answer.json` trước khi kết thúc.

## Các tool nên sử dụng
- `execute` + `import d3_tools`:
  - `snapshot_tree_hashes`, `verify_source_integrity`
  - `inventory_files(..., include_hash=True, include_text_probe=True)`
  - `find_duplicates`, `read_document`, `read_csv_rows`
  - `build_visual_sheets(..., base_dir='/app/chia_se', items_per_sheet=4, cols=2)`
  - `stage_copy_files`, `write_json_checked`, `validate_d3_output`
- `view_image`: xem các contact sheet PNG.
- `tools.checkpoint` / `tools.restore`: lưu metadata văn bản và hash trước khi xử lý tiếp.

## Kết hợp tool bằng Code Mode
- Deduplicate ảnh scan theo `sha256` **trước** khi gọi `build_visual_sheets` để không xem ảnh trùng.
- Nếu bài chỉ có tệp text (không có scan), hoàn tất toàn bộ phân tích, copy và validate trong 1–2 lượt `execute`.
- Lưu kết quả text + danh sách `sheets` vào `tools.checkpoint('d3_clean', ...)`.

## Edge case thường gặp
- **Ngày hợp lệ**: Bỏ qua `Ngày tạo bản nháp trên máy`. Chấp nhận cả `DD/MM/YYYY` và `ngày DD tháng MM năm YYYY`.
- **Dự thảo (`draft`)**: Văn bản chưa ban hành / chờ phê duyệt không đưa vào `da_sap_xep/` **và không đưa vào `giu_lai`**.
- **Niêm phong (`held`)**: Chỉ tính dấu/dòng niêm phong kiểm toán còn hiệu lực (✓ chưa gạch ngang; bỏ qua dòng gạch ngang hoặc ✗). Nếu một nhóm trùng SHA-256 bị niêm phong, **mọi đường dẫn tương đối** trong nhóm đó đều nằm trong `giu_lai` và không sao chép vào đích.
- **Mốc chốt (`DA_CHOT`)**: Đối chiếu `danh_muc_du_an.csv` và phụ lục; chỉ giữ văn bản có ngày phê duyệt `<= ngay_chot`.
- **Cấu trúc đích phẳng theo dự án**: `/app/output/da_sap_xep/{DA-xxx}/{ke_hoach|bao_cao|bien_ban|thiet_ke}{đuôi_gốc}`. Không tạo thư mục con theo mã loại.
- **Đường dẫn trong `answer.json`**: Luôn là đường dẫn tương đối POSIX tính từ `/app/chia_se/`. Không có mục nào thì ghi `[]`.

## Lỗi cần tránh
- Tin vào tên tệp (`final_chot`, `ban_nhap_tam`) thay vì đọc nội dung.
- Gọi `view_image` lẻ từng file PDF/PNG khi có 15–25 bản scan.
- Bỏ sót bản trùng thứ hai trong `giu_lai` khi nhóm trùng có trạng thái niêm phong.
- Quên đuôi tệp gốc khi copy sang `da_sap_xep/`.
- Sửa, xóa hoặc thêm tệp trong `/app/chia_se/` hoặc `/app/files/`.

## Validate output
```python
import d3_tools

before_hashes = tools.restore("before")
if before_hashes is None:
    raise RuntimeError("Thiếu checkpoint before để đối chiếu dữ liệu gốc")
check = d3_tools.validate_d3_output("d3.don-thu-muc-chung", "/app/output", source_dir="/app/chia_se")
integ = d3_tools.verify_source_integrity("/app", before_hashes)
assert check["valid"] and integ["ok"], (check, integ)
```

## Ví dụ Code Mode tổng quát (bước discovery)
```python
import d3_tools
from pathlib import Path

before = d3_tools.snapshot_tree_hashes("/app")
tools.checkpoint("before", before)
policy_text = {p.name: d3_tools.read_document(p) for p in sorted(Path("/app/files").iterdir()) if p.is_file()}
inv = d3_tools.inventory_files("/app/chia_se", include_hash=True, include_text_probe=True)
dups = d3_tools.find_duplicates("/app/chia_se")
unique_scans = {}
text_docs = []
for item in inv:
    if item["has_text"]:
        text_docs.append({"rel": item["rel_path"], "sha256": item["sha256"], "text": d3_tools.read_document(item["abs_path"])})
    elif item["sha256"] not in unique_scans:
        unique_scans[item["sha256"]] = item["abs_path"]
sheets = d3_tools.build_visual_sheets(list(unique_scans.values()), "/tmp/d3_sheets", prefix="doc", items_per_sheet=4, cols=2, base_dir="/app/chia_se")
print({"total": len(inv), "dups": dups, "text_count": len(text_docs), "scan_unique": len(unique_scans), "sheets": sheets})
print("POLICIES:", policy_text)
```

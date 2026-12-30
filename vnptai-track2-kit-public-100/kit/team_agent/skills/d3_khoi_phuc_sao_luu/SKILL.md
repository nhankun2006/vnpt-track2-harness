---
name: d3_khoi_phuc_sao_luu
description: Verify backup archive integrity, resolve user access rights at cutoff date, replay valid TOAN_PHAN/GIA_TANG chains with whiteouts, and restore allowed folders.
---

# Khôi phục sao lưu (`d3.khoi-phuc-sao-luu`)

## Khi nào sử dụng
Khi đề bài yêu cầu khôi phục thư mục từ `/app/backup/` (`muc_luc.csv` và các gói `.tar.gz`) dựa trên `/app/files/yeu_cau.txt`, `quy_che_sao_luu.pdf`, `dieu_chinh_quyen.pdf`, `bang_phan_quyen.png`, cùng các phiếu/nhật ký ảnh kèm theo.

## Đặc điểm input
- `/app/files/yeu_cau.txt`: người yêu cầu, mốc thời gian khôi phục (`YYYY-MM-DD`), danh sách thư mục yêu cầu.
- Quy chế và điều chỉnh quyền có thể là PDF có chữ hoặc **PDF scan + PNG** (`ho_so_thu_muc_*.png`, `phieu_kiem_ke_kho_*.png`, `phieu_xac_nhan_nhan_su_*.png`).
- Có thể có nhiều `nhat_ky_luu_tru_*.pdf` (mỗi file 4 trang scan ngang, ghi dấu ✓/✗ ở cột Lưu hành cho từng gói `goi_XX.tar.gz`).
- `/app/backup/muc_luc.csv`: phân cách bằng `;`, dòng **không sắp xếp theo thời gian**, cột `ngay_tao` dạng `DD/MM/YYYY`.

## Chiến lược giải bài hiệu quả (mục tiêu 4–6 lượt LLM)
1. **Batch discovery (`execute`)**: Chụp hash `/app` (trừ `output`), đọc `yeu_cau.txt`, kiểm tra text của PDF quy chế/điều chỉnh quyền, gọi `d3_tools.verify_tar_catalog('/app/backup/muc_luc.csv', '/app/backup')` để biết ngay gói nào sai SHA-256. Gom toàn bộ ảnh quyền + PDF scan vào contact sheets bằng `d3_tools.build_visual_sheets` (dùng `items_per_sheet=4` cho `nhat_ky_luu_tru_*.pdf`, vì tool tự xếp dọc 4 trang ngang để giữ độ phân giải sắc nét).
2. **Đọc ảnh song song (`view_image`)**:
   - Đọc bảng quyền + các phiếu xác nhận/điều chỉnh để chốt quyền **cuối cùng** của đúng người yêu cầu tại đúng mốc ngày (bao gồm grant/deny/hết hạn/thu hồi toàn bộ).
   - Đọc từng nhật ký lưu hành để liệt kê các gói có dấu `✗` ở cột Lưu hành (`suspended`).
3. **Chọn chuỗi & khôi phục (`execute`)**: Gọi `d3_tools.select_backup_chain` với `cutoff_date` và `suspended`, gọi `d3_tools.extract_backup_chain` chỉ cho `allowed & requested`, ghi `/app/output/answer.json` (`ban_hong`, `tu_choi`).
4. **Validate (`execute`)**: Chạy `validate_d3_output` và `verify_source_integrity`.

## Các tool nên sử dụng
- `execute` + `import d3_tools`:
  - `snapshot_tree_hashes`, `verify_source_integrity`
  - `read_document`, `verify_tar_catalog`, `select_backup_chain`, `extract_backup_chain`
  - `build_visual_sheets(..., page_stack='auto')`
  - `write_json_checked`, `validate_d3_output`
- `view_image`: đọc contact sheet quyền và nhật ký lưu hành.

## Kết hợp tool bằng Code Mode
- Chạy `verify_tar_catalog` ngay từ lượt 1 để không nhầm lẫn giữa gói sai SHA-256 và gói bị đình chỉ lưu hành.
- Có thể dùng `tools.checkpoint('catalog', records)` để lượt sau không phải tính lại SHA-256 toàn bộ archive.
- Tách nhóm contact sheet `access` (bảng quyền, hồ sơ, xác nhận) và `journal` (`nhat_ky_luu_tru_*.pdf`) để dễ đọc và tránh nhầm lẫn.

## Edge case thường gặp
- **Đình chỉ lưu hành ≠ hỏng SHA-256**: Gói bị đánh dấu `✗` trong `nhat_ky_luu_tru_*.pdf` bị loại khỏi chuỗi (cùng các `GIA_TANG` nối tiếp) nhưng **KHÔNG** ghi vào `ban_hong`. `ban_hong` chỉ chứa gói sai SHA-256 có `ngay_tao <= cutoff_date` (kiểm tra lại phạm vi ngày trong quy chế hiện hành).
- **Thứ tự thời gian**: Không dựa vào số thứ tự tên file `goi_XX.tar.gz` hay thứ tự dòng CSV; luôn dùng `ngay_tao`.
- **Chuỗi mồ côi**: Gói `GIA_TANG` có `goi_cha` bị hỏng, bị đình chỉ, hoặc không tồn tại phải bị bỏ qua. Nếu `TOAN_PHAN` mới nhất bị lỗi thì lùi về chuỗi `TOAN_PHAN` hợp lệ gần nhất trước đó.
- **Quyền theo thời gian**: Áp dụng quyết định cấp bổ sung còn hiệu lực và thu hồi tạm thời tại đúng `cutoff_date`; quyết định đã hết hạn không còn giá trị; nếu người yêu cầu bị thu hồi toàn bộ quyền thì từ chối mọi thư mục (`NGOAI_QUYEN`).
- **Tệp xóa & tệp tạm**: Xử lý `.wh.<ten>` đúng trong cùng thư mục con; không chép `.wh.*`, `.tmp`, `.bak` vào `/app/output/khoi_phuc/`.
- **An toàn đường dẫn**: Không giải nén mù `tar.extractall`; chỉ replay member file thường nằm trong thư mục được phép.

## Lỗi cần tránh
- Ghi gói bị đình chỉ (`✗`) vào `ban_hong`.
- Giải nén `tar` bằng shell khiến `.wh.*`, `.tmp`, `.bak` hoặc thư mục ngoài quyền lọt vào output.
- Bỏ sót phiếu xác nhận nhân sự/kiểm kê kho cập nhật quyền.
- Đọc thiếu 1 trong 4 trang của `nhat_ky_luu_tru_*.pdf`.
- Sửa `/app/backup/` hoặc `/app/files/`.

## Validate output
```python
import d3_tools

before_hashes = tools.restore("before")
if before_hashes is None:
    raise RuntimeError("Thiếu checkpoint before để đối chiếu dữ liệu gốc")
check = d3_tools.validate_d3_output("d3.khoi-phuc-sao-luu", "/app/output")
integ = d3_tools.verify_source_integrity("/app", before_hashes)
assert check["valid"] and integ["ok"], (check, integ)
```

## Ví dụ Code Mode tổng quát (bước discovery)
```python
import d3_tools
from pathlib import Path

before = d3_tools.snapshot_tree_hashes("/app")
tools.checkpoint("before", before)
files_dir = Path("/app/files")
print("REQUEST:\n", d3_tools.read_document(files_dir / "yeu_cau.txt"))
for name in ("quy_che_sao_luu.pdf", "dieu_chinh_quyen.pdf"):
    txt = d3_tools.read_document(files_dir / name)
    print(name, "TEXT_LEN:", len(txt), txt[:1200] if txt else "(SCANNED)")
records = d3_tools.verify_tar_catalog("/app/backup/muc_luc.csv", "/app/backup")
tools.checkpoint("catalog", records)
print("CATALOG:", [{k: r[k] for k in ("ma_goi", "tep", "loai", "goi_cha", "iso_date", "sha_ok")} for r in records])
access_imgs = sorted(files_dir.glob("*.png")) + [files_dir / n for n in ("quy_che_sao_luu.pdf", "dieu_chinh_quyen.pdf") if not d3_tools.read_document(files_dir / n)]
journals = sorted(files_dir.glob("nhat_ky_luu_tru*.pdf"))
s_acc = d3_tools.build_visual_sheets(access_imgs, "/tmp/d3_sheets", prefix="access", items_per_sheet=4, cols=2)
s_jrn = d3_tools.build_visual_sheets(journals, "/tmp/d3_sheets", prefix="journal", items_per_sheet=4, cols=2)
print("SHEETS:", {"access": s_acc, "journal": s_jrn})
```

---
name: d3_sua_cau_hinh
description: Audit change tickets against authority windows, amendments and security rules, apply minimal synchronized config edits to a copy, validate syntax, and report applied/rejected tickets.
---

# Sửa cấu hình (`d3.sua-cau-hinh`)

## Khi nào sử dụng
Khi đề bài yêu cầu xử lý cấu hình ứng dụng trong `/app/config/` dựa trên `chinh_sach_thay_doi.pdf`, `bang_tham_quyen.png`, `phieu_thay_doi.pdf`, `phieu_bo_sung.pdf` và các phiếu/bảng ảnh kèm theo trong `/app/files/`; xuất **toàn bộ** tệp cấu hình hiệu lực sang `/app/output/config/` và ghi `da_ap_dung`, `tu_choi` vào `/app/output/answer.json`.

## Đặc điểm input
- `/app/config/`: có thể gồm `portal.env`, `portal.service`, `portal.conf`, `app.json`, `cron.jobs`, `metrics.env`, `audit.ini`, và các `svc_*.env` / `svc_*.ini`.
- `/app/files/`: chính sách, phiếu thay đổi, phiếu bổ sung có thể là PDF text **hoặc PDF scan**, cộng thêm `bang_tham_quyen.png`, có thể kèm `bang_khoa_dong_bo.png`, `phieu_xac_nhan_quyen_han.png`, và nhiều `phieu_kiem_tra_dich_vu_*.pdf` (5 trang scan/file).

## Chiến lược giải bài hiệu quả (mục tiêu 4–6 lượt LLM)
1. **Batch discovery (`execute`)**: Chụp hash `/app` (trừ `output`), đọc toàn bộ `/app/config/` (in tên file + nội dung ngắn gọn), đọc text PDF chính sách/phiếu/bổ sung nếu có. Gom mọi ảnh bảng thẩm quyền/bổ sung/PDF scan vào contact sheets bằng `d3_tools.build_visual_sheets`.
2. **Đọc ảnh song song (`view_image`)**:
   - Đọc bảng thẩm quyền (tên người không chức danh, khoảng ngày hiệu lực, danh sách tệp có `✓`, bỏ người gạch ngang `ĐÃ MIỄN NHIỆM`).
   - Đọc phiếu gốc (`YC-...`, ngày duyệt, người duyệt, khóa/giá trị yêu cầu), phiếu bổ sung (hiệu chỉnh hoặc hủy phiếu), và kết luận cuối cùng có dấu `✓` trong từng `phieu_kiem_tra_dich_vu_*.pdf` (cho `POOL_SIZE` của `svc_*.env`).
3. **Kiểm tra & áp dụng trên bản sao (`execute`)**:
   - Với từng phiếu `YC-...`: kiểm tra vi phạm an toàn mạng (`0.0.0.0` / bind khác `127.0.0.1` → `VI_PHAM_AN_TOAN`), bị hủy hoặc thiếu thẩm quyền bao trùm **mọi tệp liên đới** (`d3_tools.affected_config_files`) tại đúng ngày duyệt → `THIEU_THAM_QUYEN`.
   - Áp dụng phiếu hợp lệ + điều chỉnh bổ sung hợp lệ (kiểm tra cả thẩm quyền người ký bổ sung tại ngày ký bổ sung!) bằng `d3_tools.apply_config_changes`.
   - Xuất **tất cả** tệp (kể cả tệp không đổi) sang `/app/output/config/` và ghi `/app/output/answer.json`.
4. **Validate (`execute`)**: Chạy `d3_tools.validate_config_files`, `d3_tools.validate_d3_output`, và `d3_tools.verify_source_integrity`.

## Các tool nên sử dụng
- `execute` + `import d3_tools`:
  - `snapshot_tree_hashes`, `verify_source_integrity`
  - `read_document`, `patch_text_unique`, `affected_config_files`, `apply_config_changes`, `validate_config_files`
  - `build_visual_sheets(..., page_stack='auto')`
  - `write_json_checked`, `validate_d3_output`
- `view_image`: xem contact sheet bảng thẩm quyền, chính sách scan và phiếu kiểm tra dịch vụ.

## Kết hợp tool bằng Code Mode
- Nếu `phieu_kiem_tra_dich_vu_*.pdf` có 20+ file (5 trang/file), `build_visual_sheets(..., items_per_sheet=4, cols=2)` nén còn ~7 sheet rõ nét, đọc song song trong 1–2 lượt `view_image` thay vì hàng chục lượt.
- Giữ nguyên định dạng, thứ tự dòng và comment của tệp gốc nhờ `patch_text_unique` / `apply_config_changes`.

## Edge case thường gặp
- **Quy tắc đồng bộ liên tệp**:
  - Đổi `port`: đồng bộ `portal.env` (`PORT=`), `portal.service` (`--port` / `-port`), `portal.conf` (`proxy_pass` nếu có), `app.json` (`listen` nếu có).
  - Đổi `workers`: đồng bộ `portal.env` (`WORKERS=`) và `app.json` (`workers` nếu có).
  - Đổi `cron` (`HH:MM`): viết thành `phút giờ * * *` đúng dòng backup trong `cron.jobs`.
- **Thẩm quyền phải phủ ĐỦ tệp đồng bộ**: Nếu đổi `port` mà người ký thiếu `✓` ở `app.json` hoặc `portal.conf`, từ chối toàn bộ phiếu (`THIEU_THAM_QUYEN`).
- **Phiếu bổ sung**: Kiểm tra ngày hiệu lực và thẩm quyền của **người ký bổ sung** trên đúng các tệp mà phần hiệu chỉnh chạm tới.
- **Phiếu kiểm tra dịch vụ (`svc_*.env`)**: Trong PDF 5 trang chỉ lấy dòng cuối cùng đã duyệt có `✓`, bỏ qua `✗` hoặc chưa duyệt; kiểm tra thẩm quyền `svc_*.env` (hoặc tên file cụ thể).
- **Ưu tiên mã lý do**: Yêu cầu mở `0.0.0.0` luôn bị từ chối với `VI_PHAM_AN_TOAN`.
- **Đủ tệp đầu ra**: `/app/output/config/` phải chứa **mọi** tệp từ `/app/config/`, kể cả tệp không thay đổi.

## Lỗi cần tránh
- Quên đồng bộ `app.json` hoặc `portal.conf` khi đổi `port` / `workers`.
- Viết lại toàn bộ file bằng `ConfigParser.write()` làm mất comment hoặc sai định dạng `.service`/`.ini`.
- Bỏ sót kiểm tra thẩm quyền tại ngày duyệt (chỉ xem dấu `✓` mà không kiểm tra khoảng hiệu lực).
- Sửa trực tiếp trong `/app/config/` hoặc thiếu tệp không đổi ở `/app/output/config/`.

## Validate output
```python
import d3_tools

before_hashes = tools.restore("before")
if before_hashes is None:
    raise RuntimeError("Thiếu checkpoint before để đối chiếu dữ liệu gốc")
check = d3_tools.validate_d3_output("d3.sua-cau-hinh", "/app/output", source_dir="/app/config")
integ = d3_tools.verify_source_integrity("/app", before_hashes)
assert check["valid"] and integ["ok"], (check, integ)
```

## Ví dụ Code Mode tổng quát (bước discovery)
```python
import d3_tools
from pathlib import Path

before = d3_tools.snapshot_tree_hashes("/app")
tools.checkpoint("before", before)
cfgs = {p.name: p.read_text(encoding="utf-8") for p in sorted(Path("/app/config").iterdir()) if p.is_file()}
print("CONFIGS:", list(cfgs))
files_dir = Path("/app/files")
policy_imgs = sorted(files_dir.glob("*.png"))
for name in ("chinh_sach_thay_doi.pdf", "phieu_thay_doi.pdf", "phieu_bo_sung.pdf"):
    p = files_dir / name
    if p.exists():
        txt = d3_tools.read_document(p)
        print(name, len(txt), txt[:1500] if txt else "(SCANNED)")
        if not txt:
            policy_imgs.append(p)
svc_pdfs = sorted(files_dir.glob("phieu_kiem_tra_dich_vu*.pdf"))
print("SHEETS:", {
    "policy": d3_tools.build_visual_sheets(policy_imgs, "/tmp/d3_sheets", prefix="policy", items_per_sheet=4, cols=2),
    "services": d3_tools.build_visual_sheets(svc_pdfs, "/tmp/d3_sheets", prefix="svc", items_per_sheet=4, cols=2),
})
```

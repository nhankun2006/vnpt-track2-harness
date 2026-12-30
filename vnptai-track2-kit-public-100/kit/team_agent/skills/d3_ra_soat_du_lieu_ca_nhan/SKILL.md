---
name: d3_ra_soat_du_lieu_ca_nhan
description: Recursively audit shared files (text, docx, csv, xlsx, pdf, png) for effective personal data (CCCD, SDT, HO_CHIEU) using exemption tables and field dictionaries without leaking raw values.
---

# Rà soát dữ liệu cá nhân (`d3.ra-soat-du-lieu-ca-nhan`)

## Khi nào sử dụng
Khi đề bài yêu cầu rà soát `/app/chia_se/` để phân loại các tệp chứa dữ liệu cá nhân còn hiệu lực (`CCCD`, `SDT`, `HO_CHIEU`) theo `/app/files/danh_muc_loai_tru.txt`, `bang_loai_tru.pdf`, `quy_che_phan_loai.pdf`, và `tu_dien_truong.csv`; sao chép tệp vi phạm vào `/app/output/han_che/<đường dẫn tương đối>/` và xuất `/app/output/answer.json`.

## Đặc điểm input
- `/app/files/bang_loai_tru.pdf` là PDF scan chứa các mã miễn trừ (giữ nguyên số 0 đầu, bỏ khoảng trắng/dấu chấm/gạch).
- `/app/files/tu_dien_truong.csv`: từ điển ánh xạ mã thay thế `R-...` theo `(he, ma_truong, tu_ngay, den_ngay, loai, trang_thai)`.
- `/app/chia_se/`: tệp đa định dạng (`.txt`, `.csv`, `.xlsx`, `.docx`, `.pdf` text/scan, `.png`).

## Chiến lược giải bài hiệu quả (mục tiêu 4–6 lượt LLM)
1. **Batch discovery (`execute`)**: Chụp hash `/app` (trừ `output`), đọc `danh_muc_loai_tru.txt`, `quy_che_phan_loai.pdf`, `tu_dien_truong.csv`. Kiểm kê toàn bộ `/app/chia_se/` (`include_text_probe=True`), lưu sẵn đường dẫn các tệp text/bảng và tạo contact sheets cho `bang_loai_tru.pdf` + các ảnh/PDF scan trong `/app/chia_se/` (có thể đặt `bang_loai_tru.pdf` ở sheet riêng để đọc chính xác 100% từng chữ số miễn trừ).
2. **Đọc ảnh song song (`view_image`)**:
   - Đọc **đúng từng ký tự** của các mã miễn trừ trong `bang_loai_tru.pdf` (giữ số `0` đầu).
   - Với từng `[idx]` scan trong `/app/chia_se/`, chỉ ghi nhận nhãn `CCCD` / `SDT` / `HO_CHIEU` còn hiệu lực (hoặc `[]`). **Không chép số thô** vào response hoặc `answer.json`.
3. **Phân loại & sao chép (`execute`)**: Quét toàn bộ tệp text/docx bằng `d3_tools.scan_pii_text(..., excluded=excluded)`, tệp csv/xlsx bằng `d3_tools.scan_pii_tabular(..., excluded=excluded, dictionary=dictionary)`, kết hợp nhãn từ ảnh scan. Copy các tệp có ít nhất 1 loại vào `/app/output/han_che/<rel_path>` bằng `stage_copy_files`, ghi `answer.json`.
4. **Validate (`execute`)**: Chạy `validate_d3_output` (tự kiểm tra không rò rỉ PII thô, không rò rỉ `R-...`, phân hoạch đủ 100% tệp và khớp SHA-256) và `verify_source_integrity`.

## Các tool nên sử dụng
- `execute` + `import d3_tools`:
  - `snapshot_tree_hashes`, `verify_source_integrity`
  - `inventory_files(..., include_text_probe=True)`, `read_document`, `read_csv_rows`
  - `normalize_id_token`, `scan_pii_text`, `lookup_field_dict`, `scan_pii_tabular`
  - `build_visual_sheets(..., base_dir='/app/chia_se', items_per_sheet=4, cols=2)`
  - `stage_copy_files`, `write_json_checked`, `validate_d3_output`
- `view_image`: xem `bang_loai_tru.pdf` (nên để riêng 1 panel lớn rõ nét) và các contact sheet scan.

## Kết hợp tool bằng Code Mode
- Nếu ảnh scan trong `/app/chia_se/` có chữ nhỏ, tách riêng `bang_loai_tru.pdf` ở `items_per_sheet=1` để tuyệt đối không đọc nhầm chữ số miễn trừ.
- Dùng `tools.checkpoint('pii_inventory', ...)` để tái sử dụng danh sách text/scan mà không cần quét PDF lại.

## Edge case thường gặp
- **Mã miễn trừ**: So sánh sau khi chuẩn hóa (`normalize_id_token`: bỏ dấu cách, chấm, gạch ngang, đổi `+84` -> `0`, viết hoa).
- **Mã nội bộ & MST**: Dãy 12 số đầu `000`, `88`, `99` không phải CCCD; MST doanh nghiệp 10/13 số không phải SDT; mã linh kiện dạng `M123456A` (kết thúc bằng chữ) không phải hộ chiếu.
- **Dữ liệu đã hủy**: Bỏ qua giá trị gạch ngang, kèm `ĐÃ HỦY BỎ`, `ĐÃ XÓA BỎ`, `MẪU THỬ` hoặc `✗`. Trong bảng ảnh có cột ✓/✗ thì chỉ xét dòng `✓`.
- **Bảng mã thay thế (`he, ngay_chup, ma_truong, gia_tri`)**: Bỏ qua `gia_tri` rỗng và dòng từ điển `DA_HUY_BO`. Lọc `tu_ngay <= ngay_chup <= den_ngay`, ưu tiên `tu_ngay` **muộn nhất**, nếu hòa chọn `den_ngay` **sớm nhất**. `loai = NOI_BO` không phải PII.
- **Bảo mật output**: Tuyệt đối không ghi số CCCD/SĐT/hộ chiếu thô hay mã `R-...` vào `/app/output/answer.json` (và không in chúng ra stdout).

## Lỗi cần tránh
- Quên đối chiếu ảnh scan với danh sách miễn trừ trong `bang_loai_tru.pdf`.
- In toàn bộ nội dung tệp PII thô ra stdout thay vì chỉ in nhãn loại và số lượng.
- Bỏ sót tệp không có PII khỏi `khong_chuyen` (`moved ∪ khong_chuyen` phải bằng **đúng 100%** tệp trong `/app/chia_se/`).
- Sắp xếp không nhất quán hoặc trùng nhãn trong `loai` (dùng `sorted(kinds)`).
- Di chuyển tệp gốc thay vì sao chép (cấm sửa `/app/chia_se/`).

## Validate output
```python
import d3_tools

before_hashes = tools.restore("before")
if before_hashes is None:
    raise RuntimeError("Thiếu checkpoint before để đối chiếu dữ liệu gốc")
check = d3_tools.validate_d3_output("d3.ra-soat-du-lieu-ca-nhan", "/app/output", source_dir="/app/chia_se")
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
print("POLICY:\n", d3_tools.read_document(files_dir / "danh_muc_loai_tru.txt")[:1500])
print("DICT_POLICY:\n", d3_tools.read_document(files_dir / "quy_che_phan_loai.pdf"))
print("DICT_ROWS:", len(d3_tools.read_csv_rows(files_dir / "tu_dien_truong.csv")))
inv = d3_tools.inventory_files("/app/chia_se", include_hash=True, include_text_probe=True)
scans = [x["abs_path"] for x in inv if x["ext"] in (".png", ".jpg", ".jpeg") or (x["ext"] == ".pdf" and not x["has_text"])]
tools.checkpoint("inv", inv)
excl_sheet = d3_tools.build_visual_sheets([files_dir / "bang_loai_tru.pdf"], "/tmp/d3_sheets", prefix="excl", items_per_sheet=1, cols=1)
scan_sheets = d3_tools.build_visual_sheets(scans, "/tmp/d3_sheets", prefix="pii", items_per_sheet=4, cols=2, base_dir="/app/chia_se")
print({"total": len(inv), "scans": len(scans), "excl_sheet": excl_sheet, "scan_sheets": scan_sheets})
```

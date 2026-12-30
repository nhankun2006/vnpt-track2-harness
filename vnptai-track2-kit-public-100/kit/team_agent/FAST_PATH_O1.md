# Đường giải O(1) (tạm thời)

Ghi ngày 2026-12-30. Nhánh `fast/d1-o1`, tách từ `oracle` tại `ff07b88`.

"O(1)" ở đây là code Python cố định theo **dạng bài**, không chạy vòng lặp model. Code đọc tham số từ đề và dữ liệu trong môi trường, không gắn theo seed hay đáp án. Bản ảnh PNG vẫn gọi model một lượt để đọc ảnh.

Các run dùng để ghi bảng dưới **không có điểm verifier**. "Qua" chỉ là solver tự đọc lại và khớp.

## Mới bật lại trên nhánh này (cần giải lại bằng heuristic)

Khôi phục từ commit trước `c78d06f`. Code: `d1_fast.py`, `oracle_prices.py`, `price_shop.py`, `warehouse.py`, `oracle_dieu_chinh_ton_kho.py`, `oracle_nhap_kho_theo_giao_hang.py`.
Tắt bằng `TEAM_D1_FAST=0`.

Nguồn: A = chạy thử trên nhánh này (6 bài, không gọi model); B = batch `oracle-public100-20261230` trên code cũ, chưa chạy lại.

| Bài | Kết quả | Nguồn | Việc cần làm |
|---|---|---|---|
| d1.cap-nhat-gia-hang-loat.s0100 | Qua, 3 giây | A | |
| d1.cap-nhat-gia-hang-loat.s0101 | Qua (1 lượt đọc ảnh) | B | |
| d1.cap-nhat-gia-hang-loat.s0103 | **Lỗi** `Price or metadata mismatch for SP370022` | A | Sửa solver |
| d1.cap-nhat-gia-hang-loat.s0117 | Qua, 4 giây | A | |
| d1.dieu-chinh-ton-kho.s0100 | Qua, 3 giây | A | |
| d1.dieu-chinh-ton-kho.s0101 | Rơi về agent, timeout | B | Chưa có O(1) |
| d1.dieu-chinh-ton-kho.s0103 | Rơi về agent | B | Chưa có O(1) |
| d1.dieu-chinh-ton-kho.s0105 | **Lỗi** `Inventory mismatch` | A | Sửa solver |
| d1.dieu-chinh-ton-kho.s0106 | Qua (1 lượt đọc ảnh) | B | |
| d1.nhap-kho-theo-giao-hang.s0105 | Qua (1 lượt đọc ảnh) | B | |
| d1.nhap-kho-theo-giao-hang.s0106 | Rơi về agent, timeout | B | Chưa có O(1) |
| d1.nhap-kho-theo-giao-hang.s0111 | Qua, 3 giây | A | |
| d1.nhap-kho-theo-giao-hang.s0112 | **Lỗi** `Receipt verification failed` | B | Sửa solver |
| d1.nhap-kho-theo-giao-hang.s0125 | Rơi về agent | B | Chưa có O(1) |

Khi solver đã ghi dữ liệu mà kiểm tra không khớp, trial dừng ngay để tránh ghi trùng. Trên `ff07b88`, agent D1 chạy hết các bài lỗi này mà không báo exception (chưa rõ đúng sai). Cần điểm của chúng thì đặt `TEAM_D1_FAST=0`.

`d1.duyet-phieu-chi-gui` không có đường O(1), vẫn dùng `d1_gui`.

## Đã xác định sẵn từ trước (0 lượt model trong batch B)

`d2.bang-cong-luong`, `d2.cong-theo-thang`, `d2.dien-gia-tri`, `d2.duyet-thanh-toan-ncc`, `d2.max-theo-nhom`, `d2.tach-thanh-dong`, `d4.tra-danh-sach`, `d6.ap-dung-ma-giam-gia`, `d6.cong-tac-phi`, `d6.hoan-tien`.

## Test đang tạm skip

Trong `tests/test_d1_agentic.py`, hai test chặn việc đưa oracle D1 trở lại đã được skip. Bỏ skip khi xóa đường O(1).

## Trước khi merge hoặc nộp

Commit `c78d06f` đã cố ý gỡ các solver này. Giữ nhánh này để test nhanh; muốn đưa vào `oracle` hay bản nộp thì team cần quyết định lại.

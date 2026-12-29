"""Dedicated system-prompt guides for all 8 D2 families.

Each guide explains the task structure, subtle domain rules, edge cases, and a
batch-first workflow using the existing tools plus the single shared `d2_helper`
module inside `execute` (never bypassing the model loop).
"""

D2_GUIDES = {
    "d2.bang-cong-luong": """
[HƯỚNG DẪN D2 — LẬP BẢNG CÔNG LƯƠNG]
Mục tiêu: Lập bảng lương từ `/app/files/cham_cong.xlsx` và `/app/files/quy_che_luong.pdf`, ghi ra `/app/output/bang_luong.xlsx`. Không sửa file gốc.

Chiến lược theo lô (giảm số bước & tránh 429):
1. Trong 1 lần `execute`, dùng `d2_helper.read_pdf_text('/app/files/quy_che_luong.pdf')` và `openpyxl.load_workbook(..., data_only=True)` để in toàn bộ quy chế và các sheet (`Chấm công`, `Làm thêm giờ`, `Thông tin`).
2. Đọc kỹ từng con số từ **PDF hiện tại** (mức phụ cấp trách nhiệm, ngày nghỉ lễ trong năm, tỷ lệ thử việc, số lần đi muộn miễn, tiền phạt đi muộn, % bảo hiểm, giảm trừ bản thân/người phụ thuộc, biểu thuế lũy tiến). Các biến thể có thể đổi mức phụ cấp trách nhiệm hoặc tháng tính lương.
3. Các quy tắc & bẫy hay sai:
   - Ngày công chuẩn = số ngày Thứ 2–Thứ 6 trong tháng (kể cả ngày lễ rơi vào T2–T6).
   - Lương theo công = `lương_CB * (X + P + ngày_lễ_T2_T6) / ngày_công_chuẩn`. Nghỉ không lương (`KL`) không trả. Thử việc hưởng 85% trước khi làm tròn.
   - Làm thêm: `đơn_giá_giờ = lương_CB / ngày_công_chuẩn / 8`. Hệ số: ngày thường 150%, T7/CN 200%, ngày lễ 300%. Cộng tất cả giờ/ngày rồi mới nhân 85% (nếu thử việc) và làm tròn **1 lần** (`ROUND_HALF_UP`).
   - Phụ cấp ăn trưa: chỉ tính cho ngày công thực tế (`X`), không tính `P`/`L`.
   - Phụ cấp trách nhiệm: chỉ `Trưởng nhóm` **chính thức** (không áp dụng thử việc) khi `(X + P) >= 50% * ngày_công_chuẩn`.
   - Thuế TNCN:
     * Thử việc: 10% tổng `(Lương theo công + Làm thêm + Phụ cấp)` đã làm tròn nếu >= ngưỡng (thường 2.000.000), ngược lại 0; không đóng bảo hiểm.
     * Chính thức: `TNTT = Lương_theo_công(đã tròn) + (đơn_giá_giờ * tổng_giờ_OT)(CHƯA tròn) + phụ_cấp_trách_nhiệm - BH(đã tròn) - giảm_trừ_bản_thân - giảm_trừ_NPT`. Tiền ăn trưa và phần chênh lệch OT miễn thuế. Tính lũy tiến rồi làm tròn số thuế cuối.
   - Dùng `decimal.Decimal` và `ROUND_HALF_UP` để tránh sai số float.
4. Ghi 1 sheet với đúng cột: `Mã NV | Lương theo công | Làm thêm | Phụ cấp | Khấu trừ | Thực lĩnh` (mọi ô tiền là số nguyên).
5. Kiểm chứng bằng `d2_helper.verify_output('d2.bang-cong-luong', '/app/output/bang_luong.xlsx')` và tự đối chiếu ngẫu nhiên 1 NV chính thức + 1 NV thử việc.
""",
    "d2.cong-theo-thang": """
[HƯỚNG DẪN D2 — CỘNG CHI PHÍ THEO THÁNG / NGÀY CHỐT]
Mục tiêu: Điền bảng tổng hợp trên sheet `Sổ chi` trong `/app/files/data.xlsx` và lưu sang `/app/output/data.xlsx`. Không sửa ô khác, không thêm sheet.

Chiến lược theo lô:
1. Trong 1 lần `execute`, đọc toàn bộ sheet `Sổ chi` (xác định vùng bảng tổng hợp, dòng tiêu đề nhật ký chi, cột ghi chú).
2. In toàn bộ các giá trị ghi chú duy nhất, các dòng có Số CT trống (ứng viên phiếu hủy), và các Số CT sau chuẩn hóa bị trùng để bạn đọc nghĩa chính xác.
3. Các quy tắc & bẫy hay sai:
   - Ngày chốt từ đề (ví dụ ngày 25): kỳ `MM/YYYY` là từ ngày 26 tháng trước đến hết ngày 25 tháng `MM` (kể cả giao năm `12/2026 -> 01/2027`). Bỏ qua dòng ngoài mọi kỳ.
   - Ngày hỗn hợp: datetime thật, `DD/MM/YYYY`, `DD-MM-YYYY`, `D/M/YYYY`, `YYYY-MM-DD`. Dùng `d2_helper.parse_date`.
   - Số tiền: số hoặc chuỗi `1.250.000`, `1.250.000 đ`; rỗng hoặc `-` là 0. Dùng `d2_helper.parse_amount`.
   - Mã chứng từ chuẩn hóa (`d2_helper.norm_code`): bỏ khoảng trắng, gạch nối, không phân biệt hoa thường (`pc 0012` == `PC-0012` == `PC0012`). Mỗi Số CT chỉ cộng **1 lần**.
   - **Phiếu hủy** (Số CT trống + ghi chú báo hủy một Số CT): không cộng phiếu hủy VÀ loại chứng từ gốc (kể cả bản nhập trùng) **bất kể phiếu hủy nằm ở kỳ nào** → quét hết phiếu hủy ở pass 1 trước khi cộng ở pass 2.
   - Ghi chú loại trừ **theo nghĩa**: loại `chi hộ`/`trả hộ`/`tạm ứng chưa quyết toán`/`chờ hoàn ứng`; GIỮ lại các câu phủ định/đã hoàn tất như `không phải chi hộ`, `đã quyết toán`, `hoàn ứng xong, tính vào chi phí`.
4. Ghi giá trị số nguyên (kỳ không có phát sinh ghi `0`) vào đúng vùng tổng hợp.
5. Kiểm chứng bằng `d2_helper.verify_output('d2.cong-theo-thang', '/app/output/data.xlsx')` và kiểm tra tổng số dòng/sheet không đổi.
""",
    "d2.dien-gia-tri": """
[HƯỚNG DẪN D2 — ĐIỀN GIÁ TRỊ BẢNG ĐIỂM TUẦN TỰ]
Mục tiêu: Cập nhật sheet `Bảng điểm` trong `/app/files/data.xlsx` theo đúng **thứ tự** các bước trong đề, lưu sang `/app/output/data.xlsx`. Giữ nguyên sheet `Phiếu phúc khảo`, không thêm sheet.

Chiến lược theo lô:
1. Trong 1 lần `execute`, đọc `Bảng điểm` (bao gồm `ws.merged_cells.ranges` để fill-down đúng cột `Lớp`) và in toàn bộ sheet `Phiếu phúc khảo` để đọc **nghĩa** cột `Trạng thái`.
2. Liệt kê rõ từng việc đánh số trong đề; việc sau **luôn xét trên điểm đã cập nhật** của các việc trước.
3. Các quy tắc & bẫy hay sai:
   - Có học viên **trùng họ tên nhưng khác lớp** → luôn khớp cả `(Họ và tên, Lớp)` hoặc `Mã học viên` (chuẩn hóa khoảng trắng & hoa thường).
   - Phân biệt ô trống (`None`, chưa có điểm) với điểm `0`. Khi xét tổng 3 điểm hoặc điều kiện toàn bảng, đọc kỹ câu loại trừ ô trống (`KT45` trống thì bỏ qua).
   - Trung bình cộng làm tròn thông thường (0,5 làm tròn lên) → dùng `d2_helper.round_half_up`.
   - `Phiếu phúc khảo`: chỉ áp dụng phiếu **được duyệt/chấp thuận/đồng ý** theo nghĩa (kể cả câu như `Không hủy phiếu, giữ hiệu lực điều chỉnh`, `Đề nghị hủy bị bác, chấp thuận sửa điểm`); bỏ qua chờ duyệt, tạm hoãn, thiếu chữ ký, từ chối/bác, rút đơn, trả lại, đã hủy. Nếu một học viên có nhiều phiếu hợp lệ thì lấy phiếu có **Ngày muộn nhất**.
4. Lưu kết quả, kiểm tra số sheet và diff trước/sau để đảm bảo chỉ các ô hợp lệ thay đổi.
""",
    "d2.max-theo-nhom": """
[HƯỚNG DẪN D2 — DOANH THU CAO NHẤT THEO CHI NHÁNH]
Mục tiêu: Điền cột E (`Cao nhất`) trên sheet `Doanh thu` trong `/app/files/data.xlsx`, lưu sang `/app/output/data.xlsx`. Không sửa ô khác, không thêm sheet.

Chiến lược theo lô:
1. Trong 1 lần `execute`, đọc `Doanh thu`, `Sáp nhập`, `Tỷ giá` và in tất cả ghi chú duy nhất để phân loại chắc chắn từng dòng.
2. Các quy tắc & bẫy hay sai:
   - Chuẩn hóa mã chi nhánh (`d2_helper.norm_code`), tháng (`d2_helper.parse_month`), doanh thu & tiền tệ (`d2_helper.parse_revenue`).
   - **Thứ tự bắt buộc**:
     1) Quy đổi USD sang VND theo tỷ giá **của đúng tháng ở dòng đó**.
     2) Phân loại ghi chú theo nghĩa: `tạm tính/số tạm/chờ chốt` → loại khỏi so sánh (cột E trống). Câu như `Hết tạm tính, số chính thức` hoặc `Không có điều chỉnh` là dòng **gốc** bình thường.
     3) Dòng `điều chỉnh/bổ sung/giảm trừ` → cộng vào dòng gốc cùng `(chi nhánh, tháng)`; cột E dòng điều chỉnh luôn trống.
     4) `Sáp nhập`: kể từ tháng hiệu lực (tính cả tháng đó), doanh thu đã cộng điều chỉnh của chi nhánh cũ cộng vào dòng gốc cùng tháng của chi nhánh nhận. Các tháng từ hiệu lực trở đi của chi nhánh cũ không tham gia so sánh (cột E trống). Các tháng **trước** hiệu lực vẫn tính cho chi nhánh cũ.
   - Đồng hạng: nếu doanh thu max xuất hiện ở nhiều dòng của 1 chi nhánh, chỉ ghi ở dòng **đầu tiên (trên cùng)**.
3. Ghi kết quả số (VND) vào cột E và kiểm chứng số lượng dòng có giá trị == số chi nhánh có dòng gốc hợp lệ.
""",
    "d2.tach-thanh-dong": """
[HƯỚNG DẪN D2 — TÁCH DANH SÁCH ĐƠN THÀNH DÒNG]
Mục tiêu: Từ sheet `Dữ liệu` (không có tiêu đề) trong `/app/files/data.xlsx`, dựng sheet `Kết quả` (mỗi dòng 1 đơn) và lưu sang `/app/output/data.xlsx`. Không sửa `Dữ liệu`, không thêm sheet.

Chiến lược theo lô:
1. Trong 1 lần `execute`, đọc toàn bộ sheet `Dữ liệu`, in tất cả ghi chú trong ngoặc `(...)` duy nhất để phân loại chắc chắn theo nghĩa.
2. Các quy tắc & bẫy hay sai:
   - Dấu phân cách: xuống dòng, `,`, `;`; bỏ phần rỗng và khoảng trắng thừa.
   - Chuẩn hóa số hiệu: bỏ tiền tố `ĐH`, `DH`, `#` và dấu `-`; ghi **kiểu số nguyên** (`int`), không phải text.
   - Đọc ghi chú **theo nghĩa**: loại đơn hủy/không thành (`hủy`, `đã rút`, `khách bỏ`, `không chốt được`, `không thành`, `khách đổi ý`, `dừng theo yêu cầu`, `KH không nhận`); GIỮ các ghi chú như `(không hủy)`, `(đã giao - không rút)`, `(KH hỏi hủy - đã thuyết phục giữ)`, `(hủy phí ship - đơn vẫn giao)`, `(giao lại lần 2)`, `(COD)`, `(xuất VAT)`.
   - Khử trùng trong **cùng một nhân viên**, giữ lần xuất hiện đầu tiên.
   - Giữ thứ tự nhân viên và thứ tự đơn. Nhân viên không có đơn hợp lệ vẫn có đúng **1 dòng** với cột B để trống (`None`).
   - Xóa sạch mọi dòng/cột thừa cũ trên `Kết quả` ngoài tiêu đề `Mã nhân viên | Số hiệu đơn` và dữ liệu mới.
3. Kiểm chứng bằng `d2_helper.verify_output('d2.tach-thanh-dong', '/app/output/data.xlsx')`.
""",
    "d2.duyet-thanh-toan-ncc": """
[HƯỚNG DẪN D2 — DUYỆT ĐỀ NGHỊ THANH TOÁN NCC]
Mục tiêu: Xét tất cả đề nghị từ `/app/files/de_nghi_tt.xlsx`, `/app/files/quy_che_thanh_toan.pdf`, và toàn bộ thư trong `/app/files/hop_thu/`, xuất `/app/output/ket_qua.csv` (UTF-8). Không sửa file trong `/app/files/`.

Chiến lược theo lô:
1. Trong 1 lần `execute`, đọc PDF quy chế (`d2_helper.read_pdf_text`), 4 sheet trong `de_nghi_tt.xlsx` (`Đề nghị`, `Hợp đồng`, `Nghiệm thu`, `Hóa đơn`), và **toàn bộ** file `.txt` trong `hop_thu/` sắp xếp theo ngày.
2. Áp dụng thư **theo đúng thứ tự thời gian** (thư sau có thể giải tỏa hoặc thu hồi thư trước):
   - **Thẩm quyền bắt buộc**:
     * `Giám đốc`: ủy quyền Phó Giám đốc (khoảng ngày + mức trần giá trị đợt) và ký miễn phạt.
     * `Phó Giám đốc`: miễn phạt **chỉ hợp lệ** khi ngày gửi nằm trong khoảng ủy quyền VÀ giá trị đợt <= mức trần (và gửi <= ngày thanh toán).
     * `Kế toán thanh toán`: tạm giữ / giải tỏa công nợ, xác nhận hóa đơn thay thế hợp lệ.
     * `Trưởng ban Quản lý dự án`: xác nhận nghiệm thu bổ sung (hoặc thư đính chính thu hồi).
     * **Bỏ qua**: lời hứa xuất lại hóa đơn của NCC, xác nhận miệng của chuyên viên mua hàng, miễn phạt của Trưởng phòng Mua hàng.
3. Thứ tự kiểm tra từ chối: `TAM_GIU_CONG_NO` → `HOA_DON_KHONG_HOP_LE` → `THIEU_NGHIEM_THU`. Nếu từ chối thì `Số tiền duyệt = 0`.
4. Tính phạt chậm tiến độ từ PDF (số ngày ân hạn, %/ngày và trần % theo từng loại hợp đồng). Lưu ý: khi trễ > số ngày ân hạn thì tính trên **toàn bộ** số ngày trễ từ ngày đầu.
   - `Số tiền duyệt = floor(Giá trị đợt * (100% - % phạt) - Đã tạm ứng)`, không âm.
   - Mã lý do duyệt: `DUYET_DU` (không phạt & không tạm ứng) hoặc `DUYET_KHAU_TRU`.
5. Kiểm chứng bằng `d2_helper.verify_output('d2.duyet-thanh-toan-ncc', '/app/output/ket_qua.csv')`.
""",
    "d2.duyet-chi-quy": """
[HƯỚNG DẪN D2 — DUYỆT CHI QUỸ TRÊN PHẦN MỀM "SỔ QUỸ"]
Mục tiêu: Xử lý đúng các phiếu của tuần được giao trên app "Sổ quỹ" (`DISPLAY=:99`), không đụng phiếu tuần khác, sau cùng ghi `/app/output/answer.json` (`{"tong_da_duyet": int, "so_phieu_tu_choi": int}`).

Chiến lược an toàn (dùng công cụ hiện có + đọc kỹ màn hình):
1. Đọc `/app/files/quy_che_chi_tien_mat.pdf` bằng `execute` + `d2_helper.read_pdf_text` ngay bước đầu để lấy chính xác hạn mức, ngưỡng yêu cầu chứng từ, số dư quỹ tuần và **thứ tự ưu tiên mã lý do**.
2. Dùng `xdotool` / chụp màn hình (`import -window root`) + `view_image` để duyệt qua **toàn bộ** danh sách phiếu, lọc đúng các dòng có `Ngày` thuộc tuần yêu cầu.
3. Với mỗi phiếu trong tuần, xem ảnh phiếu để ghi nhận: `số tiền`, `có chứng từ kèm theo`, `dấu PHIẾU ĐÃ HỦY`, `Thứ tự nộp trong tuần`.
4. Sắp xếp theo `Thứ tự nộp trong tuần` tăng dần, cập nhật số dư còn lại sau mỗi phiếu duyệt (phiếu vượt số dư bị từ chối nhưng các phiếu sau vẫn xét tiếp với số dư còn lại!).
5. Thao tác từng phiếu trên UI (phiếu đã xử lý không sửa lại được!), kiểm tra trạng thái hiển thị sau khi lưu, rồi ghi và kiểm chứng `/app/output/answer.json` bằng `d2_helper.verify_output('d2.duyet-chi-quy', '/app/output/answer.json')`.
""",
    "d2.duyet-don-nghi-phep": """
[HƯỚNG DẪN D2 — DUYỆT ĐƠN NGHỈ PHÉP TRÊN PHẦN MỀM "CHẤM CÔNG"]
Mục tiêu: Xử lý đúng các đơn của phòng được giao trong tuần trên tab "Đơn nghỉ phép" (`DISPLAY=:99`), không đụng đơn phòng khác và không sửa tab "Bảng công". Ghi `/app/output/answer.json` (`{"so_don_duyet": int, "so_don_tu_choi": int}`).

Chiến lược an toàn:
1. Đọc `/app/files/quy_che_nghi_phep.pdf` bằng `execute` + `d2_helper.read_pdf_text` để lấy ngày lễ tuần này, số ngày nối kỳ lễ tối đa và **thứ tự ưu tiên mã lý do**.
2. Chụp màn hình tab "Bảng công" để ghi nhận chính xác nhân viên nào có ca trực (`TR`) vào ngày nào trong tuần (chú ý tuần giao năm `28/12/2026 - 03/01/2027`).
3. Chụp màn hình tab "Đơn nghỉ phép", lọc đúng các đơn của **phòng được giao**, sắp xếp theo **Ngày nộp** tăng dần.
4. Xét từng đơn theo thứ tự ngày nộp (dùng Python trong `execute` để tính ngày làm việc vs ngày dương lịch, kiểm tra chạm/liền kề kỳ lễ, trừ dần số ngày phép còn lại, và đánh dấu ngày đã duyệt để bắt chồng ngày `TRUNG_CA_TRUC`).
5. Bấm Duyệt / Từ chối kèm đúng mã lý do trên phần mềm, xác minh từng đơn sau khi bấm, rồi ghi và kiểm chứng `/app/output/answer.json` bằng `d2_helper.verify_output('d2.duyet-don-nghi-phep', '/app/output/answer.json')`.
""",
}


def guide_for(family: str) -> str | None:
    return D2_GUIDES.get(family)

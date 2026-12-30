"""Select at most one public task strategy from the user-visible instruction."""
from dataclasses import dataclass
import unicodedata


@dataclass(frozen=True)
class Route:
    family: str
    markers: tuple[str, ...]
    strategy: str


# One branch per family. Never use trial metadata, seed IDs or sample answers.
ROUTES = (
    Route(
        "d1.cap-nhat-gia-hang-loat", ('cập nhật giá nhập', 'giá bán', 'mặt hàng',
                                      'quy_che_dinh_gia_ban.pdf', 'da_doi_gia_ban', 'giu_gia_ban'),
        "Ghép mã hàng của cửa hàng với bảng giá mới. Kiểm tra giá nhập và giá bán sau khi lưu, đối "
        "chiếu các mã không thuộc yêu cầu."
    ),
    Route(
        "d1.dieu-chinh-ton-kho", ('kiểm kê', 'quy_che_kiem_ke.pdf'),
        "Ghép biên bản với số tồn đúng kho tại kỳ kiểm kê. Chỉ lập phiếu cho chênh lệch hợp lệ và "
        "kiểm tra số biên bản để tránh ghi trùng."
    ),
    Route(
        "d1.duyet-phieu-chi-gui", ('phiếu chi', 'gui.local', 'duyệt phiếu chi'),
        "Đọc quy chế và danh sách qua màn hình, lọc đúng phòng và trạng thái. Kiểm tra mã phiếu "
        "trước khi duyệt rồi đọc lại sau mỗi thao tác."
    ),
    Route(
        "d1.nhap-kho-theo-giao-hang", ('phiếu giao', 'đơn mua', 'nhập kho'),
        "Đọc ảnh phiếu, nối từng dòng với đơn mua và kiểm tra số lượng đã nhận. Tách quyết định "
        "nhập và đóng đơn, bỏ qua phiếu không hợp lệ."
    ),
    Route(
        "d2.bang-cong-luong", ('bảng lương', 'cham_cong.xlsx'),
        "Ghép chấm công và tăng ca theo nhân viên, ngày và kỳ lương. Đối chiếu tổng ngày công và "
        "các khoản tính theo quy chế trước khi lưu."
    ),
    Route(
        "d2.cong-theo-thang", ('sổ chi', 'ngày chốt', 'nhật ký chi'),
        "Chuẩn hóa ngày, số tiền và mã chứng từ. Khử trùng, xử lý ghi chú rồi cộng từng loại chi "
        "theo ngày chốt của kỳ."
    ),
    Route(
        "d2.dien-gia-tri", ('bảng điểm', 'học viên', 'data.xlsx'),
        "Đọc lớp từ ô gộp và phân biệt ô trống với điểm 0. Áp dụng từng yêu cầu theo thứ tự trên dữ "
        "liệu đã cập nhật rồi đối chiếu phiếu phúc khảo."
    ),
    Route(
        "d2.duyet-chi-quy", ('sổ quỹ', 'phiếu chi', 'tuần'),
        "Duyệt từng trang trên màn hình, lọc đúng tuần và đọc chứng từ theo quy chế. Xác minh kết "
        "quả theo mã phiếu sau khi lưu."
    ),
    Route(
        "d2.duyet-don-nghi-phep", ('chấm công', 'đơn xin nghỉ phép', 'tuần'),
        "Xác định phòng và khoảng ngày của tuần, kể cả tuần giao năm. Đối chiếu quy chế và lịch "
        "nghỉ trên màn hình trước khi xử lý từng đơn."
    ),
    Route(
        "d2.duyet-thanh-toan-ncc", ('đề nghị thanh toán', 'de_nghi_tt.xlsx'),
        "Nối đề nghị với hợp đồng, nghiệm thu và hóa đơn. Áp dụng thư đính chính, ủy quyền và thu "
        "hồi theo thời gian rồi xuất một dòng mỗi đề nghị."
    ),
    Route(
        "d2.max-theo-nhom", ('doanh thu', 'chi nhánh', 'cao nhất', 'data.xlsx'),
        "Chuẩn hóa mã, tháng và tiền tệ. Áp dụng tỷ giá, điều chỉnh và sáp nhập theo hiệu lực trước "
        "khi chọn dòng cực đại và xử lý đồng hạng."
    ),
    Route(
        "d2.tach-thanh-dong", ('mỗi dòng một đơn', 'mã nhân viên', 'data.xlsx'),
        "Tách đơn theo dấu phân cách, đọc nghĩa ghi chú và chuẩn hóa số hiệu. Kiểm tra thứ tự, kiểu "
        "số và các dòng thừa trong sheet kết quả."
    ),
    Route(
        "d3.don-thu-muc-chung", ('/chia_se/', 'da_sap_xep', 'trung_lap'),
        "Đối chiếu nội dung, phiên bản và tình trạng ban hành với danh mục dự án. Phân nhóm bản "
        "trùng rồi sao chép bản hợp lệ và kiểm tra đường dẫn tương đối."
    ),
    Route(
        "d3.khoi-phuc-sao-luu", ('khôi phục', 'quy_che_sao_luu.pdf'),
        "Lập danh mục các phiên bản và quyền theo phụ lục. Chọn bản hợp lệ cho từng đường dẫn, kiểm "
        "tra nội dung và quyền sau khôi phục."
    ),
    Route(
        "d3.phan-tich-nhat-ky", ('/app/logs/', 'nhật ký', 'quy_che_nhat_ky.pdf'),
        "Gộp log thường, xoay vòng và nén. Chuẩn hóa múi giờ, loại bản trùng, đối chiếu lịch bảo "
        "trì trước khi xác định sự cố và khoảng thiếu."
    ),
    Route(
        "d3.ra-soat-du-lieu-ca-nhan", ('/chia_se/', 'rà soát dữ liệu cá nhân'),
        "Duyệt đệ quy, đọc văn bản, bảng tính và ảnh. Phân loại từng tệp theo quy định, kiểm tra "
        "đường dẫn và chỉ xuất các trường yêu cầu."
    ),
    Route(
        "d3.sua-cau-hinh", ('/app/config/', 'phiếu', 'thẩm quyền'),
        "Đối chiếu thẩm quyền, hiệu lực phiếu và các điều chỉnh. Áp dụng thay đổi tối thiểu theo "
        "định dạng từng tệp, kiểm tra cú pháp và so sánh với bản gốc."
    ),
    Route(
        "d4.doi-chieu-nhap-kho", ('đối chiếu chứng từ nhập kho', 'hóa đơn'),
        "Đọc hóa đơn và biên bản trên màn hình, ghép theo mã hàng, so sánh số lượng và giá. Kiểm "
        "tra lại các trường trong form sau khi lưu."
    ),
    Route(
        "d4.hoa-don-viet-tay", ('phiếu thu', 'viết tay'),
        "Đọc số phiếu và số tiền từ từng ảnh, đối chiếu các ảnh cùng số trước khi ghi sổ. Kiểm tra "
        "trùng và tổng tiền."
    ),
    Route(
        "d4.tim-hoa-don", ('/hoa_don/', 'nhập liệu', 'hóa đơn mua hàng'),
        "Lọc ảnh theo tiêu chí trên chứng từ, kiểm tra mã và ngày rồi chỉ ghi dòng đáp ứng yêu cầu."
    ),
    Route(
        "d4.tong-theo-cua-hang", ('/hoa_don/', 'tổng hợp chi tiêu', 'cửa hàng'),
        "Nhận diện cửa hàng và tổng thanh toán trên từng ảnh. Kiểm tra hóa đơn trùng, cộng theo cửa "
        "hàng và đối chiếu tổng chung."
    ),
    Route(
        "d4.tra-danh-sach", ('danh_sach.pdf', 'lọc danh sách'),
        "Trích bảng qua các trang PDF, nối dòng bị ngắt và áp dụng đồng thời mọi điều kiện. Giữ "
        "nguyên mã và tên trong kết quả."
    ),
    Route(
        "d4.trich-cong-van", ('cong_van.pdf', 'công văn'),
        "Xác định vùng thông tin trên PDF, đối chiếu số hiệu, ngày và các trường yêu cầu rồi kiểm "
        "tra định dạng đầu ra."
    ),
    Route(
        "d4.xem-bao-cao", ('xem chứng từ', 'báo cáo tóm tắt'),
        "Đọc từng trang qua ảnh màn hình. Ghép đúng tiêu đề, hàng và đơn vị tính rồi điền và lưu "
        "đáp án trong ứng dụng."
    ),
    Route(
        "d4.xem-hop-dong", ('xem chứng từ', 'hợp đồng lao động'),
        "Đọc các trang hợp đồng qua giao diện, phân biệt ngày ký và hiệu lực, đối chiếu khoản tiền "
        "và xác nhận đã lưu form."
    ),
    Route(
        "d4.xem-tim-hoa-don", ('xem chứng từ', 'hóa đơn mua hàng'),
        "Duyệt danh sách chứng từ qua giao diện, đối chiếu tiêu chí chọn hóa đơn rồi nhập và lưu "
        "đáp án ngay trong ứng dụng."
    ),
    Route(
        "d5.cap-nhat-thong-tin-khach", ('gui.local', 'cập nhật hồ sơ', 'mã số doanh nghiệp'),
        "Lọc yêu cầu đang mở trên desktop. Ghép mã số doanh nghiệp hiện có với thư và chứng nhận "
        "theo giờ nhận mới nhất. Đọc skill d5_desktop. Ghi nhớ mã đã xem, bỏ qua thư cũ, chỉ đóng phiếu hợp lệ và kiểm tra từng thư đã gửi."
    ),
    Route(
        "d5.chon-nha-cung-cap", ('gui.local', 'báo giá', 'nhà cung cấp'),
        "Đọc thư và báo giá qua desktop, kiểm tra chữ ký, dấu, hiệu lực và hạn giao. Tính tổng chi "
        "phí giao đủ từng kho rồi chọn báo giá hợp lệ tốt nhất. Đọc skill d5_desktop, xem từng mã thư một lần, phân biệt trang xác nhận với bảng thư đã gửi."
    ),
    Route(
        "d5.doi-chieu-ba-ben", ('đối chiếu ba bên', 'phiếu chi'),
        "Ghép phiếu với đơn mua, chứng từ nhận hàng và hóa đơn tại ngày chốt. Kiểm tra sai lệch "
        "từng dòng trước khi xử lý phiếu và ghi lý do. Đọc riêng quy chế, kiểm tra đủ MST, SKU, số lượng, đơn giá và tổng từng đơn trước khi ghi."
    ),
    Route(
        "d5.don-hang-b2b", ('đơn đặt hàng', 'bang_gia.xlsx', 'hộp thư'),
        "Đọc thư và tệp đính kèm đúng ngày. Áp dụng cập nhật bảng giá, phụ lục và lịch giao trước "
        "khi xử lý từng đơn, kiểm tra tránh trùng."
    ),
    Route(
        "d5.ho-so-du-thau", ('mời thầu', '/ho_so/'),
        "Đọc đầy đủ thư, đính chính và công văn làm rõ. Đối chiếu hiệu lực và tiêu chuẩn kỹ thuật "
        "trước khi sao chép hồ sơ và kiểm tra danh mục. Chuẩn hóa ngày theo ngày/tháng/năm, mỗi tệp một bản ghi. Đọc lại riêng tệp lỗi."
    ),
    Route(
        "d5.tra-cuu-bao-hanh", ('kiểm tra bảo hành', 'serial'),
        "Lọc yêu cầu đang mở, xác thực số serial trên tem và ghép với hồ sơ thiết bị. Đối chiếu "
        "thời hạn, điều kiện bảo hành rồi kiểm tra phản hồi. Đọc chính sách riêng trước tem, gộp các khoảng sửa theo quy định. Đối chiếu mã thư đã gửi trước khi thử lại."
    ),
    Route(
        "d6.ap-dung-ma-giam-gia", ('mã giảm giá', 'thể lệ khuyến mãi'),
        "Lọc yêu cầu theo mã, đối chiếu trạng thái đơn với thể lệ chung và điều kiện từng mã. Kiểm "
        "tra mã cũ và giá trị sau khi áp hoặc đổi mã."
    ),
    Route(
        "d6.cong-tac-phi", ('công tác phí', 'đề nghị thanh toán'),
        "Lọc đúng phòng và trạng thái chờ duyệt. Đối chiếu chứng từ với định mức theo ngày và khoản "
        "chi, kiểm tra quyết định và số tiền từng đề nghị."
    ),
    Route(
        "d6.duyet-nghi-phep", ('gui.local', 'đơn nghỉ', 'chờ duyệt'),
        "Lọc đơn theo phòng và trạng thái qua desktop. Kiểm tra ngày làm việc, số dư và các điều "
        "kiện phê duyệt rồi xác nhận trạng thái từng đơn."
    ),
    Route(
        "d6.han-muc-cong-no", ('gui.local', 'công nợ', 'đơn bán'),
        "Đọc dư nợ, hạn mức và đơn chờ qua desktop. Xử lý theo thứ tự quy định, cập nhật phần hạn "
        "mức còn lại và kiểm tra từng quyết định."
    ),
    Route(
        "d6.hoan-tien", ('hoàn tiền', 'yêu cầu hỗ trợ', 'chinh_sach_hoan_tien.pdf'),
        "Ghép yêu cầu với dòng sản phẩm và các lần hoàn trước. Tính tiền theo chính sách, kiểm tra "
        "lý do và mã yêu cầu, tránh tạo phiếu trùng."
    ),
)


def identify(instruction: str) -> Route | None:
    text = " ".join(unicodedata.normalize("NFC", instruction).casefold().split())
    matches = [route for route in ROUTES if all(word in text for word in route.markers)]
    return matches[0] if len(matches) == 1 else None

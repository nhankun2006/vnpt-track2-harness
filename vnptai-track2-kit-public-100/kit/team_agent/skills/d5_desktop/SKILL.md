---
name: d5_desktop
description: Hộp thư desktop, báo giá và hồ sơ doanh nghiệp.
---
Chỉ dùng ảnh và thao tác desktop. Trong execute, dùng
`import d5_screen; print(d5_screen.capture([], "mail"))` để lấy giao diện và
tọa độ các liên kết mã thư từ ảnh 1280×720. Dùng "tickets" ở bảng yêu cầu.
Mở từng mã đúng một lần bằng `d5_screen.capture([{"type":"click","x":x,"y":y}])`.
Xem state/voucher.png bằng view_image. Lệnh key dùng keys dạng danh sách,
ví dụ ["alt","Left"] quay lại, ["End"] xem cuối trang. Chỉ dùng ["ctrl","w"]
khi đã thấy tệp ở tab mới. Nếu ảnh không đổi, kiểm tra lỗi và điểm bấm trước khi thử lại.

Đối chiếu số dòng và mã trước khi lập kế hoạch. Tách thư yêu cầu, quy chế và báo giá.
Với hồ sơ, đọc MST ở chi tiết phiếu, so thời gian nhận theo từng khách hàng rồi
chọn giấy mới nhất. Bỏ qua thư ngoài phạm vi. Đọc lại trạng thái và thư đã gửi
sau mỗi thao tác ghi. Khi chưa rõ kết quả thì dừng, không bấm lại.

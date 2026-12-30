# Thông báo BTC về môi trường chạy và hạn mức

Bản chép từ ảnh thông báo do đội cung cấp. Ảnh chỉ có phần trả lời, không kèm câu hỏi. Giữ nguyên thứ tự và cách ghi số liệu của BTC.

1. Mỗi lượt chạy độc lập, trong môi trường riêng và có hạn mức riêng. Các lượt không dùng chung hạn mức, nên chạy lần lượt hay cùng lúc đều không ảnh hưởng tới nhau.
2. Hợp lệ, với các tệp đề cung cấp trong container task (ví dụ /app/files/). Dữ liệu trong phần mềm chỉ được lấy từ ảnh chụp màn hình.
3. Trả lỗi 429, không xếp hàng chờ.
4. BTC sẽ kiểm tra với đội vận hành gateway và phản hồi sau.
5. Ở vòng Private, V Pro tối đa 80.000 token/phút. Tổng 300.000 token/phút được phân bổ cố định: V Flash 120.000, V Swift 100.000, V Pro 80.000 (FAQ câu 14).
6. Không. Vòng 2 không áp dụng hạn mức token theo ngày.
7. Không. 10 phút tính cho run(); setup() có giới hạn riêng là 360 giây, chỉ dùng để chuẩn bị công cụ, không gọi mô hình, không xử lý nội dung task.

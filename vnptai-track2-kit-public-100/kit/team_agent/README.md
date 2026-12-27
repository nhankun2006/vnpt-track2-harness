# Harness của đội

`agent.py` chứa baseline `TeamAgent`: model/tool loop với shell và ảnh, giới hạn thời gian, ghi trajectory và usage. Chạy các task ví dụ với bộ chấm BTC để đo hiệu quả thực tế; chưa có kết quả hợp lệ cho toàn bộ 6 task. GUI hiện dựa vào việc model dùng shell để gọi desktop API và xem ảnh, cần đánh giá thêm.

Trong `agent/trajectory.json`, mỗi bước model và tool có `started_at`, `finished_at` (UTC) và `duration_ms`; bước model thành công có thêm `usage`. Khi gọi model thất bại, trường `error` ghi loại lỗi, mã HTTP và `retry_after` nếu có; lỗi vẫn được chuyển cho Harbor xử lý. Thời lượng model bao gồm cả thời gian SDK tự retry, không phân tách từng HTTP request. Trajectory của những lượt chạy cũ không có các trường mới này.

Khi lịch sử vượt 120.000 ký tự ước lượng, agent nén kết quả tool cũ và giữ nguyên 5 lượt gọi tool gần nhất. Kết quả shell ngắn được giữ nguyên; kết quả dài giữ phần đầu và cuối (tối đa 4.000 ký tự, hoặc 8.000 nếu exit code khác 0). Ảnh cũ được thay bằng thông báo, còn nội dung model và yêu cầu gốc được giữ lại. Đây là ngưỡng kích hoạt mềm, không bảo đảm giới hạn token hoặc tổng kích thước sau nén; dữ liệu quan trọng ở giữa output dài vẫn có thể bị mất. Trajectory tiếp tục ghi kết quả tool trước khi nén.

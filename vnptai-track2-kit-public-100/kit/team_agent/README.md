# Harness của đội

`agent.py` chứa baseline `TeamAgent`: model/tool loop với shell và ảnh, giới hạn thời gian, ghi trajectory và usage. Chạy các task ví dụ với bộ chấm BTC để đo hiệu quả thực tế; chưa có kết quả hợp lệ cho toàn bộ 6 task. GUI hiện dựa vào việc model dùng shell để gọi desktop API và xem ảnh, cần đánh giá thêm.

Trong `agent/trajectory.json`, mỗi bước model và tool có `started_at`, `finished_at` (UTC) và `duration_ms`; bước model thành công có thêm `usage`. Khi gọi model thất bại, trường `error` ghi loại lỗi, mã HTTP và `retry_after` nếu có; lỗi vẫn được chuyển cho Harbor xử lý. Thời lượng model bao gồm cả thời gian SDK tự retry, không phân tách từng HTTP request. Trajectory của những lượt chạy cũ không có các trường mới này.

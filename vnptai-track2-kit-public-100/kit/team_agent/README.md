# Harness của đội

`agent.py` chứa baseline `TeamAgent`: model/tool loop với shell và ảnh, giới hạn thời gian, ghi trajectory và usage. Chạy các task ví dụ với bộ chấm BTC để đo hiệu quả thực tế; chưa có kết quả hợp lệ cho toàn bộ 6 task. GUI hiện dựa vào việc model dùng shell để gọi desktop API và xem ảnh, cần đánh giá thêm.

Trong `agent/trajectory.json`, mỗi bước model và tool có `started_at`, `finished_at` (UTC) và `duration_ms`; bước model thành công có thêm `usage`. Khi gọi model thất bại, trường `error` ghi loại lỗi, mã HTTP và `retry_after` nếu có; lỗi vẫn được chuyển cho Harbor xử lý. Trajectory của những lượt chạy cũ không có các trường mới này.

Các worker trên cùng máy dùng cùng endpoint và API key phối hợp qua file khóa trong thư mục tạm: các lần bắt đầu request cách nhau ít nhất 2 giây. Khi gặp 429, agent chia sẻ cooldown với worker khác, chờ theo `Retry-After`/`retry-after-ms` hoặc exponential backoff có jitter (lấy mức lớn hơn), rồi thử lại tối đa 3 lần nếu còn thời gian. SDK không tự retry; lỗi khác và 429 hết lượt hoặc không đủ thời gian chờ được chuyển cho Harbor. Trajectory ghi các lần 429 vào `rate_limits`; `duration_ms` của bước model gồm cả thời gian chờ và retry. Cơ chế không phối hợp với tiến trình trên máy khác hoặc ứng dụng không dùng bộ điều phối này, và không bảo đảm tránh mọi lỗi 429.

Khi lịch sử vượt 120.000 ký tự ước lượng, agent nén kết quả tool cũ và giữ nguyên 5 lượt gọi tool gần nhất. Kết quả shell ngắn được giữ nguyên; kết quả dài giữ phần đầu và cuối (tối đa 4.000 ký tự, hoặc 8.000 nếu exit code khác 0). Ảnh cũ được thay bằng thông báo, còn nội dung model và yêu cầu gốc được giữ lại. Đây là ngưỡng kích hoạt mềm, không bảo đảm giới hạn token hoặc tổng kích thước sau nén; dữ liệu quan trọng ở giữa output dài vẫn có thể bị mất. Trajectory tiếp tục ghi kết quả tool trước khi nén.

Trước khi chấp nhận câu trả lời cuối đầu tiên, harness yêu cầu agent kiểm tra lại deliverable hoặc trạng thái ứng dụng so với task, dùng tool để thu thập bằng chứng và sửa sai nếu cần. Pha này có tối đa 4 lượt model và vẫn chịu giới hạn thời gian chung; nếu hết lượt hoặc hết thời gian, không thể coi task đã được xác minh. Model có thể không làm theo yêu cầu, nên đây không phải xác minh bắt buộc hoặc bộ chấm độc lập. Trajectory đánh dấu `verification_requested` ở lượt kích hoạt.

Tool `inspect_document` đọc theo trang PDF, dòng XLSX/text hoặc đoạn DOCX, tối đa 6.000 ký tự mỗi lần; dùng `next_char_offset` để đọc tiếp phần bị cắt. XLSX dùng thư viện chuẩn, mặc định đọc giá trị cache, không tự tính lại công thức, và trả giá trị thô (ngày có thể là số serial). PDF scan cần render và xem ảnh. Các thao tác ghi file vẫn dùng `run_shell`; không có tool ghi file chuyên dụng.

Tool `verify_evidence` cung cấp ba loại check đọc-only: `file` kiểm tra tồn tại, không rỗng và cấu trúc JSON/CSV hoặc định dạng tài liệu; `web` kiểm tra HTTP GET, status và text tùy chọn; `data` tính tổng một cột CSV bằng decimal và so với giá trị được chỉ định. Model phải cung cấp tiêu chí và nguồn phù hợp; một check đạt không xác nhận nội dung hoặc nghiệp vụ đúng. Không sử dụng test ẩn hay gold. Các helper chạy bên trong task container qua `environment.upload_file` và `environment.exec`.


Tool `inspect_html` đọc HTML tĩnh có cấu trúc và giới hạn output; xem [hướng dẫn ở root repo](../../../HTML_TOOL.md).

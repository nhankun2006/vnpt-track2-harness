# Harness của đội

`agent.py` chứa baseline `TeamAgent`: model/tool loop với shell và ảnh, giới hạn thời gian, ghi trajectory và usage. Chạy các task ví dụ với bộ chấm BTC để đo hiệu quả thực tế; chưa có kết quả hợp lệ cho toàn bộ 6 task. GUI hiện dựa vào việc model dùng shell để gọi desktop API và xem ảnh, cần đánh giá thêm.

Các lượt chạy mới ghi `agent/trajectory.json` theo ATIF để Harbor View đọc trực tiếp. Nội dung mỗi response nằm trong `message` (tool call trong `tool_calls`), response ID nằm trong `steps[].extra.response_id`. Thời gian và thông tin chẩn đoán nằm trong `extra`; usage của model nằm trong `metrics`. Batch verifier được hiển thị như bước riêng và giữ response ID cùng nội dung gốc trong `extra`. Khi gọi model thất bại, trường `error` ghi loại lỗi, mã HTTP và `retry_after` nếu có; lỗi vẫn được chuyển cho Harbor xử lý. Trajectory của những lượt chạy cũ không có các trường mới này.

Các worker trên cùng máy dùng cùng endpoint và API key phối hợp qua file khóa trong thư mục tạm: các lần bắt đầu request cách nhau ít nhất 2 giây. Khi gặp 429, agent chia sẻ cooldown với worker khác, chờ theo `Retry-After`/`retry-after-ms` hoặc exponential backoff có jitter (lấy mức lớn hơn), rồi thử lại tối đa 3 lần nếu còn thời gian. SDK không tự retry; lỗi khác và 429 hết lượt hoặc không đủ thời gian chờ được chuyển cho Harbor. Trajectory ghi các lần 429 vào `rate_limits`; `duration_ms` của bước model gồm cả thời gian chờ và retry. Cơ chế không phối hợp với tiến trình trên máy khác hoặc ứng dụng không dùng bộ điều phối này, và không bảo đảm tránh mọi lỗi 429.

Mỗi response 429 được ghi tại `rate_limits[].response`, gồm status, body tối đa 4.096 ký tự, cờ cắt ngắn và các header chẩn đoán được chọn (rate limit, retry, request ID, content type, date). HTTP error cuối cùng cũng được ghi tại `error.response`, kể cả khi lỗi xảy ra trong `batch_verification`. Các trường này chỉ ghi vào trajectory, không thêm vào hội thoại gửi model. API key và các chuỗi credential phổ biến được che; header nhạy cảm không nằm trong danh sách được lưu. Đây không phải bản sao đầy đủ mọi header hay body dài.

Khi lịch sử vượt 120.000 ký tự ước lượng, agent nén kết quả tool cũ và giữ nguyên 5 lượt gọi tool gần nhất. Kết quả shell ngắn được giữ nguyên; kết quả dài giữ phần đầu và cuối (tối đa 4.000 ký tự, hoặc 8.000 nếu exit code khác 0). Ảnh cũ được thay bằng thông báo, còn nội dung model và yêu cầu gốc được giữ lại. Đây là ngưỡng kích hoạt mềm, không bảo đảm giới hạn token hoặc tổng kích thước sau nén; dữ liệu quan trọng ở giữa output dài vẫn có thể bị mất. Trajectory tiếp tục ghi kết quả tool trước khi nén.

Sau mỗi hai lượt agent có tool call (kể cả lượt lập plan), một lượt LLM verifier nhận task, goal và kết quả để quyết định `continue` hoặc `stop`; mỗi lượt agent có thể chứa nhiều tool call. Mỗi request verifier có giới hạn 1.024 output token. Quyết định, feedback và usage của verifier được ghi cùng một mục `batch_verification` trong trajectory; feedback `continue` được chuyển lại cho agent. Nếu response rỗng hoặc không có JSON hợp lệ với `decision` và `feedback`, harness đặt `invalid_response` và tiếp tục với feedback dự phòng; tăng giới hạn token không bảo đảm khắc phục được lỗi này. Các `verify_evidence` được model yêu cầu vẫn chạy sau các thao tác khác trong loạt và cung cấp bằng chứng theo tiêu chí model chọn. Agent được hướng dẫn tự đánh giá sau mỗi loạt; nếu kết thúc sau một loạt lẻ thì loạt đó chưa được verifier kiểm tra. Verifier có thể sai, thêm một request và có thể tăng nguy cơ 429. Khi model không trả tool call, kể cả output bị cắt vì token, loop kết thúc. Xem [flow ở root repo](../../../AGENT_FLOW.md).

Tool `inspect_document` đọc theo trang PDF, dòng XLSX/text hoặc đoạn DOCX, tối đa 6.000 ký tự mỗi lần; dùng `next_char_offset` để đọc tiếp phần bị cắt. XLSX dùng thư viện chuẩn, mặc định đọc giá trị cache, không tự tính lại công thức, và trả giá trị thô (ngày có thể là số serial). PDF scan cần render và xem ảnh. Các thao tác ghi file vẫn dùng `run_shell`; không có tool ghi file chuyên dụng.

Tool `verify_evidence` cung cấp ba loại check đọc-only: `file` kiểm tra tồn tại, không rỗng và cấu trúc JSON/CSV hoặc định dạng tài liệu; `web` kiểm tra HTTP GET, status và text tùy chọn; `data` tính tổng một cột CSV bằng decimal và so với giá trị được chỉ định. Model phải cung cấp tiêu chí và nguồn phù hợp; một check đạt không xác nhận nội dung hoặc nghiệp vụ đúng. Không sử dụng test ẩn hay gold. Các helper chạy bên trong task container qua `environment.upload_file` và `environment.exec`.


Tool `inspect_html` đọc HTML tĩnh có cấu trúc và giới hạn output; xem [hướng dẫn ở root repo](../../../HTML_TOOL.md).

Khi xử lý dữ liệu bảng, agent được hướng dẫn gọi `search_skill` với đối số `{"name":"table_mannipulate"}`. Tool trả nội dung [skill](skills/table_mannipulate/SKILL.md), hướng dẫn xuất các dòng HTML bằng `inspect_html` sang JSON, chuyển sang CSV và dùng pandas để xử lý nếu có sẵn hoặc được phép cài. Nếu không thể dùng pandas, skill hướng dẫn dùng `csv` của Python. Agent vẫn cần kiểm tra phân trang, tính đầy đủ và các quy tắc nghiệp vụ. Đây là hướng dẫn cho model, không cưỡng chế tool call.

Với job cũ được tạo trước khi agent ghi ATIF, tạo bản sao trajectory để xem trong Harbor View (không sửa thư mục job gốc):

```bash
.venv/bin/python team_agent/view_trajectory.py jobs/<ten-job>
.venv/bin/harbor view harbor-view-copy --port 8081
```

Mở job trên `http://127.0.0.1:8081`. Công cụ không tự theo dõi các job mới: chạy lại lệnh chuyển với tên job mới sau khi job hoàn tất. Để tránh ghi đè, công cụ sẽ báo lỗi nếu bản sao của job đã tồn tại. Batch verifier được hiển thị thành các bước riêng trong bản sao; dữ liệu đầy đủ vẫn nằm trong trajectory gốc. Metadata trong bản sao có thể vẫn trỏ tới đường dẫn job gốc.

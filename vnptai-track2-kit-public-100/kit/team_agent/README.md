# Harness của đội

`agent.py` chứa baseline `TeamAgent`: model/tool loop với shell và ảnh, giới hạn thời gian, ghi trajectory và usage. Chạy các task ví dụ với bộ chấm BTC để đo hiệu quả thực tế; chưa có kết quả hợp lệ cho toàn bộ 6 task. GUI hiện dựa vào việc model dùng shell để gọi desktop API và xem ảnh, cần đánh giá thêm.

Các lượt chạy mới ghi `agent/trajectory.json` theo ATIF để Harbor View đọc trực tiếp. Nội dung mỗi response nằm trong `message` (tool call trong `tool_calls`), response ID nằm trong `steps[].extra.response_id`. Thời gian và thông tin chẩn đoán nằm trong `extra`; usage của model nằm trong `metrics`. Batch verifier được hiển thị như bước riêng và giữ response ID cùng nội dung gốc trong `extra`. Khi gọi model thất bại, trường `error` ghi loại lỗi, mã HTTP và `retry_after` nếu có; lỗi vẫn được chuyển cho Harbor xử lý. Trajectory của những lượt chạy cũ không có các trường mới này.

Mỗi response model thành công được lưu thêm tại `extra.gateway_response`: toàn bộ
trường có trong đối tượng response của SDK, kể cả `choices`, `finish_reason`, `content`
rỗng và các trường bổ sung của gateway. Đây là JSON do SDK parse, không phải bản sao
byte HTTP; lỗi HTTP vẫn nằm trong `error.response`. Snapshot chỉ dùng để chẩn đoán,
không được đưa trở lại context của model. Credential đã biết được che trước khi ghi;
giá trị nhạy cảm không được guard nhận diện vẫn có thể xuất hiện, nên bảo vệ trajectory
và kiểm tra trước khi chia sẻ. Lưu response đầy đủ cũng làm log lớn hơn.

Mỗi attempt còn có một file ATIF riêng trong `agent/attempts/`, tên gồm thời điểm UTC và UUID ngẫu nhiên 32 ký tự để tránh trùng. Harbor xóa toàn bộ thư mục trial trước khi retry, kể cả các file có tên riêng; agent giữ snapshot đã che credential trong bộ nhớ tiến trình và khôi phục các file attempt trước vào `self.logs_dir` ngay khi setup attempt tiếp theo. `trajectory.json` vẫn là attempt hiện tại để Harbor View đọc. Các bản cũ chỉ được khôi phục khi retry trong cùng tiến trình và setup của agent tiếp theo thực sự chạy; nếu tiến trình kết thúc hoặc retry dừng trước setup, snapshot trong bộ nhớ sẽ mất. Quy định kit chỉ cho harness ghi log trong `self.logs_dir`, nên không thể bảo đảm lưu qua việc Harbor xóa thư mục và tiến trình kết thúc bằng cách ghi thêm bản trên host. Không sửa job sau khi chạy.

Mỗi agent giữ thời điểm request tiếp theo trong bộ nhớ riêng, để các request của agent đó bắt đầu cách nhau ít nhất 8 giây; không còn file khóa cooldown trên host. Khi gặp 429, agent ghi lỗi và chuyển lỗi cho Harbor mà không tự thử lại request. SDK cũng không tự retry. CLI `track2` của BTC vẫn có thể tự chạy lại trial tối đa hai lần khi lỗi gateway đủ điều kiện; `-k` điều khiển số lượt người dùng chủ động yêu cầu. Trajectory ghi lỗi 429 vào `rate_limits`. Các agent không chia sẻ nhịp request hoặc cooldown, nên chạy nhiều worker vẫn có thể gặp 429; có thể giảm số worker bằng `-n 1`.

Mỗi response 429 được ghi tại `rate_limits[].response`, gồm status, body tối đa 4.096 ký tự, cờ cắt ngắn và các header chẩn đoán được chọn (rate limit, retry, request ID, content type, date). HTTP error cuối cùng cũng được ghi tại `error.response`, kể cả khi lỗi xảy ra trong `batch_verification`. Các trường này chỉ ghi vào trajectory, không thêm vào hội thoại gửi model. API key và các chuỗi credential phổ biến được che; header nhạy cảm không nằm trong danh sách được lưu. Đây không phải bản sao đầy đủ mọi header hay body dài.

Khi lịch sử vượt 120.000 ký tự ước lượng, agent nén kết quả tool cũ và giữ nguyên 5 lượt gọi tool gần nhất. Kết quả shell ngắn được giữ nguyên; kết quả dài giữ phần đầu và cuối (tối đa 4.000 ký tự, hoặc 8.000 nếu exit code khác 0). Ảnh cũ được thay bằng thông báo, còn nội dung model và yêu cầu gốc được giữ lại. Đây là ngưỡng kích hoạt mềm, không bảo đảm giới hạn token hoặc tổng kích thước sau nén; dữ liệu quan trọng ở giữa output dài vẫn có thể bị mất. Trajectory tiếp tục ghi kết quả tool trước khi nén.

Verifier LLM tự động hiện được tắt (`VERIFIER_ENABLED = False`); không có request verifier sau các loạt tool. Agent tự đánh giá và kiểm tra kết quả; tool `verify_evidence` vẫn có thể được agent gọi để chạy các check cụ thể, nhưng một check đạt không xác nhận toàn bộ nghiệp vụ đúng. Khi model không trả tool call, kể cả output bị cắt vì token, loop kết thúc. Nếu bật lại verifier, nó chạy sau mỗi hai lượt có tool call và có thể trả `continue` hoặc `stop`. Xem [flow của agent](../../../docs/AGENT_FLOW.md).

Advisor LLM độc lập được bật để đưa gợi ý, không quyết định hoàn thành hay dừng agent.
Advisor nhận task gốc và kết quả tool gần đây, không lấy plan/goal do agent lập làm đề bài.
Nó chạy khi tool báo lỗi, `verify_evidence` báo check không đạt, hai lượt liên tiếp gọi
cùng tool với cùng tham số, hoặc agent bắt đầu xử lý bảng/CSV/XLSX/JSON mà chưa tìm
đọc skill xử lý bảng thành công. Advisor xác định điểm nghẽn, có thể tự gọi
`search_skill` và chuyển nội dung skill cùng gợi ý vào hội thoại agent. Với các câu hỏi
dùng chung dữ liệu, advisor hướng dẫn gom tính toán vào một lượt `execute` khi phù hợp.
Mỗi attempt tối đa 2 request advisor, cách nhau ít nhất 3 lượt agent; nếu không còn
đủ thời gian thì bỏ qua. Response rỗng hoặc `NO_ADVICE` không được chuyển lại agent;
429 và lỗi advisor được ghi log rồi agent tiếp tục, không kích hoạt retry trial. Với 429
của advisor, `Retry-After` được ghi nhận nhưng không đặt cooldown dài cho agent chính;
request tiếp theo vẫn có thể gặp 429 từ gateway. Advisor
là lời khuyên do model sinh, có thể sai và không bảo đảm agent thực hiện. Trajectory
hiển thị riêng bước `Advisor` cùng trigger, usage, response hoặc lỗi.

Tool `inspect_document` đọc theo trang PDF, dòng XLSX/text hoặc đoạn DOCX, tối đa 6.000 ký tự mỗi lần; dùng `next_char_offset` để đọc tiếp phần bị cắt. Với PDF, `total_pages` là tổng số trang và `next_page_offset` chỉ trang tiếp theo (bắt đầu từ 0); `truncated` chỉ nói về trang hiện tại. `next_pages_preview` cung cấp hai câu đầu ước lượng của các trang sau, giúp chọn trang liên quan; đọc trang đầy đủ trước khi kết luận. Nếu danh sách preview quá dài, dùng `next_preview_offset` làm `preview_offset` với cùng `offset` để xem tiếp; một preview dài quá 2.500 ký tự có cờ `truncated`. Phân tách câu dựa trên dấu câu nên có thể chưa chính xác với chữ viết tắt hay bố cục phức tạp. Tool dùng `pdfinfo` và `pdftotext`; nếu không lấy được số trang, tool báo lỗi. PDF scan cần render và xem ảnh; trang không trích được text có warning. XLSX dùng thư viện chuẩn, mặc định đọc giá trị cache, không tự tính lại công thức, và trả giá trị thô (ngày có thể là số serial). Các thao tác ghi file vẫn dùng `run_shell`.

Tool `verify_evidence` cung cấp ba loại check đọc-only: `file` kiểm tra tồn tại, không rỗng và cấu trúc JSON/CSV hoặc định dạng tài liệu; `web` kiểm tra HTTP GET, status và text tùy chọn; `data` tính tổng một cột CSV bằng decimal và so với giá trị được chỉ định. Model phải cung cấp tiêu chí và nguồn phù hợp; một check đạt không xác nhận nội dung hoặc nghiệp vụ đúng. Không sử dụng test ẩn hay gold. Các helper chạy bên trong task container qua `environment.upload_file` và `environment.exec`.

`upload_file` chuyển file helper/skill của harness từ host vào container để chạy hoặc đọc tại đó. `download_file` chuyển file được task cho phép từ container về host: `view_image` và credential guard hiện lưu bản tạm trong `self.logs_dir`, đọc vào bộ nhớ rồi xóa. Không dùng các API này để lấy dữ liệu tùy ý trên host hoặc chuyển file nhạy cảm vào output. README BTC nêu API cho phép và cấm đọc file trên máy; việc đọc lại bản tạm tải xuống trong `self.logs_dir` cần BTC xác nhận nếu hiểu quy định theo nghĩa nghiêm ngặt. Nội dung ảnh được gửi cho model; credential được giữ để che output, không cố ý gửi cho model hay ghi trajectory.


Tool `inspect_html` đọc HTML tĩnh có cấu trúc và giới hạn output; xem [hướng dẫn](../../../docs/HTML_TOOL.md).

Code mode có `search` dùng BM25 để tìm tool, Python API và skill; `describe` trả schema, kiểu kết quả và ví dụ cho capability tìm được. `execute` chạy Python trong container task và inject namespace `tools` gồm `inspect_html`, `inspect_document`, `verify_evidence` và `search_skill`. Dữ liệu trung gian ở lại trong tiến trình Python; chỉ stdout/stderr giới hạn được đưa về model. Có thể export các dòng qua `inspect_html` rồi xử lý JSON trong cùng lượt `execute`; phải tự theo phân trang web. Code có quyền như `run_shell` trong môi trường task, không phải sandbox bổ sung. Xem [CODE_MODE.md](../../../docs/CODE_MODE.md) để biết API, ví dụ và giới hạn.

Khi xử lý dữ liệu bảng, agent được hướng dẫn gọi `search_skill` với đối số `{"name":"table_manipulate"}`. Tool trả nội dung [skill](skills/table_manipulate/SKILL.md), hướng dẫn xử lý JSON trực tiếp, dùng pandas DataFrame hoặc chuyển sang CSV khi thích hợp. Agent vẫn cần kiểm tra phân trang, tính đầy đủ và các quy tắc nghiệp vụ. Việc agent gọi skill phụ thuộc model, không được harness cưỡng chế.

Với job cũ được tạo trước khi agent ghi ATIF, tạo bản sao trajectory để xem trong Harbor View (không sửa thư mục job gốc):

```bash
.venv/bin/python team_agent/view_trajectory.py jobs/<ten-job>
.venv/bin/harbor view harbor-view-copy --port 8081
```

Mở job trên `http://127.0.0.1:8081`. Công cụ không tự theo dõi các job mới: chạy lại lệnh chuyển với tên job mới sau khi job hoàn tất. Để tránh ghi đè, công cụ sẽ báo lỗi nếu bản sao của job đã tồn tại. Batch verifier được hiển thị thành các bước riêng trong bản sao; dữ liệu đầy đủ vẫn nằm trong trajectory gốc. Metadata trong bản sao có thể vẫn trỏ tới đường dẫn job gốc.

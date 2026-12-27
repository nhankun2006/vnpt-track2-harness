# Tool đọc HTML có cấu trúc

Tool `inspect_html` đọc HTML tĩnh từ `url` HTTP(S) hoặc `path` trong container (chọn đúng một); có thể truyền `cookie_file` chứa giá trị header Cookie. Mặc định `section=overview` trả tiêu đề, heading, đoạn văn, link, form và danh sách bảng kèm header dưới dạng JSON. Dùng `section=headings|text|links|forms|tables` để thu hẹp; chọn `section=rows` cùng `table_index` (chỉ số bắt đầu từ 0 lấy từ danh sách bảng) để đọc từng dòng. `offset` và `count` phân trang các mục trong kết quả, `next_offset` là vị trí đọc tiếp; đây không phải tự chuyển trang trên website. Ví dụ: `{"url":"http://shop/","section":"tables"}`, rồi `{"url":"http://shop/","section":"rows","table_index":0,"offset":0,"count":20}`.

Helper chỉ GET, không thực thi JavaScript hoặc áp dụng CSS, không tự đi theo link phân trang; nội dung động cần dùng phương pháp khác. Giới hạn input 2 MB và JSON tối đa 6.000 ký tự (tính theo biểu diễn ASCII escape); các chuỗi, số ô mỗi dòng và control mỗi form cũng bị giới hạn, kết quả có cờ khi danh sách ô/control bị cắt. Span được báo trong từng ô nhưng không tự mở rộng thành lưới; hãy kiểm tra nguồn nếu cần dữ liệu đầy đủ. Form có thể chứa dữ liệu nhạy cảm và kết quả được ghi vào trajectory; giá trị password được che, các giá trị khác vẫn được trả về. Nếu cần xử lý hàng loạt, agent có thể dùng script và phải kiểm tra lại kết quả.

Thiết kế tham khảo [Tencent BrowserSkill](https://github.com/tencent/browserskill/blob/main/docs/structured-extraction.md) (đọc có cấu trúc, chọn bảng, giới hạn output và đọc thụ động) và [Vercel agent-browser](https://github.com/vercel-labs/agent-browser/blob/main/skill-data/core/SKILL.md) (ưu tiên biểu diễn ngữ nghĩa gọn); helper này là parser HTML tĩnh, không phải browser hay accessibility tree.


## Lọc và xử lý bảng lớn

Với `section=rows`, `filter_text` lọc theo chuỗi con không phân biệt hoa thường trên nội dung ô; thêm `filter_column` (chỉ số ô bắt đầu từ 0) để chỉ lọc một cột. Phép lọc áp dụng cho mọi dòng, kể cả dòng header. Các ô trong preview có tối đa ba link; file export giữ đầy đủ text và link của mọi ô, cùng chỉ số dòng gốc và thông tin rowspan/colspan. Không tự mở rộng ô gộp.

Thêm `output_path` là đường dẫn tuyệt đối tới file **mới** trong container để xuất toàn bộ dòng khớp thành JSON, không phụ thuộc `offset`/`count` của preview. Tool không ghi đè file đã tồn tại hoặc file HTML đầu vào. Model có thể xử lý JSON bằng script rồi kiểm tra số dòng và kết quả; tổng số dòng khớp trả về là `total` và `exported_count`. Ví dụ:

```json
{"url":"http://example.local/list","cookie_file":"/app/.session","section":"rows","table_index":0,"filter_text":"active","filter_column":2,"output_path":"/tmp/matching-rows.json","count":3}
```

Cookie chỉ cần khi trang yêu cầu phiên đăng nhập. Truyền đường dẫn `cookie_file` để helper đọc trong container thay vì in giá trị cookie vào conversation; helper không chuyển header cookie sang origin khác khi redirect. HTML và kết quả export vẫn có thể chứa thông tin nhạy cảm. Với các trang khác nhau, `table_index`, từ khóa và cột cần chọn dựa trên dữ liệu thực tế.

System prompt yêu cầu agent ưu tiên `inspect_html` khi khám phá web, nhưng đây là chỉ dẫn cho model, không phải cam kết tool luôn được gọi. Script, browser hoặc ảnh vẫn cần thiết khi HTML tĩnh không đủ hay task yêu cầu giao diện; cần benchmark trên task thật để đo ảnh hưởng tới số lượt và độ chính xác.

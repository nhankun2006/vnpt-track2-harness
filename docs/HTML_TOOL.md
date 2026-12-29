# Tool đọc HTML có cấu trúc

Tool `inspect_html` đọc HTML tĩnh từ `url` HTTP(S) hoặc `path` trong container (chọn đúng một); có thể truyền `cookie_file` chứa giá trị header Cookie. Mặc định `section=snapshot` tải một lần rồi lưu JSON tạm trong container. Chỉ cần truyền URL và đường dẫn cookie nếu cần đăng nhập.

File tại `output_path` chứa `content`, `headings`, `text`, `links`, `forms` và `tables`.
Mỗi bảng giữ `headers`, `row_count` và `rows` gồm cả hàng tiêu đề. Đọc
`page['tables'][i]['rows']` trong code mode. Phản hồi cho model chỉ có metadata,
đường dẫn và schema bảng. Trang không có bảng kèm tối đa 300 ký tự nội dung để
định hướng. Kiểm tra `tables_truncated` và `headers_truncated` rồi lấy schema đầy
đủ từ file khi cần. File tạm có tên ngẫu nhiên, chỉ chủ file đọc/ghi, dùng lại được
giữa các lượt trong container. Không đưa file này vào thư mục nộp bài.

Khi chọn rõ `section=content`, tool trả text của body theo thứ tự trang, bỏ markup và thêm `link: <URL>` sau nội dung của phần tử có `href`. URL tương đối được phân giải theo URL trang và thẻ `base` nếu có. Không có `<body>` thì dùng phần tài liệu có sẵn, bỏ head, script, style, template và noscript.

Với chế độ content, output JSON tối đa 6.000 ký tự (tính theo biểu diễn ASCII escape); dùng `next_char_offset` làm `char_offset` ở lần gọi tiếp để đọc tiếp text. Đây là vị trí ký tự, không phải chuyển trang website. Nội dung là các text node trong HTML, không bao gồm thuộc tính khác như `alt` hoặc `value` của input; tool không áp dụng CSS để xác định nội dung đang ẩn.

Khi cần cấu trúc, dùng `section=overview|headings|text|links|forms|tables`; chọn `section=rows` cùng `table_index` (chỉ số bắt đầu từ 0 lấy từ danh sách bảng) để đọc từng dòng. Với các section có cấu trúc, `offset`, `count` và `next_offset` phân trang mục. Ví dụ: `{"url":"http://shop/"}`, rồi `{"url":"http://shop/","section":"tables"}` hoặc `{"url":"http://shop/","section":"rows","table_index":0,"offset":0,"count":20}`.

Helper chỉ GET, không thực thi JavaScript hoặc áp dụng CSS, không tự đi theo link phân trang; nội dung động cần dùng phương pháp khác. Giới hạn input 2 MB và JSON trả trực tiếp tối đa 6.000 ký tự (tính theo biểu diễn ASCII escape); trong preview, các chuỗi, số ô mỗi dòng và control mỗi form cũng bị giới hạn, kết quả có cờ khi danh sách ô/control bị cắt. Span được báo trong từng ô nhưng không tự mở rộng thành lưới; hãy kiểm tra nguồn nếu cần dữ liệu đầy đủ. Form có thể chứa dữ liệu nhạy cảm và kết quả được ghi vào trajectory; giá trị password được che, các giá trị khác vẫn được trả về. Nếu cần xử lý hàng loạt, agent có thể dùng script và phải kiểm tra lại kết quả.

Thiết kế tham khảo [Tencent BrowserSkill](https://github.com/tencent/browserskill/blob/main/docs/structured-extraction.md) (đọc có cấu trúc, chọn bảng, giới hạn output và đọc thụ động) và [Vercel agent-browser](https://github.com/vercel-labs/agent-browser/blob/main/skill-data/core/SKILL.md) (ưu tiên biểu diễn ngữ nghĩa gọn); helper này là parser HTML tĩnh, không phải browser hay accessibility tree.


## Đọc snapshot bằng ref

TeamAgent áp dụng cách gắn ref cho phần tử từ [agent-browser](https://github.com/vercel-labs/agent-browser/blob/e461e8e92fc8b90d1952259f52b0351045ee6594/cli/src/native/snapshot.rs#L1337)
và cách tách bản ghi theo schema từ [Crawl4AI](https://github.com/unclecode/crawl4ai/blob/ae5bf8403c68688cd2893b5890d32d4dda7cfb19/crawl4ai/extraction_strategy.py#L1084).
Implementation dùng thư viện chuẩn của Python cho HTML tĩnh. Phạm vi gồm bảng,
link và form. Chưa hỗ trợ selector CSS/XPath tùy ý hay thao tác trình duyệt.

Mỗi lần đọc tạo một bộ ref mới. Giữ `output_path` cùng ref từ chính lần đọc đó.
Nếu lấy ref của lần khác, helper báo lỗi. Ref chỉ xác định phần tử trong file,
không phản ánh thay đổi trên website sau khi tải. Đọc lại trang khi cần trạng thái mới.

- `tables` chứa ref, chỉ số bảng, tên cột và số dòng tính cả header.
- `navigation` liệt kê tối đa 10 link và form ngoài bảng. Các link trong ô chỉ nằm trong file.
  Khi `navigation_truncated` bằng true, đọc tiếp `links` và `forms` có ref trong file.
- Tìm `extract_snapshot` qua `search` hoặc `describe` với `kind="python_api"`.
  Hàm chỉ đọc file trong `execute`. Link trả dict có `href`, form trả dict có `controls`.
  Hàm không gửi GET hoặc submit form. Kiểm tra nguồn URL trước khi dùng cookie.

Ví dụ cho bảng có cột Mã đơn và Trạng thái, với `meta` là kết quả `tools.inspect_html`.

```python
import pandas as pd

fields = {
    'id': 'Mã đơn',
    'state': 'Trạng thái',
    'url': {'column': 'Mã đơn', 'attr': 'href'},
}
records = tools.extract_snapshot(path=meta['output_path'],
                                 ref=meta['tables'][0]['ref'], fields=fields)
df = pd.DataFrame.from_records(records, columns=list(fields))
state = 'Đã giao'
selected = df.query('state == @state', engine='python')
print(len(selected), selected['url'].nunique())
```

Bỏ `fields` để lấy mọi cột theo header duy nhất. Có thể dùng chỉ số cột từ 0
khi thiếu hoặc trùng header. Hàng đầu chỉ được bỏ khi toàn bộ ô là `th`.
Giá trị text giữ nguyên dạng chuỗi. `href` trả `None` nếu ô không có link và báo
lỗi nếu có nhiều link. Dùng `attr='links'` để lấy cả danh sách. Khi có ô gộp hoặc
số ô không đều, helper báo lỗi để agent kiểm tra trực tiếp `rows` đã lưu.

## Lọc và xử lý bảng lớn

Với `section=rows`, `filter_text` lọc theo chuỗi con không phân biệt hoa thường trên nội dung ô; thêm `filter_column` (chỉ số ô bắt đầu từ 0) để chỉ lọc một cột. Phép lọc áp dụng cho mọi dòng, kể cả dòng header. Các ô trong preview có tối đa ba link; file export giữ đầy đủ text và link của mọi ô, cùng chỉ số dòng gốc và thông tin rowspan/colspan. Không tự mở rộng ô gộp.

Thêm `output_path` là đường dẫn tuyệt đối tới file **mới** trong container để xuất toàn bộ dòng khớp thành JSON, không phụ thuộc `offset` hay `count`. Phản hồi export chỉ chứa metadata, đường dẫn, số dòng và tiêu đề cột. `row_count` đếm toàn bảng trước lọc, kể cả header. Nếu `headers_truncated` là true, cần kiểm tra lại tiêu đề từ nguồn. Đọc `items` trong file và in bằng chứng cần thiết từ `execute` để đưa vào context. Tool không ghi đè file đã tồn tại hoặc file HTML đầu vào. Model có thể xử lý JSON bằng script rồi kiểm tra số dòng và kết quả; tổng số dòng khớp trả về là `total` và `exported_count`. Ví dụ:

```json
{"url":"http://example.local/list","cookie_file":"/app/.session","section":"rows","table_index":0,"filter_text":"active","filter_column":2,"output_path":"/tmp/matching-rows.json"}
```

Cookie chỉ cần khi trang yêu cầu phiên đăng nhập. Truyền đường dẫn `cookie_file` để helper đọc trong container thay vì in giá trị cookie vào conversation; helper không chuyển header cookie sang origin khác khi redirect. HTML và kết quả export vẫn có thể chứa thông tin nhạy cảm. Với các trang khác nhau, `table_index`, từ khóa và cột cần chọn dựa trên dữ liệu thực tế.

Dùng `search` và `describe` để tìm tool hoặc Python API phù hợp theo [hướng dẫn code mode](CODE_MODE.md).

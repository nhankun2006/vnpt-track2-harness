# Code mode của TeamAgent

Code mode cung cấp `search`, `describe` và `execute`, lấy ý tưởng từ cách khám phá và
thực thi của Cloudflare Code Mode. Đây là implementation Python cục bộ của harness,
không sử dụng Cloudflare Workers, không có cùng sandbox hay toàn bộ tính năng của Cloudflare.
Lượt đầu chỉ gửi schema `update_plan`. Sau khi có kế hoạch, agent thấy thêm
`search`, `describe`, `search_skill`, `view_image` và `execute`. Tìm kiếm trả danh sách ngắn.
Khi `describe` có kết quả loại `tool`, harness thêm schema tương ứng từ lượt sau
cho các lượt kế tiếp. Khi phát hiện đọc nhiều URL tương tự, harness ẩn schema `inspect_html` một lượt và đưa hướng dẫn batch vào hội thoại. Ví dụ `{"name":"inspect_html","kind":"tool"}` mở lời gọi trực tiếp.
Chọn `kind="python_api"` để dùng trong code mà không thêm schema tool.
Việc chọn schema chỉ điều khiển danh sách gửi model, không phân quyền thực thi.

`search` dùng BM25 để xếp hạng từ khóa trong danh mục cục bộ gồm các tool của harness, các Python
API được `execute` cung cấp và metadata của skill. Ví dụ `{"query":"table skill"}`
có thể trả skill `table_manipulate`; gọi `search_skill` để đọc nội dung. Dùng
`describe` với `{"name":"inspect_html","kind":"python_api"}` để xem schema và ví dụ.
`kind` có thể là `tool`, `python_api` hoặc `skill`; BM25 không tìm dữ liệu trong task.

`execute` nhận một trường `code` chứa Python, chạy trong container task qua
`environment.exec`, với tối đa 60 giây và không vượt deadline chung. Harness upload
runner và helper vào container bằng `environment.upload_file`. Không có dịch vụ ngoài
hay thay đổi CLI của BTC. Mỗi lần gọi chạy tiến trình Python mới; các biến không giữ
giữa các lần gọi, nhưng file do script tạo trong container vẫn tồn tại theo vòng đời task.

Trong `execute`, có thể dùng `tools` trực tiếp, `import tools` hoặc `from tools import read_file`.
Các hàm nhận tham số keyword tương ứng với tool gốc:

- `tools.inspect_html(**kwargs)`: kết quả như tool `inspect_html`, bao gồm giới hạn preview.
- `tools.extract_snapshot(path=..., ref=..., fields=...)` đọc [bảng, link hoặc form đã lưu](HTML_TOOL.md#đọc-snapshot-bằng-ref) theo ref, chỉ dùng trong code mode.
- `tools.read_file(**kwargs)`: kết quả như tool `read_file`.
- `tools.verify_evidence(**kwargs)`: kết quả như tool `verify_evidence`.
- `tools.search_skill(name='table_manipulate')`: trả text hướng dẫn skill trong cùng
  lượt execute. Skill `batch_processing` hướng dẫn đọc hàng loạt. Model cũng có thể gọi tool `search_skill` riêng.

Với HTML tĩnh, đọc một lần và giữ file tạm cho các lượt tiếp theo.

```python
meta = tools.inspect_html(path='/tmp/orders.html')
print(meta['output_path'], meta['tables'])
```

Dùng đường dẫn và ref từ lượt trước. Ví dụ giả định bảng có cột `status`.
Nếu biết schema từ đầu, dùng thẳng `meta['output_path']` và `meta['tables'][0]['ref']`
trong cùng lượt `execute` và bỏ lệnh in metadata.

```python
import pandas as pd

rows = tools.extract_snapshot(path='/tmp/page-example.json', ref='@ab123456:t0',
                              fields={'status': 'status'})
df = pd.DataFrame.from_records(rows, columns=['status'])
state = 'done'
selected = df.query('status == @state', engine='python')
print(dict(total=len(df), matched=len(selected)))
```

Đọc skill `table_manipulate` để biết cách chuyển JSON sang pandas DataFrame và xử lý các câu hỏi liên quan trong code mode. Nếu pandas không có, dùng thư viện chuẩn.
Gom các câu hỏi dùng chung nguồn trong cùng một lượt thực thi khi phù hợp.

Có thể import Python standard library hoặc package đã cài, kể cả pandas nếu có. Chỉ
`print` thông tin cần thiết: stdout/stderr vẫn bị giới hạn như `run_shell`, còn biến
trung gian không đi vào context của model. Kiểm tra exit code, lỗi, headers, kiểu dữ
liệu, số dòng, điều kiện nghiệp vụ và output; đừng kết luận đúng chỉ vì code chạy xong.
Theo link để lấy các trang khác hoặc chi tiết đơn khi cần: `inspect_html` không tự theo
phân trang website và không chạy JavaScript; giới hạn HTML đầu vào của helper vẫn áp dụng.

Đây là code do model sinh, có quyền thực thi trong container tương tự `run_shell`: nó
có thể đọc/ghi file, chạy lệnh và dùng mạng **theo quyền và chính sách mạng của task**.
Tool không tạo sandbox bảo mật thứ hai, không tự kiểm tra quy tắc nghiệp vụ và không
bảo đảm chặn thao tác trái yêu cầu. Không in cookie hay token, không truy cập nguồn bị
cấm; output vẫn qua credential guard và giới hạn độ dài của harness. Mục tiêu là giảm
các lượt model cần thiết để nối thao tác, không bảo đảm tránh 429 hoặc tăng điểm.

## Dữ liệu dùng lại giữa các bước

- `tools.batch_html(page_url=..., hrefs=..., cookie_file=..., cache="items")` trả hai dict theo URL, gồm các snapshot thành công và các lỗi. Hàm chỉ GET cùng origin, loại URL trùng và từ chối redirect. Đặt tên cache để lưu từng kết quả ngay khi đọc thành công. Dùng tên mới sau khi thay đổi dữ liệu hoặc phiên đăng nhập.
- `tools.checkpoint("progress", data)` lưu dữ liệu JSON và `tools.restore("progress")` đọc lại. Các file tạm chỉ tồn tại trong task hiện tại. Agent vẫn phải ghi và kiểm tra file đích theo đề.
- `tools.save_script("calc", source)` lưu Python. Dùng `tools.read_script("calc")`, `tools.patch_script("calc", old, new)` và `tools.run_script("calc")` để sửa duy nhất một vị trí rồi chạy lại. Tên không có đuôi file. Khi execute lỗi, mã được lưu dưới tên `failed` trừ các thao tác sửa và chạy script. Kiểm tra tác động trước khi chạy lại.
- Nếu stdout Python vượt 3.000 ký tự, agent nhận preview cùng đường dẫn đầy đủ trong task. Với kết quả HTML dài chưa lưu, tool native trả `result_path` chứa JSON của phần đọc hiện tại. Phải theo dõi phân trang.
- `extra.runtime` ở bước đầu ghi những import đã xác minh. `extra.guidance` ghi nhắc nhở về đọc lặp, lỗi lặp, phép cộng thủ công hay sai định dạng plan. Các nhắc nhở này không gọi thêm model.

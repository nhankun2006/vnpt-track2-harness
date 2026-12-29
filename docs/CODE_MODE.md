# Code mode của TeamAgent

Code mode cung cấp `search`, `describe` và `execute`, lấy ý tưởng từ cách khám phá và
thực thi của Cloudflare Code Mode. Đây là implementation Python cục bộ của harness,
không sử dụng Cloudflare Workers, không có cùng sandbox hay toàn bộ tính năng của Cloudflare.
Lượt đầu chỉ gửi schema `update_plan`. Sau khi có kế hoạch, agent thấy thêm
`search`, `describe`, `search_skill` và `execute`. Tìm kiếm trả danh sách ngắn.
Khi `describe` có kết quả loại `tool`, harness thêm schema tương ứng từ lượt sau
đến hết attempt. Ví dụ `{"name":"inspect_html","kind":"tool"}` mở lời gọi trực tiếp.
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

Trong `execute`, namespace `tools` được inject sẵn; **không import các hàm này**.
Các hàm nhận tham số keyword tương ứng với tool gốc:

- `tools.inspect_html(**kwargs)`: kết quả như tool `inspect_html`, bao gồm giới hạn preview.
- `tools.read_file(**kwargs)`: kết quả như tool `read_file`.
- `tools.verify_evidence(**kwargs)`: kết quả như tool `verify_evidence`.
- `tools.search_skill(name='table_manipulate')`: trả text hướng dẫn skill trong cùng
  lượt execute; tên khác báo lỗi. Model cũng có thể gọi tool `search_skill` riêng.

Với HTML tĩnh, đọc một lần và giữ file tạm cho các lượt tiếp theo.

```python
meta = tools.inspect_html(path='/tmp/orders.html')
print(meta['output_path'], meta['tables'])
```

Thay đường dẫn bên dưới bằng `output_path` vừa nhận. Ví dụ giả định bảng đầu tiên
có một hàng tiêu đề và cột `status`. Nếu đã biết schema, gộp hai đoạn trong cùng
`execute` và dùng trực tiếp `meta['output_path']` thay cho đường dẫn minh họa.

```python
import json
import pandas as pd

with open('/tmp/page-example.json', encoding='utf-8') as f:
    table = json.load(f)['tables'][0]
rows = table['rows']
assert len(rows) == table['row_count']
df = pd.DataFrame([[c['text'] for c in r['cells']] for r in rows[1:]],
                  columns=table['headers'], dtype='string')
state = 'done'
selected = df.query('status == @state', engine='python')
print(dict(total=len(df), matched=len(selected)))
```

Đọc skill `table_manipulate` để biết cách chuyển JSON sang pandas DataFrame và xử lý các câu hỏi liên quan trong code mode. Nếu pandas không có và không thể cài theo quy định task, dùng thư viện chuẩn.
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

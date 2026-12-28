# Code mode của TeamAgent

Code mode cung cấp `search`, `describe` và `execute`, lấy ý tưởng từ cách khám phá và
thực thi của Cloudflare Code Mode. Đây là implementation Python cục bộ của harness,
không sử dụng Cloudflare Workers, không có cùng sandbox hay toàn bộ tính năng của Cloudflare.
Các tool khác của harness vẫn được cung cấp riêng.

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
- `tools.inspect_document(**kwargs)`: kết quả như tool `inspect_document`.
- `tools.verify_evidence(**kwargs)`: kết quả như tool `verify_evidence`.
- `tools.search_skill(name='table_manipulate')`: trả text hướng dẫn skill trong cùng
  lượt execute; tên khác báo lỗi. Model cũng có thể gọi tool `search_skill` riêng.

Ví dụ sau khi xác định nguồn và bảng, dùng một lượt `execute` để export và xử lý:

```python
import json
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as folder:
    output = str(Path(folder) / 'rows.json')
    tables = tools.inspect_html(path='/tmp/orders.html', section='tables')
    summary = tools.inspect_html(path='/tmp/orders.html', section='rows',
                                 table_index=tables['items'][0]['index'], output_path=output)
    with open(output, encoding='utf-8') as f:
        data = json.load(f)
    rows = data['items']
    assert len(rows) == data['total'] == summary['exported_count']
    print({'headers': [cell['text'] for cell in rows[0]['cells']], 'rows': len(rows) - 1})
```

Đọc skill `table_manipulate` để biết cách kiểm tra và xử lý dữ liệu; pandas là tùy chọn.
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

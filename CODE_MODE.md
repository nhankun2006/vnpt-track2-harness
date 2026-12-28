# Code mode của TeamAgent

`execute_code` nhận một trường `code` chứa Python, chạy trong container task qua
`environment.exec`, với tối đa 60 giây và không vượt deadline chung. Harness upload
runner và helper vào container bằng `environment.upload_file`. Không có dịch vụ ngoài
hay thay đổi CLI của BTC. Mỗi lần gọi chạy tiến trình Python mới; các biến không giữ
giữa các lần gọi, nhưng file do script tạo trong container vẫn tồn tại theo vòng đời task.

Các hàm có sẵn nhận tham số keyword tương ứng với tool gốc:

- `inspect_html(**kwargs)`: kết quả như tool `inspect_html`, bao gồm giới hạn preview.
- `inspect_document(**kwargs)`: kết quả như tool `inspect_document`.
- `verify_evidence(**kwargs)`: kết quả như tool `verify_evidence`.
- `table_rows(**kwargs)`: lấy toàn bộ dòng khớp của một bảng HTML tĩnh vào dictionary
  trong bộ nhớ Python, có `items`, `total`, `source` và `table_index`. Mỗi row có
  `cells`, mỗi cell có `text`, `header`, `links`, `rowspan`, `colspan`. Kết quả gồm
  cả header; không tự mở rộng ô gộp. Hàm dùng export JSON tạm trong container và xóa
  khi xong. Nhận `url` hoặc `path`, `table_index`, cùng `cookie_file`, `filter_text`,
  `filter_column` khi cần. Không nhận `section`, `output_path`, `offset` hay `count`.

Ví dụ code truyền vào `execute_code` sau khi đã xác định nguồn và cột thực tế:

```python
tables = inspect_html(path='/tmp/orders.html', section='tables')
data = table_rows(path='/tmp/orders.html', table_index=tables['items'][0]['index'])
rows = data['items']
headers = [cell['text'] for cell in rows[0]['cells']]
print({'headers': headers, 'rows': len(rows) - 1})
```

Có thể import Python standard library hoặc package đã cài, kể cả pandas nếu có. Chỉ
`print` thông tin cần thiết: stdout/stderr vẫn bị giới hạn như `run_shell`, còn biến
trung gian không đi vào context của model. Kiểm tra exit code, lỗi, headers, kiểu dữ
liệu, số dòng, điều kiện nghiệp vụ và output; đừng kết luận đúng chỉ vì code chạy xong.
Theo link để lấy các trang khác hoặc chi tiết đơn khi cần: `table_rows` không tự theo
phân trang website và không chạy JavaScript; giới hạn HTML đầu vào của helper vẫn áp dụng.

Đây là code do model sinh, có quyền thực thi trong container tương tự `run_shell`: nó
có thể đọc/ghi file, chạy lệnh và dùng mạng **theo quyền và chính sách mạng của task**.
Tool không tạo sandbox bảo mật thứ hai, không tự kiểm tra quy tắc nghiệp vụ và không
bảo đảm chặn thao tác trái yêu cầu. Không in cookie hay token, không truy cập nguồn bị
cấm; output vẫn qua credential guard và giới hạn độ dài của harness. Mục tiêu là giảm
các lượt model cần thiết để nối thao tác, không bảo đảm tránh 429 hoặc tăng điểm.

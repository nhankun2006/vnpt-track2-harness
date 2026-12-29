# VNPT AI Hackathon 2026 — Track 2

Thư mục `vnptai-track2-kit-public-100/kit` chứa CLI của BTC, 6 task ví dụ và baseline harness trong `team_agent/`.

## Chuẩn bị

- Python 3.12, `uv`, Docker Engine, Docker Compose và Buildx.
- Khôi phục `tasks/public/` từ bản kit public-100 gốc vào `vnptai-track2-kit-public-100/kit/tasks/public/`. Thư mục này không có trong Git vì dung lượng khoảng 56 MB. Giữ nguyên các tệp kit và task.
- Tạo `.env.team` trong thư mục kit theo README của BTC, với `VNPTAI_API_KEY`, `VNPTAI_BASE_URL` và `VNPTAI_MODELS`. Không commit key.

```bash
cd vnptai-track2-kit-public-100/kit
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .
source .venv/bin/activate
track2 doctor
```

## Chạy ví dụ và chấm

Từ gốc repository, vào thư mục kit và kích hoạt môi trường trước mỗi phiên làm việc:

```bash
cd vnptai-track2-kit-public-100/kit
source .venv/bin/activate
```

Chạy lời giải mẫu để kiểm tra hệ thống, sau đó so sánh agent có sẵn và agent của đội:

```bash
track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a oracle
track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a terminus-2
track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 --agent-import-path team_agent.agent:TeamAgent
```

Oracle dùng lời giải mẫu, kỳ vọng điểm 1.0 và giúp kiểm tra môi trường. Terminus-2 là agent baseline có sẵn của Harbor. Mỗi ví dụ có `tests/` để chấm kết quả; task public không có bộ chấm local. Lệnh batch và quy tắc nộp bài xem README gốc trong kit.

Baseline gọi model mặc định qua gateway, thực thi shell và xem ảnh trong container, ghi `trajectory.json` và thống kê token. Giới hạn hiện tại là 60 bước hoặc 540 giây. Đây là điểm khởi đầu chưa benchmark; chạy các ví dụ có bộ chấm để đo thực tế. Task GUI và các bài nhiều bước cần được đánh giá và cải thiện thêm. Các bài test mock chỉ xác minh vòng lặp, không thay thế điểm BTC.

Kiểm tra nhanh không cần Docker: `python -m unittest discover -s team_agent/tests`.

Hướng dẫn tool đọc HTML có cấu trúc và phân trang: [HTML_TOOL.md](docs/HTML_TOOL.md). Flow lập kế hoạch và thực thi: [AGENT_FLOW.md](docs/AGENT_FLOW.md). Các tài liệu khác nằm trong [docs/](docs/).

## Batch chính thức và đóng gói

Sau khi kiểm tra harness trên các ví dụ, khôi phục đầy đủ `tasks/public/` từ kit gốc và chạy từ thư mục kit:

```bash
track2 batch run --batch-id b0001 --agent-import-path team_agent.agent:TeamAgent -n 2
# Nếu batch bị gián đoạn, tiếp tục cùng batch:
track2 batch resume b0001
# Đóng gói kết quả batch để nộp:
track2 submit pack b0001
```

Mỗi batch dùng một mã mới và chạy một lượt cho mỗi task public. Không ghép các batch hoặc sửa task, `track2.json`, kết quả hay trajectory sau khi chạy. `resume` chỉ chạy lại các lượt đủ điều kiện theo quy định của BTC.

`submit pack` đóng gói **kết quả của batch đã chạy**, tạo `batch_b0001.zip` trong thư mục kit để nộp qua cổng BTC; đây không phải lệnh đóng gói mã nguồn harness thành một package Python. Công cụ kiểm tra key bị lộ trong job, lượt trùng và giới hạn 200 MB. Xem README gốc trong kit để biết đầy đủ điều kiện và quy tắc nộp.

## Xem trajectory qua các lần retry

Skill `track2-trajectory-viewer` chạy độc lập, lưu bản sao trajectory quan sát được ngoài thư mục job và mở Harbor View tại `http://127.0.0.1:8765`. Cần cài Harbor trong `.venv` của kit; có thể chỉ đường dẫn khác bằng `--harbor`. Chạy từ gốc repo trước khi chạy task:

```bash
python3 .agents/skills/track2-trajectory-viewer/scripts/viewer.py -- track2 run <các đối số>
```

Có thể bỏ phần `-- track2 ...` để theo dõi một lệnh chạy ở terminal khác; dùng `--port` nếu cổng 8765 đã được dùng. Viewer tiếp tục chạy sau khi lệnh kết thúc; nhấn Ctrl-C để dừng. Nếu lệnh con còn chạy, Ctrl-C cũng kết thúc lệnh đó.

Archive mặc định nằm ở `.trajectory-archive/` và không được đưa vào Git. Viewer dùng sự kiện inotify trên Linux để cập nhật một file cho mỗi attempt quan sát được, kể cả khi attempt kết thúc hoặc gặp 429; viewer không sửa job gốc. Bản sao ATIF được trình bày trong Harbor như các trial giả lập, không có điểm hay kết quả chấm. Với agent không tạo file attempt riêng, viewer dùng một ID dự phòng cho mỗi vòng đời trial quan sát được. Các trajectory không phải ATIF vẫn được lưu nhưng không hiển thị trong Harbor.

Khởi động viewer trước `track2`. Nếu file bị xóa trước khi sự kiện được đọc hoặc hàng đợi sự kiện bị tràn thì vẫn có thể mất dữ liệu; viewer không khôi phục được trajectory đã mất trước đó. Archive có thể chứa dữ liệu nhạy cảm, cần kiểm tra trước khi chia sẻ. Xem [skill](.agents/skills/track2-trajectory-viewer/SKILL.md) để biết thêm cách dùng.

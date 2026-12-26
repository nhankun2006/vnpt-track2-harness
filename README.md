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

```bash
track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a oracle
track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a terminus-2
track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 --agent-import-path team_agent.agent:TeamAgent
```

Oracle dùng lời giải mẫu, kỳ vọng điểm 1.0 và giúp kiểm tra môi trường. Terminus-2 là agent baseline có sẵn của Harbor. Mỗi ví dụ có `tests/` để chấm kết quả; task public không có bộ chấm local. Lệnh batch và quy tắc nộp bài xem README gốc trong kit.

Baseline gọi model mặc định qua gateway, thực thi shell và xem ảnh trong container, ghi `trajectory.json` và thống kê token. Giới hạn hiện tại là 60 bước hoặc 540 giây. Đây là điểm khởi đầu chưa benchmark; chạy các ví dụ có bộ chấm để đo thực tế. Task GUI và các bài nhiều bước cần được đánh giá và cải thiện thêm. Các bài test mock chỉ xác minh vòng lặp, không thay thế điểm BTC.

Kiểm tra nhanh không cần Docker: `python -m unittest discover -s team_agent/tests`.

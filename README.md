# VNPT AI Hackathon 2026 — Track 2

Thư mục `vnptai-track2-kit-public-100/kit` chứa CLI của BTC và 6 task ví dụ. `team_agent/` là nơi phát triển harness của đội; hiện chưa có agent giải bài.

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
```

Oracle dùng lời giải mẫu, kỳ vọng điểm 1.0 và giúp kiểm tra môi trường. Terminus-2 là agent baseline có sẵn của Harbor. Mỗi ví dụ có `tests/` để chấm kết quả; task public không có bộ chấm local. Lệnh batch và quy tắc nộp bài xem README gốc trong kit.

Harness riêng cần kế thừa `BaseAgent`, triển khai `setup` và `run`, dùng gateway VNPT, thao tác qua môi trường Harbor và ghi `trajectory.json`. Sau khi cài đặt harness, chạy từ thư mục kit bằng `track2 run ... --agent-import-path team_agent.agent:TeamAgent`.

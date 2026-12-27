# Điều phối cooldown khi gọi LLM

`TeamAgent` điều phối các request dùng cùng endpoint và API key giữa các worker trên cùng máy. Mục tiêu là giảm số lỗi HTTP 429 khi chạy task song song; cơ chế này không đảm bảo tránh hoàn toàn rate limit.

## Cách hoạt động

- Các request bắt đầu cách nhau ít nhất 2 giây. Worker chia sẻ thời điểm được gọi tiếp theo qua file có khóa `flock` trong thư mục tạm `vnpt-team-agent-cooldowns`. Tên file là hash của endpoint và API key; API key không được ghi dưới dạng rõ.
- Khi nhận 429, worker cập nhật cooldown chung và thử lại tối đa 3 lần. Thời gian chờ là giá trị lớn hơn giữa header `retry-after-ms`/`Retry-After` và exponential backoff có jitter.
- Mọi thời gian chờ nằm trong deadline chung của task. Nếu không còn đủ thời gian hoặc hết lượt retry, lỗi 429 được chuyển cho Harbor. Các lỗi khác cũng được chuyển tiếp; SDK không tự retry.
- Mỗi bước model trong `agent/trajectory.json` ghi các lần gặp 429 trong `rate_limits`, gồm số lần thử, header và thời gian cooldown. `duration_ms` gồm cả thời gian chờ và thử lại.

Các hằng số `LLM_REQUEST_INTERVAL`, `LLM_RATE_LIMIT_RETRIES` và `LLM_BACKOFF_BASE` nằm trong `vnptai-track2-kit-public-100/kit/team_agent/agent.py`. Điều chỉnh chúng theo giới hạn thực tế và thời gian cho phép của task. Khoảng cách request được áp dụng theo endpoint và key, không giới hạn token/phút.

Cơ chế dựa trên file khóa cục bộ và cần các worker truy cập cùng thư mục tạm. Nó không phối hợp với máy khác hoặc ứng dụng không dùng bộ điều phối này. Đồng hồ hệ thống cũng ảnh hưởng tới thời điểm cooldown được chia sẻ.

## Kiểm tra

Từ thư mục `vnptai-track2-kit-public-100/kit`:

```bash
.venv/bin/python -m unittest discover -s team_agent/tests -v
```

Các test mô phỏng 429, retry, cooldown giữa worker và deadline; chúng không thay thế việc chạy task thật để đo tỉ lệ 429 và ảnh hưởng tới thời gian hoàn thành.

# Điều phối thời điểm gọi LLM

Mỗi `TeamAgent` giữ thời điểm được gọi tiếp theo trong bộ nhớ của agent đó. Các request của cùng agent bắt đầu cách nhau ít nhất 8 giây; không tạo file khóa hoặc trạng thái cooldown trên host. Các tiến trình hoặc agent khác không chia sẻ trạng thái này, vì vậy có thể vẫn gặp HTTP 429 khi chạy đồng thời. Giảm số lượt song song bằng `-n 1` nếu cần.

Khi gateway trả 429, agent ghi thông tin giới hạn vào trajectory và chuyển lỗi ra ngoài, không tự retry request. SDK cũng được cấu hình không retry. CLI `track2` của BTC vẫn có thể chạy lại trial tối đa hai lần đối với lỗi gateway đủ điều kiện. Không sửa CLI hoặc cấu hình chuẩn của BTC để thay đổi cơ chế này.

`LLM_REQUEST_INTERVAL`, `LLM_RATE_LIMIT_RETRIES` và `LLM_BACKOFF_BASE` nằm trong `vnptai-track2-kit-public-100/kit/team_agent/agent.py`; `LLM_RATE_LIMIT_RETRIES` hiện bằng 0. Thời gian chờ nằm trong deadline của task. Test mock không thay thế việc chạy task thật để đo tỉ lệ 429.

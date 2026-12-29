# Điều phối request LLM

Mỗi attempt dùng một bộ đếm trong RAM cho agent chính, Advisor và retry. Các giá trị
trong `team_agent/agent.py` là mức thử nghiệm dựa trên log D1. Gateway chưa công bố
quota qua các response 429 đã quan sát. Không có bộ đếm chung giữa các attempt hay worker.

- `LLM_REQUEST_INTERVAL = 12` giây ban đầu, sau đó giãn cách theo 60 / RPM.
- `LLM_RPM = 5` lần gửi ban đầu trong cửa sổ trượt 60 giây, kể cả request bị từ chối.
- `LLM_TPM = 60000` token ban đầu trong cùng cửa sổ. Trước khi gửi, ước lượng prompt từ
  kích thước UTF-8 của request, khoảng 3 byte/token, cộng dự phòng cho ảnh và
  `max_tokens`. Khi có usage, thay dự toán bằng input + output thực tế. Mỗi 429
  không có usage tính 0 token. Nếu một request tự nó vượt ngân sách, chờ cửa sổ
  trống rồi gửi riêng. Đây là điều tiết theo ước lượng, có thể vượt quota thực.

Chỉ gửi khi đủ cả ba điều kiện và hết cooldown. Trajectory ghi `request_budget`
ở mỗi lần kiểm tra với số request và token trước đó, dự toán mới và thời gian
cần chờ. Một lần gửi có thể có nhiều lần kiểm tra.

## Điều chỉnh tự động

Sau mỗi 60 giây có phản hồi thành công, chỉ tăng ngân sách đã gây chờ.
RPM tăng 1 đến tối đa 15, TPM tăng 15.000 đến tối đa 150.000.
Khi gặp 429, giảm cả hai còn 60%, tối thiểu 3 RPM và 40.000 TPM.
Chờ ít nhất 60 giây và hết cooldown trước khi tăng lại. Các mức này là
tham số thử nghiệm. Cửa sổ chỉ lưu thời điểm và chi phí, không cắt hội thoại.

Agent dành 2.048 token cho kế hoạch và 4.096 cho các lượt thực thi.
Khi bị cắt, bỏ cả nhóm lệnh chưa hoàn chỉnh, nhắc viết ngắn và cho phép
tăng gấp đôi nếu còn đủ chỗ theo ước lượng. Dừng sau 3 lượt bị cắt liên tiếp.
Trong 120 giây cuối, ưu tiên ghi và kiểm tra kết quả, bỏ qua Advisor và
không tăng giới hạn đầu ra. Trajectory ghi thêm max_tokens, rpm và tpm.

## Khi gateway trả 429

Ưu tiên `retry-after-ms` hoặc `Retry-After`. Nếu thiếu, chờ sang phút kế tiếp
theo HTTP `Date` của gateway cộng 1–2 giây. Dùng đồng hồ local khi không đọc được
`Date`. Luôn giữ mức backoff tối thiểu 5 rồi 10 giây cộng jitter. Ví dụ bị chặn
lúc 11h10m39s thì chờ khoảng 22–23 giây hoặc lâu hơn nếu cửa sổ RPM/TPM còn đầy.

Agent chính retry cùng request tối đa 2 lần nếu deadline cho phép. Advisor không
retry nhưng vẫn cập nhật cooldown chung. SDK tắt retry. Khi hết lượt hoặc thiếu
thời gian chờ, harness trả lỗi cho Harbor. CLI `track2` vẫn có thể chạy lại trial
tối đa hai lần với lỗi gateway đủ điều kiện. Không thay đổi cấu hình CLI của BTC.

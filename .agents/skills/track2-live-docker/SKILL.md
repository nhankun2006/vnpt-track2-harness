---
name: track2-live-docker
description: Run and debug VNPT Track 2 tasks D1–D6 in live Docker containers with Harbor and TeamAgent. Use for live trials, batch tests, Docker daemon is not running, Docker socket permission denied, sudo password blockers, or inspecting a running task in this repository.
---

# Chạy task Track 2 trên Docker

Từ bất kỳ thư mục nào trong repo, đặt biến sau trong mỗi shell mới. Helper tự chuyển vào `vnptai-track2-kit-public-100/kit` và dùng môi trường của kit.

```bash
live="$(git rev-parse --show-toplevel)/.agents/skills/track2-live-docker/scripts/live.py"
"$live" check
```

## Phân biệt lỗi quyền với lỗi daemon

Helper kiểm tra Docker Server bằng `docker info`. Nếu socket cục bộ báo từ chối quyền và tài khoản đã được cấp nhóm Docker nhưng shell chưa nhận nhóm, helper thử lại bằng `sg docker`. Khi thành công, nó chạy **toàn bộ lệnh Track 2** trong nhóm đó để Harbor và Compose kế thừa quyền. Chỉ chạy `sg docker -c 'docker ps'` một lần sẽ không thay đổi nhóm của shell cha.

Nếu kiểm tra thất bại, giữ nguyên thông báo lỗi và đối chiếu bằng các lệnh sau.

```bash
id
getent group docker
ls -l /var/run/docker.sock
docker context show
docker context inspect --format '{{.Endpoints.docker.Host}}'
systemctl is-active docker
```

- Trên Linux, nếu user có trong `getent group docker` nhưng thiếu trong `id`, thử `sg docker -c 'docker info --format "{{.ServerVersion}}"'`. Đây là trường hợp đã gặp trên máy của đội.
- Nếu socket không tồn tại hoặc kết nối bị từ chối, kiểm tra `DOCKER_HOST`, context và dịch vụ tương ứng. Với Docker rootless, kiểm tra `systemctl --user is-active docker`. Trạng thái systemd của máy chủ không phản ánh mọi context.
- Nếu user chưa có quyền, báo rõ endpoint và quyền còn thiếu. Không tự đổi quyền socket, thêm user vào nhóm, yêu cầu mật khẩu hay restart daemon dùng chung. Nếu Docker thực sự chưa truy cập được, tiếp tục các test offline và ghi rõ phần live chưa chạy.

## Chạy trial thật

Kiểm tra `.venv/bin/track2`, `.env.team`, thư mục task và gói runtime trong kit. Không in khóa hoặc cookie. Khi thiếu gói đúng phiên bản của `task-requirements.txt`, chạy `.venv/bin/python build_runtime.py` từ kit. Nếu chạy trong worktree mới, kiểm tra đường dẫn môi trường và dữ liệu public của worktree đó. Helper giữ `PYTHONPATH` và ưu tiên mã kit hiện tại.

Chọn lệnh phù hợp với phạm vi người dùng yêu cầu. Mặc định `run` sử dụng `team_agent.agent:TeamAgent`. Ba lệnh dưới đây lần lượt chạy một bài, một nhóm và một bài mẫu có bộ chấm.

```bash
"$live" run -p tasks/public/d4.tra-danh-sach.s0102 -n 1
"$live" run -p tasks/public -i 'd4.*' -n 2 --job-name "d4-$(date +%s)"
"$live" run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a oracle
```

Nếu cần test đúng các bài còn lại, truyền nhiều `-i 'tên-task'` vào cùng lệnh. Giữ dấu nháy quanh glob. Có thể giảm `-n` khi thiếu RAM hoặc Docker hết subnet. Không xóa container, volume hoặc network của job khác. Khi tiến trình còn chạy, theo dõi đến lúc kết thúc trước khi kết luận.

## Kiểm tra container và kết quả

Trong shell khác, đặt lại biến `live`. Đối chiếu tên trial trong `jobs/<job>/` với tên container, gồm cả hậu tố ngẫu nhiên. Chỉ kiểm tra container main của trial đang debug. Sau lệnh đầu, đặt biến `main` thành tên container chính xác từ danh sách.

```bash
"$live" docker ps --format '{{.Names}} {{.Status}}'
"$live" docker exec "$main" ls -la /app/output
```

Để Harbor quản lý vòng đời task. Không can thiệp vào bài đang chấm, đọc seed hay truy cập backend nội bộ. Bài GUI dùng screenshot và action API theo đề.

Sau khi chạy, kiểm tra `result.json` của job và từng trial, `exception.txt` nếu có, `agent/trajectory.json`, `artifacts/app/output/` và `artifacts/out/db_diff.jsonl` nếu task có ghi nghiệp vụ. Mã thoát CLI thành công vẫn có thể đi kèm trial lỗi. So với `pseudo_ground_truth/` ngoại tuyến sau khi chạy. Tách thời gian `agent_execution` khỏi toàn bộ trial và phân biệt kết quả đối chiếu local với điểm BTC.

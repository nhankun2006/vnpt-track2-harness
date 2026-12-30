# Harness của đội

`agent.py` chứa baseline `TeamAgent`: model/tool loop với shell và ảnh, giới hạn thời gian, ghi trajectory và usage. Chạy các task ví dụ với bộ chấm BTC để đo hiệu quả thực tế; chưa có kết quả hợp lệ cho toàn bộ 6 task. GUI hiện dựa vào việc model dùng shell để gọi desktop API và xem ảnh, cần đánh giá thêm.

## Chuẩn bị thư viện offline

Từ thư mục `kit/`, chạy một lần trên Linux x86-64 với Python 3.12 và uv. Chạy lại sau khi đổi `task-requirements.txt`.

```bash
.venv/bin/python build_runtime.py
.venv/bin/track2 run -p tasks/examples --agent-import-path team_agent.agent:TeamAgent -n 1
```

Gói nén trong `.task-runtime/` chỉ dùng ở máy local và được Git bỏ qua. Khi clone mới cần tạo lại. Thiếu gói đúng phiên bản thì agent vẫn dùng các thư viện đã có trong task. Kiểm tra `steps[0].extra.runtime.bundled` và `imports` trong trajectory. Agent upload helper và dependency một lần trong setup. Không cài package qua mạng khi giải bài.

Để dựng image harness, dùng `docker build --platform linux/amd64 -t track2-harness:local .` từ `kit/`. Docker tự tạo gói dependency từ file khóa phiên bản và chỉ copy mã harness với các file cần thiết. Không đưa file môi trường hoặc dữ liệu task vào image. Khi chuẩn bị ZIP nộp, kèm cả build_runtime.py, task-requirements.txt và Dockerfile.dockerignore cùng các file BTC yêu cầu.

## Điều phối 37 dạng public trên nhánh oracle

`oracle_routes.py` khai báo mỗi dạng một lần trong `ROUTES`. Hàm `identify` chỉ đọc nội dung đề, chuẩn hóa Unicode, hoa thường và khoảng trắng. Khi đúng một dạng khớp, agent thêm hướng giải cho dạng đó và ghi `steps[0].extra.oracle_family`. Nếu thiếu dấu hiệu hoặc nhiều dạng cùng khớp, agent dùng luồng mặc định.

Các dạng chưa có solver dùng model cùng hướng giải riêng. Khi triển khai solver cho một dạng, dùng `route.family` trong `TeamAgent.run` để gọi module tương ứng. Đọc tham số từ đề và dữ liệu trong môi trường, kiểm tra kết quả sau thao tác. Nếu đã ghi dữ liệu thì đối chiếu trạng thái trước khi thử lại để tránh ghi trùng.

Chạy `.venv/bin/python -m unittest team_agent.tests.test_oracle_routes` từ kit. Khi có bộ public, test đối chiếu cả 100 đề và các bản biến đổi với tên dạng trong thư mục. Tên thư mục chỉ dùng trong test. Bài kiểm tra này đo nhận diện, chưa đo độ chính xác của lời giải.

## D3 xử lý tài liệu theo lô

Trong `run()`, khi đã nạp đủ thư viện offline, agent dùng `d3_batches.py` cho khôi phục sao lưu, phân tích nhật ký, rà soát dữ liệu cá nhân và sửa cấu hình. Nhánh dọn thư mục tiếp tục dùng vòng lặp thông thường.

1. `prepare` lưu hash nguồn, đọc văn bản và ghép ảnh đánh số vào thư mục tạm của Code Mode. Mỗi chỉ số gắn với đường dẫn tương đối của một tệp.
2. Agent đọc skill và trích dữ kiện từng lô ở `temperature=0`. Khi cấu trúc không hợp lệ, agent yêu cầu đọc lại đúng lô đó, tối đa hai lần nữa. Kết quả được chuyển dưới dạng JSON.
3. `finish` áp dụng quyền theo ngày, kiểm tra chuỗi sao lưu, tổng hợp log theo UTC+7, phân loại tệp hoặc áp dụng phiếu theo phạm vi được duyệt. Agent kiểm tra cấu trúc kết quả và hash nguồn trước khi sao chép từ thư mục tạm sang output. Thư mục đích rỗng do kit tạo sẵn được giữ lại.

Khi đọc lại cùng dữ kiện, Python có thể tái tạo đầu ra mà không gọi model. Khi đọc ảnh mới, model vẫn có thể nhận sai dấu hoặc nội dung. Kiểm tra cấu trúc không thay thế điểm BTC. Xem [thông báo của BTC](../../../docs/BTC_GROUND_TRUTH.md) về dữ liệu và giới hạn thời gian.

## D1 kiến trúc Agentic Harness 4 lớp

Bốn nhóm D1 (`d1.cap-nhat-gia-hang-loat`, `d1.dieu-chinh-ton-kho`, `d1.nhap-kho-theo-giao-hang`, `d1.duyet-phieu-chi-gui`) đã được chuyển sang kiến trúc 4 lớp giống D3 thay cho các solver oracle cứng cũ:

1. **System Prompt cô lập**: `_d1_system_guidance(family)` trong `agent.py` chỉ chèn cho 4 dạng D1 (phân biệt chế độ Web ERP dùng `/app/.session` và Desktop GUI dùng `/app/.gui_token`).
2. **4 Skill chuyên biệt**: `d1_cap_nhat_gia_hang_loat`, `d1_dieu_chinh_ton_kho`, `d1_nhap_kho_theo_giao_hang`, `d1_duyet_phieu_chi_gui` dưới `team_agent/skills/`, load qua `search_skill` hoặc `tools.search_skill`.
3. **Reusable Toolkit (`team_agent/d1_tools.py`)**: Top-level stdlib, lazy-import `requests`/`bs4`/`pypdf`/`PIL`. Gồm `ErpClient` tự xử lý trang xác nhận 2 bước (`xac_nhan=1`, khắc phục #51), crop/zoom ảnh chứng từ + `clean_count_rows` (#52) + `normalize_delivery_notes` (#53), `GuiClient` có so sánh ảnh màn hình + lưới tọa độ + PDF-open gate + repetition/no-progress guard (#50), và `validate_d1_output`. Không có hàm `solve()`.
4. **LLM Orchestration**: Vòng lặp agent chuẩn thực hiện `Read-All → Compute & Cross-Check → Write Once → Verify Post-State → Write & Validate answer.json`.

Chạy `.venv/bin/python -m unittest team_agent.tests.test_d1_tools team_agent.tests.test_d1_agentic` để kiểm thử offline (gồm mock server `/quan-ly` và desktop GUI). Cần benchmark riêng trên model thật để đo độ chính xác và số step.

## D4 phiếu thu và hóa đơn ảnh

Sau khi nhận diện đề, `oracle_receipts.py` dùng một lệnh Code Mode để liệt kê ảnh và chuẩn bị bản phóng to trong thư mục tạm. Agent gửi tối đa 12 ảnh có đánh số trong một lượt. Khi thiếu ảnh, mã trùng mâu thuẫn hoặc sai số cửa hàng, agent quay về luồng mặc định. Lệnh thứ hai ghi CSV hoặc XLSX vào file tạm, đọc lại và chỉ thay file đích sau khi đối chiếu.

Với phiếu thu, Pillow phóng to vùng viết tay trên mẫu ngang. Nếu cấu hình có `v-flash` khác model chính, agent dùng thêm một lượt đọc độc lập tên người nộp trên chính lô ảnh đó. Chỉ nhận thay đổi cho một âm tiết ở giữa tên khi hai chữ đầu khớp, độ dài chênh tối đa một ký tự và lần đọc sau nhận ra thêm dấu. Đây là cách xử lý gần đúng, vẫn có thể nhầm tên. Nếu không đọc được cả lô, agent thử lại trên bản gốc. Khi số và chữ lệch nhau, agent đọc riêng dòng chữ trên bản đã che số của mẫu ngang, ưu tiên `v-pro` nếu có trong `VNPTAI_MODELS`. Python đổi chữ sang đồng và gộp theo số phiếu. Với hóa đơn bán lẻ, agent giữ riêng các tên gần giống, không suy ngược tổng bị mờ từ tiền thừa và chỉ đánh dấu các tổng bị ảnh hưởng. XLSX cần `openpyxl`.

## D4 đọc báo cáo, hợp đồng và hóa đơn trong Xem chứng từ

Agent kiểm tra đề và bố cục màn hình 1280×800 trước khi dùng chuột lật trang. `document_viewer.py` cuộn từng trang, ghép các phần trùng nhau bằng Pillow và dừng khi chỉ báo trang không đổi. Một lượt model chép dữ liệu của cả lô. Python kiểm tra các khoản trên báo cáo, phân biệt lương thử việc ban đầu với lương gia hạn hoặc chọn đúng hóa đơn theo tên cửa hàng.

Agent chỉ nhập sau khi xác thực dữ liệu. Từng ô được đọc lại trước và sau khi bấm lưu, đồng thời kiểm tra thông báo lưu thành công. Nếu thiếu bằng chứng trước khi nhập, agent quay về luồng mặc định. Sau khi bắt đầu nhập, lỗi xác nhận sẽ dừng lượt chạy để tránh ghi đè hoặc lưu lần nữa.

## D5 xếp lịch phỏng vấn

Với đề có hộp thư tuyển dụng, quy chế PDF, lịch XLSX và thông báo PNG, agent dùng một lượt model đọc ảnh rồi gọi `oracle_interviews.run` qua Code Mode. Cần gói offline ở trên cho `openpyxl`, `pypdf`, `requests` và `bs4`. Solver xác thực thư, tối ưu lịch theo quy chế, ghi hai tệp JSON và đối chiếu thư đã gửi sau mỗi lần POST. Nếu hộp thư có phản hồi mâu thuẫn, solver dừng để tránh gửi trùng.

Test `test_oracle_interviews.py` dùng tệp example, hộp thư giả lập và dữ liệu ảnh được chép sẵn trong test. Cần chạy benchmark riêng để kiểm tra khả năng đọc ảnh của model và giao diện mail của BTC.

## Trajectory

Các lượt chạy mới ghi `agent/trajectory.json` theo ATIF để Harbor View đọc trực tiếp. Nội dung mỗi response nằm trong `message` (tool call trong `tool_calls`), response ID nằm trong `steps[].extra.response_id`. Thời gian và thông tin chẩn đoán nằm trong `extra`; usage của model nằm trong `metrics`. Advisor được hiển thị như bước riêng và giữ response ID cùng nội dung gốc trong `extra`. Khi gọi model thất bại, trường `error` ghi loại lỗi, mã HTTP và `retry_after` nếu có; lỗi vẫn được chuyển cho Harbor xử lý. Trajectory của những lượt chạy cũ không có các trường mới này.

Mỗi response model thành công được lưu thêm tại `extra.gateway_response`: toàn bộ
trường có trong đối tượng response của SDK, kể cả `choices`, `finish_reason`, `content`
rỗng và các trường bổ sung của gateway. Đây là JSON do SDK parse, không phải bản sao
byte HTTP; lỗi HTTP vẫn nằm trong `error.response`. Snapshot chỉ dùng để chẩn đoán,
không được đưa trở lại context của model. Credential đã biết được che trước khi ghi;
giá trị nhạy cảm không được guard nhận diện vẫn có thể xuất hiện, nên bảo vệ trajectory
và kiểm tra trước khi chia sẻ. Lưu response đầy đủ cũng làm log lớn hơn.

Mỗi attempt còn có một file ATIF riêng trong `agent/attempts/`, tên gồm thời điểm UTC và UUID ngẫu nhiên 32 ký tự để tránh trùng. Harbor xóa toàn bộ thư mục trial trước khi retry, kể cả các file có tên riêng; agent giữ snapshot đã che credential trong bộ nhớ tiến trình và khôi phục các file attempt trước vào `self.logs_dir` ngay khi setup attempt tiếp theo. `trajectory.json` vẫn là attempt hiện tại để Harbor View đọc. Các bản cũ chỉ được khôi phục khi retry trong cùng tiến trình và setup của agent tiếp theo thực sự chạy; nếu tiến trình kết thúc hoặc retry dừng trước setup, snapshot trong bộ nhớ sẽ mất. Quy định kit chỉ cho harness ghi log trong `self.logs_dir`, nên không thể bảo đảm lưu qua việc Harbor xóa thư mục và tiến trình kết thúc bằng cách ghi thêm bản trên host. Không sửa job sau khi chạy.

Agent chính, Advisor và retry dùng chung AIMD, khởi điểm cách 12 giây với ngân sách 5 RPM và 60.000 TPM trong mỗi attempt. Khi bị 429 mà thiếu `Retry-After`, đợi qua đầu phút theo giờ gateway. Xem [điều phối request](../../../docs/LLM_COOLDOWN.md).

Mỗi response 429 được ghi tại `rate_limits[].response`, gồm status, body tối đa 4.096 ký tự, cờ cắt ngắn và các header chẩn đoán được chọn (rate limit, retry, request ID, content type, date). HTTP error cuối cùng cũng được ghi tại `error.response`, kể cả khi lỗi xảy ra ở advisor. Các trường này chỉ ghi vào trajectory, không thêm vào hội thoại gửi model. API key và các chuỗi credential phổ biến được che; header nhạy cảm không nằm trong danh sách được lưu. Đây không phải bản sao đầy đủ mọi header hay body dài.

Khi lịch sử vượt 120.000 ký tự ước lượng, agent nén kết quả tool cũ và giữ nguyên 5 lượt gọi tool gần nhất. Kết quả shell ngắn được giữ nguyên; kết quả dài giữ phần đầu và cuối (tối đa 4.000 ký tự, hoặc 8.000 nếu exit code khác 0). Ảnh cũ được thay bằng thông báo, còn nội dung model và yêu cầu gốc được giữ lại. Đây là ngưỡng kích hoạt mềm, không bảo đảm giới hạn token hoặc tổng kích thước sau nén; dữ liệu quan trọng ở giữa output dài vẫn có thể bị mất. Trajectory tiếp tục ghi kết quả tool trước khi nén.

Advisor đối chiếu kết quả tool với yêu cầu gốc, chỉ ra bằng chứng thiếu hoặc mâu thuẫn và đề xuất cách kiểm tra hoặc sửa lỗi. Agent chính quyết định khi nào hoàn tất và có thể gọi `verify_evidence` để kiểm tra từng điều kiện. Xem [flow của agent](../../../docs/AGENT_FLOW.md).

Advisor nhận task gốc và kết quả tool gần đây, không lấy plan/goal do agent lập làm đề bài.
Nó chạy khi tool báo lỗi, `verify_evidence` báo check không đạt, hai lượt liên tiếp gọi
cùng tool với cùng tham số, hoặc agent bắt đầu xử lý bảng/CSV/XLSX/JSON mà chưa tìm
đọc skill xử lý bảng thành công. Khi trigger là `table_discovery`, harness gọi `search_skill`
trước request tư vấn và chia sẻ kết quả đọc thành công với agent chính. Skill yêu cầu
đọc JSON, tạo DataFrame, query và tải các chi tiết cần thiết trong cùng một `execute`.
Mỗi attempt có tối đa 2 lượt tư vấn cách nhau ít nhất 3 lượt agent. Với trigger khác,
advisor có thể gọi tool thật và cần thêm một request để phân tích kết quả. Nếu model
viết lời gọi giả cho `table_manipulate`, harness bỏ lời gọi đó và đọc skill cố định
nếu chưa đọc. Nếu gặp bảng khi hết lượt tư vấn hoặc chưa đủ khoảng cách giữa
các lượt, harness vẫn đọc skill và đánh dấu `guidance_only` mà không gọi thêm LLM.
Lỗi Advisor được ghi log. Khi gặp 429, Advisor chia sẻ cooldown với agent chính.
Nội dung tư vấn là lời khuyên do model sinh, có thể sai và không bảo đảm agent thực hiện. Trajectory
hiển thị riêng bước `Advisor` cùng trigger, usage, response hoặc lỗi.

Tool `read_file` đọc theo trang PDF, dòng XLSX/text hoặc đoạn DOCX, tối đa 6.000 ký tự mỗi lần; dùng `next_char_offset` để đọc tiếp phần bị cắt. Với PDF, `total_pages` là tổng số trang và `next_page_offset` chỉ trang tiếp theo (bắt đầu từ 0); `truncated` chỉ nói về trang hiện tại. `next_pages_preview` cung cấp hai câu đầu ước lượng của các trang sau, giúp chọn trang liên quan; đọc trang đầy đủ trước khi kết luận. Nếu danh sách preview quá dài, dùng `next_preview_offset` làm `preview_offset` với cùng `offset` để xem tiếp; một preview dài quá 2.500 ký tự có cờ `truncated`. Phân tách câu dựa trên dấu câu nên có thể chưa chính xác với chữ viết tắt hay bố cục phức tạp. Tool dùng `pdfinfo` và `pdftotext`; nếu không lấy được số trang, tool báo lỗi. PDF scan cần render và xem ảnh; trang không trích được text có warning. XLSX dùng thư viện chuẩn, mặc định đọc giá trị cache, không tự tính lại công thức, và trả giá trị thô (ngày có thể là số serial). Các thao tác ghi file vẫn dùng `run_shell`.

Tool `verify_evidence` cung cấp ba loại check đọc-only: `file` kiểm tra tồn tại, không rỗng và cấu trúc JSON/CSV hoặc định dạng tài liệu; `web` kiểm tra HTTP GET, status và text tùy chọn; `data` tính tổng một cột CSV bằng decimal và so với giá trị được chỉ định. Model phải cung cấp tiêu chí và nguồn phù hợp; một check đạt không xác nhận nội dung hoặc nghiệp vụ đúng. Không sử dụng test ẩn hay gold. Các helper chạy bên trong task container qua `environment.upload_file` và `environment.exec`.

`upload_file` chuyển file helper/skill của harness từ host vào container để chạy hoặc đọc tại đó. `download_file` chuyển file được task cho phép từ container về host: `view_image` và credential guard hiện lưu bản tạm trong `self.logs_dir`, đọc vào bộ nhớ rồi xóa. Không dùng các API này để lấy dữ liệu tùy ý trên host hoặc chuyển file nhạy cảm vào output. README BTC nêu API cho phép và cấm đọc file trên máy; việc đọc lại bản tạm tải xuống trong `self.logs_dir` cần BTC xác nhận nếu hiểu quy định theo nghĩa nghiêm ngặt. Nội dung ảnh được gửi cho model; credential được giữ để che output, không cố ý gửi cho model hay ghi trajectory.


Tool `inspect_html` đọc HTML tĩnh có cấu trúc và giới hạn output; xem [hướng dẫn](../../../docs/HTML_TOOL.md).

Code mode có `search` dùng BM25 để tìm tool, Python API và skill; `describe` trả schema, kiểu kết quả và ví dụ cho capability tìm được. `execute` chạy Python trong container task và nạp module `tools` hỗ trợ `import tools`, gồm `batch_html`, `checkpoint`, `restore`, `inspect_html`, `extract_snapshot`, `read_file`, `verify_evidence` và `search_skill`. Dữ liệu trung gian ở lại trong tiến trình Python; chỉ stdout/stderr giới hạn được đưa về model. Có thể export các dòng qua `inspect_html` rồi xử lý JSON trong cùng lượt `execute`; phải tự theo phân trang web. Code có quyền như `run_shell` trong môi trường task, không phải sandbox bổ sung. Xem [CODE_MODE.md](../../../docs/CODE_MODE.md) để biết API, ví dụ và giới hạn.

Khi xử lý dữ liệu bảng, agent được hướng dẫn tìm và đọc [skill](skills/table_manipulate/SKILL.md) qua `search_skill`. Skill ưu tiên chuyển JSON đầy đủ thành pandas DataFrame rồi lọc, join và tổng hợp trong code mode; khi pandas không khả dụng, agent dùng thư viện chuẩn. Agent vẫn cần kiểm tra phân trang, tính đầy đủ và các quy tắc nghiệp vụ. Khi nhận diện bảng, harness tự đọc skill nếu agent chưa đọc thành công.

Với job cũ được tạo trước khi agent ghi ATIF, tạo bản sao trajectory để xem trong Harbor View (không sửa thư mục job gốc):

```bash
.venv/bin/python team_agent/view_trajectory.py jobs/<ten-job>
.venv/bin/harbor view harbor-view-copy --port 8081
```

Mở job trên `http://127.0.0.1:8081`. Công cụ không tự theo dõi các job mới: chạy lại lệnh chuyển với tên job mới sau khi job hoàn tất. Để tránh ghi đè, công cụ sẽ báo lỗi nếu bản sao của job đã tồn tại. Advisor được hiển thị thành các bước riêng trong bản sao; dữ liệu đầy đủ vẫn nằm trong trajectory gốc. Metadata trong bản sao có thể vẫn trỏ tới đường dẫn job gốc.

## Chạy test từ thư mục kit

Sau khi cài kit, cài các thư viện của task vào môi trường test bằng `uv` để chạy cả test bảng và D5.
Container của từng task có môi trường Python riêng.

```bash
uv pip install --python .venv/bin/python -r team_agent/tests/requirements.txt
.venv/bin/python -m unittest discover -s team_agent/tests
```

## D6 · Quyết định theo quy chế

Chuẩn bị gói thư viện bằng `.venv/bin/python build_runtime.py` trước khi chạy. Nếu thiếu thư viện cần thiết, agent đi theo vòng lặp thông thường.

- `d6_web.py` dùng cookie phiên, đọc PDF và lấy dữ liệu qua giao diện mà đề chỉ định. Với công tác phí, agent quét các trang, lọc phòng và trạng thái, tính ngày hết hạn, tra quyết định cử đi nếu có, đối chiếu chứng từ với định mức rồi mới ghi. Với khuyến mãi, agent xét ngày đặt, lượt đã dùng, nhóm loại trừ, mức tối thiểu và khả năng cộng dồn theo thứ tự ưu tiên. Với hoàn tiền, agent ghép sản phẩm được yêu cầu với dòng hàng, kiểm tra phiếu cũ và thời hạn rồi phân bổ phí vận chuyển. Bài ví dụ hỗ trợ đổi địa chỉ, hủy đơn và đổi cỡ cùng sản phẩm.
- `d6_gui.py` chỉ dùng ảnh và thao tác desktop 1280×720. Agent mở quy chế, đọc danh sách chờ, kiểm tra chi tiết, tính quỹ phép hoặc công nợ và xác nhận từng kết quả. Python trừ khoản thu đã phân bổ theo hóa đơn, cộng dồn đơn bán chịu đã duyệt của cùng khách và bỏ qua đơn trả trước khi tính dư nợ. Khi đọc lại không chắc chắn, agent kiểm tra ảnh lần nữa trước khi dừng, không gửi lại thao tác ghi.
- Phạm vi đã thử là các giao diện và mẫu câu trong D6 public. Luồng nghỉ phép xử lý phép năm. Cần kiểm tra lại nếu bố cục desktop, mẫu chứng từ, điều kiện chính sách hoặc cách diễn đạt yêu cầu thay đổi.

Chạy bộ public từ thư mục kit và đối chiếu ngoại tuyến sau khi job kết thúc.

```bash
.venv/bin/track2 run -p tasks/public -i 'd6.*' --agent-import-path team_agent.agent:TeamAgent --job-name d6-public
.venv/bin/python team_agent/tests/compare_d6.py ../../pseudo_ground_truth jobs/d6-public
```

Có thể truyền thêm thư mục job chạy lại ở cuối lệnh so sánh. Công cụ dùng lượt mới nhất trong job cuối có chứa bài đó. Nó so JSON đã phân tích và các thay đổi nghiệp vụ trong `db_diff.jsonl` với `answer.json` và `expected_actions.json`, kể cả quỹ phép được hệ thống tự trừ. Công cụ bỏ qua nhật ký kiểm toán và mốc thời gian ghi. Dữ liệu tham chiếu chỉ dùng lúc kiểm thử ngoài harness. Điểm chính thức phụ thuộc bộ chấm của BTC.

## D5 trên desktop và đọc tài liệu

Chạy `.venv/bin/python build_runtime.py` để đóng gói Pillow và requests. Với hai dạng cập nhật hồ sơ và chọn nhà cung cấp, `d5_screen.capture` nhận diện liên kết qua ảnh Chromium 1280×720 ở bốn giao diện đã kiểm tra. Skill `d5_desktop` mô tả thao tác trong Code Mode. Agent điều hướng bằng desktop API và gửi từng ảnh cho model đọc theo loại chứng từ. Mỗi lần đọc có tối đa hai yêu cầu model khi phản hồi thiếu trường. Python chọn thư mới nhất, lập danh sách việc cần làm và đối chiếu sau khi đóng phiếu hoặc gửi thư. Nếu không xác nhận được kết quả, lượt chạy dừng để tránh ghi trùng.

Các điểm bấm, vị trí dấu và màu liên kết phụ thuộc giao diện và mức zoom. Chỉ hỗ trợ danh sách nằm trọn trên màn hình đầu tiên. Khi bố cục đổi cần kiểm tra lại bằng ảnh. Với bảo hành, agent đọc văn bản chính sách riêng, dùng ảnh khi PDF không trích được quy định. Với đối chiếu ba bên, agent tách quy chế khỏi đơn mua và đọc lại từng ảnh khi lô sai cấu trúc. Chỉ thực hiện bước ghi sau khi thu đủ bản ghi. Task public không có bộ chấm cục bộ.

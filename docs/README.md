# Tiếp quản Smart Door IoT

Bắt đầu bằng [demo webcam](../README.md). Khi demo ổn định, thử [JPEG từ OV3660](OV3660.md), sau đó [firmware tích hợp](../firmware/README.md) và [nghiệm thu trên bàn](SMART_DOOR_EVALUATION.md). Chỉ dùng dữ liệu của người đồng ý tham gia.

## Tìm mã theo chức năng

| Khi cần kiểm tra | Tệp chính | Dữ liệu và kết quả |
| --- | --- | --- |
| Khởi động và giao diện | [Launcher](../scripts/run_web.py), [FastAPI](../smartdoor/server.py), [web](../smartdoor/web/) | `/` phục vụ trang quản trị, `/assets` chứa JS và CSS. FastAPI tích hợp tài liệu API tại `/docs` |
| Đăng nhập và cấp quyền | [admin.py](../smartdoor/admin.py), [storage.py](../smartdoor/storage.py) | Tài khoản quản trị khác hồ sơ người vào cửa. `permissions` nối người và thiết bị |
| Thu mẫu | [enrollment.py](../smartdoor/enrollment.py) | Phiên 3 phút. Đủ 5–10 mẫu mới thay bộ vector cũ. Ảnh trùng hoặc có nhiều mặt bị loại |
| Phân tích JPEG | [vision.py](../smartdoor/vision.py), [ai_pipeline](../ai_pipeline/) | YuNet, chất lượng, căn chỉnh và SFace. `CompiledGallery` xếp hạng theo từng người. Các thử nghiệm tiền xử lý trong thư viện không quyết định quyền |
| Giao tiếp và quyết định | [access.py](../smartdoor/access.py), [protocol.py](../smartdoor/protocol.py), [đặc tả](SMART_DOOR_PROTOCOL.md) | Kiểm tra chữ ký, nhận dạng, tra quyền, lưu `events` và `event_faces`. Phân biệt quyết định chung với kết quả từng mặt |
| Thiết bị | [simulator.py](../smartdoor/simulator.py), [hardware.py](../smartdoor/hardware.py), [sketch](../firmware/smart_door/smart_door.ino) | Simulator gửi ảnh và mô phỏng ACK. Firmware điều khiển chân relay khi đã cấu hình |
| Đo lường | [capture.py](../smartdoor/capture.py), [replay.py](../smartdoor/replay.py), [evaluate.py](../smartdoor/evaluate.py) | Capture lưu ảnh cục bộ. Replay so cấu hình ngoại tuyến. Evaluate hiệu chỉnh theo sự kiện hoặc tổng hợp CSV nghiệm thu |

## Cài thủ công bằng PowerShell

Đây là cách thay thế cho `start_demo.ps1`. Chạy từ thư mục gốc sau khi clone. Dùng cùng môi trường cho cả hai cửa sổ.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-smartdoor.txt
.\.venv\Scripts\python.exe -m smartdoor.setup
.\.venv\Scripts\python.exe -m smartdoor.models
.\.venv\Scripts\python.exe scripts\run_web.py
```

Mở [web quản trị](http://127.0.0.1:8000). Cửa sổ thứ hai chạy `.\.venv\Scripts\python.exe -m smartdoor.simulator`. Có thể thêm `--camera 1` hoặc `--esp <IP>`. Các lệnh `python` trong tài liệu kỹ thuật dùng đúng Python của môi trường này.

`requirements.txt` trỏ tới `requirements-smartdoor.txt`. Hai script PowerShell ưu tiên cùng .venv tại repo. Khi thiếu, chúng cùng dùng FaceID-SmartDoorRuntime dưới Local AppData. Chạy start_demo.ps1 -Mode Check trước để chuẩn bị môi trường và đối chiếu đường dẫn cùng số mẫu. Xem [quy trình demo](DEMO.md).

## Dữ liệu và cập nhật

Mặc định trên Windows, dữ liệu ở `%LOCALAPPDATA%\FaceID-SmartDoor`. Python Microsoft Store có thể chuyển đường dẫn này vào LocalCache. Có thể đặt `SMARTDOOR_HOME` trong môi trường hoặc tệp `.env` ở gốc repo, ưu tiên biến môi trường. Dùng đường dẫn tuyệt đối ngoài repo và OneDrive. Kiểm tra thư mục thực với `-Mode Check` hoặc trong môi trường thủ công bằng lệnh sau.

```powershell
.\.venv\Scripts\python.exe -c "from smartdoor.storage import data_directory; print(data_directory())"
```

Giữ riêng SQLite, `simulator.json`, thư mục TLS, sketch đã cấu hình, ảnh và báo cáo có mã người. Ảnh xem trực tiếp ở bộ nhớ tạm. Công cụ Capture chủ động lưu ảnh. Sao lưu riêng sau khi đã dừng simulator và web.

Để cập nhật bản đang chạy, dừng hai tiến trình, xác nhận đang ở `main` và kiểm tra thay đổi cục bộ trước khi kéo mã.

```powershell
git status --short --branch
git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) { throw 'Dừng cập nhật để kiểm tra nhánh và thay đổi cục bộ.' }
```

Mở lại bằng cách cài ban đầu. Với `.venv`, cập nhật thư viện theo lệnh pip ở trên. Giữ nguyên tài khoản Windows, đường dẫn dữ liệu và bộ mẫu. Tải lại web bằng Ctrl+F5. Không cần khởi tạo lại hồ sơ.

| Hiện tượng | Kiểm tra trước |
| --- | --- |
| Cổng 8000 đã được sử dụng | Mở địa chỉ web hiện tại. Nếu đã có đúng server, chỉ chạy simulator. Dừng đúng tiến trình cũ trước khi đổi bản |
| Đăng nhập sai hoặc thiếu người dùng | Đối chiếu thư mục dữ liệu và tài khoản. Để đặt lại mật khẩu admin hiện có trên laptop, chạy `python -m smartdoor.setup --username admin --reset-password` bằng Python của dự án; các phiên của tài khoản này hết hiệu lực, hồ sơ và khóa thiết bị vẫn giữ nguyên. |
| Có tên nhưng không mở | Kiểm tra quyền trên thiết bị đang chọn, lý do từ chối, yêu cầu hiệu chỉnh và xác nhận ngắt xung trước. Ảnh trùng không được dùng lại |
| Không có ACK ngắt | Đối chiếu request trên Serial và lịch sử. Bản chỉ-camera không kích GPIO nên không có ACK. Nếu mất ACK, kiểm tra đầu ra đã tắt, khắc phục kết nối rồi khởi động lại simulator hoặc bo không tải. Không phát lại lệnh |
| Mất kết nối với máy chủ | Kiểm tra tiến trình web, địa chỉ, chứng chỉ và mạng. Giao diện tự thử lại phần đọc. Kiểm tra trạng thái trước khi gửi lại thao tác ghi |
| Hai người chỉ hiện một khung | Ghi ánh sáng, khoảng cách và kích thước ảnh. Kiểm tra phát hiện mặt trước khi đánh giá quyền |
| Không nhận ảnh ESP | Phân biệt sketch HTTP `/capture` với firmware gửi HTTPS. Kiểm tra nguồn ảnh, địa chỉ LAN và trạng thái thiết bị |

## Kiểm thử có thể lặp lại

Sau khi cài thủ công và tải mô hình, chạy tại gốc repo. Bài Chromium dùng hình vẽ tổng hợp, máy chủ cục bộ và relay giả lập.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-browser.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m ruff check .
node --check smartdoor/web/app.js
.\.venv\Scripts\python.exe -m pytest -q --run-door-browser
```

Node.js chỉ cần cho bước kiểm tra cú pháp JS. Khi không chạy trình duyệt, cài `requirements-dev.txt` và chạy `python -m pytest -q`. Xem [bộ test](../tests/) và [quy trình CI](../.github/workflows/smart-door.yml). Bài biên dịch cấu hình tích hợp dùng thông tin giả lập. Không dùng chân GPIO trong bài test để đấu mạch.

Khi ghi kết quả, lưu mã commit (`git rev-parse HEAD`), thiết bị, phiên bản mô hình, điều kiện, số lượt và nguồn bằng chứng. Tách kết quả phần mềm, biên dịch, thử camera và quan sát chốt thật. Số lượt thử độc lập khác số dòng lịch sử do mỗi dòng ứng với một ảnh.

# Smart Door IoT

**Hệ thống nhận dạng và xác thực khuôn mặt ứng dụng IoT để mở khóa cửa điện**

Đồ án IoT cá nhân · Nguyễn Văn Hậu · N23DCCN018

Người dùng nhìn vào camera để yêu cầu mở cửa. Laptop xác định người trong ảnh rồi kiểm tra quyền tại **đúng thiết bị**. Quản trị viên dùng web để đăng ký mẫu khi có sự đồng ý, cấp hoặc thu hồi quyền, xem camera, mở thử và tra cứu từng lượt truy cập.

Đây là mô hình trình diễn trên bàn. Kiểm tra người sống (liveness) mặc định chỉ quan sát, chưa chặn mở khóa; hệ thống không có cảm biến vị trí chốt. Không dùng để bảo vệ cửa thật.

**Đang dùng bản cũ?** Xem [cập nhật, đổi Wi-Fi và kiểm tra trước khi demo](docs/DEMO.md) và [cách thu số liệu theo từng lượt](docs/SMART_DOOR_EVALUATION.md). Giữ nguyên CSDL cũ. Cần nạp lại nếu muốn dùng các thay đổi bên ESP32.

**Bản 29/12** · [Một lệnh Windows, cập nhật firmware, tín hiệu còi và bài thử trước cửa](docs/DOOR_RUN.md). Nạp lại bản mới trước khi dùng ESP32 với xung 4 giây.

## Từ ảnh đến quyết định

```mermaid
flowchart TD
    C["ESP32-S3 N16R8 và OV3660"] -->|"JPEG qua Wi-Fi LAN, HTTPS và HMAC"| B["FastAPI trên laptop"]
    B --> V["YuNet phát hiện mặt, SFace trích đặc trưng"]
    V --> P{"Đủ điều kiện mở tự động?"}
    D[("SQLite · mẫu, quyền, ngưỡng")] --> P
    P -->|"Đã xác thực, đang nghỉ"| W["Giữ lượt qua mất dấu"]
    W -->|"Hết nghỉ, còn quyền, trao đổi mới hợp lệ"| G
    P -->|"Có thể mở ngay"| G["Ghi sự kiện GRANTED"]
    P -->|"Không"| N["Ghi sự kiện từ chối hoặc lỗi"]
    G --> R["ESP32 kiểm tra chữ ký và hạn lệnh"]
    N --> K["Giữ khóa"]
    R -->|"Lệnh hợp lệ và đã bật đầu ra"| L["Relay điều khiển LY-03 trong 4 giây"]
    R -->|"Lệnh sai hoặc hết hạn"| K
    L -->|"ACK bắt đầu và kết thúc"| B
```

- **Nhận dạng** dùng OpenCV trên CPU. YuNet phát hiện mặt và các điểm mốc. Hệ thống loại ảnh kém chất lượng, căn chỉnh, trích vector 128 chiều bằng SFace rồi so độ tương đồng cosine với mẫu đã đăng ký. Điểm cao nhất phải đạt ngưỡng và cách đủ xa ứng viên thứ hai.
- **Xác thực tự động** cần cùng một người có quyền trong hai JPEG mới liên tiếp cách nhau tối đa 4 giây, cùng phiên thiết bị. Không phụ thuộc thứ tự người đứng. Thiết bị thật phải được hiệu chỉnh trước.
- **Nhiều mặt** được kiểm tra riêng, tối đa 8 mặt đầu do YuNet phát hiện. Một người đạt yêu cầu là đủ, kể cả khi có người lạ, chưa có quyền hoặc ảnh mặt bên cạnh bị mờ. Đăng ký mẫu vẫn chỉ nhận một người.
- **Chu kỳ mở** gồm xung 4 giây và nghỉ ít nhất 6 giây. Người đứng lại hoặc quay lại được xác thực cho chu kỳ tiếp theo, không giới hạn số lượt. [Xem giao thức](docs/SMART_DOOR_PROTOCOL.md).
- **Mở thử** là lệnh riêng của quản trị viên, có ghi nhật ký. ACK cho biết thiết bị báo đã điều khiển đầu ra. Muốn xác nhận chốt dịch chuyển phải quan sát trực tiếp.

## Dùng tại cửa, không cần màn hình

[Cập nhật firmware và kiểm tra nhận diện xoay, đếm ngược](docs/ROLL_WAIT.md)

Đứng trước cửa, nhìn vào camera. Một nốt êm báo đã thấy mặt. Hai nốt lên là đã nhận lượt chờ. Sau dãy đếm tăng dần, chỉ đẩy cửa khi nghe **ba nốt lên**. Hai nốt cao gấp báo sắp ngắt. Âm thanh xác nhận đầu ra GPIO, chuyển động chốt cần quan sát riêng.

Còi mặc định **chỉ ghi log** đến khi xác minh mạch điều khiển và GPIO. Có thể nghe trước trên laptop bằng `python scripts/preview_buzzer.py`, xem [bảng âm và cách kiểm tra](firmware/README.md#phản-hồi-bằng-còi).

Khi nghỉ, một lần xác thực thành công là đủ để giữ lượt. Camera mất dấu, kể cả khi người đã rời khung, vẫn có thể dẫn đến mở khi hết nghỉ. Backend cần trao đổi mới có chữ ký và quyền còn hiệu lực. Chỉ dùng mô hình trình diễn có người giám sát.

## Chọn chế độ

| Thiết bị trên web | Đường đi của ảnh | Đầu ra |
| --- | --- | --- |
| `webcam-demo` · dự phòng | Simulator đọc webcam laptop | Relay giả lập |
| `esp-demo` · thử camera thật | Simulator lấy JPEG từ `/capture` của sketch GĐ2 rồi gửi đến backend | Relay giả lập |
| `door-kit` · tích hợp | Firmware ESP32 gửi JPEG trực tiếp qua HTTPS và nhận quyết định có chữ ký | Mặc định vô hiệu hóa relay. Chỉ bật sau khi xác minh phần cứng |

Cả ba dùng chung backend, mô hình và hồ sơ khuôn mặt. **Quyền cấp riêng theo thiết bị**. Xem [cách thử OV3660](docs/OV3660.md) và [cấu hình firmware, relay, khóa LY-03](firmware/README.md).

## Chạy lần đầu trên Windows

Cần Git, Python 3.11 có lệnh `py -3.11` và Internet khi cài gói, tải hai mô hình. Nếu đã có repo, xem [cách cập nhật và giữ hồ sơ](docs/README.md). Với máy mới, mở PowerShell ở thư mục muốn lưu mã nguồn.

```powershell
git clone https://github.com/ngvanhau1604/Image_Processing_FaceID.git
Set-Location Image_Processing_FaceID
.\scripts\start_demo.ps1
```

Lần đầu đặt mật khẩu cho `admin`, tối thiểu 10 ký tự. Chờ web sẵn sàng rồi mở [bảng điều khiển](http://127.0.0.1:8000). Giữ cửa sổ này chạy. Trong **PowerShell thứ hai tại thư mục repo**, chạy một nguồn ảnh.

```powershell
.\scripts\start_demo.ps1 -Mode Webcam
```

Dùng `-Camera 1` nếu cần webcam thứ hai. Để thay webcam bằng OV3660 đang phục vụ JPEG, dừng simulator bằng Ctrl+C rồi chạy lệnh sau.

```powershell
$cam = Read-Host "IP ESP32 trên Serial Monitor"
.\scripts\start_demo.ps1 -Mode ESP -Address $cam
```

Sau khi cài đủ thư viện và mô hình, demo có thể chạy cục bộ. Chế độ ESP cần mạng LAN. Dùng `.\scripts\start_demo.ps1 -Mode Check` để kiểm tra môi trường và mô hình. [Cài bằng .venv, cấu hình dữ liệu và xử lý lỗi](docs/README.md).

## Kiểm tra trên web

1. Chọn đúng thiết bị ở đầu trang. Trong **Người dùng và quyền**, tạo mã, nhập tên, ghi nhận đồng ý và cấp quyền.
2. Vào **Camera và đăng ký khuôn mặt**, chọn người và thu 5–10 mẫu. Mỗi lần chỉ một người trong ảnh, nhìn thẳng rồi nghiêng nhẹ. Khi đủ mẫu, nhận diện tự chạy lại. Kiểm tra quyền của đúng thiết bị.
3. Trong **Lịch sử truy cập**, đối chiếu tên, quyền, lý do và phản hồi relay. Với giả lập, xem cửa sổ simulator để kiểm tra `confirm_face` rồi `GRANTED` với lý do `authorized`. Thử nhóm có một người hợp lệ, sau đó chỉ để người lạ hoặc người bị thu hồi quyền. Chỉ nhóm đầu được cấp lệnh.
4. Dừng simulator rồi dừng web bằng Ctrl+C trong từng cửa sổ. **Rút đồng ý sẽ xóa mẫu và mọi quyền**. Chỉ thu hồi quyền tại thiết bị nếu muốn giữ bộ mẫu.

## Trạng thái và bằng chứng

| Phạm vi | Đã có | Cần xác minh tiếp |
| --- | --- | --- |
| Phần mềm | Web, API, nhận dạng, phân quyền, nhật ký, giả lập và kiểm thử Chromium với hình vẽ tổng hợp, ONNX thật | Đo độc lập với người thật trong điều kiện trình diễn |
| Thử trực tiếp | Đã truyền JPEG từ OV3660 qua Wi-Fi. Người thực hiện xác nhận đăng ký hai người và thử lại nhận diện nhiều mặt ở GĐ5 | Chưa có báo cáo định lượng cho nhóm từ 5 người |
| Firmware và khóa | Có firmware, bộ hẹn giờ ngắt, cấu hình HTTPS và bài biên dịch tự động | Chưa có bằng chứng nghiệm thu toàn tuyến AI → relay → chốt LY-03, kể cả khi mất mạng và reset |

[Mục tiêu nghiệm thu](docs/SMART_DOOR_EVALUATION.md) gồm ít nhất 5 người, cấp đúng ≥ 90% lượt hợp lệ, không mở sai trong tập thử, p95 ≤ 5 giây và theo dõi 30 chu trình. Đây là các chỉ tiêu cần đo.

## Tiếp quản và kiểm thử

- [Bản đồ mã nguồn, cấu hình, lệnh kiểm thử và xử lý lỗi](docs/README.md)
- [Giao thức thiết bị, quyết định truy cập và ACK](docs/SMART_DOOR_PROTOCOL.md)
- [Thu ảnh, benchmark ngoại tuyến và so sánh kết quả](docs/OV3660.md)
- [Hiệu chỉnh thiết bị và đo trên bàn](docs/SMART_DOOR_EVALUATION.md)

Dữ liệu riêng nằm ngoài Git và OneDrive. Không đưa ảnh mặt, vector, SQLite, mật khẩu, khóa thiết bị hoặc sketch đã cấu hình lên GitHub. Repo này chỉ lưu sản phẩm và tài liệu kỹ thuật. Hồ sơ môn Quản lý dự án phần mềm được quản lý riêng.

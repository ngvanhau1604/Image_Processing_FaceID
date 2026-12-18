# Smart Door IoT

**Hệ thống nhận dạng và xác thực khuôn mặt ứng dụng IoT để mở khóa cửa điện**

Đồ án IoT cá nhân · Nguyễn Văn Hậu · N23DCCN018

Người dùng nhìn vào camera để yêu cầu mở cửa. Laptop xác định người trong ảnh rồi kiểm tra quyền tại **đúng thiết bị**. Quản trị viên dùng web để đăng ký mẫu khi có sự đồng ý, cấp hoặc thu hồi quyền, xem camera, mở thử và tra cứu từng lượt truy cập.

Đây là mô hình trình diễn trên bàn. Hệ thống chưa có kiểm tra người sống hay cảm biến vị trí chốt. Không dùng để bảo vệ cửa thật.

## Từ ảnh đến quyết định

```mermaid
flowchart TD
    C["ESP32-S3 N16R8 và OV3660"] -->|"JPEG qua Wi-Fi LAN, HTTPS và HMAC"| B["FastAPI trên laptop"]
    B --> V["YuNet phát hiện mặt, SFace trích đặc trưng"]
    V --> P{"Đủ điều kiện mở tự động?"}
    D[("SQLite · mẫu, quyền, ngưỡng")] --> P
    P -->|"Có"| G["Ghi sự kiện GRANTED"]
    P -->|"Không"| N["Ghi sự kiện từ chối hoặc lỗi"]
    G --> R["ESP32 kiểm tra chữ ký và hạn lệnh"]
    N --> K["Giữ khóa"]
    R -->|"Lệnh hợp lệ và đã bật đầu ra"| L["Relay điều khiển LY-03 trong 2 giây"]
    R -->|"Lệnh sai hoặc hết hạn"| K
    L -->|"ACK bắt đầu và kết thúc"| B
```

- **Nhận dạng** dùng OpenCV trên CPU. YuNet phát hiện mặt và các điểm mốc. Hệ thống loại ảnh kém chất lượng, căn chỉnh, trích vector 128 chiều bằng SFace rồi so độ tương đồng cosine với mẫu đã đăng ký. Điểm cao nhất phải đạt ngưỡng và cách đủ xa ứng viên thứ hai.
- **Xác thực tự động** cần đúng một mặt, cùng người có quyền trong hai JPEG khác nhau liên tiếp trong 3 giây, cùng lần khởi động thiết bị. Thiết bị thật phải được hiệu chỉnh trước. Sau khi mở, người dùng cần rời khung để bắt đầu lượt mới.
- **Nhiều mặt** có thể hiện tên và quyền riêng của từng người. Khi phát hiện từ hai mặt, quyết định chung là giữ khóa, kể cả khi cả hai đều có quyền. Nếu camera bỏ sót một mặt thì quy tắc này không phát hiện được nhóm.
- **Mở thử** là lệnh riêng của quản trị viên, có ghi nhật ký. ACK cho biết thiết bị báo đã điều khiển đầu ra. Muốn xác nhận chốt dịch chuyển phải quan sát trực tiếp.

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
2. Vào **Camera và đăng ký khuôn mặt**, chọn người và thu 5–10 mẫu. Mỗi lần chỉ một người trong ảnh, nhìn thẳng rồi nghiêng nhẹ. Chờ đủ mẫu, rời khung khoảng 2 giây rồi quay lại.
3. Trong **Lịch sử truy cập**, đối chiếu tên, quyền, lý do và phản hồi relay. Với giả lập, xem cửa sổ simulator để kiểm tra `confirm_face` rồi `GRANTED` với lý do `authorized`. Thử người lạ, hai người và người vừa bị thu hồi quyền. Các lượt đó phải giữ khóa.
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

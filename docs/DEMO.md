# Cập nhật, kiểm tra và demo Smart Door IoT

Với bộ đã cấu hình, dùng [lệnh Windows mới và quy trình 4/6](DOOR_RUN.md). Các bước bên dưới phục vụ kiểm tra riêng từng thành phần.

## Laptop đã có dữ liệu

Dừng simulator, LAN và backend bằng Ctrl+C. Đóng Serial Monitor. Giữ nguyên tài khoản Windows và biến SMARTDOOR_HOME. Trước khi cập nhật, sao lưu thư mục dữ liệu riêng khi đã dừng hệ thống. Không gửi file cấu hình, ảnh, CSDL hay thư mục TLS lên Git. Không chạy lại setup để chữa lỗi sai đường dẫn.

~~~powershell
Set-Location C:\IoT_SmartDoor\Image_Processing_FaceID
git status -sb
git log -1 --oneline
~~~

Chỉ tiếp tục khi đang ở main, không có thay đổi cục bộ cần bảo toàn.

~~~powershell
git pull --ff-only origin main
if ($LASTEXITCODE) { throw "Kiem tra lai nhanh va thay doi cuc bo" }
.\scripts\start_demo.ps1 -Mode Check
~~~

Đối chiếu đường dẫn Python, thư mục dữ liệu, số tài khoản và mẫu. Nếu thấy trống bất thường, dừng và tìm lại SMARTDOOR_HOME cũ. Script ưu tiên .venv, sau đó mới dùng FaceID-SmartDoorRuntime. Cả hai dùng cùng thư mục dữ liệu khi cấu hình đúng. Khi mở backend lần đầu, SQLite tự thêm cột và chỉ mục, giữ tài khoản và mẫu cũ. Dùng Ctrl+F5 để tải giao diện mới.

## Mạng và phần cứng

1. Chạy `ipconfig` và `[System.IO.Ports.SerialPort]::GetPortNames()`. Dùng IPv4 của Wi-Fi laptop, chọn COM theo Device Manager. Nếu đổi mạng, kiểm tra SSID, IPv4, NTP và chứng chỉ có cùng IP. Giữ bản sao riêng của TLS và sketch cũ trước khi [cấp lại cấu hình](../firmware/README.md). Không tắt xác thực TLS.
2. Chạy `.\scripts\start_demo.ps1 -Mode Lan -Address <IPv4-laptop>` với địa chỉ thật. Script kiểm tra mô hình, dữ liệu, TLS, IP và TCP 8443. Nếu cổng bận, xem `Get-NetTCPConnection -LocalPort 8443`. Không dừng tiến trình lạ. Kiểm tra quyền truy cập TCP 8443 trong LAN và UDP 123 cho thời gian nội bộ.
3. Nạp firmware mới theo [quy trình tích hợp](ROLL_WAIT.md) khi đã tách relay và nguồn khóa. Chạy camera-only trước. Cần nạp lại để nhận thay đổi xử lý GPIO, âm chờ và hạn lệnh. Không nạp khi chỉ thử backend hoặc webcam.
4. Đối chiếu khung hình, tên người, quyền, chế độ, thời gian nghỉ và lịch sử. Ngắt LAN bằng Ctrl+C rồi dừng backend. Nếu cửa sổ bị đóng đột ngột, kiểm tra `Get-Service W32Time` và `Get-NetFirewallRule -Name 'SmartDoor-LAN-Time-*'` để đối chiếu với trạng thái ban đầu.
5. Dự phòng khi không có ESP32, dừng các tiến trình LAN, chạy `.\scripts\start_demo.ps1 -Mode Web` và `.\scripts\start_demo.ps1 -Mode Webcam` trong hai cửa sổ. Chọn webcam-demo và kiểm tra quyền cấp riêng. Kịch bản ngắn gồm nhận đúng, thu hồi quyền, bị từ chối, mở lịch sử và giải thích hai ảnh xác nhận.

## Nhận diện và quyền

YuNet trả khung và 5 mốc mặt. SFace căn chỉnh ảnh gốc, trích vector, so cosine chuẩn hóa, chọn điểm cao nhất của từng người và kiểm tra chênh lệch với người thứ hai. Không tự chỉnh ngưỡng theo phiên demo. Khi đăng ký, mẫu gần trùng từ 0,995 bị loại. Kiểm tra với mẫu đầu và trung vị các mẫu đã nhận từ 0,45. Cảnh báo và từ chối khi hồ sơ khác đứng đầu từ 0,60. Đây là quy tắc sàng lọc mẫu, cần kiểm chứng bằng dữ liệu thật. Khi bị cảnh báo, kiểm tra người đứng trước ống kính, không cố ghi đè. Mẫu cũ chỉ được thay khi hoàn tất.

Roll là nghiêng đầu trong mặt phẳng ảnh, yaw là quay sang bên và pitch là cúi hoặc ngẩng. Xoay ảnh chỉ hỗ trợ roll. Khi đăng ký hoặc đang giữ lượt trên thiết bị thật, hệ thống quét đủ hướng hoặc dừng ngay khi phát hiện nhiều mặt lúc đăng ký. Ngoài các trường hợp này, luồng trực tiếp chia lượt dò xoay giữa các ảnh và thử lại góc vừa thấy người mới. Một lượt đã xác thực trong thời gian nghỉ được giữ kể cả khi không còn thấy mặt. Điểm bất lợi là người mới đứng nghiêng có thể cần thêm vài khung hình trước khi được phát hiện.

## Kịch bản theo số người

| Người tự nguyện | Thử trên camera, sau đó mới đến tải giả đã kiểm tra |
| --- | --- |
| 1 | 40, 60, 80 cm. Ánh sáng thuận, ngược sáng, nghiêng hai bên, kính nếu có. Đứng yên sau khi được phục vụ, rời khung và quay lại. |
| 2 | A có quyền. B lần lượt chưa đăng ký, đăng ký chưa cấp quyền và có quyền. Đổi vị trí, đứng gần và xa, thử đăng ký khi có hai mặt. |
| 3 | A+B đã được phục vụ. C đến trong xung hoặc lúc nghỉ. Thử ở lại, rời đi, che mặt và bị thu hồi trước khi hết nghỉ. Kiểm tra âm chờ, nhịp cuối và số lệnh. |
| 5 trở lên | Tách phiên thu mẫu, hiệu chỉnh và nghiệm thu. Mỗi người 10 lượt độc lập. Mời thêm người lạ không có trong bộ mẫu. Không đếm số khung thành số lượt. |
| Lỗi | Trên tải giả, kiểm tra khởi động, mất Wi-Fi, dừng backend, reset và kết nối lại. Không cấp xung mới do mất phản hồi. Ngừng thử khi có lỗi GPIO hoặc xung bất thường. |

Thứ tự ưu tiên là camera và còi, quyền và nhóm, relay không tải, tải giả và lỗi, cuối cùng mới đến chốt thật khi đã xác minh điều kiện. [Công cụ ghi CSV, hiệu chỉnh và báo cáo](SMART_DOOR_EVALUATION.md) tách nhận diện, cấp lệnh, phản hồi đầu ra và quan sát cơ khí. Mục tiêu tham khảo là mở đúng từ 90% lượt hợp lệ, không mở sai trong tập thử, p95 xác thực không quá 5 giây ngoài phần nghỉ.

## Đo phần mềm trên Windows

Dùng `python -m scripts.bench_stream` với hai mô hình ONNX, OpenCV 4.14, 2 luồng. Mỗi cảnh dùng một ảnh vẽ cố định, bỏ 3 lượt làm nóng rồi đo 30 lượt. So với 031e1e4 trên cùng máy, đơn vị ms, gồm giải mã và suy luận. Cặp xoay dùng hai bản của cùng hình vẽ. Mức CPU tính theo 100% mỗi lõi, RSS là bộ nhớ tiến trình tại cuối cảnh.

| Cảnh | p50 / p95 cũ | p50 / p95 mới | Giải mã / dò / căn chỉnh / vector, p50 mới | CPU / RSS mới |
| --- | --- | --- | --- | --- |
| Trống | 239,7 / 267,1 | 125,4 / 143,2 | 0,8 / 124,5 / — / — | 161% / 182 MB |
| Một mặt | 64,8 / 78,3 | 75,8 / 121,6 | 0,9 / 42,7 / 0,12 / 28,1 | 155% / 197 MB |
| Thẳng và xoay 90° | 174,5 / 201,5 | 225,2 / 271,4 | 0,8 / 161,2 / 0,14 / 28,7 | 157% / 183 MB |

Số lần phát hiện đủ hai mặt tăng từ 0/30 lên 30/30. Các cảnh có người tốn thêm thời gian. Thử API cục bộ 600 yêu cầu gồm 200 lượt hình vẽ chưa cấp quyền, 200 hình vẽ lạ và 200 dữ liệu JPEG lỗi. Không có GRANTED, p50/p95 một yêu cầu 79/108 ms, RSS lấy mẫu mỗi 100 yêu cầu khoảng 205–214 MB. Không suy ra độ chính xác trên người thật, độ trễ cả lượt, độ ổn định dài hạn hay hoạt động của khóa từ các phép đo này.

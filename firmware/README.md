# Smart Door IoT · Firmware ESP32-S3 N16R8 và OV3660

[Hồ sơ camera của bo đã thử](hau-ov3660.camera.json) ghi chân DVP theo sketch JPEG GĐ2 của Nguyễn Văn Hậu. Hai trường relay còn trống. [Mẫu cho bo khác](wmx88-ov3660.profile.example.json) cần đối chiếu từng chân theo đúng phiên bản PCB và ghi nguồn vào `pinout_source`. Chỉ điền -1 cho PWDN/RESET khi xác nhận chúng không nối GPIO. Không suy ra chân relay từ ví dụ biên dịch.

## Sơ đồ kết nối chức năng

```mermaid
flowchart TD
    C["OV3660"] -->|"DVP"| E["ESP32-S3 N16R8"]
    E <-->|"Wi-Fi LAN · JPEG, quyết định và ACK qua HTTPS"| L["Laptop chạy Smart Door IoT"]
    E -->|"GPIO đã xác minh"| R["Module relay"]
    P["Nguồn 12 V DC riêng"] -->|"Nhánh tải có bảo vệ"| S["Tiếp điểm thường hở"]
    R -.->|"Đóng trong thời gian cấp lệnh"| S
    S --> K["Chốt LY-03"]
```

Sơ đồ chỉ mô tả chức năng. Xác minh nguồn nuôi module, mức kích, chân tín hiệu và bảo vệ tải trước khi đấu. Không cấp 12 V cho ESP32 hoặc GPIO. Không nối khóa trực tiếp vào GPIO.

[Demo lấy ảnh HTTP từ sketch GĐ2](../docs/OV3660.md) dùng relay giả lập. Firmware dưới đây chủ động gửi ảnh tới laptop. Nó không cung cấp đường dẫn `/capture`.

## Biên dịch

Arduino CLI, core esp32:esp32 3.3.7, FQBN esp32:esp32:esp32s3:FlashSize=16M,PSRAM=opi. Lệnh từ thư mục repo:

    arduino-cli core update-index --additional-urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
    arduino-cli core install esp32:esp32@3.3.7 --additional-urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
    arduino-cli compile --fqbn esp32:esp32:esp32s3:FlashSize=16M,PSRAM=opi firmware/smart_door

Bản này biên dịch ở chế độ chờ, chưa chọn chân, chưa có thông tin mạng. Sau khi [cài đặt và khởi tạo tài khoản](../docs/README.md), dùng Python của dự án. Ví dụ dưới đây dành cho bo đã thử, chỉ bật camera.

    python -m smartdoor.hardware tls 192.168.1.20
    python -m smartdoor.hardware prepare --profile firmware/hau-ov3660.camera.json --url https://192.168.1.20:8443 --ssid LAB --ntp 192.168.1.20

Thay IP, SSID và máy NTP bằng cấu hình LAN thực. Lệnh prepare hỏi mật khẩu Wi-Fi và tạo sketch riêng tại `firmware/smart_door` bên trong thư mục dữ liệu do `data_directory()` trả về. Biên dịch và nạp **thư mục riêng đó**. Wi-Fi, khóa và chứng chỉ nằm ngoài Git. Chứng chỉ LAN tự cấp có hạn một năm. Khi thay chứng chỉ gốc, cấp lại cấu hình cho thiết bị. Dùng NTP trong LAN khi không có Internet hoặc đồng hồ laptop và ESP32 lệch nhau.

### Chạy nhanh mô hình chỉ-camera đã cấu hình trên Windows

Sau khi backend HTTPS đang chạy, giữ ngắt nguồn khóa và relay, đóng Serial Monitor trong IDE. Từ PowerShell Administrator tại gốc repo:

    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_integrated_lan.ps1 -Address 192.168.1.20 -Port COM10

Thay IP và COM theo máy thật. Script kiểm tra HTTPS, chỉ sửa tham số NTP trong cấu hình riêng có relay tắt, tìm Arduino CLI của IDE, biên dịch/nạp rồi đọc Serial. Nếu không tìm được CLI, mở thư mục sketch để nạp thủ công; cũng có thể chọn `-ManualUpload`. Script tạm dừng Windows Time nếu đang chạy và tạo quy tắc UDP 123 chỉ cho LAN của card Wi-Fi. Ctrl+C kết thúc và dọn dịch vụ, quy tắc tạm, khôi phục Windows Time nếu trước đó đang chạy. Nếu bị buộc đóng, kiểm tra Windows Time và xóa quy tắc tạm còn sót. Không nạp khi relay hoặc khóa đã nối. Chế độ mặc định tắt relay. Riêng bộ Hậu đã xác nhận relay thật kích HIGH trên GPIO21 và ngắt sau 2 giây trong bài test độc lập, có thể thêm `-RelayBench` để biên dịch/nạp cấu hình GPIO21 thử trên bàn (gõ BENCH khi được hỏi, tháo relay và nguồn khóa trước khi nạp). Chỉ nối relay không tải sau khi kiểm tra tương thích điện và mức tắt an toàn; chưa dùng LY-03. Chạy lại không có tùy chọn này sẽ trả cấu hình về chỉ-camera, có xác nhận CAMERA nếu cần.

### Đồng hồ nội bộ dùng khi demo

Chạy một PowerShell riêng trong thư mục repo, với IP của card Wi-Fi. Lệnh này chỉ chạy một dịch vụ UDP 123 trong mạng riêng đã chọn, không chỉnh giờ Windows và không phụ thuộc Internet.

    $ip = "192.168.1.20"
    $nic = Get-NetIPAddress -IPAddress $ip -AddressFamily IPv4
    python -m smartdoor.lan_time --host $ip --network "$ip/$($nic.PrefixLength)"

Thay IP ví dụ bằng địa chỉ thật. Nếu firewall chặn, cho phép UDP 123 đến đúng IP Wi-Fi từ subnet cục bộ đáng tin cậy; không mở cổng trên router. Nếu cổng đã có dịch vụ khác sử dụng, kiểm tra dịch vụ đang chiếm trước khi thay đổi. Giữ cửa sổ chạy và chọn IP này làm `--ntp` khi chuẩn bị firmware. Khi nhận truy vấn, công cụ in `NTP reply to ...`. Dừng bằng Ctrl+C. Đồng hồ ESP32 sẽ theo đồng hồ backend; laptop vẫn cần đặt đúng ngày giờ để chứng chỉ còn hiệu lực. Đây là nguồn thời gian cục bộ phục vụ mô hình trên bàn, không xác thực UTC và không phải máy chủ NTP thương mại. HTTPS, HMAC và các giới hạn thời hạn vẫn giữ nguyên.

Chạy server HTTPS thay cho server demo. Ví dụ PowerShell khi Python của dự án đã được kích hoạt trong terminal.

    $data = python -c "from smartdoor.storage import data_directory; print(data_directory())"
    $tls = Join-Path $data 'tls'
    python scripts/run_web.py --host 0.0.0.0 --port 8443 --cert "$tls/server.pem" --key "$tls/server.key"

Mở cổng server cho mạng LAN thử nghiệm. ESP32 xác minh CA và hostname/IP. Thiếu đồng hồ, lỗi TLS, sai mã cảm biến, mất camera hoặc mất backend đều không tạo xung mở.

## Hướng ảnh camera

Firmware door-kit xoay ảnh OV3660 180 độ tại cảm biến (đảo cả hai trục so với hướng khởi tạo), trước khi gửi JPEG. Backend và webcam dự phòng không đổi. Sau khi nạp kiểm tra log `OV3660 rotation=180`, ảnh đúng hướng và nhận diện lại hồ sơ có quyền; chỉ hiệu chỉnh lại nếu kết quả thực tế cho thấy cần thiết.

## Thử trên bàn

1. Giữ nhánh khóa 12 V ngắt nguồn. Nạp cấu hình chỉ-camera. Đọc Serial 115200 để xác nhận OV3660, thử ảnh JPEG và trạng thái thiết bị trên UI. Khi sử dụng cổng USB Serial/JTAG tích hợp (VID 303A, PID 1001), chọn Tools → USB CDC On Boot → Enabled và USB Mode → Hardware CDC and JTAG trong Arduino IDE. Khi dùng USB-UART bên ngoài, Serial qua UART0 dùng cấu hình CDC disabled. Nhật ký hiển thị Wi-Fi, đồng bộ giờ NTP và lỗi HTTP; không in mật khẩu, khóa thiết bị hay nội dung chứng chỉ. Nếu chờ NTP, kiểm tra DNS và máy chủ thời gian đã chọn; đồng bộ được khởi tạo khi mạng Wi-Fi đã kết nối.
2. Xác nhận GPIO riêng, mức kích, khả năng nhận 3,3 V và điện trở kéo bảo đảm relay ngắt từ lúc cấp nguồn đến khi firmware chạy. Kiểm tra lúc reset, mất mạng và mất nguồn bằng tải chỉ thị. Sau khi xác nhận, điền `relay.gpio` và `relay.active_high` trong bản sao JSON ngoài Git. Dùng đường dẫn bản sao cho `--profile`, thêm `--enable-verified-relay`, biên dịch và nạp lại để thử tải giả trước khi nối khóa.
3. Board nhận 5 V từ USB. Dùng nhánh 12 V riêng cho tải LY-03 qua tiếp điểm relay, tiếp điểm thường hở, cầu chì và diode dập xung đúng cực trên cuộn khóa. Kiểm tra định mức DC theo đúng linh kiện nhận được. Theo mô tả LY-03 của Linhkien24hShop, khóa thường đóng dùng 12 V DC, 350 mA (4,2 W), nguồn yêu cầu 12 V/1 A và mỗi lần cấp điện phải dưới 5 giây. Cả mở tự động và mở thử dùng xung cố định 2 giây. Đo riêng độ dài xung ở tải, kiểm tra cực tính theo linh kiện thực. Nhà bán chưa công bố chu kỳ nghỉ cho phép, nên xác nhận trước bài thử lặp 30 chu trình. Bộ hẹn giờ trên ESP32 ngắt GPIO độc lập với yêu cầu mạng.
4. [Hiệu chỉnh ngưỡng theo camera](../docs/SMART_DOOR_EVALUATION.md) trước khi nghiệm thu mở tự động. Lưu log thời gian, phản hồi GPIO và quan sát chốt như các bằng chứng riêng.

[Mô tả kit wmx88.vn](https://shopee.vn/product/1679957109/57405226101) · [Mô tả khóa LY-03 của Linhkien24hShop](https://shopee.vn/product/1119097536/42117424209) · [Driver camera Espressif](https://github.com/espressif/esp32-camera) · [Giới hạn GPIO ESP32-S3](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-reference/peripherals/gpio.html)

## Bản điều khiển theo sự hiện diện

Giữ GPIO21 kích HIGH trên bộ Hậu, xoay OV3660 180° tại cảm biến. Firmware dùng lại kết nối HTTPS, bỏ ảnh đệm cũ trước khi chụp, tiếp tục quét trong xung và gửi ACK ngắt sau khi timer chạy. Lệnh là 2.000 ms. Timer đặt sớm 10 ms để dự phòng độ trễ xử lý. Cần đo trên chân và tải thực, ACK không xác nhận vị trí chốt.

Chỉ thử lặp trên relay giả lập. Đầu ra thật có thêm khoảng nghỉ tối thiểu 10 giây và một xung mỗi lượt. Không suy ra chu kỳ an toàn của LY-03 từ khoảng nghỉ này. Khóa [12 V, 0,35 A do Nshop mô tả](https://nshopvn.com/product/khoa-chot-dien-tu-ly-03-12vdc-tiet-kiem-nang-luong/) có điều kiện nhiệt độ. [Một biến thể cùng tên](https://www.mantech.co.za/Datasheets/Products/ly-03-190204a.pdf) lại ghi 0,8 A. Cần đúng tài liệu của khóa đang cầm và xác minh chu kỳ, nhiệt độ trước khi cân nhắc thay đổi chế độ.

Giữ nguồn 12 V ngắt và tháo relay khi nạp. Thử camera trước, sau đó relay không tải. Kiểm tra lúc khởi động và reset không tự kích, người có quyền đứng cùng người lạ chỉ tạo một xung, dừng backend giữa xung vẫn tự ngắt. Nếu xung quá 2 giây, kích bất thường hoặc thiếu xác nhận, dừng thử và kiểm tra log. Không thử nối tiếp các block trên khóa thật.

## Phản hồi bằng còi

Không cần màn hình ở cửa. Bản mặc định chỉ in `cue=... output=log_only` trên Serial. Không cấp điện cho còi khi chỉ có dấu PCDZ+, màu dây và thông tin về khả năng đổi cao độ. Cần xác nhận điện áp, dòng, mạch điều khiển và chân trống trên đúng bo. GPIO21 dành riêng cho relay.

| Sự kiện | Âm thanh |
|---|---|
| Sẵn sàng sau phản hồi hợp lệ khi khung trống | 1 tiếng 1.500 Hz |
| Đang xác nhận lần hai | 1 tiếng ngắn 1.200 Hz |
| Đã kích đầu ra | 2 tiếng tăng từ 1.600 lên 2.400 Hz |
| Sắp ngắt | 1 tiếng 1.800 Hz khoảng 0,35 giây trước khi ngắt |
| Đã nhận lượt chờ | 2 tiếng 1.000 Hz, mỗi tiếng 75 ms, cách nhau 70 ms |
| Còn khoảng 3, 2 và 1 giây | 1.550 Hz, 1.550 Hz, 2.150 Hz. Chỉ phát khi có ảnh xác nhận mới |
| Chưa có quyền | 2 tiếng trầm 600 Hz |
| Ảnh chưa đủ để nhận diện | 1 tiếng trầm 600 Hz kéo dài 500 ms |
| Gián đoạn kết nối hoặc xử lý kéo dài | 1 tiếng dài 500 Hz |
| Đăng ký | 2 tiếng bắt đầu, 1 tiếng ngắn mỗi mẫu, 3 tiếng tăng dần khi đủ mẫu |
| Nhiều mặt kéo dài khi thu mẫu hoặc hết hạn | 1 tiếng 750 Hz hoặc 650 Hz dài |

Không báo từ chối theo từng ảnh. Chờ ít nhất 1,5 giây cho lỗi nhận diện, bỏ qua người quá xa và ưu tiên người hợp lệ trong nhóm. Tín hiệu cấp lệnh từ backend không thể tự phát tiếng mở. Các cảnh báo có thể được thay thế bởi sự kiện mới hơn. Không nghe âm thành công nếu GPIO relay tắt.

**Nghe thử trên Windows** tại thư mục repo. Mức âm thực tế trên còi còn tùy linh kiện.

```powershell
.\.venv\Scripts\python.exe scripts\preview_buzzer.py --list
.\.venv\Scripts\python.exe scripts\preview_buzzer.py open
.\.venv\Scripts\python.exe scripts\preview_buzzer.py
```

**Cấu hình sau khi xác minh.** Trong bản sao riêng của hồ sơ camera ngoài Git, thêm đối tượng `buzzer` với `gpio` đã đối chiếu, `source` ghi căn cứ, `mode` là `pwm` cho còi đa cao độ và `verified_pwm_driver` bằng true sau khi xác minh mạch kích mức HIGH. Khi chuẩn bị firmware mới thêm cờ `--enable-verified-buzzer` vào lệnh `smartdoor.hardware prepare`. Không lấy GPIO giả trong kiểm thử để đấu dây. Không có cờ sẽ tắt đầu ra. Chế độ dự phòng `on_off` yêu cầu `verified_on_off_driver` riêng, chỉ phân biệt nhịp. Script LAN giữ cấu hình còi riêng và sao chép cả buzzer.h. PWM dùng LEDC timer 3, kênh 7. Camera dùng timer 0, kênh 0.

**Kiểm tra trên bàn.** Ngắt nguồn khóa và tháo relay khi nạp. Kiểm tra chế độ camera, ảnh xoay, âm sẵn sàng, các mẫu đăng ký và mất kết nối trước. Sau đó thử relay không tải. Đối chiếu tiếng mở với GPIO, ACK và thời gian xung. Thử A+B cùng có quyền, sau đó thêm C khi đang nghỉ. A và B không được tự kích lại. Nếu C rời đi hoặc bị thu hồi quyền trước khi hết nghỉ thì không cấp lệnh mới. Nếu C ở lại, phải có ảnh mới hợp lệ sau thời gian nghỉ. Chưa dùng khóa LY-03 cho bài thử lặp.

## Kiểm tra bản cập nhật

[Quy trình cập nhật](../docs/DEMO.md) giữ nguyên pinout, mức kích, xung 2.000 ms và nghỉ tối thiểu 10.000 ms. Cấu hình 4 giây / 6 giây chưa có căn cứ về chu kỳ nhiệt của đúng khóa. Hẹn giờ độc lập mạng có thể trễ khi hệ thống bận, cần đo thực tế. Xem [ESP Timer](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-reference/system/esp_timer.html).

Khi thao tác GPIO hoặc khởi tạo xung báo lỗi, firmware khóa các xung mới, thử đưa đầu ra về mức nghỉ và không gửi ACK ngắt thành công giả. Dừng thử khi có `Relay GPIO/timer fault`. Không dùng tín hiệu phần mềm thay cho quan sát tải. Khi đăng ký, một tiếng trầm yêu cầu kiểm tra lại mẫu nếu không nhất quán hoặc trùng hồ sơ.

CI biên dịch sketch mặc định và bốn tổ hợp camera với relay tắt/bật, còi tắt/PWM. Dữ liệu cấu hình giả chỉ dùng để biên dịch.

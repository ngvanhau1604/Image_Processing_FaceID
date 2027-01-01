# Smart Door IoT · Vận hành trước cửa

Áp dụng cho bộ Hậu đã cấu hình. [Đặc tả 29/12](USER_FACING_SPEC_2026-12-29.md) thay hướng dẫn 2 giây mở, 10 giây nghỉ. Chỉ dùng trên mô hình có người giám sát. Nếu người được nhận lượt rời hẳn, cửa vẫn có thể mở cho người đứng sau.

## Cập nhật lần đầu

Dừng backend, NTP và Serial Monitor cũ. Giữ nguyên tài khoản Windows, môi trường Python, SMARTDOOR_HOME, hồ sơ thiết bị và thư mục dữ liệu. Không chạy lại setup. Mở Windows PowerShell bằng quyền quản trị trong thư mục dự án. Nếu có sửa đổi riêng, giữ lại trước khi kéo mã.

~~~powershell
Set-Location C:\IoT_SmartDoor\Image_Processing_FaceID
git status -sb
git pull --ff-only origin main
Set-ExecutionPolicy -Scope Process RemoteSigned
.\scripts\door.ps1 -Mode Check
~~~

Check hiển thị Wi-Fi, cổng USB phù hợp, HTTPS, NTP, lần gửi ảnh cuối, độ trễ và lỗi. Trước khi chạy, hai dịch vụ có thể báo False. Nếu báo sai BASE_URL, NTP_HOST hoặc TRUST_CA, xem phần đổi mạng. Firmware cũ từ chối lệnh 4.000 ms, nên nạp bản mới một lần. Tắt nguồn khóa, tháo dây điều khiển relay trước khi nạp. Cắm đúng ESP32 và đối chiếu cổng COM. Nếu phát hiện nhiều cổng, thêm -Port COMxx với số thật. Lệnh nạp kiểm tra xác nhận cổng.

~~~powershell
.\scripts\door.ps1 -Mode CameraOnly -Trace
~~~

Khi thấy HTTPS và SNTP đã được kiểm tra, mở URL in trên PowerShell. Chọn door-kit. Kiểm tra ảnh thẳng, nhận diện, âm xử lý, từ chối và camera_only. Chế độ này không kích đầu ra, không phát âm mở. Dừng bằng Ctrl+C. Nếu đã đạt, vẫn tách relay và nguồn khóa, nạp cấu hình GPIO21 HIGH dành riêng cho bộ Hậu, gõ BENCH khi được hỏi.

~~~powershell
.\scripts\door.ps1 -Mode RelayBench -Trace
~~~

Hai lệnh trên tự khởi động dịch vụ, nạp và theo dõi Serial. Bản nạp được dựng trong thư mục riêng. Luôn sao lưu header trước khi thay, giữ chân camera và còi. Đầu ra chỉ được bật bằng lựa chọn RelayBench. Nếu nạp thất bại, kiểm tra chế độ thực tế trước khi nối lại thiết bị.

## Những lần sau

Chỉ chạy lệnh dưới đây. Không nạp lại, không thay đổi chế độ đang có trên bo.

~~~powershell
.\scripts\door.ps1
~~~

Có thể thêm -Trace để ghi chi tiết ở backend mới, -NoMonitor nếu dùng Serial Monitor riêng, -Address với IPv4 Wi-Fi khi có nhiều card hoặc -Port với COM đã kiểm tra. Thiếu cổng thì Run vẫn phục vụ HTTPS và NTP. Cắm lại bo rồi chạy Check. Để bật theo dõi khi cổng xuất hiện sau lúc chạy, dừng và chạy lại Run. Xem nhật ký trong PowerShell khác tại cùng thư mục.

~~~powershell
.\scripts\door.ps1 -Mode Check
.\scripts\door.ps1 -Mode Logs
.\scripts\door.ps1 -Mode Stop
~~~

Stop thay cho Ctrl+C. Tiến trình nền kiểm tra PowerShell chủ còn chạy và nhận cờ dừng. Khi đóng cửa sổ đột ngột, nó tự dọn dịch vụ do mình tạo, hai luật riêng theo mã phiên và khởi động lại W32Time nếu đã tạm dừng. Nếu cả tiến trình bị dừng cưỡng bức, chạy Stop để xử lý bản ghi còn lại. Dịch vụ HTTPS hay NTP được tái sử dụng vẫn do chủ cũ quản lý. Nếu UDP 123 bị chiếm mà không trả lời hợp lệ, kiểm tra Get-NetUDPEndpoint -LocalPort 123. Không tự kết thúc tiến trình lạ.

## Tự khởi động và vòng đời backend (SmartDoorRun)

Backend chạy dưới Scheduled Task `SmartDoorRun` gọi `door.ps1 -Mode Run -NoMonitor`. Task tạo tay ngoài repo sẽ giữ mặc định Windows rất dễ chết âm thầm: không trigger nên reboot/đăng nhập lại không tự chạy, `RestartCount=0` nên crash một lần là dừng hẳn, `ExecutionTimeLimit=PT72H` nên Windows tự giết backend sau 3 ngày, và `DisallowStartIfOnBatteries`/`StopIfGoingOnBatteries=true` nên rút sạc là dừng cửa. Cài/cập nhật task bằng script trong repo (idempotent: đúng cấu hình thì không đổi gì, lệch thì sao lưu định nghĩa cũ dạng XML vào `%LOCALAPPDATA%\SmartDoorTaskBackup` trước khi thay; instance đang chạy không bị đụng tới, cấu hình mới áp dụng từ lần start kế tiếp):

~~~powershell
# Chỉ đọc, không cần Administrator: kiểm tra task, sleep/hibernate AC/DC,
# pin, DHCP, MAC randomization từng profile, IP firmware so với IP Wi-Fi,
# địa chỉ backend đang bind. Exit 0=OK, 2=có cảnh báo, 1=có lỗi.
.\scripts\smartdoor_task.ps1 -Mode Preflight

# Administrator: trigger AtLogOn+30s, RestartCount 999 mỗi 1 phút,
# không giới hạn thời gian chạy, không dừng vì pin, IgnoreNew.
.\scripts\smartdoor_task.ps1 -Mode Install -WhatIf   # xem trước
.\scripts\smartdoor_task.ps1 -Mode Install           # áp dụng
.\scripts\smartdoor_task.ps1 -Mode Install -StartNow # áp dụng + chạy ngay nếu chưa chạy
~~~

Mặc định không ghim `-Address`: `door.ps1` tự chọn IPv4 Wi-Fi vật lý duy nhất lúc start, restart mỗi phút tự lành khi Wi-Fi/DHCP lên chậm. Chỉ ghim `-Address <IPv4>` khi địa chỉ đó đã reservation/static; ghim IP DHCP cũ sẽ làm mọi lần restart đều fail. Script không đổi power plan, IP/DHCP, MAC randomization, profile Wi-Fi hay firmware. Preflight báo `[FAIL]` lệch IP firmware/backend thì xử lý thủ công có giám sát theo mục Đổi mạng bên dưới (Stop → Network → nạp CameraOnly, tắt nguồn khóa), không tự xoay CA/flash. Sleep DC ngắn (ví dụ 180 giây) và MAC randomization riêng profile vẫn là rủi ro vận hành: cắm AC khi demo, tắt randomization cho profile demo và/hoặc DHCP reservation theo MAC ổn định, hoặc dùng AP/hotspot riêng theo kế hoạch demo trường.

Kiểm chứng sau Install: `Get-ScheduledTask SmartDoorRun` phải có trigger AtLogOn, `Settings.RestartCount=999`, `Settings.ExecutionTimeLimit=PT0S`, hai cờ battery đều `False`; rồi `.\scripts\door.ps1 -Mode Check` và web trả 200. Rollback: khôi phục XML đã sao lưu bằng `Register-ScheduledTask -TaskName SmartDoorRun -Xml (Get-Content -Raw <file.xml>) -Force`, hoặc gỡ hẳn bằng `.\scripts\smartdoor_task.ps1 -Mode Remove` (không dừng backend đang chạy; dừng bằng `door.ps1 -Mode Stop`). Lưu ý `door.ps1 -Mode Stop` kết thúc task với exit 0 nên restart-on-failure không tự dựng lại backend sau khi dừng chủ động; muốn chạy lại thì Start task hoặc chạy `door.ps1` thủ công.

**Đổi mạng.** Dừng các phiên cũ. Khi IP thay đổi, chạy Network. Thêm -Wifi nếu đổi cả SSID hoặc mật khẩu, nhập trong máy. Chỉ chạy khi cần thay cấu hình mạng. Công cụ sao lưu TLS và private_config.h trong backups ngoài Git, tạo CA và chứng chỉ máy chủ mới vì khóa ký CA cũ không được lưu, đồng bộ IP và NTP. Kiểm tra đúng CA mới trên laptop trước khi tin cậy, giữ xác thực TLS. Nạp lại CameraOnly rồi mới thử RelayBench. Giữ bản sao lưu riêng, không gửi lên GitHub.

~~~powershell
.\scripts\door.ps1 -Mode Network
~~~

Phần cứng đã lắp (HW-803/F1A/buck/còi/LY-03) nghiệm thu theo [checklist lạnh → không tải → LY-03 có giám sát](HARDWARE_ACCEPTANCE.md) trước khi nối khóa thật.

## Nghe và kiểm tra

~~~powershell
.\.venv\Scripts\python.exe scripts\preview_buzzer.py all
.\.venv\Scripts\python.exe scripts\preview_buzzer.py visit --seconds 6
.\.venv\Scripts\python.exe scripts\preview_buzzer.py visit --seconds 3
.\.venv\Scripts\python.exe scripts\preview_buzzer.py visit --seconds 0
~~~

Nếu không có .venv tại repo, nạp hàm bằng lệnh «. .\scripts\door_runtime.ps1» rồi dùng «& (Resolve-DoorPython)» thay cho đường dẫn Python. Dùng --list để xem tần số. [Bảng âm](../firmware/README.md#phản-hồi-bằng-còi) áp dụng cho còi PWM.

| Tình huống | Kết quả cần thấy hoặc nghe |
|---|---|
| Người mới, chưa biết mã âm | Một nốt êm báo xử lý. Hai nốt đi xuống nhẹ nhắc chỉnh tư thế, tối đa mỗi 4 giây. Hai nốt trầm đi xuống báo từ chối một lần. Hỏi người nghe họ sẽ làm gì tiếp theo. |
| A đã có quyền | Đủ hai ảnh xác nhận tạo một lần xác thực. Ba nốt lên chỉ sau kích GPIO. Hai nốt cao gấp trước khi ngắt. A đứng yên qua 3 chu kỳ trên tải giả. Mỗi lần xác thực lại khi nghỉ phải có âm nhận lượt, đếm tăng dần từ giây còn lại (tối đa 5), sau đó mở lại. Thử thêm A quay lại khi còn 3 giây rồi rời khung sau âm nhận lượt. |
| B được xác thực khi nghỉ | Hai nốt lên báo nhận lượt. Thử vào từ 5 giây và từ 3 giây. Kiểm tra lần lượt tick5 đến tick1 hoặc tick3 đến tick1, năm nốt ngắn đều nhịp và giai điệu mở khóa ngay sau giây 1, không khựng ở nốt cuối. Mất dấu B, đổi tư thế, ảnh trống vẫn giữ lượt. |
| Gián đoạn | Thử riêng thu hồi quyền, khởi động lại, ngắt mạng và tắt backend. Không mở bằng lịch cũ. Mất liên lạc không bíp còi, chỉ web báo ngoại tuyến. Xung đã kích vẫn phải tự ngắt. |
| Kiểm tra web và tốc độ | Chạy 15 phút liên tục, đánh dấu mọi lần dừng. Sau 3,5 giây ảnh cũ phải mờ và có nhãn. Sau 10 giây mất liên lạc báo ngoại tuyến. Kiểm tra tự phục hồi. |
| Thử nhiều người | Ít nhất 5 người, 10 lượt độc lập mỗi người. Thử thêm người lạ, người bị thu hồi và nhiều mặt. Tách nghiêng đầu khỏi quay sang bên ở 15° và 30°. Chấm theo lượt, không theo ảnh. |

Mỗi lượt ghi thời điểm, mã thử, điều kiện, kết quả mong đợi, request, reason, audio_start, ACK stopped (started chỉ nếu simulator/firmware cũ), pulse_ms và quan sát chốt riêng. Kiểm tra thời gian ngắt GPIO bằng dụng cụ khi có thể. Mục tiêu mở đúng từ 90%, không mở sai trong tập thử và p95 xác thực ngoài thời gian nghỉ không quá 5 giây. Chỉ đếm một lượt chờ đã nhận cho người ban đầu. Ghi riêng nguy cơ người khác đi qua sau khi người đó rời đi.

**Đo nhiệt và dòng.** Chưa có số đo của chính khóa này. Xung 4 giây và nghỉ ít nhất 6 giây tương ứng tối đa 40% thời gian cấp điện theo thiết kế. Đối chiếu thông số đúng biến thể trước khi thử lặp. Một số [LY-03 0,35 A](https://nshopvn.com/product/khoa-chot-dien-tu-ly-03-12vdc-tiet-kiem-nang-luong/) và [bản tải lớn](https://dientutuyetnga.com/products/ly-03-khoa-chot-dien-tai-lon-12v) có giới hạn khác nhau. Chưa xác minh được thì chỉ thử GPIO, relay không tải hoặc tải giả. Khi đã xác minh cho phép, dùng dụng cụ đo dòng DC và nhiệt độ phù hợp, có người giám sát, ghi dòng và nhiệt ban đầu rồi từng chu kỳ cấp/ngắt thực tế. Dừng và ngắt nguồn ngay khi quá giới hạn của linh kiện, nóng bất thường, dòng bất thường, có mùi hoặc chốt kẹt. Không coi điện áp danh định hay ACK là phép đo dòng hoặc nhiệt. Không có vòng tự kích tải trong firmware.

| Lượt | Thời gian bật / nghỉ thực | Điện áp tải | Dòng đỉnh / duy trì | Nhiệt độ môi trường / vỏ trước / sau | Chốt, âm thanh, bất thường |
|---|---|---|---|---|---|
| Chưa đo | — | — | — | — | — |

## Đối chiếu với bản kiểm thử 6fa2319

| Hạng mục | a7d3487 | Bản sau đặc tả 257e937 | Phần chưa đạt nghiệm thu |
|---|---|---|---|
| P0 · truyền ảnh, ClientDisconnect, timeout | Đã đo từng chặng, chặn ảnh dở. Lỗi biên dịch lớp TLS | Đã sửa và biên dịch. Đo capture, tuổi JPEG, khoảng ảnh, kết nối, gửi, trả lời, lỗi và lần kết nối | Tỷ lệ lỗi và p95 Wi-Fi thật |
| P0 · web | Đã tách ảnh mới, chậm, ngoại tuyến và lượt truy cập | Chromium kiểm tra ảnh cũ, khôi phục, lượt chờ và ACK | Độ mượt tại cửa |
| P1 · nhận diện | Tối ưu lượt dò roll, hướng dẫn đăng ký đa góc | Giữ YuNet, SFace, ngưỡng, margin và đối sánh nhóm | Yaw, ánh sáng, nhiều người thật |
| P1 · còi, lượt chờ, relay | Ba nhịp, mất dấu hủy lượt, 2/10 | Đã đổi 5 nhịp, giữ lượt, 4/6, kiểm tra quyền và xác nhận đầu ra | Nghe thật, chuyển động, nhiệt và dòng |
| P1 · vận hành | Còn thiếu lệnh chung | Đã có Run, Check, Stop, Logs, CameraOnly, RelayBench và Network | Kiểm tra trực tiếp trên Wi-Fi, COM và dịch vụ Windows thật |

**Đọc log.** Ghép request trên Serial với verify trong lan.log. db_auth_ms gồm kiểm tra chữ ký và giao dịch đầu. db_decision_ms gồm đối sánh, kiểm tra quyền, ghi sự kiện và commit. send_ms là thời gian trả qua ASGI, reply_ms ở ESP32 tính từ lúc ghi xong tới khi nhận xong. Các khoảng có thể lồng nhau. Check báo p50/p95 trong 15 phút và tách bộ đếm Serial tích lũy riêng. Giữ log ở máy.

**Xoay vòng log và lưu trữ sự kiện.** Mỗi lần khởi động phiên, `lan.log`/`serial.log` lớn hơn 10 MB được xoay thành `.1`–`.3` (giữ tối đa 3 bản cũ), không đụng cơ sở dữ liệu. Khung xử lý chậm hơn 800 ms ghi một dòng `slow_frame` kèm thời gian từng giai đoạn (decode/detect/embedding/liveness) để truy nguyên nhân đứng hình mà không cần bật DEBUG toàn bộ. Sự kiện trong cơ sở dữ liệu **không tự xóa**: lịch sử người dùng đang xem giữ nguyên; chính sách gom/lưu trữ dài hạn (ví dụ gộp sự kiện khung hình cũ hơn 90 ngày thành lượt truy cập, sao lưu trước khi gộp) chỉ triển khai sau demo khi đã có bản sao lưu và xác nhận của chủ máy.

### Đo gián đoạn sau aa7776c

Nạp lại bằng CameraOnly -Trace theo mục trên. Chạy liên tục hơn 15 phút sau khi nhìn thấy ảnh đầu tiên. Giữ web mở, chuyển giữa camera và lịch sử, ghi riêng lúc can thiệp vật lý. Chạy lệnh sau ở cửa sổ PowerShell thứ hai khi phiên vẫn đang hoạt động.

```powershell
.\scripts\door.ps1 -Mode Check
```

- Đọc Last 15 min trước. Xác nhận span_ms gần 900000, boots bằng 1, p95 gap dưới 1500 ms, max_gap_ms không quá 3500, processing_timeout bằng 0. Kiểm tra thêm tuổi sự kiện cuối vì khoảng im lặng chưa kết thúc chưa có trong gap. Web không báo ngoại tuyến (mất kết nối không bíp còi, chỉ báo trên web). Đối chiếu số khung khớp với Serial và trace. Không có log thì chưa thể kết luận.
- window lọc Serial theo thời gian máy tính nhận dòng. esp_p50_p95 tính cả lần truyền hỏng có số đo. backend_p50_p95 ghép bằng mã yêu cầu với sự kiện trong CSDL. Check đọc tối đa 8 MB Serial và 16 MB log máy chủ. Dòng Serial tail là thống kê cũ trên 1 MB, không cộng với window.
- p95_gap_final_request mô tả yêu cầu kết thúc khoảng trống p95. Khoảng trống còn có thể chứa các lần gửi hỏng. idle_ms đo từ lúc kết thúc POST trước tới lúc bắt đầu chụp lần này, gồm cả ACK. planned_ms chỉ là thời gian chủ động đợi. worst_write_ms đo lần ghi TLS lâu nhất. body_ms gồm chờ từ khi nhận header đến đủ ảnh, stall_ms đo lần đợi dữ liệu dài nhất. dispatch_ms và lock_ms tách hàng đợi luồng khỏi chờ khóa. db_open_ms và db_reopen_ms nằm trong hai khoảng DB, không cộng hai lần.
- Web báo chậm khi ảnh gần nhất đã 1,5 giây. Mốc hết hạn ảnh vẫn là 3,5 giây và mất liên lạc là 10 giây. Wi-Fi ps=0 xác nhận không tiết kiệm điện. jpeg_q là mức nén đang đặt, giá trị tăng làm ảnh nhỏ hơn. Giữ VGA, giới hạn 12–22 khi có mặt, tới 28 khi trống. Có thể còn ảnh đệm từ mức trước. Kiểm tra lại người có quyền, người lạ và người quay lại từ khoảng cách 50 cm trước khi thử relay.
- Bản aa7776c ngày 29/12, 556 sự kiện, 41 gap trên 3500 ms. Tại gap 4308 ms, backend đợi JPEG 3890 ms, chờ khóa 0 ms, AI 47 ms, DB đầu 16 ms, DB cuối dưới độ phân giải đồng hồ. Kết nối được dùng lại. Trong toàn cửa sổ, p95 nhận JPEG 2657 ms. Các số đo hai đầu không xác định được tỷ lệ mất gói vô tuyến.
- Đo đối chứng bằng python -m scripts.bench_https --seconds 900 --poll trên máy, dùng dữ liệu tạm. Thử riêng --seconds 45 --poll --kib-s 16 --quality 47 rồi đổi thành 28. Cùng cảnh VGA giả lập và lần ghi 4096 byte, ảnh 25816 và 14143 byte cho p95 gap 1750 và 1076 ms trên hai bản. Chỉ số chất lượng OpenCV khác thang OV3660. Đây là thử độ nhạy theo kích thước ảnh, chưa phải kết quả trên bo.

**Kiểm thử ngày 29/12.** Bản de92168 đạt 207 bài kiểm thử cục bộ trên Windows, gồm Chromium, mô hình ONNX, HTTPS, gói SNTP qua loopback và phục hồi TLS bằng dữ liệu tạm. Việc thay đổi dịch vụ Windows, tường lửa và đóng tiến trình chủ được mô phỏng. [GitHub Actions](https://github.com/ngvanhau1604/Image_Processing_FaceID/actions/runs/52452019934) đã biên dịch sketch mặc định và bốn tổ hợp relay/còi với Arduino ESP32 3.3.7. Trình biên dịch 3.3.12 cục bộ gặp lỗi DLL. Chưa nạp bo hoặc đo tải thật.

**Đo lặp trên laptop.** Dùng python -m scripts.bench_https trên hai bản với cùng script, CPU hai luồng OpenCV, HTTPS loopback, SQLite tạm, CA riêng, bỏ 3 lượt đầu rồi đo 30 lượt mỗi cảnh. Ảnh trống 5.426 byte và ảnh vẽ một mặt 13.510 byte. Chưa hiệu chỉnh thiết bị thử nên một mặt trả calibration_required. Không đo thời gian cơ khí hay tỷ lệ mở.

| Cảnh | 6fa2319 p50 / p95 (ms) | de92168 p50 / p95 (ms) |
|---|---:|---:|
| Trống | 157,91 / 197,87 | 82,84 / 103,25 |
| Một mặt | 89,50 / 133,57 | 89,92 / 135,23 |

Lần đo trước ở a7d3487 cũng cho p95 trống giảm từ 180,11 xuống 113,46 ms, một mặt từ 152,48 lên 154,27 ms. Không có bằng chứng tăng tốc đáng kể khi có mặt. Đo riêng bench_roll đạt 50/50 ảnh có vector ở cả hai bản, dùng một ảnh mẫu xoay 10 góc, mỗi góc 5 biến thể. Kết quả không đại diện cho 50 người hoặc quay mặt 3D.

## Liveness detection (chống ảnh in/video mặt)

Mặc định **quan sát** (`observe`): mỗi khung nhận diện được đều được chấm điểm MiniFASNet, ghi vào log, lịch sử web và cột `liveness_status/liveness_score/liveness_mode` của sự kiện, nhưng **không chặn mở khóa**. Người thật không phải làm thêm thao tác nào. Chỉ bật chặn sau khi đã đo đủ trên chính bộ này.

Cập nhật một lần (tải thêm hai mô hình MiniFASNet đã ghim checksum và cài `onnxruntime`):

~~~powershell
git pull --ff-only origin main
. .\\scripts\\door_runtime.ps1
& (Resolve-DoorPython) -m pip install -r requirements-smartdoor.txt
& (Resolve-DoorPython) -m smartdoor.models
.\\scripts\\door.ps1 -Mode RelayBench -Trace
~~~

Đọc điểm khi test: dòng `liveness device=door-kit mode=observe status=... score=...` trong `lan.log` (xem bằng `-Mode Logs`), khung trạng thái ảnh trên web (`Liveness: live 0.987`), và cột lý do trong Lịch sử truy cập. `status` gồm `live` (điểm thấp nhất của hai mô hình ≥ ngưỡng, mặc định 0,90), `spoof` (cả hai mô hình ≤ 0,05), `uncertain` (ở giữa), `unavailable` (thiếu/lỗi mô hình — luôn hiện rõ, không âm thầm coi như đã kiểm tra).

Kế hoạch đo trước khi chặn: (1) người thật chính diện khoảng 50 cm nhiều lượt qua vài chu kỳ mở lại; (2) ảnh in mặt người được phép đưa trước camera; (3) video mặt trên điện thoại; (4) người lạ. Ghi khoảng điểm của từng nhóm. Chỉ chuyển sang chặn khi người thật qua ổn định trên ngưỡng và ảnh giả nằm dưới ngưỡng rõ rệt; nếu hai nhóm chồng lấn, giữ quan sát và báo lại số đo thay vì hạ ngưỡng mù.

Bật chặn (chỉ sau khi đo đạt):

~~~powershell
.\\scripts\\door.ps1 -Mode RelayBench -Trace -LivenessMode enforce
~~~

Ở chế độ chặn, khung `spoof/uncertain` bị từ chối bằng lý do `liveness_retry` và còi nhắc chỉnh tư thế; khung tiếp theo luôn được chấm lại nên một lần điểm thấp không khóa cứng người thật ngoài cửa. Lượt chờ đã xác thực không bị xét lại khi mất dấu. Nếu mô hình không khả dụng ở chế độ chặn, hệ thống **mở theo nhận diện như cũ (fail-open)** kèm cảnh báo log và trạng thái trên web, vì đây là mô hình trình diễn ưu tiên thân thiện: thiếu mô hình không được khóa chủ nhà ngoài cửa; đổi lại, khi đó ảnh giả không bị chặn và trạng thái `unavailable` phải được xử lý ngay. Đổi ngưỡng bằng biến môi trường `SMARTDOOR_LIVENESS_THRESHOLD` (0,5–1) trước khi chạy, tắt hẳn bằng `-LivenessMode off`.

## Thu mẫu nhiều phiên có hướng dẫn

- Mỗi lần thu tạo một **phiên mẫu** mới, không xóa phiên cũ. Nhận diện dùng tối đa **3 phiên đang dùng gần nhất** của mỗi người; phiên cũ hơn chuyển sang lưu trữ, có thể kích hoạt lại hoặc xóa trên web.
- Người mới chỉ cần **1 phiên** là dùng được; không bắt buộc thu đủ 3 phiên. Thu thêm phiên Có kính/Không kính/Ánh sáng yếu/Khoảng cách xa để bổ sung điều kiện.
- Chế độ **Hướng dẫn theo góc** tự lọc khung real-time theo 7 góc: chính diện, quay trái, quay phải, nghiêng trái, nghiêng phải, ngửa nhẹ, cúi nhẹ. Mục tiêu khoảng 10 giây; chưa đủ góc thì tiếp tục hướng dẫn trong thời hạn phiên, không lưu bộ mẫu thiếu chính diện hoặc thiếu một phía quay. Hoàn tất khi đủ 10 mẫu và ít nhất 5/7 góc gồm chính diện + quay hai phía.
- Thu thêm cho người đã có mẫu, hoặc thu người mới, khi hiệu chỉnh đang tốt đều giữ hiệu chỉnh và dùng được ngay. Ngưỡng/biên hiệu chỉnh là thuộc tính của camera + mô hình, đã đo với phiên người lạ; khi thu người mới hệ thống kiểm tra mẫu mới không khớp hồ sơ khác ở mức ngưỡng mở trước khi lưu, nếu quá giống sẽ dừng ở `identity_conflict` và không đụng bộ mẫu hiện tại.
- **Trọng số phiên:** điểm khớp của mỗi phiên nhân với trọng số ưu tiên theo độ mới trước khi lấy điểm cao nhất: phiên mới nhất **1,00**, thứ hai **0,98**, thứ ba **0,96**. Đây là tham số thiết kế giảm nhẹ theo tuổi mẫu (template aging), không phải hằng số lý thuyết; phải kiểm chứng bằng đo người thật/người lạ. Trọng số không bao giờ làm tăng điểm. Danh sách phiên trên web hiện trọng số của từng phiên đang dùng.
- **Hiệu chỉnh tự động:** khi hiệu chỉnh đã cũ, hệ thống tự dùng lại nguyên ngưỡng/biên đã đo tại lúc khởi động backend và sau mỗi lần thu mẫu/kích hoạt lại/xóa phiên, nếu kiểm tra an toàn đạt (metadata hợp lệ, các hồ sơ tách biệt dưới ngưỡng, mẫu từng người nhất quán), ghi audit `recover_calibration_auto`. Luồng thường không có nút bấm hay terminal. Chỉ khi kiểm tra không đạt hệ thống mới chặn nhận diện, web báo rõ lý do và giữ nút **Khôi phục hiệu chỉnh cũ** ở tab Thiết bị để thử lại thủ công; vẫn không đạt thì hiệu chỉnh đầy đủ có phiên UNKNOWN. Ngưỡng không bao giờ tự hạ.
- Không lưu ảnh ứng viên; chỉ lưu vector mẫu và metadata phiên (nhãn, góc đã phủ, thời gian).
- **Hai bản giao diện:** mặc định **Bản đơn giản** thân thiện (trạng thái, đăng ký khuôn mặt, lịch sử dễ hiểu, không thông tin kỹ thuật); nút trên cùng chuyển sang **Bản đầy đủ (demo)** giữ nguyên mọi chức năng/nút bấm/chi tiết kỹ thuật. Lựa chọn được ghi nhớ trên trình duyệt.
- **Còi tại cửa** chỉ báo tương tác thiết yếu: đang xử lý, chỉnh tư thế, tiếp nhận, đếm ngược, mở khóa, sắp đóng, từ chối và tiến độ thu mẫu. Mất kết nối/backend lỗi **không bíp**; trạng thái ngoại tuyến hiện trên web.
- **Lịch sử truy cập** gộp ở máy chủ các khung liên tiếp thành từng lượt đến cửa (trạng thái trung gian không tính thất bại, mở thử tách khỏi người, tìm tên không dấu đúng người, phân trang Trang trước/Trang sau kèm tổng trang, tạm dừng cập nhật và thử lại khi lỗi; bản đầy đủ cảnh báo dữ liệu thật) bằng tiếng Việt dễ hiểu (Đã mở cửa cho…, Người lạ — không mở); điểm khớp/lý do kỹ thuật nằm trong mục **Chi tiết kỹ thuật** thu gọn ở bản đầy đủ. Lịch sử có ba danh mục: **Chung** (mọi lượt), **Thất bại** (người lạ/bị từ chối/lỗi), **Thành công** (đã cấp lệnh mở), kèm số đếm từng danh mục và tổng lượt mở cửa theo từng người trong khoảng thời gian đang lọc (mặc định toàn bộ thời gian). Có tìm kiếm theo tên/mã, sắp xếp theo thời gian/tên/kết quả và phân trang; số đếm luôn theo cùng phạm vi tìm kiếm/thời gian/người đang lọc. Bản đơn giản giữ tab, tìm kiếm và sắp xếp cơ bản; bản đầy đủ thêm bộ lọc chi tiết.
- **Đường lui:** bản ổn định trước nâng cấp là nhánh `stable-2026-12-29-liveness`. Nếu bản mới có lỗi, dừng backend, chuyển mã về nhánh đó và chạy lại RelayBench. Dữ liệu phiên mới nằm trong bảng riêng; bản cũ bỏ qua bảng này nhưng chỉ dùng mẫu gắn phiên nếu quay lui cần kiểm tra lại trên bản sao DB trước khi dùng thật.

### Checklist nghiệm thu bảo vệ
1. Thu phiên Có kính theo hướng dẫn, ghi thời gian và số góc đạt.
2. Đứng chính diện khoảng 50 cm, mở ngay không hiệu chỉnh terminal.
3. Thu phiên Không kính, kiểm tra mở cả đeo kính và tháo kính.
4. Quay mặt khoảng 15° hai phía, ghi tỉ lệ mở.
5. Người lạ thật không mở; ảnh/video điện thoại ghi liveness spoof ở observe.
6. Thu tới phiên thứ tư, kiểm tra phiên cũ vào lưu trữ và danh sách web đúng.
7. Kiểm tra độ ổn định 15 phút đối chiếu mốc trước.


### Nguyên tắc giao diện người dùng đơn giản
Bản đơn giản bỏ chọn thiết bị, mã người dùng, số mẫu, điểm số và chữ trạng thái kỹ thuật; khuôn mặt chỉ hiện Đủ/Cần bổ sung/Chưa có, quyền chỉ hiện Được vào/Chưa được vào, cửa tốt chỉ hiện chấm xanh, có vấn đề mới hiện nhãn ngắn. Mọi phần tử còn lại phải giúp người dùng quyết định hoặc hành động; chi tiết kỹ thuật chỉ ở bản đầy đủ (demo) theo nguyên tắc tối giản và tiết lộ dần thông tin. Thiết kế theo Nielsen Norman Group (trạng thái hệ thống, ngôn ngữ đời thường, tối giản) https://www.nngroup.com/articles/ten-usability-heuristics/ và WCAG 2.2 (tương phản, vùng chạm lớn; mục tiêu thiết kế 44px) https://www.w3.org/TR/WCAG22/ . Bản đầy đủ (demo) giữ quản lý thiết bị/kỹ thuật.


## Nghiệp vụ web (rà soát 29/12/2026)
- Nielsen Norman Group, 10 Usability Heuristics: https://www.nngroup.com/articles/ten-usability-heuristics/ — trạng thái hệ thống rõ, ngôn ngữ đời thường, phòng lỗi, nhận diện thay vì nhớ, tối giản.
- WCAG 2.2: https://www.w3.org/TR/WCAG22/ — nhãn/lỗi rõ, focus nhìn thấy, mục tiêu bấm đủ lớn, không truyền đạt chỉ bằng màu.
- Mẫu quản trị dữ liệu: lọc/tìm/sắp xếp/phân trang giữ ngữ cảnh, phân trang cuối danh sách, bấm tổng hợp theo người để xem chi tiết (drill-down), thao tác chính hiện rõ, lỗi có thử lại và không trắng trang.

## Tạm tắt mở cửa / nhận diện

- Thẻ **Cửa** có **Tạm tắt mở cửa** (vẫn nhận diện/ghi lịch sử/thu mẫu, không cấp mở) và **Tạm tắt nhận diện** (không nhận diện, không cấp mở, không thu mẫu).
- Thời gian: mốc nhanh 5 phút, 30 phút, 2 giờ; nhập số + phút/giờ tối đa 7 ngày; hoặc đến khi mở lại.
- Trạng thái lưu bền theo thiết bị, còn sau khởi động lại backend. Hết hạn/mở lại không tự mở bù.
- Trước khi rollback về code cũ không hiểu tạm tắt: bấm **Mở lại ngay** hoặc giữ backend dừng trong lúc rollback, vì code cũ có thể bỏ qua trạng thái tạm tắt.

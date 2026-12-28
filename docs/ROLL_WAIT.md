# Smart Door · Nhận diện khi ảnh xoay và chờ mở cửa

## Cập nhật bộ Hậu đã cấu hình

1. Dừng backend và cửa sổ LAN cũ bằng Ctrl+C. Đóng Serial Monitor. Tháo dây điều khiển relay và ngắt nguồn khóa trước khi nạp. Giữ nguyên thư mục dữ liệu riêng, chứng chỉ và cấu hình còi. Không chạy lại setup hay xóa mẫu.
2. Mở PowerShell tại thư mục dự án đã có .venv. Kiểm tra đang ở main và cây làm việc sạch. Nếu có sửa đổi riêng, bảo toàn chúng trước khi kéo bản mới. Với bộ đã cấu hình, dùng cùng IPv4 Wi-Fi đã cấp chứng chỉ.

~~~powershell
git status -sb
git pull --ff-only origin main
.\scripts\start_demo.ps1 -Mode Check
$py = ".\.venv\Scripts\python.exe"
$data = & $py -B -c "from smartdoor.storage import data_directory; print(data_directory())"
$tls = Join-Path $data 'tls'
& $py scripts\run_web.py --host 0.0.0.0 --port 8443 --cert "$tls/server.pem" --key "$tls/server.key"
~~~

3. Giữ cửa sổ đầu chạy. Mở PowerShell thứ hai bằng quyền Administrator tại cùng thư mục. Thay IP và cổng COM theo ipconfig và Device Manager. Nếu IP đã đổi, xem [cấp lại cấu hình LAN](../firmware/README.md) và dùng hồ sơ riêng đã xác minh với --enable-verified-buzzer. Không gửi nội dung private_config.h cho người khác.

~~~powershell
$ip = "192.168.1.20"
$port = "COM10"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_integrated_lan.ps1 -Address $ip -Port $port
~~~

4. Lần đầu dùng chế độ chỉ camera. Xác nhận CAMERA nếu script yêu cầu sau khi đã ngắt tải. Script chép cả sketch lẫn buzzer.h vào thư mục riêng, giữ cấu hình còi. Kiểm tra Serial 115200 có OV3660 ready, Buzzer enabled, Clock ready và phản hồi HTTPS. Nếu thấy log_only, kiểm tra hồ sơ PWM GPIO14. Mở https://<IPv4-laptop>:8443 bằng trình duyệt đã tin cậy CA riêng, chọn door-kit. Kiểm tra ảnh thẳng, xoay, mặt mờ, hai mặt, xác nhận quyền và camera_only. Chế độ này không cấp xung.
5. Ctrl+C cửa sổ LAN. Vẫn tháo relay và nguồn khóa. Để thử đường điều khiển GPIO21 HIGH đã đối chiếu cho đúng bộ này, chạy lệnh sau rồi xác nhận BENCH. Không dùng tùy chọn này cho bo khác.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_integrated_lan.ps1 -Address $ip -Port $port -RelayBench
~~~

6. Quan sát Serial và đối chiếu GPIO trước, sau đó thử relay không tải theo [hướng dẫn phần cứng](../firmware/README.md). Giữ LY-03 ngoài bài thử lặp cho đến khi xác minh định mức chu kỳ của đúng linh kiện. Kết thúc bằng Ctrl+C cửa sổ LAN để dọn luật tường lửa và khôi phục dịch vụ thời gian, rồi Ctrl+C backend.

## Hành vi tại cửa

- A mở một lần. Chờ ACK stopped. Khi A đứng yên, A không được kích lần hai. Thêm B có quyền trong lúc nghỉ. Sau hai JPEG khác nhau cùng nhận ra B, nghe hai tiếng ngắn cùng cao độ. Web báo thời gian nghỉ còn lại theo ảnh mới nhất.
- Giữ B trong khung. Nghe từng nhịp khoảng 3, 2, 1 giây, nhịp cuối cao hơn. Âm mở tăng dần chỉ phát sau khi GPIO kích thành công. Kiểm tra ACK started, stopped và pulse_ms riêng. ACK không đo được chuyển động chốt.
- Thử lại với B đến muộn, B và C đồng thời, B rời đi, B bị thu hồi quyền, người lạ, đăng ký, ngắt Wi-Fi, tắt backend, reset bo. Không phát lại các nhịp đã qua. Không có lệnh chờ lưu sẵn. Khi gián đoạn, cần xác nhận mới. Một người hợp lệ còn lại vẫn có thể được phục vụ theo chính sách nhóm.
- Backend tính mốc sớm nhất bằng giá trị lớn hơn giữa thời điểm cấp lệnh cộng 2 giây và thời điểm nhận ACK ngắt, rồi cộng 10 giây. ESP32 tự chặn 10 giây từ lần ngắt thực bằng millis(). Giữ timer cắt độc lập, có dự phòng 10 ms. Mất ACK ngắt trong cùng boot tiếp tục chặn. Khoảng nghỉ 10 giây là giới hạn hiện hành của mô hình, chưa chứng minh chu kỳ nhiệt của LY-03.
- Mỗi nhịp wait/tick3/tick2/tick1 nằm trong lý do có chữ ký của phản hồi DENIED, thời lượng relay 0. Lúc sắp hết nghỉ, thiết bị nhắm chu kỳ thu 150 ms nếu mạng cho phép. Không có timer tự phát âm hay tự mở sau mất kết nối. ESP bỏ nhịp đếm khi xử lý khung kéo dài từ 1 giây. Mạng chậm có thể làm thiếu nhịp. Mở tại phản hồi GRANTED hợp lệ đầu tiên khi đủ điều kiện, không hứa đúng từng mili giây.
- Firmware gửi X-Door-Previous là mã yêu cầu verify đã nhận phản hồi hợp lệ trước đó, hoặc reset sau lỗi. Đây là gợi ý bổ sung chỉ có thể ngắt chuỗi xác nhận. Backend vẫn kiểm tra HMAC, nonce, thời hạn, boot, khoảng cách hai ảnh tối đa 4 giây và quyền trên từng ảnh. Firmware cũ thiếu header vẫn hoạt động nhưng không có đủ tín hiệu mới. Mất xác nhận hủy chờ ngay. Ảnh mờ, mơ hồ hoặc người chưa rõ danh tính không đủ chứng minh người đã phục vụ rời đi.

## Giải thích và đo nhận diện

VGA JPEG chất lượng 12 và cấu hình xoay sensor giữ nguyên. YuNet ban đầu có thể bỏ sót mặt nằm ngang hoặc cho mốc sai khi nghiêng. SFace cần năm mốc trước khi căn chỉnh. Ảnh thẳng rõ đi một lượt. Với một mặt có đường mắt nghiêng từ 9° hoặc điểm dò dưới 0,925, thử thêm ±30°. Khi không thấy mặt hoặc đang thu mẫu, thử cả ±30°, ±90° và 180° trừ khi đã đủ bằng chứng từ chối ảnh đăng ký nhiều người. ±30° đưa độ nghiêng 15–45° về trong khoảng ±15°. Đây là roll trong mặt phẳng, không khắc phục che khuất hay quay mặt 3D. Luồng nhanh có thể bỏ sót người nằm ngang cạnh một mặt đứng rõ.

Quy đổi bốn góc khung và năm mốc về ảnh gốc. Gộp theo tâm khung và tâm cụm mốc giữa các lượt, giữ hàng YuNet điểm cao nhất. Không gộp hai mặt từ cùng một lượt. Dùng kích thước trước khi khung bao nở, đo sáng, tương phản và độ nét trên pixel gốc trong vùng mặt. Căn chỉnh SFace trên ảnh gốc, giữ profile và 128 số thực. Chưa cần đổi mẫu. Đối sánh cosine chuẩn hóa cả hai phía, lấy điểm tốt nhất mỗi người. Giữ nguyên ngưỡng, margin và xác nhận hai ảnh. Chưa có bằng chứng để thay tiền xử lý hoặc nới hiệu chỉnh.

Bật tạm $env:SMARTDOOR_DEBUG="1" trước khi chạy backend để xem số lượt dò, góc hiệu chỉnh, chỉ số chất lượng, điểm thứ nhất/thứ hai và thời gian từng bước. Tắt bằng Remove-Item Env:SMARTDOOR_DEBUG rồi khởi động lại. Chỉ dùng log cục bộ. Không ghi ảnh, vector hay khóa vào chẩn đoán. Phân biệt no_face, small/dark/blurry/overexposed/low_detail, unknown (chưa qua ngưỡng), ambiguous (chênh lệch chưa đủ), permission_denied, confirm_face và cooldown với wait_ms dương.

### Đo CPU cục bộ

Chạy python -m scripts.bench_roll với hai mô hình và scikit-image tùy chọn. Dùng mẫu astronaut có sẵn trong thư viện, VGA, 5 biến thể vị trí và mức nén mỗi góc sau lượt làm nóng. So cùng script trên 2091148 và bản mới, OpenCV 4.14.0. Không lưu ảnh hoặc vector. Số ảnh tạo được vector tăng từ 31/50 lên 50/50. Cosine thấp nhất ở −45° tăng từ 0,140 lên 0,962 so với ảnh chuẩn cùng nguồn.

| Góc | Có vector trước → sau | Trung vị ms trước → sau | p95 ms trước → sau |
| --- | --- | --- | --- |
| 0 | 5 → 5 | 29,7 → 32,5 | 47,2 → 32,8 |
| +15 | 5 → 5 | 29,8 → 32,5 | 34,8 → 33,1 |
| −15 | 5 → 5 | 29,0 → 96,3 | 33,6 → 102,2 |
| +30 | 5 → 5 | 30,1 → 104,1 | 60,2 → 107,2 |
| −30 | 5 → 5 | 33,6 → 103,4 | 38,5 → 110,3 |
| +45 | 1 → 5 | 18,2 → 163,4 | 30,2 → 165,3 |
| −45 | 5 → 5 | 32,3 → 99,5 | 38,0 → 130,3 |
| +90 | 0 → 5 | 17,3 → 163,2 | 22,1 → 166,7 |
| −90 | 0 → 5 | 17,2 → 166,8 | 20,0 → 170,5 |
| 180 | 0 → 5 | 16,9 → 159,3 | 20,7 → 168,2 |

Thời gian trên chỉ đo observe, gồm cả ca bỏ sót sớm. Một ảnh gốc và năm phép đo mỗi góc chỉ giúp phát hiện hồi quy. Chưa thể kết luận tỷ lệ nhận đúng, FAR, FRR hay p95 toàn lượt trên ESP32.

### Nghiệm thu có người thật

Dùng ít nhất 5 người đồng ý đăng ký, thêm tối thiểu 2 người lạ tự nguyện. Mỗi hồ sơ thu 5–10 ảnh rõ, thay đổi nhẹ vị trí, khoảng cách và kính. Giữ tập hiệu chỉnh riêng. Với mỗi người đã cấp quyền, thử 10 lượt tách biệt gồm chính diện, lệch vị trí, gần/xa, đổi sáng, kính nếu có và nghiêng hai chiều. Thử riêng roll 90° và 180°, nhóm, người bị thu hồi và từng người lạ. Phân biệt camera nghiêng với thay đổi góc nhìn. Không thay ngưỡng theo tập nghiệm thu.

Ghi một dòng mỗi lượt theo [mẫu CSV](SMART_DOOR_EVALUATION.md), kể cả lỗi và hết giờ. Ghi auth_ms khi có mốc đo đồng bộ. Không dùng latency_ms của khung cuối thay cả lượt. Mục tiêu ít nhất 90% cấp đúng, p95 xác thực tối đa 5 giây ngoài phần nghỉ, không cấp sai, không có xung hay mở sai. Ghi riêng lượt không quan sát được chốt, không suy diễn từ thử không tải. Báo mẫu số từng nhóm. Không đưa dữ liệu cá nhân lên Git.

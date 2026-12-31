# Giao thức Smart Door v1

ESP32 chủ động gửi một JPEG tại một thời điểm. Simulator dùng cùng giao thức. Giới hạn mỗi ảnh 1 MB, tối đa 2048 pixel mỗi chiều. Kiểm tra quyền dựa trên người được nhận diện trong toàn bộ tập người đồng ý. Thiết bị thực chỉ được mở tự động sau khi hiệu chỉnh đúng thiết bị và phiên bản mô hình.

Xem [sơ đồ luồng mở tự động](../README.md) và [phân công phần cứng](../firmware/README.md). Với `esp-demo`, simulator nhận ảnh từ sketch HTTP trước khi ký yêu cầu gửi đến backend. Với `door-kit`, chính firmware ký và gửi yêu cầu.

## Yêu cầu và phản hồi

POST /api/v1/access/verify nhận JPEG nhị phân. POST /api/v1/access/ack nhận ba dòng ASCII gồm request_id của lệnh mở, started hoặc stopped và số mili giây. Firmware hiện chỉ gửi stopped với độ dài xung do thiết bị đo để không chặn vòng chụp/báo ngắt bằng ACK started đồng bộ; backend vẫn nhận started từ simulator/firmware cũ và started gửi 0. Cả hai dùng X-Device, X-Boot, X-Request, X-Nonce, X-Sent (Unix ms) và X-Signature. Mỗi boot/request/nonce là 32 ký tự hex thường. Mỗi lần gửi ACK lại phải tạo request/nonce mới và giữ nguyên mã lệnh gốc.

HMAC-SHA256 dùng khóa 32 byte giải mã từ hex. Chuỗi ký nối từng trường bằng LF, không có LF cuối. Chữ ký hex thường. Yêu cầu ký theo thứ tự:

    v1 | đường dẫn API | device | boot | request | nonce | sent | sha256(body)

Phản hồi verify dạng text/plain 5 dòng: quyết định, lý do, thời điểm hết hạn (Unix ms), độ dài xung (0 hoặc 4000) và chữ ký. Chuỗi ký phản hồi:

    reply | device | boot | request | nonce | sent | quyết định | lý do | hết hạn | độ dài xung

Dấu | trong tài liệu biểu thị ranh giới trường. Kiểm tra thời gian UTC và thời gian chờ bằng đồng hồ đơn điệu tại thiết bị. Backend từ chối yêu cầu quá 6500 ms hoặc đi trước hơn 1000 ms. Lệnh có hiệu lực tối đa 2500 ms kể từ lúc xử lý xong, đồng thời chịu giới hạn 6500 ms từ lúc gửi. Thiết bị thật yêu cầu TLS xác minh máy chủ. Khi DB không thể ghi và commit sự kiện, backend không trả lệnh cấp quyền.

## Nhận diện và quyết định khi có nhiều mặt

YuNet dò ảnh gốc trước. Khi cần, hệ thống thử thêm tối đa năm hướng, quy đổi các mốc về ảnh gốc và gộp các phát hiện trùng giữa các hướng. Xem [chi tiết dò xoay và chờ](ROLL_WAIT.md). Hệ thống giữ tổng số mặt phát hiện, kiểm tra chất lượng và căn chỉnh riêng tối đa 8 mặt đầu theo thứ tự YuNet để giới hạn chi phí CPU. Các vector đạt yêu cầu được so cùng một lượt với thư viện mẫu hiện tại. Ngưỡng điểm và chênh lệch hai ứng viên không thay đổi. Trong phiên thu, ảnh nhiều mặt bị loại trước khi trích đặc trưng. Thiết bị thật chưa hiệu chỉnh không gán danh tính.

Hai khung liên tiếp phải cùng có ít nhất một danh tính được cấp quyền, cùng boot, cùng phiên backend, cách nhau tối đa 4 giây. Tính giao hai tập người đủ quyền, không ghép theo vị trí. Một mặt mờ, người lạ hoặc chưa có quyền không loại người khác. Khi có nhiều người hợp lệ, ghi một người đại diện và giữ kết quả từng mặt. Đăng ký nhiều mặt vẫn bị từ chối. Yêu cầu mở thử thủ công gặp ảnh nhóm sẽ bị hủy, xác thực tự động vẫn chạy.

Backend kiểm tra lại quyền mỗi ảnh. Với ảnh có người đủ quyền, lưu dấu vân tay SHA-256 để từ chối JPEG trùng trong 60 giây. Không dùng ảnh của lệnh vừa cấp làm xác nhận cho lệnh tiếp. Lệnh mở còn bị giới hạn tuổi tính từ X-Sent, tối đa 2 giây với simulator và 4 giây với ESP32. Các giới hạn này không thay thế kiểm tra người sống.

Preview quản trị trả JPEG cùng X-Face-Boxes và X-Face-Results cho đúng ảnh, không chứa vector. Nhật ký thêm face_count và bảng event_faces liên kết theo ID sự kiện và vị trí, chỉ lưu mã hồ sơ khớp và lý do từng mặt. Tên hiển thị lấy từ hồ sơ hiện tại. GET /api/v1/access/events nhận device, person, decision, reason, since (bao gồm), until (không bao gồm) theo Unix ms, before (ID nhỏ hơn) và limit 1–100. Giao thức trả lời thiết bị và ACK giữ nguyên.

## Trạng thái điều khiển

- Quyết định GRANTED được ghi trước khi gửi. Khi mất ACK, lịch sử hiển thị chưa có xác nhận. ACK stopped có thể cập nhật trực tiếp nếu mất started. ACK đến muộn không làm trạng thái lùi. Chưa có cảm biến xác nhận cửa.
- Mỗi lệnh gắn với một yêu cầu. Khi đang chạy, ảnh mới chỉ cung cấp bằng chứng nhận diện. Mất nhận diện không cắt ngang block và không cấp thêm. Nếu mất ACK ngắt, không cấp lại trong cùng boot. Boot mới vẫn phải chờ hết thời hạn tối đa của lệnh trước, xung và thời gian nghỉ, rồi xác nhận lại.
- Cả hai chế độ dùng 4 giây mở và ít nhất 6 giây nghỉ. Trong thời gian nghỉ, một phiên xác thực hoàn tất được giữ trong RAM theo thiết bị, lệnh trước và phiên bản bộ mẫu. Mất mặt, đổi tư thế hay sai nhận diện sau đó vẫn giữ lượt. Sau nghỉ, phản hồi mới có thể là GRANTED với lý do `authorized_wait` kể cả khi ảnh trống. Người được cấp lệnh nằm ở trường person, các mặt hiện tại nằm trong event_faces.
- Không lưu lượt qua khởi động lại, mất chuỗi kết nối, chuyển sang chỉ camera, mở phiên đăng ký hay thu hồi quyền. Thời hạn cứng của lượt là hết nghỉ cộng tối đa 4 giây. ACK ngắt, kiểm tra quyền và lệnh mới có chữ ký vẫn bắt buộc. Thời gian mở thực tế có thể trễ một vòng truyền ảnh.
- Mỗi chu kỳ cần xác thực mới. Cùng một người có thể đứng lại hoặc quay lại trong thời gian nghỉ, không cần ra khỏi khung. Không dùng trạng thái cũ trong held hoặc served. Khi đang cấp xung, pulse_active chỉ bảo vệ thời gian cấp điện. Không cộng dồn thời gian hoặc tích lượt qua nhiều chu kỳ. Xung thật báo quá 4 giây vẫn chặn cấp tiếp để kiểm tra.
- Với một mặt thẳng từ 150 px trên door-kit đã qua kiểm tra chất lượng, YuNet tìm lại 5 điểm ở kích thước mặt khoảng 110 px. Chỉ thử thay điểm SFace nếu điểm gốc thiếu tối đa 0,10 và đủ chênh lệch. Phải trùng vị trí, dịch từng điểm tối đa 12% cạnh ngắn, cùng ứng viên, hai vector tương đồng ít nhất 0,80 và không dưới ngưỡng. Điểm mới vẫn phải đạt ngưỡng và độ chênh đã hiệu chỉnh. Hai cách căn trên một ảnh chỉ tính là một ảnh. Dùng -Trace để xem near native, alternate, agreement và landmark_shift. Kiểm tra lại với người thật và người lạ sau cập nhật.
- Đăng ký là một phiên riêng theo người và thiết bị, hạn 3 phút. Người đăng ký lại dùng bộ mẫu cũ cho đến khi đủ bộ mới. Hủy phiên hoặc rút đồng ý xóa mẫu tạm. Trong lúc thu, cả thao tác mở thử cũng bị chặn.
- Đăng nhập quản trị dùng cookie HttpOnly, SameSite Strict, Secure khi chạy HTTPS. Danh sách người, cấp quyền, lịch sử, trạng thái máy, mở phiên thu và mở thử đều yêu cầu đăng nhập. Mở thử có thời hạn 5 giây và ghi tài khoản thao tác.

Giao diện quản trị lấy ảnh mới nhất đã xác thực và các khung YuNet từ bộ nhớ; quá 3,5 giây ảnh không còn được phục vụ. Ưu tiên duy nhất một frame đang xử lý trên mỗi nguồn. [Luồng OV3660 và đo offline](OV3660.md).

## Phản hồi có chữ ký và nhịp gửi ảnh

ESP32 gửi X-Door-Feedback phiên bản 2. Dòng lý do được ký gồm reason|cue|interval_ms|end_ms. Mốc UTC cuối chỉ dùng để lập lịch còi, bằng 0 nếu không chờ. Lịch dùng millis(), hiệu lực tối đa 2,2 giây tính từ lần chụp và được gia hạn qua phản hồi hợp lệ. Phiên bản 1 của simulator nhận ba trường đầu. X-Door-Output disabled chỉ hạ quyền, không tạo lệnh chờ ACK. Firmware 2 giây phải được nạp lại.

Chỉ ESP32 được phát tín hiệu mở và sắp ngắt. Ngắt relay chạy bằng timer độc lập. Mất ACK ngắt sẽ thử gửi lại với nonce mới, không lặp lệnh mở. Khởi động backend nạp sẵn hai mô hình nếu đã cài. Khoảng cách mục tiêu giữa các lần gửi ảnh là 600 ms khi trống, 180 ms khi cần xác nhận, 240–350 ms khi đang xử lý và 150–300 ms khi chờ. Thời gian thực còn phụ thuộc camera, HTTPS và CPU. Hệ thống bỏ qua ảnh đệm cũ trên ESP32.

Biến `SMARTDOOR_ZONE_PX` điều chỉnh kích thước tối thiểu của cạnh ngắn khung mặt theo pixel trước khi trích đặc trưng khi truy cập. Mặc định 80 px, không hạ dưới giới hạn chất lượng. Dùng kích thước khung mặt đo trên JPEG thực để hiệu chỉnh, không suy ra khoảng cách tuyệt đối. Thiết lập trước khi khởi động web. Không áp dụng vùng này vào bước thu mẫu, vẫn giữ kiểm tra chất lượng ban đầu.

## Thử trên webcam với relay giả lập

1. Đăng ký riêng A và C, cấp quyền cho cả hai tại webcam-demo. Để B chưa có quyền. Kiểm tra từng khuôn mặt và đúng thiết bị ở đầu trang.
2. A đứng cùng B qua 2–3 block. Trong lịch sử, bật **Hiện từng khung hình**. Đối chiếu thời gian, lệnh, ACK ngắt và lý do từng mặt. Không được có hai lệnh cho cùng block.
3. C vào trước khi A rời đi. Giữ B trong ảnh suốt bài. Sau hai lần xác nhận C, vẫn được cấp block. Thu hồi quyền C khi A đã đi. Block hiện tại kết thúc, không có block mới. A trở lại thì được cấp lại sau xác nhận.
4. Che mặt, để khung trống hoặc dừng web trong một block. Không cấp thêm bằng kết quả cũ. Theo dõi thông báo ngắt của simulator. Khởi động lại web, đợi giao diện kết nối lại và đối chiếu ACK. Nếu thiếu ACK, dừng và chạy lại simulator.
5. Kiểm tra ESP32 riêng theo [hướng dẫn phần cứng](../firmware/README.md). Không dùng kết quả mô phỏng để kết luận về nhiệt độ, độ trễ thực tế hoặc vị trí chốt.

## Xử lý đồng thời và ảnh xem trước

Một tiến trình backend dùng chung hai mạng ONNX. Các yêu cầu verify lần lượt giữ chỗ nonce trong SQLite, nhả khóa ghi để xử lý ảnh rồi đọc lại phiên, mẫu, quyền và trạng thái relay trong giao dịch quyết định. ACK và quản trị có thể ghi trong lúc AI chạy. Khi phiên thay đổi giữa chừng, phản hồi lỗi `context_changed` yêu cầu ảnh mới. Ảnh đến ngược thứ tự không nối tiếp xác nhận. Không chạy nhiều worker cho một cửa.

Chỉ cache ma trận vector theo phiên bản và mô hình. Trigger tăng phiên bản khi mẫu thay đổi hoặc rút đồng ý có mẫu. Quyền được đọc lại trên từng lượt. Thiết bị không được tự chạy lệnh theo bộ đếm. Còi chờ và đếm được giới hạn bởi thời gian nghỉ còn lại. `X-Preview-TTL` là số ms còn lại để hiển thị ảnh, tối đa 3500 ms. Sau 3,5 giây, ảnh đã tải được đánh dấu cũ và làm mờ. Sau 10 giây, khi đăng xuất hoặc mất kết nối máy chủ, ảnh bị ẩn. Lịch sử vẫn giữ xác nhận thiết bị, tách biệt với trạng thái trực tiếp.

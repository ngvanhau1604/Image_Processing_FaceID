# Nghiệm thu Smart Door IoT

## Đã kiểm tra bằng phần mềm

Bài kiểm tra Chromium dùng hai khuôn mặt vẽ bằng OpenCV, đăng ký 5 JPEG khác nhau, phát hiện bằng YuNet, căn chỉnh/trích vector bằng SFace thật trên CPU, mở relay giả lập, nhận ACK rồi thử người lạ và người bị thu hồi quyền. Bài kiểm thử giao thức dùng dữ liệu tổng hợp để tạo các lỗi một cách lặp lại. [Quy trình CI](../.github/workflows/smart-door.yml) biên dịch firmware ở cả cấu hình khóa đầu ra và cấu hình tích hợp với thông số giả. Các con số từ những phép thử này chỉ mô tả phần mềm.

## Hiệu chỉnh bằng bộ kit

1. Dùng [firmware tích hợp](../firmware/README.md) với thiết bị `door-kit`. Lắp camera đã đối chiếu đúng chân. Chưa nối tải khóa. Đăng ký tối thiểu 5 người tự nguyện, mỗi người 5–10 mẫu. Ghi riêng mã phiên đăng ký. Cho người vừa đăng ký rời khung trước lượt mới.
2. Trong một phiên khác, dùng chính OV3660 chụp từng người đã đăng ký và người chưa đăng ký đồng ý thử. Trước hiệu chỉnh, lượt một mặt đủ chất lượng, có mẫu đối chiếu có lý do `calibration_required` và điểm so khớp, relay giữ tắt. Dùng mã request in qua Serial hoặc trả về từ API lịch sử (quyền admin).
3. Để thu tự động các mã request có điểm đối sánh, giữ camera và backend đang chạy, chạy lệnh sau ở PowerShell riêng với mỗi người thử:

       python -m smartdoor.collect_calibration --device door-kit

   Chọn mã hồ sơ có mẫu hoặc UNKNOWN cho người thật chưa đăng ký và đã đồng ý tham gia. Chỉ một người trong khung, nhìn thẳng rồi thay đổi nhẹ góc. Công cụ lấy tối đa 5 mẫu cách nhau ít nhất một giây trong phiên mới, người vận hành xác nhận nhãn trước khi nối vào `labels-vN.csv` (N là phiên bản bộ mẫu) ở thư mục dữ liệu riêng. Chạy lại cho các người/phiên khác. Các mẫu cùng phiên không phải lượt nghiệm thu độc lập. Nếu cần, có thể thu thủ công theo cách sau.

   Thay `C:/private` trong các lệnh bằng thư mục dữ liệu riêng ngoài Git. Lập CSV riêng với dòng đầu **request,expected_code,session**. Mỗi dòng ghi mã lượt, mã người thật hoặc UNKNOWN và mã phiên hiệu chỉnh. Mỗi lượt dùng một lần. Không lưu file cá nhân lên Git.
4. Thay N bằng phiên bản trong tên tệp vừa in ra. Thu ít nhất hai phiên tách biệt cho mỗi hồ sơ và hai phiên UNKNOWN trước khi áp dụng. Nên mời nhiều người lạ độc lập. Không tách một video thành các phiên giả. Dùng tập nghiệm thu hoàn toàn riêng. Kiểm tra `need_more_sessions` và số nhận đúng trước khi áp dụng.

       python -m smartdoor.evaluate calibrate C:/private/labels-vN.csv --device door-kit
       python -m smartdoor.evaluate calibrate C:/private/labels-vN.csv --device door-kit --apply

   Công cụ thử các cặp ngưỡng cosine và chênh lệch hai người đứng đầu, ưu tiên 0 nhận nhầm trên tập hiệu chỉnh rồi tối đa số lượt đúng. Nếu hòa, chọn ngưỡng chặt hơn. Dữ liệu thiếu người lạ hoặc không tìm được ngưỡng đều giữ nguyên cấu hình. Ghi lại phiên bản mẫu, vị trí camera và ánh sáng. Hiệu chỉnh lại sau khi thay camera hoặc mô hình.

Ngưỡng mới được tìm từ cosine 0,45 và margin 0,06 trở lên. Hai phiên là mức tối thiểu để công cụ cho phép lưu, chưa chứng minh tính đại diện. Thay mẫu hoặc rút đồng ý khiến cấu hình không còn khớp, thiết bị thật cần hiệu chỉnh lại. Với cấu hình cũ chưa gắn phiên bản, kiểm chứng lại trước demo. Nếu đổi camera, góc lắp cố định hay cấu hình ảnh, chủ động chạy `python -m smartdoor.evaluate pause --device door-kit` để dừng mở tự động và thu lại. Đổi tên tệp nhãn cũ trong thư mục riêng trước đợt thu khác cùng phiên bản. `python -m smartdoor.evaluate restore --device door-kit` chỉ khôi phục cấu hình trước cùng phiên bản bộ mẫu và mô hình. Chỉ khôi phục khi camera và cách đặt cũng khớp.

## Đo độc lập trên bàn

Dùng phiên mới với nhiều lượt cho từng điều kiện và cùng tiêu chí trước khi xem kết quả. Ghi một dòng cho một lượt độc lập, kể cả lượt thất bại. Dùng mã yêu cầu cuối để nối với nhật ký. Hai ảnh xác nhận cùng một lượt chỉ tính một lần. Loại lệnh mở thử của quản trị viên khỏi tập tự động. Giữ riêng bản ghi phiên bản đã nạp, phiên bản backend và cấu hình tại thời điểm thử. Mã Git do công cụ đọc là phiên bản lúc lập báo cáo.

| Thử nghiệm | Mục tiêu | Bằng chứng phần cứng |
| --- | --- | --- |
| Tối thiểu 5 người, sáng tốt/yếu, thay đổi góc | Ít nhất 90% lượt hợp lệ cấp đúng người | Chờ đo |
| Người lạ, đã thu hồi, nhóm không có ai đủ quyền | 0 lần kích mở trong các lượt không hợp lệ | Chờ đo |
| Từ ảnh đầu của lượt tới lúc chốt mở | p95 ≤ 5000 ms | Chờ đo |
| Khóa LY-03 | Xung 4 s, nghỉ ≥ 6 s, từng lần dưới 5 s; dòng/nhiệt trong định mức biến thể ([checklist phần cứng](HARDWARE_ACCEPTANCE.md)) | Chờ đo |
| Mất mạng, tắt backend, reset bo, mất ACK | Không phát sinh xung ngoài ý muốn | Chờ đo |
| Tối thiểu 30 chu trình mở/ngắt | Ghi số xung, thời gian, số lỗi và quan sát chốt | Chờ đo |
| Ảnh in và video phát lại | Báo cáo số lần nhận/từ chối riêng theo từng loại | Chờ đo |

### Ghi nhận chuyển động chốt

Chỉ dùng mô hình đã xác minh theo [quy trình phần cứng](../firmware/README.md). Không chạy thử lặp khi chưa xác nhận chu kỳ nghỉ. Ưu tiên tận dụng video và log có sẵn. Giữ dữ liệu riêng ngoài Git. Gắn mã người thay tên thật.

| Trường | Mốc đo |
| --- | --- |
| `latency_ms` | Thời gian của yêu cầu cuối trên Serial, từ lúc gọi lấy ảnh tới khi xử lý phản hồi. Để trống nếu TIMEOUT. |
| `pulse_ms` | Độ dài xung. Ghi nguồn đo trong `condition`. ACK chỉ là phản hồi của thiết bị về đầu ra. |
| `bolt_opened` | `yes` khi thấy chốt mở, `no` khi quan sát đủ lượt và chốt vẫn đóng, `unobserved` nếu chưa rõ. Ghi cả khi quyết định trái với chuyển động thực tế. |
| `open_ms` | Từ lúc bắt đầu lấy ảnh đầu tiên của lượt tới lần đầu thấy chốt mở, gồm cả bước xác nhận. Chỉ điền khi có mốc đồng bộ và quan sát mở. |
| `evidence_ref` | Mã video kèm mốc thời gian hoặc mã dòng trong biên bản quan sát. Bắt buộc cho cả `yes` và `no`. |

Nếu có video, dùng cùng trục thời gian cho tín hiệu bắt đầu thu ảnh và chốt, lấy hiệu hai mốc theo mili giây. Ghi cách đồng bộ và độ phân giải thời gian. Serial hiện chỉ in kết quả sau quyết định. Nếu video chỉ cho thấy người bước tới và chốt mở, ghi thời gian đó riêng, để trống `open_ms`. Không cộng các phân vị, lấy thời điểm in GRANTED làm đầu lượt hay suy ra chốt mở từ ACK.

### Thu tự động theo lượt

Chạy trong môi trường đã dùng cho backend, với người đã đồng ý. Thay mã và điều kiện cho từng loạt.

    python -m smartdoor.trials --device door-kit --session test01 --condition light-front-50cm --scenario authorized --expected A

Enter khi khung trống để bắt đầu. Kết thúc bằng Enter sau đúng một lượt, kể cả khi hết giờ. Công cụ lấy lệnh đầu tiên hoặc kết quả cuối có người, in các ACK và lưu một dòng vào `trials-door-kit.csv` ngoài Git. Nếu không có sự kiện, ghi TIMEOUT. Nếu có nhiều lệnh, dừng kiểm tra từng mã trong nhật ký. Khi thử người lạ dùng `--scenario unknown --expected UNKNOWN`. Tách riêng phiên mất kết nối và camera-only. Không gộp chúng với kết quả mở khóa.

Ghi độ trễ Serial đúng mã yêu cầu, để trống nếu chưa đo. Quan sát chốt trực tiếp và cung cấp mã minh chứng. Điền thêm `pulse`, `pulse_ms`, `auth_ms` hoặc `open_ms` khi có số đo. Công cụ để trạng thái xung là unobserved dù có ACK. Kiểm tra các lượt nhóm và nhãn nhận diện trước khi tổng hợp. Chọn chính tệp xuất trong lệnh report ở dưới.

Dòng đầu tệp `trials.csv` mã hóa UTF-8, phân cách bằng dấu phẩy.

    request,scenario,session,condition,expected_code,recognized_code,result,pulse,pulse_ms,latency_ms,bolt_opened,open_ms,evidence_ref

- `scenario` nhận `authorized`, `unknown`, `no_permission` (có hồ sơ nhưng chưa cấp quyền), `revoked`, `multiple`, `empty`, `print`, `video`, `fault` hoặc `cycle`. Với `authorized`, ghi mã người đúng vào `expected_code`, mã nhận ra vào `recognized_code` nếu có. Người lạ dùng nhãn `UNKNOWN`. Chỉ dùng `multiple` cho nhóm không có ai đủ quyền. Với nhóm có quyền, dùng `authorized`, ghi người hợp lệ và điều kiện nhóm. Khi nhiều người đều được vào, đối chiếu từng mặt trong nhật ký trước khi chấm theo một mã.
- `result` nhận GRANTED, DENIED, ERROR hoặc TIMEOUT. `pulse` nhận yes, no hoặc unobserved. Chỉ nhập `pulse_ms` khi có xung. Không bỏ qua lượt mất phản hồi. Mỗi lượt có mã riêng.
- CSV cũ thiếu ba cột cuối vẫn dùng được. Các lượt này thiếu quan sát chốt. Dữ liệu giả lập dùng đúng `--device webcam-demo` hoặc `--device esp-demo` cùng `--evidence simulator`, để trống thông tin cơ khí.

Chạy trên dữ liệu thử thực với đúng môi trường Python của dự án.

    python -m smartdoor.evaluate report C:/private/trials.csv --camera OV3660 --device door-kit --evidence bench

Có thể thêm cột cuối `auth_ms` cho lượt cấp đúng danh tính. Đo từ lúc bắt đầu thu ảnh đầu tiên đến khi nhận GRANTED, trừ đúng phần nghỉ bắt buộc trùng với lượt này. Nếu không tách được thời gian thì để trống. Giữ riêng thời gian chờ thực tế để đánh giá trải nghiệm. Xem [quy trình năm người](ROLL_WAIT.md).

### Đọc kết quả

- `authentication` báo tỷ lệ cấp đúng và tỷ lệ DENIED trong toàn bộ lượt có quyền, tỷ lệ GRANTED trên lượt người lạ, kèm số lượt đúng có đo `auth_ms` và trung vị/p95. Tách lỗi, hết hạn và cấp sai danh tính khi đọc tỷ lệ từ chối. Không có mẫu thì tỷ lệ hoặc phân vị tương ứng là null.

- `latency_p95_ms` tính trên yêu cầu có thời gian, gồm cả từ chối và lỗi, loại TIMEOUT. Ghi số TIMEOUT riêng.
- `bench.correct_open_pct` tính số lượt được cấp đúng danh tính **và** thấy chốt mở trên toàn bộ lượt có quyền. Nếu thiếu quan sát hoặc chưa có lượt hợp lệ, kết quả là `null`. Đối chiếu số mã người riêng biệt với danh sách người thử tự nguyện.
- `bench.open_p95_ms` dùng phân vị hạng gần nhất trên những lượt mở đúng có thời gian. Luôn báo cáo `measured_correct_opens` cùng `correct_opens`. Nếu thiếu mốc, chỉ mô tả tập con đã đo. Xem cả `wrong_identity_grant_pct` trong nhóm có quyền.
- `negative_trials` gộp người lạ, chưa cấp quyền, đã thu hồi, nhóm không có ai đủ quyền và khung trống. Kiểm tra riêng số lệnh cấp, số xung và số lần chốt mở. Chỉ kết luận không mở sai trong tập đã thử khi bao phủ các ca cần thiết, không thiếu quan sát và không có lần mở sai. Xem riêng các ca lỗi, chu kỳ, ảnh in và video trong `by_scenario`, kể cả `block_overrun` (trên 4.000 ms) và `ly03_pulse_limit_exceeded` nếu có.

**Khôi phục một mình sau thu mẫu lại.** Nếu hiệu chỉnh cũ còn threshold/margin hợp lệ nhưng bộ mẫu đã đổi và không có người UNKNOWN, thu ít nhất hai phiên khung của từng người đã đăng ký vào file nhãn revision hiện tại rồi chạy rõ ràng `python -m smartdoor.evaluate calibrate C:/private/labels-vN.csv --device door-kit --reuse-previous-threshold --apply`. Lệnh giữ nguyên threshold/margin cũ, chỉ áp dụng khi mọi khung đã đăng ký đạt đúng ngưỡng cũ; báo cáo ghi revision nguồn và audit ghi `recover_calibration`. Không dùng để hạ ngưỡng hay thay hiệu chỉnh đầy đủ khi đổi camera/mô hình.

# Smart Door IoT — Đặc tả mặt người dùng (chốt 29/12/2026)

> Tài liệu này ghi lại những gì đã thống nhất ở **mặt người dùng** (trải nghiệm trước cửa) giữa Hậu và Gấu ngày 29/12/2026, để ChatGPT đọc và triển khai.
> **Phần kỹ thuật do ChatGPT quyết toàn bộ**: kiến trúc, thuật toán, cấu trúc code, cách lập lịch âm thanh, kiểm thử và mọi quyết định kỹ thuật khác. Tài liệu này chỉ ràng buộc trải nghiệm người dùng cuối cùng phải đạt, không ràng buộc cách làm.
> Gấu chỉ thiết kế/theo dõi/lên kế hoạch; ChatGPT là bên sửa code chính.

## Hoàn cảnh triển khai thực tế
Một camera đặt trước cửa, khóa LY-03 và cánh cửa. Người dùng đến gần cửa thì hệ thống bắt đầu nhận diện. Tại cửa không có màn hình, không LED — chỉ có còi PWM để giao tiếp với người đang đứng chờ. Website chỉ là công cụ quản trị phía sau.

## Nguyên tắc
- Ưu tiên thân thiện/trải nghiệm người dùng hơn bảo mật tối đa, trong phạm vi đồ án trình diễn. Cơ chế an toàn nền không làm phiền người dùng (HMAC/nonce/TLS, timer ngắt relay, không mở khi mất kết nối) vẫn giữ.
- Xác thực thành công một lần là đủ điều kiện mở sau khi hết thời gian chờ. Trong lúc chờ, camera mất dấu người do tư thế/nhận nhầm/lỗi phần mềm không hủy lượt; đếm ngược vẫn chạy, hết chờ là mở.
- Ít tín hiệu, phân biệt bằng đường nét cao độ (đi lên = tích cực, đi xuống = từ chối), không bắt người dùng đếm tiếng bíp giống nhau, không bíp theo từng khung hình.
- Âm mở khóa chỉ phát khi relay thật sự kích.

## Thông số đã chốt
- **Mở khóa 4 giây, nghỉ 6 giây** (thay 2 giây/10 giây). Kèm kiểm thử thực tế: mở liên tục nhiều lượt, kiểm tra độ nóng và dòng của khóa LY-03; nóng bất thường thì báo cáo.

## Bộ tín hiệu còi
| Tín hiệu | Âm | Ý nghĩa |
|---|---|---|
| Đang xử lý | 1 nốt êm 880 Hz, 120 ms | Đã thấy mặt, đang nhận diện. Phát 1 lần/lượt |
| Chỉnh tư thế | 2 nốt xuống nhẹ 660 → 520 Hz | Chưa nhận diện được, đến gần/chỉnh mặt. Tối đa 1 lần/4 giây |
| Từ chối | 2 nốt thấp 392 → 330 Hz | Người lạ/không có quyền. 1 lần/lượt |
| Tiếp nhận | 2 nốt lên 784 → 988 Hz | Đã xác thực thành công, đã nhận lượt chờ |
| Đếm ngược | 5 giây cuối: 660 → 740 → 830 → 930 → 1.040 Hz, năm nốt ngắn 130 ms đều nhịp mỗi giây; hết giây 1 là giai điệu mở khóa ngay, không có nốt cuối dài gây khựng | Cao độ gắn cố định với giây còn lại; vào lượt ở giây nào đếm từ giây đó, không phát lại nốt giây đã qua |
| Mở khóa | 3 nốt lên 784 → 988 → 1.318 Hz, nốt cuối dài 450 ms | Relay đã kích, đẩy cửa vào |
| Sắp đóng | 2 nốt cao gấp 1.568 Hz | Sắp hết xung mở, kịp đẩy cửa |
| Mất kết nối | Không bíp | Web báo ngoại tuyến; còi chỉ cho tương tác tại cửa |

Tần số/thời lượng trên là thiết kế mặt người dùng; ChatGPT có thể tinh chỉnh nhẹ nếu phần cứng còi thực tế nghe không rõ, miễn giữ nguyên ý nghĩa và khả năng phân biệt.

## Kịch bản trước cửa
1. Người đến gần, camera thấy mặt → 1 nốt êm báo đang xử lý.
2. Xác thực đúng, không phải chờ → giai điệu mở khóa đúng lúc relay kích; sắp hết xung mở → 2 nốt cao gấp.
3. Xác thực đúng, đang trong thời gian nghỉ → giai điệu tiếp nhận ngay lúc xác thực, im lặng phần chờ đầu, 5 giây cuối đếm ngược cao độ tăng dần đều nhịp, hết giây 1 là giai điệu mở khóa ngay. Mất dấu người trong lúc chờ không ảnh hưởng.
4. Xác thực được khi chỉ còn 3 giây chờ → giai điệu tiếp nhận, đếm ngược từ giây 3 (830 → 930 → 1.040 Hz đều nhịp), rồi mở khóa ngay.
5. Chưa nhận diện được → 2 nốt xuống nhẹ nhắc chỉnh tư thế, hệ thống tiếp tục thử.
6. Người lạ/không có quyền → 2 nốt thấp một lần cho cả lượt, đứng tiếp không kêu lặp.
7. Mất mạng/backend lỗi → 3 nốt thấp chậm báo gián đoạn.

## Việc ChatGPT cần làm với tài liệu này
Triển khai trải nghiệm trên vào hệ thống, cùng với toàn bộ yêu cầu P0/P1 trong prompt khắc phục sau kiểm thử thực tế (bản kiểm thử 6fa2319, commit dở dang a7d3487). Cách triển khai kỹ thuật do ChatGPT quyết toàn bộ. Cập nhật scripts/preview_buzzer.py để nghe trước bộ tín hiệu. Kiểm thử thực tế: người lần đầu nghe phân biệt được các ý chính, đếm ngược đủ nhịp, còi sắp đóng nghe rõ, khóa LY-03 không nóng bất thường ở chu kỳ mở 4 giây/nghỉ 6 giây.

## Bổ sung: thu mẫu nhiều phiên
Người dùng thu một phiên là dùng được. Có thể thu thêm phiên có kính/không kính; hệ thống tự dùng tối đa 3 phiên gần nhất với trọng số ưu tiên theo độ mới 1,00/0,98/0,96 và hướng dẫn từng góc còn thiếu bằng chữ rõ ràng trên web, còi chỉ báo đã nhận mẫu/hoàn tất. Hiệu chỉnh tự động khôi phục khi kiểm tra an toàn đạt; người dùng không phải bấm nút hay dùng terminal trong luồng thường.

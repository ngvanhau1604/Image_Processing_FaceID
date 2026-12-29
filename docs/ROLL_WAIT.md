# Smart Door · Nhận diện xoay và lượt chờ

[Quy trình vận hành, tín hiệu và kiểm thử hiện hành](DOOR_RUN.md) · [Đặc tả 29/12](USER_FACING_SPEC_2026-12-29.md) · [Giao thức](SMART_DOOR_PROTOCOL.md).

## Giải thích và đo nhận diện

Giữ VGA JPEG chất lượng 12 và hướng OV3660. Khi đường mắt nghiêng từ 9° đến 45°, ưu tiên hiệu chỉnh 30° theo dấu góc nghiêng. Lúc trống kéo dài, dò thêm một hướng mỗi ảnh, lần lượt qua cả năm hướng. Phiên đăng ký và chốt chống mở lặp vẫn dùng dò đầy đủ. Xoay trong mặt phẳng ảnh hỗ trợ roll. Để hỗ trợ yaw, thu mẫu quay nhẹ hai phía trên camera thực.

Quy đổi bốn góc khung và năm mốc về ảnh gốc. Gộp theo tâm khung và tâm cụm mốc giữa các lượt, giữ hàng YuNet điểm cao nhất. Không gộp hai mặt từ cùng một lượt. Dùng kích thước trước khi khung bao nở, đo sáng, tương phản và độ nét trên pixel gốc trong vùng mặt. Căn chỉnh SFace trên ảnh gốc, giữ profile và 128 số thực. Chưa cần đổi mẫu. Đối sánh cosine chuẩn hóa cả hai phía, lấy điểm tốt nhất mỗi người. Giữ nguyên ngưỡng, margin và xác nhận hai ảnh. Chưa có bằng chứng để thay tiền xử lý hoặc nới hiệu chỉnh.

Bật tạm $env:SMARTDOOR_DEBUG="1" trước khi chạy backend để xem số lượt dò, góc hiệu chỉnh, chỉ số chất lượng, điểm thứ nhất/thứ hai và thời gian từng bước. Tắt bằng Remove-Item Env:SMARTDOOR_DEBUG rồi khởi động lại. Chỉ dùng log cục bộ. Không ghi ảnh, vector hay khóa vào chẩn đoán. Phân biệt no_face, small/dark/blurry/overexposed/low_detail, unknown (chưa qua ngưỡng), ambiguous (chênh lệch chưa đủ), permission_denied, confirm_face và cooldown với wait_ms dương.

### Kết quả lịch sử trước bản 29/12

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

# Đo nhận diện nhiều lượt (Đợt 1, kế hoạch 01/01/2027)

Mục tiêu: biến cảm nhận "ổn/chưa ổn" thành số liệu lặp lại được, ưu tiên
**0 lượt mở sai người** hơn tỷ lệ khung đạt. Không hạ ngưỡng 0,72, không
nới khoảng cách người thứ hai (margin), không tắt kiểm tra người thật.

## Công cụ

`python -m smartdoor.trials --session <phiên> --condition <điều kiện>
--scenario <kịch bản> --expected <mã người|UNKNOWN>` chạy trên laptop.
Mỗi lượt người điều khiển phân định ghi một dòng CSV gồm kết quả, mã người
nhận diện, và phân bố điểm của lượt: số khung, số khung có điểm, điểm cao
nhất/trung vị/mốc 10%, tỷ lệ khung đạt ngưỡng, margin nhỏ nhất, trạng thái
kiểm tra người thật, thời gian từ mặt xuất hiện tới cấp mở, các lý do.
CSV cũ thiếu cột đo được tự bổ sung cột trống, không mất dòng cũ.

Kịch bản hợp lệ: `authorized`, `unknown`, `no_permission`, `revoked`,
`multiple`, `empty`, `print`, `video`, `fault`, `cycle`.

## Điều kiện chuẩn và lượt độc lập

- Vị trí giữa khung 45–50 cm, sáng hướng vào mặt, nền sạch.
- Một lượt độc lập bắt đầu từ khung trống, sau khi hết lượt giữ/nghỉ của
  lượt trước; lượt nhiễm thời gian nghỉ không tính là lượt độc lập.
- Ghi khoảng cách/ánh sáng/góc vào `--condition` cho từng lượt.
- Phân biệt cấp mở trực tiếp với lượt giữ (`authorized_wait`).

## Ma trận cần đo (cần người thật, không mô phỏng thay)

1. Mỗi người demo: 10 lượt chuẩn. Cổng đề xuất: ít nhất 9/10 cấp mở trực
   tiếp, **0 lượt mở sai**. Ghi điểm trung vị/mốc 10%/tỷ lệ khung đạt
   ngưỡng/margin/thời gian cấp mở.
2. Điều kiện phụ: lệch vị trí, quay nhẹ, sáng thay đổi, rời rồi quay lại,
   người đứng kèm, khung trống.
3. Không nhận nhầm (cổng cứng): người lạ, người đã đăng ký nhưng không có
   quyền/tạm khóa, hai người cùng khung, ảnh tĩnh, video phát lại. Một
   lượt mở sai = không đạt toàn bộ, dừng đánh dấu ổn định, tìm nguyên
   nhân gốc trước khi đo tiếp.
4. Đúng người bỏ sót một số khung không tự động không đạt nếu đủ khung
   đúng xác nhận trong lượt; chỉ không đạt trải nghiệm khi lặp lại không
   mở được.

## Trạng thái tại thời điểm lập

- Chưa chạy ma trận người thật: cần Hậu đứng cửa theo từng lượt (Nhật chỉ
  khi sẵn sàng và mẫu/quyền đã khép). Không bịa số liệu test người.
- Kiểm tra người thật đang ở chế độ quan sát (observe), chưa chặn ảnh/video
  giả tuyệt đối; kết quả `print`/`video` phải báo kèm giới hạn này.

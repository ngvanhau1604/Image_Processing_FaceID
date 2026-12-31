# Smart Door · Nghiệm thu phần cứng bộ đã lắp

Áp dụng cho bộ của Hậu: adapter 12 V/2 A, relay HW-803 cuộn 12 V jumper **H**
(kích HIGH), buck LM2596 hạ 12 V → 5 V cho ESP32-S3, còi trần 2 chân
(GND + GPIO14), khóa LY-03. Đây là mô hình trình diễn có người giám sát,
không phải khóa cửa thật. ACK, tiếng còi và log **không** chứng minh chốt
đã dịch chuyển; phải quan sát chốt và đo điện riêng.

Thứ tự bắt buộc: **lạnh (không điện) → từng khối không tải/tải giả →
LY-03 có giám sát**. Không bỏ qua cổng nào. Bất kỳ mục "dừng" nào xảy ra
thì ngắt adapter 12 V trước, ghi lại hiện tượng, không thử lại để "xem có
hết không".

## Sơ đồ đích (đối chiếu từng dây, không đấu theo màu đoán)

```text
Adapter 12 V (tâm dương, đo xác nhận) ── đỏ +12 V ── cầu chì F1A250V ──┬─ relay DC+
                                                                      ├─ relay COM
                                                                      └─ buck IN+
Adapter đen GND (điểm sao) ─┬─ relay DC-      buck OUT+ 5,0 V ── ESP32 5V (chỉ khi tháo USB)
                            ├─ buck IN-/OUT-  buck OUT- ──────── ESP32 GND
                            ├─ ESP32 GND      GPIO21 ─────────── relay IN
                            ├─ LY-03 đen      relay NO ───────── LY-03 đỏ (+)
                            ├─ còi chân −     GPIO14 ─────────── còi chân + (sau khi xác minh loại/dòng)
                            └─ diode anode    diode cathode (vạch bạc) ── LY-03 đỏ
Relay NC: không nối, cách điện đầu dây.
```

Cảnh báo cứng:

- **Không bao giờ cấp ESP32 bằng USB và buck cùng lúc.** Nạp firmware/đọc
  Serial qua USB thì tháo dây buck OUT+ khỏi chân 5V của ESP32 (tắt adapter
  thôi chưa đủ) và tháo relay IN + nguồn khóa theo prompt của script.
  Chạy bằng buck thì tháo cáp USB.
- Cầu chì **F1A phải lắp nối tiếp dây đỏ +12 V trước mọi lần cấp điện cho
  relay/khóa/buck toàn mạch**. Không tăng trị số cầu chì để hết đứt; đứt
  cầu chì là kết quả kiểm tra thất bại, phải tìm nguyên nhân.
- Không cấp 12 V vào ESP32/GPIO, không nối LY-03 trực tiếp vào GPIO,
  không đổi jumper relay khỏi H khi đang có điện.

## Cổng 0 · Lạnh, không điện (adapter rút, USB rút)

- [ ] Đọc nhãn thật từng linh kiện và ghi lại: LY-03 (điện áp, dòng 0,35 A
      hay biến thể 0,8 A, giới hạn thời gian cấp/chu kỳ nghỉ nếu có),
      HW-803 (cuộn 12 V, jumper H, định mức tiếp điểm DC), diode (mã thật,
      không suy từ hình dáng; nếu là 1N4007 ghi rõ), tụ hóa 470 µF
      (**điện áp định mức in trên vỏ**; không đọc được hoặc ≤ điện áp nút
      sẽ nối thì không nối tụ đó), tụ phim 220 nF/100 V, BC337-25 nếu dùng.
- [ ] Đối chiếu từng dây với sơ đồ đích bằng mắt + đo thông mạch: F1A nằm
      trên dây đỏ trước điểm chia; COM/DC+/buck IN+ cùng phía sau cầu chì;
      NO → dây đỏ LY-03; GND chung một điểm sao; NC cách điện; không sợi
      dây thừa chạm nhau, đầu JST-XH đúng cực đỏ = +.
- [ ] Diode song song tại khóa: vạch bạc (cathode) về dây đỏ, anode về
      GND. Đo chế độ diode khi đã tách một đầu: thông một chiều, ngược
      không thông. Diode ngược chiều = ngắn mạch qua tiếp điểm relay khi
      đóng — đây là lỗi phải bắt ở cổng này, không phải bằng cầu chì.
- [ ] Tụ hóa (nếu nối): vạch âm về GND, đúng nút đã chốt trong sơ đồ kỹ
      thuật; không tự thêm tụ vào nút chưa chốt. Tụ phim không phân cực.
- [ ] Đo điện trở +12 V–GND và +5 V–GND (mạch lạnh): không ngắn mạch cứng
      (số đo tụ nạp tăng dần là bình thường; ~0 Ω đứng yên là dừng).
- [ ] Kiểm tra cơ khí: chốt LY-03 trượt tự do bằng tay, không kẹt, dây
      không căng/kẹp, module không chạm vật dẫn điện, tản nhiệt buck
      không chạm dây.

## Cổng 1 · Từng khối, không tải khóa

Mỗi khối cấp điện riêng, LY-03 chưa nối. Ghi số đo vào bảng cuối trang.

### 1A. Adapter + buck (ESP32 chưa nối)

- [ ] Đo adapter không tải: đúng cực tâm dương, điện áp ghi lại (quanh
      12 V). Sai cực → dừng, không "đảo dây cho chạy".
- [ ] Chỉ cấp buck qua F1A: chỉnh/đo OUT **5,0 V** không tải, đúng cực
      OUT+/OUT−. Sau đó tải giả (điện trở/đèn) kéo dòng tương đương ESP32:
      điện áp giữ 4,75–5,25 V, buck không nóng bất thường, không sụt khi
      tải thay đổi. Khóa vị trí biến trở sau khi đạt.
- [ ] Chỉ sau 1A đạt mới được nối buck OUT+ vào ESP32 5V, và chỉ khi USB
      đã tháo. Lần đầu chạy buck: quan sát ESP32 boot, Wi-Fi, camera ổn
      định ≥ 5 phút, không reset/brownout, đo lại 5 V tại chân ESP32.

### 1B. ESP32 + camera (USB, relay/còi/buck tháo)

- [ ] Nạp CameraOnly, kiểm tra ảnh thẳng (xoay 180°), nhận diện người có
      quyền, người lạ bị từ chối, che mặt/khung trống không cấp lệnh.
      Chế độ này không kích đầu ra, không phát âm mở.

### 1C. Còi GPIO14 (xác minh loại trước khi nối vào GPIO)

Còi trần 2 chân có dấu + chưa rõ chủ động (active) hay thụ động (passive).
Không nối thẳng GPIO14 khi chưa biết dòng.

- [ ] Cấp thử ngoài ESP32 bằng nguồn hạn dòng, bắt đầu 3,3 V qua điện trở
      nối tiếp: kêu đều khi cấp DC = active; chỉ "tách" khi đóng/ngắt,
      cần PWM mới kêu = passive. Đo dòng ở điện áp sẽ dùng.
- [ ] Dòng còi > ~15 mA, hoặc còi từ tính passive: lái qua BC337 (GPIO14 →
      điện trở base, collector → còi, emitter → GND, diode dập xung song
      song còi từ tính), không lái trực tiếp GPIO. Chỉ lái trực tiếp khi
      dòng đo được nằm trong giới hạn chân ESP32-S3 và đã ghi số đo.
- [ ] Khớp cấu hình firmware với loại thật: passive = `mode: pwm` +
      `verified_pwm_driver`, active = `mode: on_off` +
      `verified_on_off_driver`. Sai cặp này cho tiếng sai nghĩa (active ăn
      PWM kêu rè/không đổi cao độ; passive ăn on_off chỉ tách).
- [ ] Nghe đủ bộ âm: thấy mặt, chỉnh tư thế, từ chối, nhận lượt, đếm
      5→1, mở, sắp ngắt. **Mất kết nối không bíp** — chỉ web báo ngoại
      tuyến; nếu còi bíp khi mất mạng là sai cấu hình.

### 1D. Relay HW-803 không tải / tải giả

- [ ] Trước khi nối IN vào GPIO21: cấp 12 V cho cuộn qua F1A, đo điện áp
      hở mạch tại IN so với GND. IN tự lên cao gần 12 V hoặc kéo dòng bất
      thường khi ép 3,3 V → dừng: module không tương thích lái trực tiếp
      3,3 V, cần tầng đệm/cách ly, không nối GPIO21.
- [ ] Đo dòng IN khi kích 3,3 V và ngưỡng kích/nhả; relay phải **nhả chắc
      chắn** khi IN = 0 V, khi IN thả nổi (ESP32 reset/tắt) và khi ESP32
      mất nguồn mà cuộn relay còn 12 V. Nếu thả nổi mà relay hút/chập
      chờn: thêm điện trở kéo xuống IN→GND (chọn trị số theo dòng IN đo
      được, ví dụ bắt đầu 10 kΩ) rồi đo lại toàn bộ mục này.
- [ ] Nạp RelayBench khi relay/khóa/buck đã tháo theo prompt. Nối relay
      không tải (COM/NO chưa nối khóa; dùng đèn/đồng hồ/tải giả 33 Ω/10 W
      ở phía tiếp điểm nếu muốn đo dòng giả ~0,36 A).
- [ ] Đo tại tiếp điểm/tải giả, không suy từ log: xung **≈4,0 s** (không
      vượt 5 s), nghỉ **≥6,0 s**, người có quyền đứng yên được mở lại mỗi
      chu kỳ sau đếm ngược, quay lại giữa lúc nghỉ vẫn giữ lượt.
- [ ] Không xung khi: boot/cấp nguồn, reset ESP32 giữa xung (tải giả phải
      ngắt ngay), mất Wi-Fi, tắt backend giữa xung (xung tự ngắt đúng giờ),
      người lạ, người bị thu hồi, che mặt, ảnh trống, mở thử trong lúc
      nghỉ/bận. Người lạ đứng cùng người có quyền thì cửa mở theo thiết
      kế — ghi nhận rủi ro đi kèm (tailgating), không tính là đạt an ninh.
- [ ] Liveness đang ở `observe` thì ảnh in/video **có thể vẫn mở**; chỉ
      ghi điểm. Không nghiệm thu chống giả mạo ở chế độ observe.

## Cổng 2 · LY-03 có giám sát

Điều kiện vào cổng: cổng 0–1 đạt hết, F1A đã lắp, diode đúng chiều, biến
thể LY-03 và dòng định mức đã xác minh từ nhãn/tài liệu của chính khóa
đang cầm. Chưa xác minh được chu kỳ nghỉ cho phép thì chỉ thử từng xung
đơn cách quãng, không chạy chuỗi 4 s/6 s lặp.

- [ ] Chuẩn bị: đồng hồ đo dòng DC (kẹp hoặc nối tiếp đúng thang, cầu chì
      trong đồng hồ còn tốt), đo nhiệt (hồng ngoại/cặp nhiệt), người thứ
      hai quan sát chốt, tay sẵn sàng rút adapter. Ghi nhiệt môi trường,
      nhiệt vỏ khóa, điện áp tại khóa trước xung đầu.
- [ ] Xung đơn đầu tiên bằng mở thử: chốt rút hết hành trình trong xung,
      trả về khi ngắt, không kêu rè/chập chờn relay, ESP32 không reset,
      buck không sụt. Ghi dòng đỉnh/duy trì, điện áp tại khóa khi có tải,
      nhiệt vỏ ngay sau xung.
- [ ] Dừng ngay và ngắt 12 V nếu: xung > 5 s, dòng vượt định mức biến thể
      hoặc tiến gần F1A bất thường, cầu chì đứt, nhiệt vỏ tăng liên tục
      qua từng chu kỳ/nóng bất thường/có mùi, chốt kẹt hoặc không trả về,
      relay dính tiếp điểm (khóa còn điện sau khi GPIO đã ngắt).
- [ ] Tăng dần 1 → 3 → 10 chu kỳ có người đứng thật (mở lại sau nghỉ),
      chỉ lên mức tiếp theo khi dòng/nhiệt ổn định và chốt đủ hành trình
      mọi lần. Chuỗi 30 chu trình 4 s/6 s chỉ chạy khi tài liệu biến thể
      cho phép chu kỳ đó; nếu không, nghiệm thu lặp thực hiện trên tải giả
      và ghi rõ LY-03 chưa được chứng minh ở chu kỳ lặp.
- [ ] Kịch bản người thật tại khóa: người có quyền 40–50 cm chính diện,
      đứng yên qua ≥3 chu kỳ, rời khung rồi quay lại lúc nghỉ, người lạ
      một mình, che mặt, mất mạng trước xung (không mở) và giữa xung
      (tự ngắt). Mỗi lượt ghi request, reason, `pulse_ms`, quan sát chốt
      riêng theo [mẫu CSV](SMART_DOOR_EVALUATION.md).

## Bảng ghi số đo (điền tại chỗ, không điền từ trí nhớ)

| Hạng mục | Giá trị đo | Dụng cụ/điều kiện | Đạt? |
|---|---|---|---|
| Adapter không tải / cực | | | |
| Buck OUT không tải / có tải giả / tại ESP32 | | | |
| IN relay: V hở mạch / dòng kích 3,3 V / trạng thái thả nổi | | | |
| Còi: loại active/passive / điện áp / dòng / driver | | | |
| Xung tại tải giả: bật / nghỉ / mở lại | | | |
| LY-03: dòng đỉnh / duy trì / V tại khóa | | | |
| LY-03: nhiệt môi trường / vỏ trước / sau từng mức | | | |
| Chốt: hành trình mở / trả về / bất thường | | | |

## Tiêu chí gọi là stable

Chỉ gắn nhãn stable mới (nhánh/tag mới, không sửa ba nhánh
`stable-2026-12-29*` đã đóng băng) khi **tất cả** đạt trên cùng một SHA:

1. CI xanh cả hai job (windows-demo, esp32s3) tại đúng SHA; pytest cục bộ
   và biên dịch firmware 4 tổ hợp relay/còi đạt; không lỗi console/E2E.
2. Soak ≥ 15 phút: không `processing_timeout`, gap p95 < 1,5 s, web không
   báo ngoại tuyến giả, tự phục hồi sau mất mạng/backend.
3. Nhận diện: ≥ 5 người, 10 lượt độc lập/người, mở đúng ≥ 90% lượt hợp
   lệ, 0 lần mở sai (người lạ/thu hồi/che mặt/trống), p95 xác thực ngoài
   nghỉ ≤ 5 s. Liveness chỉ tính là chặn khi đã đo và bật `enforce` đạt.
4. Phần cứng: cổng 0–2 đạt, bảng số đo điền đủ, xung/nghỉ đo tại tải,
   dòng/nhiệt LY-03 trong định mức biến thể, không xung khi boot/reset/
   mất mạng/mất backend.
5. Tài liệu khớp thực tế đã đo (cấu hình còi, dòng, nhiệt, biến thể khóa)
   và đường lui đã diễn tập trên bản sao DB.

Thiếu bất kỳ mục nào thì gọi đúng tên là bản thử nghiệm, ghi mục còn
thiếu; không gọi stable theo cảm giác "chạy được".

## Đường lui (rollback)

1. Ngắt adapter 12 V trước; tháo tải khóa khỏi NO. Không rollback phần mềm
   trong lúc khóa còn có thể được cấp điện.
2. Dừng backend (`door.ps1 -Mode Stop`), sao lưu DB + `private_config.h`
   hiện tại ra ngoài Git (bản sao lưu chính thức, kiểm tra mở được).
3. Chuyển mã về nhánh stable gần nhất còn tương thích
   (`stable-2026-12-29-liveness` = 2314370; cả ba nhánh stable đều dùng
   xung 4.000 ms/nghỉ 6.000 ms như main). DB: schema mới chỉ thêm
   bảng/cột nên bản cũ mở được, nhưng mẫu gắn phiên thu ở bản mới có thể
   không được bản cũ dùng — muốn quay lui trọn vẹn thì khôi phục DB từ
   bản sao lưu trước nâng cấp, không chỉ đổi mã.
4. Nạp lại firmware theo thứ tự CameraOnly → kiểm tra camera/người lạ →
   RelayBench (relay/khóa/buck tháo khi nạp, USB và buck không cùng cấp).
5. Chỉ nối lại relay không tải, đạt lại cổng 1D, rồi mới nối LY-03 và
   thử một xung có giám sát như cổng 2.

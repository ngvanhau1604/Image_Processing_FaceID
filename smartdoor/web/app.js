"use strict";
const labelNames={thuong:"Thường",kinh:"Có kính","khong-kinh":"Không kính","sang-yeu":"Ánh sáng yếu",xa:"Khoảng cách xa",khac:"Khác"};
const el = (id) => document.getElementById(id);
let people = [],
  devices = [],
  filters = {},
  historyCategory = "all",
  historyOffset = 0,
  before = null,
  nextPage = null,
  historyVersion = 0, historyPaused = false, historyTotal = 0,
  editing = null, personFilter = null, personFilterName = "", msgTimer = null,
  peopleSignature = "", pauseMode = "unlock",
  version = 0;
const reasons = {
  confirm_face: "Giữ mặt trong khung để xác nhận lần hai",
  authorized_wait: "Đã cấp lệnh cho lượt đã xác thực trước đó",
  authorized: "Đã xác nhận và có quyền",
  permitted: "Có quyền",
  permission_denied: "Đã nhận diện · chưa có quyền",
  unknown: "Người lạ · Không đủ độ tin cậy",
  ambiguous: "Hai danh tính có điểm quá gần nhau",
  manual: "Quản trị mở thử",
  no_face: "Không có mặt",
  multiple_faces: "Nhiều khuôn mặt",
  wait_until_clear: "Lượt cũ đã kết thúc",
  no_authorized: "Không có người nào đủ điều kiện",
  duplicate_frame: "Ảnh trùng · chờ ảnh mới",
  pulse_active: "Đầu ra đang trong chu kỳ mở 4 giây",
  block_active: "Đã cấp block 4 giây · không cộng thêm thời gian",
  cooldown: "Đang nghỉ giữa hai xung",
  single_pulse: "Nhóm vừa mở đã được phục vụ · vẫn nhận người mới",
  awaiting_stop: "Đang chờ thiết bị xác nhận đã ngắt",
  pulse_overrun: "Xung vượt 4 giây · ngừng thử và kiểm tra thiết bị",
  ai_unavailable: "Mô hình chưa sẵn sàng",
  invalid_jpeg: "Ảnh không hợp lệ",
  camera_only: "Đủ điều kiện · đầu ra relay đang tắt",
  paused_unlock: "Đang tạm tắt mở cửa · nhận diện vẫn hoạt động",
  paused_recognition: "Đang tạm tắt nhận diện",
  small: "Hãy tiến gần camera",
  blurry: "Ảnh mờ · giữ yên",
  edge: "Mặt sát mép · nhìn vào giữa khung",
  dark: "Thiếu sáng · quay mặt về phía nguồn sáng",
  overexposed: "Quá sáng",
  low_detail: "Mặt thiếu chi tiết",
  calibration_required: "Cần hiệu chỉnh camera",
  sample_collected: "Đã nhận mẫu",
  duplicate_sample: "Mẫu quá giống · nghiêng nhẹ sang bên khác",
  inconsistent_sample: "Mẫu không nhất quán · kiểm tra người trong khung",
  identity_conflict: "Mặt giống hồ sơ khác · kiểm tra lại danh tính",
  context_changed: "Phiên hoặc cấu hình vừa thay đổi · chờ ảnh mới",
  enrollment_complete: "Đã hoàn tất bộ mẫu",
  processing_timeout: "Quá thời hạn xử lý",
  liveness_retry: "Chưa chắc người thật · giữ yên, nhìn thẳng để thử lại",
  shadow_testing: "Đang tự kiểm tra mẫu web tại cửa · chưa mở cửa",
  auto_activated: "Mẫu web đạt và đã tự kích hoạt",
  auto_activated_hold: "Mẫu web đã kích hoạt · chưa có quyền vào nên chưa mở",
  approved_blocked: "Mẫu web đạt · đang tự áp dụng",
  pose_not_frontal: "Giữ mặt thẳng hoặc quay nhẹ hai bên, không nghiêng/cúi nhiều",
  move_closer: "Tiến gần hơn, mặt cách camera khoảng 45–50 cm",
  move_farther: "Lùi ra một chút, mặt cách camera khoảng 45–50 cm",
  center_face: "Đưa mặt vào giữa khung",
  turn_less: "Quay ít lại, chỉ quay nhẹ",
  straighten_head: "Giữ đầu thẳng, không nghiêng nhiều",
  bin_full: "Góc này đã đủ ứng viên, làm theo hướng dẫn góc tiếp theo",
};
const execution = {
  pending: "Đã cấp lệnh, chưa có xác nhận",
  started: "Thiết bị báo đã kích",
  stopped: "Thiết bị báo đã ngắt",
};
const states = { GRANTED: "Cấp lệnh", DENIED: "Không cấp lệnh mới", ERROR: "Lỗi" };
const deviceName = (d) =>
  d.id === "esp-demo" ? "OV3660 — relay giả lập" : d.simulated ? "Webcam · thiết bị giả lập" : "ESP32-S3 N16R8 · OV3660 · LY-03";
function setDoorStatus(state, label) {
  const box = el("doorStatus");
  box.dataset.state = state;
  box.setAttribute("aria-label", label);
  box.querySelector("b").hidden = state === "online";
  box.querySelector("b").textContent = state === "online" ? "" : label;
}
const isSimple = () => document.body.classList.contains("simple");
function applyView(simple) {
  document.body.classList.toggle("simple", simple);
  document.querySelector('[data-page="faces"]').textContent = simple ? "Cửa" : "Camera và đăng ký khuôn mặt";
  document.querySelector('[data-page="users"]').textContent = simple ? "Người được vào" : "Người dùng và quyền";
  document.querySelector('[data-page="history"]').textContent = simple ? "Lịch sử" : "Lịch sử truy cập";
  el("facesTitle").textContent = simple ? "Cửa nhà bạn" : "Nhận diện trực tiếp";
  el("usersTitle").textContent = simple ? "Người được vào" : "Người dùng và quyền";
  el("historyTitle").textContent = simple ? "Lịch sử" : "Lịch sử truy cập";
  el("thPerson").textContent = simple ? "Người" : "Người dùng";
  el("thSamples").textContent = simple ? "Khuôn mặt" : "Số mẫu";
  el("thPermission").textContent = simple ? "Được vào cửa" : "Quyền tại thiết bị";
  el("thResult").textContent = simple ? "Kết quả" : "Kết quả từng mặt";
  el("code").required = !simple;
  peopleSignature = "";
  if (devices.length) render();
  if (!el("history").hidden && !el("workspace").hidden) loadHistory().catch(() => {});
  el("viewToggle").textContent = simple ? "Bản đầy đủ (demo)" : "Bản đơn giản"; el("demoWarning").hidden = simple; el("historySearch").placeholder = simple ? "Tìm theo tên…" : "Tên, mã người dùng…";
  try { localStorage.setItem("smartdoor-view", simple ? "simple" : "full"); } catch {}
}
el("viewToggle").onclick = () => applyView(!document.body.classList.contains("simple"));
applyView((() => { try { return localStorage.getItem("smartdoor-view") !== "full"; } catch { return true; } })());
const msg = (text) => {
  el("message").textContent = text;
  clearTimeout(msgTimer);
  if (text) msgTimer = setTimeout(() => { el("message").textContent = ""; }, 8000);
};
function signedIn(active) {
  if (!active) {
    ++version;
    ++historyVersion;
    el("password").value = "";
    before = null;
    clearPreview();
    el("events").replaceChildren();
  }
  el("login").hidden = active;
  el("workspace").hidden = !active;
  el("logout").hidden = !active;
  el("viewToggle").hidden = !active;
}
function offline() {
  el("network").hidden = false;
  el("network").textContent = "Mất kết nối với máy chủ. Đang tự thử lại…";
  el("connection").textContent = "Chưa rõ trạng thái thiết bị"; setDoorStatus("offline", "Mất kết nối");
  el("hardwareState").textContent = "Chưa rõ trạng thái thiết bị";
  el("connection").dataset.state = "offline";
  el("mode").textContent = "";
  el("relayStatus").textContent = el("lastPulse").textContent = "Mất kết nối · chưa rõ trạng thái relay";
  el("manual").disabled = el("startSession").disabled = true;
  clearPreview();
}
async function api(path, method = "GET", body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch("/api/v1/" + path, {...options, signal: AbortSignal.timeout(5000)});
  } catch {
    offline();
    throw Error(method === "GET" ? "Chưa tải được dữ liệu." : "Chưa xác nhận thao tác. Kiểm tra lại trước khi thử tiếp.");
  }
  if (r.status === 401) { el("network").hidden = true; signedIn(false); }
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw Error(
      typeof data.detail === "string" ? data.detail : "Yêu cầu không hợp lệ",
    );
  }
  return r.json();
}
let submitting = false;
function action(fn) {
  return async (event) => {
    event.preventDefault();
    if (submitting) { msg("Đang xử lý thao tác trước, chờ một chút rồi bấm lại."); return; }
    submitting = true;
    const control = event.currentTarget || event.target || {};
    const wasDisabled = control.disabled;
    if (control.tagName === "BUTTON") { control.disabled = true; control.setAttribute("aria-busy", "true"); }
    try {
      await fn(event);
    } catch (e) {
      msg(e.message);
    } finally {
      submitting = false;
      if (control.isConnected && control.tagName === "BUTTON") { control.disabled = wasDisabled; control.removeAttribute("aria-busy"); }
    }
  };
}
// Two-step in-page confirmation. Native confirm() dialogs are invisible to
// some automation/embedded views and made danger buttons look dead; arming
// the button itself works for mouse, keyboard and automation alike.
const armedUntil = new Map();
function armable(key, armedText, explain, fn) {
  return async (event) => {
    const btn = event.currentTarget;
    if ((armedUntil.get(key) || 0) < Date.now()) {
      armedUntil.set(key, Date.now() + 8000);
      btn.dataset.armed = "1";
      const old = btn.textContent;
      btn.textContent = armedText;
      msg(explain);
      setTimeout(() => {
        if ((armedUntil.get(key) || 0) < Date.now() && btn.isConnected) {
          btn.dataset.armed = ""; btn.textContent = old;
        }
      }, 8200);
      return;
    }
    armedUntil.delete(key);
    btn.dataset.armed = "";
    await fn(event);
  };
}
const isArmed = (key) => (armedUntil.get(key) || 0) >= Date.now();
function cells(parent, values) {
  const row = parent.insertRow();
  for (const v of values) row.insertCell().textContent = v;
  return row;
}
function button(cell, label, fn, kind = "secondary", ariaLabel = label, confirmStep = null) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "btn-" + kind; b.setAttribute("aria-label", ariaLabel);
  b.textContent = confirmStep && isArmed(confirmStep.key) ? confirmStep.armedText : label;
  if (confirmStep && isArmed(confirmStep.key)) b.dataset.armed = "1";
  b.onclick = action(confirmStep
    ? armable(confirmStep.key, confirmStep.armedText, confirmStep.explain, fn)
    : fn);
  cell.append(b);
  return b;
}
function selectOptions(select, pairs) {
  const old = select.value;
  if (select.options.length === pairs.length && pairs.every(([v, t], i) =>
    select.options[i].value === String(v) && select.options[i].text === t)) return;
  select.replaceChildren(...pairs.map(([v, t]) => new Option(t, v)));
  if (pairs.some(([v]) => String(v) === old)) select.value = old;
}
function render() {
  selectOptions(
    el("device"),
    devices.map((d) => [d.id, deviceName(d)]),
  );
  selectOptions(
    el("subject"),
    people.filter((p) => p.consent).map((p) => [p.id, isSimple() ? p.name : p.name + " · " + p.code]),
  );
  // The simple view has one door camera and hides the selector. Never let
  // a stale simulated device (listed first historically) drive its status:
  // prefer a real device, then the most recently seen heartbeat.
  const ranked = [...devices].sort((a, b) =>
    Number(a.simulated) - Number(b.simulated) ||
    (b.last_seen || 0) - (a.last_seen || 0));
  let device = devices.find((d) => d.id === el("device").value);
  if (isSimple() || !device) {
    device = ranked[0];
    if (device) el("device").value = device.id;
  }
  if (!device) return;
  renderPause(device);
  el("connection").textContent = device.link === "live" ? "Đang nhận ảnh" :
    device.link === "slow" ? "Ảnh cập nhật chậm · Chờ ảnh mới" : "Ngoại tuyến · chưa có ảnh mới";
  el("connection").dataset.state = device.link === "live" ? "online" : device.link || "offline";
  // awaiting_stop is the normal wait for the ESP32 stop ACK after a pulse;
  // only a wait beyond the pulse plus 15 s (or a real overrun) is a fault.
  const awaitingMs = device.guard === "awaiting_stop"
    ? (device.awaiting_ms ?? (device.grant_time ? Date.now() - device.grant_time - 4000 : 0)) : 0;
  const relayFault = device.guard === "pulse_overrun" || awaitingMs > 15000;
  const awaitingStop = device.guard === "awaiting_stop" && !relayFault;
  const calibFault = !device.simulated && device.calibration_state === "stale";
  setDoorStatus(relayFault ? "offline" : calibFault || device.link === "slow" ? "slow" : el("connection").dataset.state,
    relayFault ? "Cửa cần kiểm tra — chưa mở thêm" : calibFault ? "Cửa cần kiểm tra khuôn mặt mẫu" : device.link === "live" ? "Camera đang hoạt động" : device.link === "slow" ? "Camera đang chậm" : "Camera mất kết nối");
  el("doorStateText").textContent = relayFault ? "Khóa: cần kiểm tra, chưa mở thêm." :
    awaitingStop ? "Khóa: đang chờ cửa đóng hẳn." :
    device.guard === "pulse_active" || device.guard === "block_active" ? "Khóa: đang mở trong chu kỳ 4 giây." :
    device.guard === "cooldown" ? "Khóa: đang đóng, nghỉ " + Math.ceil((device.rest_ms||0)/1000) + " giây." :
    device.manual_pending ? "Khóa: đã nhận yêu cầu mở thử 4 giây." : "Khóa: đang đóng.";
  el("mode").textContent = device.simulated ? "Giả lập" : !device.online ? "ESP32 · chưa rõ đầu ra"
    : device.camera_only ? "Chỉ camera · relay tắt" : "ESP32 · chế độ relay";
  el("mode").dataset.bench = String(!device.simulated && device.online && !device.camera_only);
  if (el("preview").hidden || !device.simulated) el("policy").textContent = device.simulated
    ? "Giả lập · duy trì theo block 4 giây khi có xác thực mới."
    : "ESP32 · Mở 4 giây, nghỉ ít nhất 6 giây. Có thể mở lại sau xác thực mới.";
  el("hardwareState").textContent =
    deviceName(device) + " · " + el("connection").textContent;
  el("calibration").textContent = device.simulated
    ? "Relay mô phỏng trên laptop"
    : ({
        current: "Đã hiệu chỉnh với bộ mẫu hiện tại",
        legacy: "Hiệu chỉnh cũ · cần kiểm chứng lại trên camera",
        stale: "Hiệu chỉnh tự động chưa đạt kiểm tra an toàn · mẫu các người có thể quá giống nhau; bấm Khôi phục hiệu chỉnh cũ để thử lại hoặc hiệu chỉnh đầy đủ với người lạ",
      })[device.calibration_state] || "Chờ hiệu chỉnh bằng camera thực";
  const live = device.liveness;
  el("livenessState").textContent = !live ? "Liveness: chưa rõ trạng thái"
    : live.mode === "off" ? "Liveness: tắt"
    : "Liveness: " + (live.mode === "enforce" ? "ĐANG CHẶN ảnh giả" : "quan sát, chỉ ghi điểm, không chặn") +
      " · ngưỡng " + live.threshold +
      (live.ready ? " · mô hình sẵn sàng" : " · mô hình CHƯA sẵn sàng" + (live.error ? " (" + live.error + ")" : ""));
  el("relayStatus").textContent = device.grant_time
    ? "Lệnh relay gần nhất · " + new Date(device.grant_time).toLocaleString("vi-VN") + " · " + relayText(device)
    : "Chưa có lệnh mở relay";
  el("lastPulse").textContent = el("relayStatus").textContent;
  if (!device.online) {
    el("relayStatus").textContent = el("lastPulse").textContent =
      "Không có ảnh mới · Chưa rõ đầu ra hiện tại. " + el("relayStatus").textContent;
  } else if (device.guard) {
    el("lastPulse").textContent += " · " + reasons[device.guard];
    if (device.rest_ms > 0) el("lastPulse").textContent += " · Còn khoảng " + Math.ceil(device.rest_ms/1000) + " giây";
    el("relayStatus").textContent = el("lastPulse").textContent;
  }
  el("startSession").disabled = Boolean(device.person) || Boolean(browserSession) || !el("subject").value || device.pause?.mode === "recognition";
  el("cancelSession").disabled = !device.person && !browserSession;
  el("recoverCalibration").hidden = device.simulated || device.calibration_state !== "stale";
  if (!isArmed("manual-unlock")) el("manual").textContent = "Mở thử 4 giây"; el("manual").disabled = !device.online || Boolean(device.pause || device.person || device.guard || device.manual_pending || device.camera_only); el("manual").title = el("manual").disabled ? "Chưa mở thử được: kiểm tra camera, phiên thu, chu kỳ nghỉ hoặc chế độ relay." : "Mở khóa 4 giây, sau đó nghỉ ít nhất 6 giây. Mở thủ công bỏ qua kiểm tra người thật (liveness).";
  el("samples").hidden = !device.person;
  el("samples").max = device.target || 5;
  el("samples").value = device.collected;
  const ep=device.enroll_progress;
  const checklist=el("binChecklist"); if(!browserSession)checklist.replaceChildren();
  if(device.person&&ep){for(const b of ["frontal","turn_left","turn_right","tilt_left","tilt_right","up","down"]){const li=document.createElement("li");li.textContent=(ep.bins.includes(b)?"✓ ":"○ ")+({frontal:"Chính diện",turn_left:"Quay trái",turn_right:"Quay phải",tilt_left:"Nghiêng trái",tilt_right:"Nghiêng phải",up:"Ngửa nhẹ",down:"Cúi nhẹ"})[b];checklist.append(li);}}
  if(!browserSession) el("progress").textContent = device.person
    ? isSimple()
      ? "Đang thêm khuôn mặt cho " + (people.find(p => p.id === device.person)?.name || "") + (ep?.instruction ? " · " + ep.instruction : " · Nhìn vào camera và đổi góc nhẹ")
      : "Đang thu mẫu cho " + (people.find(p => p.id === device.person)?.name || "") + " · " + device.collected + "/" + device.target +
        (ep ? " · góc đã đạt " + ep.bins.length + "/7 · " + ep.instruction : "") +
        " · còn " + Math.ceil(device.session_ms/1000) + " giây"
    : isSimple() ? "" : "Chưa có phiên thu đang chạy";
  selectOptions(el("filterPerson"), [["", "Tất cả"], ...people.map(p => [p.id, p.name + " · " + p.code])]);
  if (el("subject").value && el("subject").dataset.loaded !== el("subject").value) { el("subject").dataset.loaded = el("subject").value; loadSessions().catch(()=>{}); }
  const signature = JSON.stringify([device.id, people]);
  if (signature === peopleSignature) return;
  peopleSignature = signature;
  el("people").replaceChildren();
  for (const p of people) {
    const allowed = p.devices.includes(device.id);
    const row = cells(el("people"), isSimple() ? [
      p.name,
      p.consent ? "Có" : "Chưa",
      !p.consent ? "Chưa đồng ý" : p.samples >= 10 ? "Đủ" : p.samples ? "Cần bổ sung" : "Chưa có",
      allowed ? "Được vào" : "Chưa được vào",
    ] : [
      p.name + " · " + p.code,
      p.consent ? "Có" : "Chưa",
      p.samples,
      !p.consent ? "Cần đồng ý trước khi cấp quyền" :
        (allowed ? "Được phép" : "Chưa cấp") + (p.samples ? "" : " · chưa có mẫu"),
    ]);
    const ops = row.insertCell(); ops.className = "ops";
    button(ops, isSimple() ? "Đổi tên" : "Sửa", () => {
      editing = p.id;
      el("code").value = p.code;
      el("name").value = p.name;
      el("consent").checked = !!p.consent;
      el("save").textContent = "Lưu";
      el("cancelEdit").hidden = false;
      el("name").focus();
    }, "secondary", "Đổi tên " + p.name);
    if (p.consent) button(ops, "Thêm khuôn mặt", async () => { el("subject").value=p.id; document.querySelector('[data-page="faces"]').click(); msg("Bấm Bắt đầu thu để thêm khuôn mặt cho " + p.name + "."); await loadSessions(); el("startSession").focus(); }, "primary", "Thêm khuôn mặt cho " + p.name);
    if (p.consent)
      button(ops, isSimple() ? (allowed ? "Không cho vào" : "Cho vào") : (allowed ? "Thu hồi" : "Cấp quyền"), async () => {
        await api("people/" + p.id + "/permission", "PUT", {
          device: device.id,
          allowed: !allowed,
        });
        msg(isSimple() ? (allowed ? p.name + " sẽ không vào được nữa." : p.name + " đã được vào cửa.") : (allowed ? "Đã thu hồi quyền của " : "Đã cấp quyền cho ") + p.name + " trên " + deviceName(device) + ".");
        await refresh();
      }, allowed ? "warning" : "primary", (allowed ? "Không cho " : "Cho ") + p.name + " vào cửa");
    if (allowed) button(ops, "Tạm khóa", async () => { await api("people/" + p.id + "/suspend", "POST"); msg("Đã tạm khóa quyền vào của " + p.name + "."); await refresh(); }, "secondary", "Tạm khóa " + p.name,
      {key: "suspend:" + p.id, armedText: "Bấm lại để tạm khóa", explain: "Tạm khóa gỡ quyền của " + p.name + " trên mọi cửa, mẫu khuôn mặt vẫn được giữ. Bấm lại nút để xác nhận."});
    button(ops, "Xóa người", async () => { await api("people/" + p.id, "DELETE"); msg("Đã xóa " + p.name + ", mẫu và quyền vào. Lịch sử mở cửa vẫn được giữ."); await refresh(); }, "danger", "Xóa người " + p.name,
      {key: "delete-person:" + p.id, armedText: "Bấm lại để xóa hẳn", explain: "Xóa " + p.name + ", mẫu khuôn mặt và quyền vào. Lịch sử mở cửa vẫn được giữ kèm tên người này. Bấm lại nút để xác nhận."});
  }
}

function pauseText(pause) {
  if (!pause) return "";
  const mode = pause.mode === "unlock" ? "Đang tạm tắt mở cửa" : "Đang tạm tắt nhận diện";
  if (!pause.until) return mode + " đến khi mở lại · không tự hết hạn";
  const remain = Math.max(0, pause.remaining_ms ?? (pause.until - (pause.server_now || Date.now())));
  const mins = Math.ceil(remain / 60000);
  const left = mins >= 60 ? Math.floor(mins/60) + " giờ " + (mins%60) + " phút" : mins + " phút";
  return mode + " · còn " + left + " · hết hạn lúc " + new Date(pause.until).toLocaleString("vi-VN");
}
function renderPause(device) {
  const pause = device.pause;
  el("pauseBanner").hidden = !pause;
  el("pauseBannerText").textContent = pauseText(pause);
  el("pauseTitle").textContent = pause ? pauseText(pause) : "Cửa đang hoạt động";
  el("pauseState").textContent = pause
    ? (pause.mode === "unlock" ? "Nhận diện vẫn hoạt động và ghi lịch sử, nhưng cửa không mở." : "Không nhận diện, không mở cửa và không thu mẫu.")
    : "Nhận diện và mở cửa đang hoạt động bình thường.";
  el("resumePauseCard").hidden = !pause;
  el("pauseUnlock").hidden = pause?.mode === "unlock";
  el("pauseRecognition").hidden = pause?.mode === "recognition";
}
function updatePauseForm() {
  const until = el("pauseUntilReenabled").checked;
  el("pauseValue").disabled = el("pauseUnit").disabled = until;
  const value = el("pauseValue").value, unit = el("pauseUnit").value === "hour" ? "giờ" : "phút";
  const label = pauseMode === "unlock" ? "Tạm tắt mở cửa" : "Tạm tắt nhận diện";
  el("confirmPause").textContent = label + (until ? " đến khi mở lại" : " " + value + " " + unit);
  el("confirmPause").className = pauseMode === "unlock" ? "btn-warning" : "btn-danger-solid";
  document.querySelectorAll("[data-pause-preset]").forEach(b => {
    const [v,u] = b.dataset.pausePreset.split(":");
    b.setAttribute("aria-pressed", String(!until && value === v && el("pauseUnit").value === u));
  });
}
function openPause(mode) {
  pauseMode = mode;
  el("pauseForm").hidden = false;
  el("pauseFormTitle").textContent = mode === "unlock" ? "Tạm tắt mở cửa trong bao lâu?" : "Tạm tắt nhận diện trong bao lâu?";
  el("pauseError").textContent = "";
  updatePauseForm(); el("pauseValue").focus();
}
el("pauseUnlock").onclick = () => openPause("unlock");
el("pauseRecognition").onclick = () => openPause("recognition");
el("cancelPause").onclick = () => { el("pauseForm").hidden = true; };
document.querySelectorAll("[data-pause-preset]").forEach(b => b.onclick = () => {
  const [v,u] = b.dataset.pausePreset.split(":");
  el("pauseUntilReenabled").checked = false; el("pauseValue").value = v; el("pauseUnit").value = u; updatePauseForm();
});
["pauseValue","pauseUnit","pauseUntilReenabled"].forEach(id => { el(id).oninput = updatePauseForm; el(id).onchange = updatePauseForm; });
el("pauseForm").onsubmit = action(async () => {
  const until = el("pauseUntilReenabled").checked;
  const value = Number(el("pauseValue").value), unit = el("pauseUnit").value;
  const minutes = value * (unit === "hour" ? 60 : 1);
  if (!until && (!Number.isInteger(value) || value <= 0 || minutes > 10080)) {
    el("pauseError").textContent = "Nhập số nguyên dương, tối đa 7 ngày. Lâu hơn hãy chọn Đến khi mở lại.";
    el("pauseValue").focus(); return;
  }
  await api("devices/" + encodeURIComponent(el("device").value) + "/pause", "POST",
    until ? {mode: pauseMode, until_reenabled: true} : {mode: pauseMode, duration_value: value, unit});
  el("pauseForm").hidden = true;
  msg(pauseMode === "unlock" ? "Đã tạm tắt mở cửa." : "Đã tạm tắt nhận diện.");
  await refresh();
});
async function resumePause() {
  await api("devices/" + encodeURIComponent(el("device").value) + "/pause", "DELETE");
  msg("Đã mở lại cửa."); await refresh();
}
el("resumePause").onclick = action(resumePause);
el("resumePauseCard").onclick = action(resumePause);
function relayText(e) {
  return (execution[e.execution] || "Không cấp lệnh") +
    (e.pulse_ms != null ? " · " + e.pulse_ms + " ms" : "");
}
function livenessText(status, score, mode) {
  if (!status) return "";
  return "Liveness: " + status +
    (score == null ? "" : " " + Number(score).toFixed(3)) +
    (mode ? " (" + mode + ")" : "");
}
function faceText(face) {
  const p = face.name ? face : people.find(p => p.id === face.person);
  const identity = p ? p.name + " (" + p.code + ") · " : "";
  return identity + (reasons[face.reason] || face.reason);
}
function scoreText(e) {
  if (e.score == null) return "";
  const fmt = v => Number(v).toFixed(3).replace(".", ",");
  let text = "Điểm gần nhất " + fmt(e.score) + " · cần " + fmt(e.threshold ?? 0.72);
  if (e.runner_up != null) text += " · người thứ hai " + fmt(e.runner_up) +
    " · cách " + fmt(e.score - e.runner_up) + " (cần cách " + fmt(e.margin ?? 0.06) + ")";
  let diag = e.diagnostics;
  if (typeof diag === "string") { try { diag = JSON.parse(diag); } catch { diag = null; } }
  if (diag?.face_side != null) text += "\nMặt " + Math.round(diag.face_side) + " px" +
    (diag.quality?.brightness != null ? " · sáng " + Math.round(diag.quality.brightness) : "") +
    (diag.quality?.laplacian_variance != null ? " · nét " + Math.round(diag.quality.laplacian_variance) : "") +
    (diag.alternate_alignment ? " · căn chỉnh phụ " + fmt(diag.alternate_alignment.alternate_score) : "");
  let perSession = e.session_scores;
  if (typeof perSession === "string") { try { perSession = JSON.parse(perSession); } catch { perSession = null; } }
  if (Array.isArray(perSession) && perSession.length)
    text += "\nĐiểm theo phiên mẫu: " + perSession.map((row, i) =>
      (labelNames[row.label] || row.label || "Thường") + " " + fmt(row.score) +
      (i === 0 ? " (phiên thắng)" : "")).join(" · ");
  return text;
}
function historyText(e) {
  const wait = e.reason === "authorized_wait" ? "Lượt đã xác thực · " + (e.name || "—") : "";
  if (!e.faces.length) return wait || (e.name ? "Hồ sơ · " + e.name : "—");
  const lines = e.faces.map((f, i) => (i + 1) + ". " + faceText(f));
  const score = scoreText(e);
  if (score) lines.push(score);
  const live = livenessText(e.liveness_status, e.liveness_score, e.liveness_mode);
  if (live) lines.push(live);
  if (e.face_count > e.faces.length)
    lines.push("Chưa xử lý " + (e.face_count - e.faces.length) + " mặt còn lại");
  if (wait) lines.unshift(wait + "\nẢnh lúc cấp lệnh");
  return lines.join("\n");
}
const blockReasons = ["authorized", "pulse_active", "cooldown", "confirm_face"];
function turnText(items) {
  const e = items[0];
  const grants = items.filter(x => x.decision === "GRANTED");
  const who = e.name || (e.faces.find(f => f.name) || {}).name;
  if (grants.length) return "Đã mở cửa" + (who ? " cho " + who : "");
  if (e.reason === "manual") return "Quản trị mở thử";
  if (e.faces.some(f => f.reason === "unknown") || e.reason === "unknown")
    return "Người lạ — không mở";
  if (e.faces.some(f => f.reason === "permission_denied") || e.reason === "permission_denied")
    return (who ? who + " chưa có quyền" : "Chưa có quyền") + " — không mở";
  if (e.decision === "ERROR") return "Có lỗi kỹ thuật — không mở";
  return "Chưa mở — " + (reasons[e.reason] || "đang chờ xác thực");
}
function historyGroups(rows) {
  const groups = [];
  const detail = el("detail").checked || Object.keys(filters).length;
  for (const e of rows) {
    const kind = blockReasons.includes(e.reason) ? "cycle" : e.reason;
    const key = JSON.stringify([e.boot, kind, e.face_count, e.faces.map(f => [f.person, f.reason]).sort()]);
    const prev = groups.at(-1);
    if (!detail && prev?.key === key && prev.last - e.time <= 4000 && kind !== "manual") {
      prev.items.push(e);
      prev.last = e.time;
    } else groups.push({ key, last: e.time, items: [e] });
  }
  return groups;
}
el("detail").onchange = action(loadHistory);
let historyBusy = false, historyRerun = false;
async function loadHistory() {
  if (historyBusy) { historyRerun = true; return; }
  historyBusy = true;
  try {
    do { historyRerun = false; await loadHistoryOnce(); } while (historyRerun);
  } finally { historyBusy = false; }
}
async function loadHistoryOnce() {
  const seq = ++historyVersion;
  const device = devices.find(d => d.id === el("device").value);
  if (!device || el("history").hidden || el("workspace").hidden) return;
  el("historyUpdated").textContent = "Đang tải lịch sử…";
  el("retryHistory").hidden = true;
  const params = new URLSearchParams({ device: device.id, limit: 25, category: historyCategory,
    sort: el("historySort").value, offset: historyOffset });
  for (const k of ["since","until"]) if (filters[k]) params.set(k, filters[k]); if (personFilter) params.set("person", personFilter); else if (filters.person) params.set("person", filters.person);
  const query = el("historySearch").value.trim();
  if (query) params.set("q", query);
  try { localStorage.setItem("smartdoor-history", JSON.stringify({category:historyCategory,offset:historyOffset,q:query,sort:el("historySort").value,person:personFilter,personName:personFilterName})); } catch {}
  let data;
  try { data = await api("access/visits?" + params); }
  catch (e) {
    if (seq !== historyVersion) return;
    el("pageInfo").textContent = "Chưa tải được lịch sử. Dữ liệu cũ vẫn được giữ.";
    el("retryHistory").hidden = false;
    return;
  }
  if (seq !== historyVersion) return;
  const rows = data.rows || [];
  historyTotal = data.total || 0;
  nextPage = historyOffset + rows.length < historyTotal ? historyOffset + 25 : null;
  el("older").disabled = !nextPage; el("lastPage").disabled = !nextPage;
  el("newest").disabled = historyOffset === 0; el("firstPage").disabled = historyOffset === 0;
  const pages = Math.max(1, Math.ceil(historyTotal / 25));
  const page = Math.min(pages, historyOffset / 25 + 1);
  el("pageInfo").textContent = historyTotal
    ? "Trang " + page + "/" + pages + " · lượt " + (historyOffset + 1) + "–" + (historyOffset + rows.length) + " trong " + historyTotal
    : "Chưa có lượt nào trong mục này";
  el("historyUpdated").textContent = historyPaused ? "Đã tạm dừng cập nhật để bạn đọc." :
    "Cập nhật lúc " + new Date().toLocaleTimeString("vi-VN");
  const labels = { all: "Chung", failed: "Thất bại", success: "Thành công" };
  for (const b of el("historyTabs").querySelectorAll("button")) {
    b.textContent = isSimple() ? labels[b.dataset.category] : labels[b.dataset.category] + " (" + (data.counts?.[b.dataset.category] ?? 0) + ")";
    b.setAttribute("aria-pressed", String(b.dataset.category === historyCategory)); b.disabled=false;
  }
  const opens=(data.opens_by_person||[]).map(o=>o.name+(o.deleted?" (đã xóa)":"")+": "+o.count+" lượt").join(" · ");
  el("opensSummary").textContent="Tổng lượt mở cửa: "+(opens||"chưa có")+(data.manual_opens?" · Mở thử thủ công: "+data.manual_opens+" lượt":"")+".";
  const cardsKey=JSON.stringify([data.opens_by_person,data.manual_opens,personFilter]);
  if(el("opensCards").dataset.key!==cardsKey){el("opensCards").dataset.key=cardsKey;
  const cards=(data.opens_by_person||[]).map(o=>{const c=document.createElement("button");c.type="button";c.className="personCard";c.setAttribute("aria-label","Xem lịch sử của "+o.name);const n=document.createElement("strong");n.textContent=o.name+(o.deleted?" (đã xóa)":"");const s=document.createElement("span");s.textContent=o.count+" lần mở cửa · bấm để xem lịch sử";c.append(n,s);c.onclick=action(async()=>{personFilter=o.person||o.id;personFilterName=o.name;historyCategory="all";await firstPage();});return c;});
  if(data.manual_opens){const c=document.createElement("article");const n=document.createElement("strong");n.textContent="Mở thử thủ công";const s=document.createElement("span");s.textContent=data.manual_opens+" lần";c.append(n,s);cards.push(c);}
  el("opensCards").replaceChildren(...cards);}
  el("activeFilter").hidden=!personFilter;
  if(personFilter && el("activeFilter").dataset.key!==String(personFilter)){el("activeFilter").dataset.key=String(personFilter);el("activeFilter").textContent="Đang xem lịch sử của "+personFilterName+". ";const b=document.createElement("button");b.type="button";b.textContent="Bỏ lọc người";b.onclick=action(async()=>{personFilter=null;personFilterName="";el("activeFilter").dataset.key="";await firstPage();});el("activeFilter").append(b);}
  el("events").replaceChildren();
  if(!rows.length){const r=cells(el("events"),["","",query||personFilter?"Không có lượt nào khớp bộ lọc này":"Chưa có lượt nào trong mục này","","",""]);r.cells[2].colSpan=4;}
  for(const e of rows){
    const who=e.people?.map(x=>x.name+(x.deleted?" (đã xóa)":"")).join(", ");
    const causeText={unknown:"Người lạ — không mở",permission:(who||"Người này")+" chưa được vào — không mở",technical:"Cửa gặp trục trặc kỹ thuật — không mở",liveness:"Chưa chắc người thật — không mở",quality:"Ảnh chưa đủ rõ — không mở",waiting:"Đang chờ xác thực — chưa mở",manual:"Mở thử thủ công",paused:"Đang tạm tắt — không mở",success:"Đã mở cửa"+(who?" cho "+who:"")};
    const text=(causeText[e.cause]||causeText[e.outcome==="success"?"success":"waiting"])+(e.tailgating?" · Cảnh báo: có người lạ/chưa có quyền đi kèm":"");
    const row=cells(el("events"),[new Date(e.visit_start||e.time).toLocaleString("vi-VN"),deviceName(device),text,e.outcome==="success"?"Thành công":"Thất bại",reasons[e.reason]||e.reason,relayText(e)]);
    if(!isSimple()){const d=document.createElement("details");d.className="technical";const hd=document.createElement("summary");hd.textContent="Chi tiết kỹ thuật";const bd=document.createElement("div");bd.textContent="#"+e.id+" · "+(e.frame_count||1)+" khung hình\n"+historyText(e);d.append(hd,bd);row.cells[2].append(d);}
  }
}
for (const b of el("historyTabs").querySelectorAll("button"))
  b.onclick = action(async () => { historyCategory = b.dataset.category; await firstPage(); });
function firstPage() {
  before = null;
  historyOffset = 0;
  return loadHistory();
}
el("historyTools").onsubmit = action(async () => { await firstPage(); });
el("historySort").onchange = action(async () => { await firstPage(); });
selectOptions(el("filterReason"), [["", "Tất cả"], ...Object.entries(reasons)]);
selectOptions(el("filterDecision"), [["", "Tất cả"], ...Object.entries(states)]);
el("filters").onsubmit = action(async () => {
  const query = {};
  for (const key of ["Person", "Decision", "Reason"]) {
    const value = el("filter" + key).value;
    if (value) query[key.toLowerCase()] = value;
  }
  for (const key of ["since", "until"])
    if (el(key).value) query[key] = new Date(el(key).value).getTime();
  if (query.since >= query.until) throw Error("Thời gian bắt đầu phải trước thời gian kết thúc");
  filters = query;
  msg("");
  await firstPage();
});
el("resetFilters").onclick = action(() => {
  el("filters").reset();
  filters = {};
  historyCategory = "all";
  el("historySearch").value = "";
  el("historySort").value = "time_desc";
  msg("");
  return firstPage();
});
el("newest").onclick = action(() => { historyOffset = Math.max(0, historyOffset - 25); return loadHistory(); });
el("firstPage").onclick = action(() => { historyOffset = 0; return loadHistory(); });
el("lastPage").onclick = action(() => { historyOffset = Math.max(0, (Math.ceil(historyTotal/25)-1)*25); return loadHistory(); });
el("goPage").onclick = action(() => { const pages=Math.max(1,Math.ceil(historyTotal/25)); const page=Math.min(pages,Math.max(1,Number(el("jumpPage").value)||1)); historyOffset=(page-1)*25; return loadHistory(); });
el("retryHistory").onclick = action(loadHistory);
el("clearSearch").onclick = action(() => { el("historySearch").value=""; personFilter=null; personFilterName=""; return firstPage(); });
el("pauseHistory").onclick = () => { historyPaused=!historyPaused; el("pauseHistory").textContent=historyPaused?"Tiếp tục cập nhật":"Tạm dừng cập nhật"; el("pauseHistory").setAttribute("aria-pressed",String(historyPaused)); el("historyUpdated").textContent=historyPaused?"Đã tạm dừng cập nhật để bạn đọc.":""; if(!historyPaused) loadHistory().catch(()=>{}); };
el("older").onclick = action(() => {
  if (!nextPage) return;
  historyOffset = nextPage;
  return loadHistory();
});
let lastPeople = 0;
async function refresh(background = false) {
  const seq = ++version;
  const reload = !background || !el("users").hidden || performance.now() - lastPeople > 7000;
  const rows = await Promise.all([reload ? api("people") : people, api("devices/health")]);
  if (seq !== version) return;
  if (!el("network").hidden && el("message").textContent === "Chưa tải được dữ liệu.") msg("");
  el("network").hidden = true;
  [people, devices] = rows;
  if (reload) lastPeople = performance.now();
  signedIn(true);
  render();
}
let previewTag = "", previewVersion = 0, previewExpiry, staleExpiry;
let heldUntil = 0, candidate = "", repeats = 0, waitingUntil = 0, queueNames = "", contradictoryAt = [];
function banner(text, kind = "") {
  const panel = el("visit");
  if (panel.textContent !== text) panel.textContent = text;
  panel.dataset.kind = kind;
}
function countdown() {
  if (!waitingUntil) return;
  const seconds = Math.ceil((waitingUntil - performance.now()) / 1000);
  banner(seconds > 0 ? queueNames + (isSimple() ? " · Cửa sắp mở sau " + seconds + " giây" : " · Còn " + seconds + " giây nghỉ · Đã giữ lượt") :
    "Đã hết thời gian nghỉ dự kiến · Chờ lệnh mở", "wait");
}
setInterval(countdown, 250);
function visit(result, age) {
  const now = performance.now();
  const names = ids => ids.map(id => people.find(p => p.id === id)?.name || "#" + id).join(", ");
  const permitted = names(result.faces.filter(f => f.reason === "permitted").map(f => f.person));
  const accompanying = permitted && result.faces.length >= 2 &&
    result.faces.some(f => f.reason === "unknown" || f.reason === "permission_denied")
    ? " · Cảnh báo: có người lạ/chưa có quyền đi kèm" : "";
  const wasWaiting = waitingUntil > 0;
  waitingUntil = 0;
  const key = result.reason + ":" + permitted;
  repeats = key === candidate ? repeats + 1 : 1;
  candidate = key;
  const contradictory = !permitted && result.faces.some(f => f.reason === "unknown" || f.reason === "permission_denied");
  contradictoryAt = contradictory ? [...contradictoryAt.filter(at => now - at <= 1500), now] :
    result.decision === "GRANTED" || result.reason === "no_face" ? [] : contradictoryAt.filter(at => now - at <= 1500);
  const contradictoryRepeated = contradictoryAt.length >= 2;
  if (result.enrolling) {
    heldUntil = 0;
    banner(result.reason === "enrollment_complete" ? (isSimple() ? "Đã thêm khuôn mặt xong. Dùng được ngay." : "Đã lưu bộ mẫu · Kiểm tra trạng thái hiệu chỉnh ở tab Thiết bị") : (isSimple() ? "Đang thêm khuôn mặt…" : "Đang đăng ký · Không cấp lệnh mở"));
  } else if (result.decision === "GRANTED") {
    heldUntil = now + 3500;
    banner((isSimple() ? "Đã mở cửa" + (result.admitted?.length || permitted ? " cho " + (result.admitted?.length ? names(result.admitted) : permitted) : "") :
      "Lượt vừa qua · Đã cấp lệnh " + (result.reason === "manual" ? "thủ công" : "cho " + (result.admitted?.length ? names(result.admitted) : permitted)) +
      " · Xem xác nhận đầu ra bên dưới") + accompanying, "grant");
  } else if (result.waiting?.length && result.wait_ms > 0) {
    heldUntil = 0;
    waitingUntil = now + Math.max(0, result.wait_ms - age);
    queueNames = names(result.waiting) + (isSimple() ? "" : " · Đã xác nhận quyền") + accompanying;
    countdown();
  } else if (wasWaiting) {
    banner("Lượt đã gián đoạn · Vui lòng thử lại");
  } else if (now >= heldUntil ||
      contradictoryRepeated) {
    // A contradictory face in the live frame overrides the held grant
    // banner so the text never disagrees with the label on the image.
    if (result.reason === "permission_denied") {
      heldUntil = now + 2400;
      banner(names(result.faces.map(f => f.person)) + (isSimple() ? " chưa được vào cửa" : " · Không có quyền"), "deny");
    } else if (permitted) {
      heldUntil = now + 1400;
      banner("Vừa nhận diện · " + permitted + " · " + (reasons[result.reason] || result.reason) + accompanying);
    }
    else if (result.reason === "no_face") banner(isSimple() ? "Chờ người đến cửa" : "Chờ lượt truy cập");
    else if (repeats >= 2) {
      heldUntil = now + 1600;
      banner(reasons[result.reason] || "Chưa xác nhận · Nhìn thẳng và giữ yên", "deny");
    } else banner("Đang kiểm tra · Giữ mặt trong khung");
  }
}
function markStale() {
  if (el("preview").hidden || el("preview").classList.contains("stale")) return;
  el("preview").classList.add("stale");
  if (el("connection").dataset.state === "online") {
    el("connection").dataset.state = "slow";
    el("connection").textContent = "Ảnh cập nhật chậm · Chờ ảnh mới"; setDoorStatus("slow", "Camera đang chậm");
  }
  el("faceList").replaceChildren();
  el("frameStatus").textContent = "Ảnh cũ · Không dùng để xác thực";
  el("liveLiveness").textContent = "Liveness: ảnh cũ, chưa có điểm mới";
  el("feedback").textContent = "";
  el("manual").disabled = true;
  waitingUntil = heldUntil = 0;
  banner("Đang chờ ảnh mới · Chưa thể xác thực", "wait");
  staleExpiry = setTimeout(clearPreview, 6500);
}
function clearPreview() {
  ++previewVersion;
  clearTimeout(staleExpiry);
  heldUntil = waitingUntil = repeats = 0;
  candidate = ""; contradictoryAt = [];
  banner(isSimple() ? "Chờ người đến cửa" : "Chờ lượt truy cập");
  clearTimeout(previewExpiry);
  previewTag = "";
  el("preview").hidden = true;
  el("faceList").replaceChildren();
  el("frameStatus").textContent = "Đang chờ ảnh";
  el("liveLiveness").textContent = "Liveness: chưa có khung hình";
  el("policy").textContent = "";
  el("feedback").textContent = "";
}
function drawFaces(ctx, boxes, result) {
  el("faceList").replaceChildren();
  const stopped = !result.enrolling && result.decision !== "GRANTED" &&
    !result.faces.some(f => f.reason === "permitted");
  const state = stopped ? "Dừng cấp block" : states[result.decision];
  const ageMs = result.frame_at ? Math.max(0, Date.now() - result.frame_at) : null;
  el("frameStatus").textContent = result.count + " mặt · Backend · " + state +
    " · " + (reasons[result.reason] || result.reason) +
    (scoreText(result) ? " · " + scoreText(result) : "") +
    (ageMs == null ? "" : " · ảnh cách đây " + (ageMs / 1000).toFixed(1).replace(".", ",") + " giây");
  el("liveLiveness").textContent =
    livenessText(result.liveness_status, result.liveness_score, result.liveness_mode) ||
    (result.enrolling ? "Liveness: không chấm khi thu mẫu" : "Liveness: chưa chấm khung này");
  if (result.wait_ms > 0) {
    el("frameStatus").textContent = result.count + " mặt · Đã xác nhận quyền · Còn khoảng " +
      Math.ceil(result.wait_ms / 1000) + " giây nghỉ · Đã giữ lượt";
  }
  if (result.waiting?.length && result.wait_ms > 0) {
    el("frameStatus").textContent += " · Đang chờ " +
      result.waiting.map(id => people.find(p => p.id === id)?.name || "#" + id).join(", ");
  }
  const current = devices.find(d => d.id === el("device").value);
  if (current?.simulated) {
    el("policy").textContent = result.enrolling ? "Tạm dừng mở khóa khi đăng ký mẫu." :
      stopped ? "Không gia hạn. Block đã cấp sẽ tự kết thúc." :
      result.reason === "authorized" || result.reason === "pulse_active" || result.reason === "cooldown"
        ? "Giả lập · duy trì theo block 4 giây, nghỉ ít nhất 6 giây giữa các block."
        : "Giả lập · chờ xác thực mới.";
  }
  el("feedback").textContent = result.enrolling && result.count > 1
    ? "Không lưu mẫu. Chỉ để người đăng ký trong khung hình."
    : result.enrolling && result.reason === "sample_collected" ? "Đã lưu mẫu tạm. Đổi góc nhẹ, giữ yên và nhìn về camera."
    : result.enrolling ? reasons[result.reason] || "" : "";
  ctx.lineWidth = 3;
  const size = Math.max(14, Math.round(ctx.canvas.width / 38));
  ctx.font = "bold " + size + "px Segoe UI, sans-serif";
  boxes.forEach(([x, y, w, h], i) => {
    const f = result.faces[i];
    const color = !f ? "#185693" : f.reason === "permitted" ? "#096447" :
      f.person ? "#985500" : f.reason === "unknown" ? "#9b2839" : "#555076";
    ctx.strokeStyle = color;
    ctx.strokeRect(x, y, w, h);
    const text = f ? faceText(f) : "Thu mẫu";
    const item = document.createElement("li");
    item.textContent = text;
    item.style.color = color;
    el("faceList").append(item);
    const name = people.find(p => p.id === f?.person)?.name;
    const label = isSimple() ? (name || (f?.reason === "unknown" ? "Người lạ" : "Đang kiểm tra")) : (i + 1) + " · " + (name || (f?.reason === "unknown" ? "Người lạ" : text));
    const width = Math.min(Math.max(80, w + 28), ctx.measureText(label).width + 14, ctx.canvas.width);
    const left = Math.max(0, Math.min(x, ctx.canvas.width - width));
    const top = Math.max(0, y - size - 10);
    ctx.fillStyle = color;
    ctx.fillRect(left, top, width, size + 10);
    ctx.fillStyle = "white";
    ctx.fillText(label, left + 6, top + size + 1, width - 12);
  });
  if (result.count > boxes.length)
    el("feedback").textContent += " Chỉ hiển thị " + boxes.length + " mặt đầu tiên.";
}
let previewBusy = false;
setInterval(async () => {
  const canvas = el("preview");
  const device = el("device").value;
  if (document.hidden || el("faces").hidden || el("workspace").hidden || !device) {
    clearPreview();
    return;
  }
  if (previewBusy) return;
  previewBusy = true;
  const generation = previewVersion;
  const start = performance.now();
  try {
    const response = await fetch("/api/v1/devices/" + encodeURIComponent(device) + "/preview", {
      cache: "no-store", signal: AbortSignal.timeout(3500),
      headers: previewTag ? {"If-None-Match": previewTag} : {},
    });
    if (generation !== previewVersion || device !== el("device").value) return;
    if (response.status === 304) return;
    if (response.status === 401) signedIn(false);
    if (response.status !== 200) {
      if (response.headers.has("X-Preview-Stale")) markStale();
      else clearPreview();
      return;
    }
    const image = await createImageBitmap(await response.blob());
    const ttl = Number(response.headers.get("X-Preview-TTL")) - (performance.now() - start);
    if (ttl <= 0 || generation !== previewVersion) { image.close(); return; }
    if (el("device").value !== device || el("workspace").hidden || el("faces").hidden) { image.close(); canvas.hidden = true; return; }
    canvas.width = image.width;
    canvas.height = image.height;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0);
    image.close();
    const result = JSON.parse(response.headers.get("X-Face-Results"));
    clearTimeout(staleExpiry);
    canvas.classList.remove("stale");
    drawFaces(ctx, JSON.parse(response.headers.get("X-Face-Boxes")), result);
    visit(result, 3500 - ttl);
    previewTag = response.headers.get("ETag");
    clearTimeout(previewExpiry);
    previewExpiry = setTimeout(markStale, ttl);
    canvas.hidden = false;
  } catch { if (generation === previewVersion) markStale(); }
  finally { previewBusy = false; }
}, 400);
function resetForm() {
  if (editing) armedUntil.delete("withdraw:" + editing);
  editing = null;
  el("personForm").reset();
  el("save").textContent = isSimple() ? "Thêm người" : "Thêm người dùng";
  el("cancelEdit").hidden = true;
}
el("login").onsubmit = action(async () => {
  await api("login", "POST", {
    username: el("username").value,
    password: el("password").value,
  });
  el("password").value = "";
  msg("");
  await refresh();
});
el("logout").onclick = action(async () => {
  await api("logout", "POST");
  ++version;
  signedIn(false);
  resetForm();
  msg("");
});
el("personForm").onsubmit = action(async () => {
  el("personError").textContent = "";
  if (!el("name").value.trim()) { el("personError").textContent = "Hãy nhập họ tên."; el("name").focus(); return; }
  if (!editing && !el("consent").checked) { el("personError").textContent = "Cần xác nhận người này đã đồng ý thu mẫu khuôn mặt."; el("consent").focus(); return; }
  const person = {
    code: el("code").value || ("nguoi-" + Date.now().toString(36)),
    name: el("name").value,
    consent: el("consent").checked,
  };
  if (
    editing &&
    people.find((p) => p.id === editing)?.consent &&
    !person.consent &&
    !isArmed("withdraw:" + editing)
  ) {
    armedUntil.set("withdraw:" + editing, Date.now() + 8000);
    el("save").textContent = "Bấm lại để rút đồng ý và lưu";
    msg("Rút đồng ý sẽ xóa mẫu khuôn mặt và thu hồi mọi quyền. Bấm lại nút để xác nhận.");
    return;
  }
  armedUntil.delete("withdraw:" + editing);
  const saved = await api(
    editing ? "people/" + editing : "people",
    editing ? "PUT" : "POST",
    person,
  );
  resetForm();
  await refresh();
  if (person.consent) el("subject").value = saved.id;
  if (isSimple() && person.consent && !editing) {
    document.querySelector('[data-page="faces"]').click();
    msg("Bước 2: bấm Bắt đầu thu để thêm khuôn mặt cho " + person.name + ".");
    el("startSession").focus();
  } else msg(isSimple() ? "Đã lưu. Kiểm tra quyền vào cửa của người này." : "Đã lưu hồ sơ. Kiểm tra quyền trên thiết bị đang chọn và đăng ký mẫu nếu cần.");
});
el("cancelEdit").onclick = resetForm;
el("device").onchange = () => {
  clearPreview();
  render();
  el("events").replaceChildren();
  firstPage().catch(e => msg(e.message));
};
let browserStream=null,browserTimer=null,browserSession=null,browserSeq=0,browserBusy=false,pendingTimer=null;
async function stopBrowserCamera(cancel=false){if(browserTimer)clearInterval(browserTimer);browserTimer=null;if(browserStream)browserStream.getTracks().forEach(t=>t.stop());browserStream=null;el("browserCamera").hidden=true;if(cancel&&browserSession){try{await fetch("/api/v1/browser-enrollments/"+browserSession.token,{method:"DELETE",headers:{"X-Lease":browserSession.lease}});}catch{}}browserSession=null;}
el("enrollForm").onsubmit = action(async () => {
  if(el("enrollSource").value==="browser"){
    if(!navigator.mediaDevices?.getUserMedia)throw new Error("Trình duyệt không hỗ trợ camera hoặc trang chưa dùng HTTPS được tin cậy.");
    browserSession=await api("browser-enrollments","POST",{device:el("device").value,person:Number(el("subject").value),samples:Number(el("count").value),label:el("enrollLabel").value,mode:el("enrollMode").value});
    try {
      browserStream=await navigator.mediaDevices.getUserMedia({video:{facingMode:"user",width:{ideal:960},height:{ideal:720}},audio:false});
    } catch (e) {
      await stopBrowserCamera(true);
      throw new Error("Không mở được camera laptop/điện thoại: " + e.message + ". Phiên thu đã hủy, bấm Bắt đầu thu để thử lại.");
    }
    const video=el("browserCamera");video.srcObject=browserStream;video.hidden=false;await video.play();browserSeq=0;
    msg("Thu bằng laptop/điện thoại là luồng chính. Giữ mặt giữa khung, sáng chiếu vào mặt, cách khoảng 45–50 cm; hệ thống thu dư ứng viên rồi chọn bộ mẫu mặt thẳng chiếm đa số.");
    video.scrollIntoView({behavior:"smooth",block:"center"});
    browserTimer=setInterval(async()=>{if(!browserSession||browserBusy||video.readyState<2)return;browserBusy=true;try{const scale=Math.min(1,960/Math.max(video.videoWidth,video.videoHeight));const canvas=el("browserCanvas");canvas.width=Math.round(video.videoWidth*scale);canvas.height=Math.round(video.videoHeight*scale);canvas.getContext("2d").drawImage(video,0,0,canvas.width,canvas.height);const blob=await new Promise(r=>canvas.toBlob(r,"image/jpeg",0.85));if(!blob||!browserSession)return;const res=await fetch("/api/v1/browser-enrollments/"+browserSession.token+"/frame",{method:"POST",headers:{"Content-Type":"image/jpeg","X-Lease":browserSession.lease,"X-Frame-Seq":String(++browserSeq),"X-Idempotency-Key":crypto.randomUUID()},body:blob});const data=await res.json();if(!res.ok)throw new Error(data.detail||"Thu mẫu web lỗi");el("progress").textContent="Đã thu "+data.collected+"/"+data.target+" ứng viên để chọn "+data.final_target+" mẫu · "+(reasons[data.reason]&&data.reason!=="sample_collected"?reasons[data.reason]+" · ":"")+data.progress.instruction;const cl=el("binChecklist");cl.replaceChildren();for(const b of ["frontal","turn_left","turn_right"]){const li=document.createElement("li");const have=data.progress.counts?.[b]||0,quota=data.progress.quotas?.[b]||0;li.textContent=(have>=quota&&quota?"✓ ":"○ ")+binNames[b]+" "+have+"/"+quota;cl.append(li);}if(data.pending_id){await stopBrowserCamera(false);msg(data.instruction||"Đã thu xong. Hệ thống tự kiểm tra bằng camera này; đạt sẽ tự áp dụng và cấp quyền vào ngay.");await loadSessions();await refresh();}}catch(e){el("feedback").textContent=e.message;}finally{browserBusy=false;}},1000);
    return;
  }
  await api("enrollments", "POST", {device: el("device").value,person: Number(el("subject").value),samples: Number(el("count").value),label: el("enrollLabel").value,mode: el("enrollMode").value});
  msg("Nhìn vào camera cửa và làm theo hướng dẫn."); await refresh(); await loadSessions();
});
const binNames={frontal:"Chính diện",turn_left:"Quay trái",turn_right:"Quay phải",tilt_left:"Nghiêng trái",tilt_right:"Nghiêng phải",up:"Ngửa nhẹ",down:"Cúi nhẹ"};
async function loadSessions(){
  const person=el("subject").value, box=el("sessionList");
  if(!person){box.textContent="Chưa chọn người.";return;}
  try{
    const rows=await api("people/"+person+"/enrollment-sessions"); await loadPending(person);
    box.replaceChildren();
    if(!rows.length){box.textContent="Chưa có phiên mẫu. Thu 1 phiên là dùng được.";return;}
    for(const s of rows){
      const line=document.createElement("p");
      let bins=[]; try{bins=JSON.parse(s.bins||"[]")}catch{}
      const health=s.health==="weak"?" · ⚠ phiên yếu tại cửa":s.health==="door_confirmed"?" · đã mở được tại cửa":"";
      const cons=s.consistency?.median!=null?" · nhất quán "+String(s.consistency.median).replace(".",","):"";
      line.textContent=new Date(s.created_at).toLocaleString("vi-VN")+" · "+(labelNames[s.label]||s.label)+" · "+s.sample_count+" mẫu · "+(s.active?"Đang dùng":"Lưu trữ")+health+cons+(bins.length?" · góc: "+bins.map(b=>binNames[b]||b).join(", "):"");
      if(!s.active){const b=document.createElement("button");b.type="button";b.className="btn-secondary";b.textContent="Kích hoạt lại";b.onclick=action(async()=>{await api("enrollment-sessions/"+s.id+"/reactivate","POST");msg("Đã kích hoạt lại phiên mẫu.");await loadSessions();await refresh();});line.append(" ",b);}
      const d=document.createElement("button");d.type="button";d.className="btn-danger";d.textContent=isArmed("delete-session:"+s.id)?"Bấm lại để xóa phiên":"Xóa phiên";d.onclick=action(armable("delete-session:"+s.id,"Bấm lại để xóa phiên","Xóa hẳn phiên mẫu này. Bấm lại nút để xác nhận.",async()=>{await api("enrollment-sessions/"+s.id,"DELETE");msg("Đã xóa phiên mẫu.");await loadSessions();await refresh();}));line.append(" ",d);
      box.append(line);
    }
  }catch(e){box.textContent=e.message;}
}
async function loadPending(person){const box=el("pendingList");try{const rows=await api("browser-enrollments/pending?person="+person);const cycle=await api("browser-enrollments/phone-cycle?person="+person);const ambiguous=await api("browser-enrollments/ambiguous?person="+person).catch(()=>[]);box.replaceChildren();let poll=false;const fmt=(v)=>String(v).replace(".",",");
if(cycle.must_use_esp32){const warn=document.createElement("p");warn.textContent="⚠ Đã thu điện thoại 3 lần vẫn mở không được tại cửa"+(cycle.last_failure?" (điểm cao nhất "+fmt(cycle.last_failure.best)+", cần "+fmt(cycle.last_failure.threshold)+")":"")+". Bắt buộc lấy mẫu bằng camera ESP32 tại cửa; thu điện thoại/web đã bị khóa cho người này.";box.append(warn);const input=document.createElement("input");input.type="text";input.placeholder="Lý do xóa đếm (quản trị)";input.setAttribute("aria-label","Lý do xóa đếm thu điện thoại");const reset=document.createElement("button");reset.type="button";reset.className="btn-secondary";reset.textContent=isArmed("reset-cycle:"+person)?"Bấm lại để xóa đếm":"Xóa đếm thu điện thoại";reset.onclick=action(armable("reset-cycle:"+person,"Bấm lại để xóa đếm","Chỉ xóa khi có lý do rõ ràng; lý do được ghi nhật ký.",async()=>{await api("browser-enrollments/phone-cycle/reset","POST",{person:Number(person),reason:input.value});msg("Đã xóa đếm thu điện thoại.");await loadSessions();}));box.append(input," ",reset);}
else if(cycle.last_failure){poll=false;const warn=document.createElement("p");warn.textContent="⚠ Mẫu điện thoại lần "+cycle.last_failure.attempt+" mở chưa được tại cửa (điểm cao nhất "+fmt(cycle.last_failure.best)+", điểm giữa "+fmt(cycle.last_failure.median)+", cần "+fmt(cycle.last_failure.threshold)+"). Hãy lấy mẫu lại bằng điện thoại/web: ánh sáng chiếu vào mặt, tắt làm đẹp da, giữ khoảng cách và đủ góc.";box.append(warn);}
else if(cycle.awaiting_session){poll=true;const note=document.createElement("p");note.textContent="Mẫu điện thoại lần "+cycle.attempt_count+" đã áp dụng và cấp quyền vào. Lần tới ra cửa hệ thống mở theo luồng thường, không cần xác nhận lại.";box.append(note);}
for(const a of ambiguous){const warn=document.createElement("p");warn.textContent="⚠ Có một lượt tại cửa chưa rõ là ai (điểm cao nhất "+fmt(a.best)+", "+a.frames+" khung, "+new Date(a.created_at).toLocaleString("vi-VN")+"). Hệ thống chưa tính là lần mở hỏng. Nếu đúng là người này đứng cửa mà không mở được, bấm xác nhận để tính một lần; nếu là người khác, bấm không phải.";const yes=document.createElement("button");yes.type="button";yes.className="btn-warning";yes.textContent=isArmed("amb-yes:"+a.id)?"Bấm lại để tính là lần mở hỏng":"Đúng là người này";yes.onclick=action(armable("amb-yes:"+a.id,"Bấm lại để tính là lần mở hỏng","Tính lượt này là một lần mẫu điện thoại mở chưa được. Lần thứ 3 sẽ bắt buộc thu bằng ESP32. Bấm lại nút để xác nhận.",async()=>{await api("browser-enrollments/ambiguous/"+a.id+"/confirm","POST");msg("Đã tính lượt mơ hồ là lần mở chưa được.");await loadSessions();}));const no=document.createElement("button");no.type="button";no.className="btn-secondary";no.textContent="Không phải người này";no.onclick=action(async()=>{await api("browser-enrollments/ambiguous/"+a.id+"/dismiss","POST");msg("Đã bỏ qua lượt mơ hồ, không tính vào đếm.");await loadSessions();});box.append(warn,yes," ",no);}
for(const r of rows){const st=r.test_stats||{};let title="",detail="";
if(r.state==="testing"){poll=true;title="Đang chẩn đoán tại cửa (tùy chọn)";detail=" · Đứng giữa khung 45–50 cm trước ESP32, mặt thẳng.";}
else if(r.state==="approved"){poll=true;title="Đã đạt kiểm tra · đang tự áp dụng";detail=" · "+(st.block_message||"Hệ thống sẽ tự áp dụng và cấp quyền vào ngay, không cần bấm thêm, không cần ra cửa.");}
else if(r.state==="activated"){title="Đã áp dụng và cấp quyền vào";detail=" · Không cần ra cửa xác nhận; lần tới ra cửa hệ thống mở theo luồng thường"+(r.pause==="unlock"?" (đang tạm tắt mở cửa nên chưa mở).":".")+(st.old_samples?.supplementary_warning?" ⚠ "+st.old_samples.supplementary_warning:"")+(st.shadow_self_check&&!st.shadow_self_check.passed?" ⚠ Tiêu chí chặt đang chạy bóng chưa đạt: "+st.shadow_self_check.reasons.join("; ")+". Mẫu vẫn được áp dụng theo tiêu chí hiện tại; nếu ra cửa mở khó, thu lại đúng khoảng cách/sáng hoặc dùng ESP32 dự phòng.":"")+(st.domain_shadow?.samples?" Chuẩn hóa miền chạy bóng: "+st.domain_shadow.samples+" mẫu phụ, kết luận "+st.domain_shadow.recommendation+", chưa đưa vào thư viện mở cửa.":"");}
else if(st.conclusion==="self_check_failed"){title="Chưa đạt kiểm tra bằng camera thu mẫu";detail=" · "+((st.reasons||[]).join("; ")||"Hãy thu lại")+". Mẫu chưa được áp dụng; xóa mẫu chờ rồi thu lại.";}
else if(st.conclusion==="failed"){title="Chưa đạt chẩn đoán tại cửa";detail=" · Mẫu chưa được áp dụng. Xóa mẫu chờ rồi thu lại.";}
else if(st.conclusion==="blocked"||st.conclusion==="must_use_esp32"){title="Chưa áp dụng được";detail=" · "+(st.block_message||"Hãy xóa mẫu chờ và thu lại.");}
else{poll=true;title="Đang tự kiểm tra bằng camera thu mẫu";detail=" · Hệ thống so chất lượng"+(st.old_samples?.exists?" và mẫu cũ/lịch sử mở cửa":"")+"; đạt sẽ tự áp dụng và cấp quyền vào ngay, không cần ra cửa.";}
const line=document.createElement("p");line.textContent="Mẫu camera web: "+title+" · "+r.sample_count+" mẫu"+detail;
if(r.state!=="activated"){const d=document.createElement("button");d.type="button";d.className="btn-danger";d.textContent=isArmed("delete-pending:"+r.id)?"Bấm lại để xóa mẫu chờ":"Xóa mẫu chờ";d.onclick=action(armable("delete-pending:"+r.id,"Bấm lại để xóa mẫu chờ","Xóa mẫu camera web đang chờ này. Bấm lại nút để xác nhận.",async()=>{await api("browser-enrollments/pending/"+r.id,"DELETE");msg("Đã xóa mẫu chờ.");await loadSessions();}));line.append(" ",d);}
box.append(line);}
if(pendingTimer)clearTimeout(pendingTimer);pendingTimer=poll?setTimeout(()=>{if(el("subject").value==String(person))loadPending(person).catch(()=>{});},2000):null;}catch(e){box.textContent=e.message;}}
el("subject").onchange=()=>loadSessions();
el("cancelSession").onclick = action(async () => {
  if(browserSession){await stopBrowserCamera(true);msg("Đã hủy phiên thu camera web.");return;}
  await api("enrollments/" + el("device").value, "DELETE");
  msg("Đã hủy phiên thu.");
  await refresh();
});
el("recoverCalibration").onclick = action(armable("recover-calibration", "Bấm lại để khôi phục hiệu chỉnh",
  "Dùng lại ngưỡng hiệu chỉnh đã đo trước đây; hệ thống kiểm tra mẫu các người không quá giống nhau trước khi áp dụng. Bấm lại nút để xác nhận.", async () => {
  const r = await api("devices/" + encodeURIComponent(el("device").value) + "/calibration/reuse-previous", "POST");
  msg("Đã khôi phục hiệu chỉnh cũ · ngưỡng " + r.threshold + " · biên " + r.margin + ". Nhận diện dùng được ngay.");
  await refresh();
}));
el("manual").onclick = action(armable("manual-unlock", "Bấm lại để mở thử 4 giây",
  "Mở thử sẽ cấp lệnh mở 4 giây và BỎ QUA kiểm tra người thật (liveness). Chỉ tiếp tục khi đã nhìn trực tiếp người ở cửa và kiểm tra tải. Bấm lại nút để xác nhận.", async () => {
  const d = devices.find(item => item.id === el("device").value);
  if (!d) return;
  await api("access/manual-unlock", "POST", { device: el("device").value });
  msg("Đã yêu cầu mở thử. Xem xác nhận trong lịch sử.");
  el("manual").disabled = true;
}));
for (const b of document.querySelectorAll("[data-page]"))
  b.onclick = () => {
    for (const n of document.querySelectorAll("[data-page]")) {
      el(n.dataset.page).hidden = n !== b;
      n.setAttribute("aria-current", n === b ? "page" : "false");
    }
    clearPreview(); msg("");
    if (b.dataset.page === "history") loadHistory().catch(e => msg(e.message));
  };
document.querySelector("[data-page]").click();
let refreshing = false;
async function poll() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  try { await refresh(true); } catch (e) {
    if (el("network").hidden && !el("workspace").hidden) msg(e.message);
  } finally { refreshing = false; }
}
try { const saved=JSON.parse(localStorage.getItem("smartdoor-history")||"null"); if(saved){historyCategory=saved.category||"all";historyOffset=saved.offset||0;el("historySearch").value=saved.q||"";el("historySort").value=saved.sort||"time_desc";personFilter=saved.person||null;personFilterName=saved.personName||"";} } catch {}
poll(); loadSessions().catch(()=>{});
setInterval(() => {
  if (!el("workspace").hidden || !el("network").hidden) poll();
}, 2000);
// History grouping is the heaviest read; refresh it sparsely and only
// while visible so it cannot contend with door verification.
setInterval(() => {
  if (!document.hidden && !historyPaused && !historyOffset &&
      !el("history").hidden && !el("workspace").hidden) loadHistory().catch(() => {});
}, 15000);

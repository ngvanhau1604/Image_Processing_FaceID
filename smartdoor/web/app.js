"use strict";
const el = (id) => document.getElementById(id);
let people = [],
  devices = [],
  filters = {},
  before = null,
  nextPage = null,
  historyVersion = 0,
  editing = null,
  version = 0;
const reasons = {
  confirm_face: "Giữ mặt trong khung để xác nhận lần hai",
  authorized: "Đã xác nhận và có quyền",
  permitted: "Có quyền",
  permission_denied: "Đã nhận diện · chưa có quyền",
  unknown: "Người lạ · Không đủ độ tin cậy",
  manual: "Quản trị mở thử",
  no_face: "Không có mặt",
  multiple_faces: "Nhiều khuôn mặt · chỉ mở khi có một mặt",
  wait_until_clear: "Chờ rời khung hình",
  ai_unavailable: "Mô hình chưa sẵn sàng",
  invalid_jpeg: "Ảnh không hợp lệ",
  small: "Hãy tiến gần camera",
  blurry: "Ảnh mờ",
  dark: "Thiếu sáng",
  overexposed: "Quá sáng",
  low_detail: "Mặt thiếu chi tiết",
  calibration_required: "Cần hiệu chỉnh camera",
  sample_collected: "Đã nhận mẫu",
  duplicate_sample: "Mẫu trùng",
  enrollment_complete: "Đã hoàn tất bộ mẫu",
  processing_timeout: "Quá thời hạn xử lý",
};
const execution = {
  pending: "Đã cấp lệnh, chưa có xác nhận",
  started: "Thiết bị báo đã kích",
  stopped: "Thiết bị báo đã ngắt",
};
const states = { GRANTED: "Cấp lệnh", DENIED: "Giữ khóa", ERROR: "Lỗi" };
const deviceName = (d) =>
  d.id === "esp-demo" ? "OV3660 — relay giả lập" : d.simulated ? "Webcam · thiết bị giả lập" : "ESP32-S3 N16R8 · OV3660 · LY-03";
const msg = (text) => {
  el("message").textContent = text;
};
function signedIn(active) {
  if (!active) {
    ++historyVersion;
    before = null;
    clearPreview();
    el("events").replaceChildren();
  }
  el("login").hidden = active;
  el("workspace").hidden = !active;
  el("logout").hidden = !active;
}
async function api(path, method = "GET", body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const r = await fetch("/api/v1/" + path, options);
  if (r.status === 401) signedIn(false);
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw Error(
      typeof data.detail === "string" ? data.detail : "Yêu cầu không hợp lệ",
    );
  }
  return r.json();
}
function action(fn) {
  return async (event) => {
    event.preventDefault();
    try {
      await fn();
    } catch (e) {
      msg(e.message);
    }
  };
}
function cells(parent, values) {
  const row = parent.insertRow();
  for (const v of values) row.insertCell().textContent = v;
  return row;
}
function button(cell, label, fn) {
  const b = document.createElement("button");
  b.textContent = label;
  b.onclick = action(fn);
  cell.append(b);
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
    people.filter((p) => p.consent).map((p) => [p.id, p.name + " · " + p.code]),
  );
  const device = devices.find((d) => d.id === el("device").value);
  if (!device) return;
  el("connection").textContent = device.online ? "Đang kết nối" : "Ngoại tuyến";
  el("hardwareState").textContent =
    deviceName(device) + " · " + el("connection").textContent;
  el("calibration").textContent = device.simulated
    ? "Relay mô phỏng trên laptop"
    : device.profile
      ? "Đã hiệu chỉnh cho thiết bị"
      : "Chờ hiệu chỉnh bằng camera thực";
  el("relayStatus").textContent = device.grant_time
    ? "Lệnh relay gần nhất · " + new Date(device.grant_time).toLocaleString("vi-VN") + " · " + relayText(device)
    : "Chưa có lệnh mở relay";
  el("startSession").disabled = Boolean(device.person) || !el("subject").value;
  el("cancelSession").disabled = !device.person;
  el("manual").disabled = !device.online || Boolean(device.person);
  el("progress").textContent = device.person
    ? "Đang thu mẫu cho " + (people.find(p => p.id === device.person)?.name || "") + " · " + device.collected + "/" + device.target
    : "Chưa có phiên thu đang chạy";
  selectOptions(el("filterPerson"), [["", "Tất cả"], ...people.map(p => [p.id, p.name + " · " + p.code])]);
  el("people").replaceChildren();
  for (const p of people) {
    const allowed = p.devices.includes(device.id);
    const row = cells(el("people"), [
      p.name + " · " + p.code,
      p.consent ? "Có" : "Chưa",
      p.samples,
      !p.consent ? "Cần đồng ý trước khi cấp quyền" :
        (allowed ? "Được phép" : "Chưa cấp") + (p.samples ? "" : " · chưa có mẫu"),
    ]);
    const ops = row.insertCell();
    button(ops, "Sửa", () => {
      editing = p.id;
      el("code").value = p.code;
      el("name").value = p.name;
      el("consent").checked = !!p.consent;
      el("save").textContent = "Lưu";
      el("cancelEdit").hidden = false;
      el("name").focus();
    });
    if (p.consent)
      button(ops, allowed ? "Thu hồi" : "Cấp quyền", async () => {
        await api("people/" + p.id + "/permission", "PUT", {
          device: device.id,
          allowed: !allowed,
        });
        await refresh();
      });
  }
}

function relayText(e) {
  return (execution[e.execution] || "Không cấp lệnh") +
    (e.pulse_ms != null ? " · " + e.pulse_ms + " ms" : "");
}
function faceText(face) {
  const p = face.name ? face : people.find(p => p.id === face.person);
  const identity = p ? p.name + " (" + p.code + ") · " : "";
  return identity + (reasons[face.reason] || face.reason);
}
function historyText(e) {
  if (!e.faces.length) return e.name ? "Hồ sơ · " + e.name : "—";
  const lines = e.faces.map((f, i) => (i + 1) + ". " + faceText(f));
  if (e.face_count > e.faces.length)
    lines.push("Chưa xử lý " + (e.face_count - e.faces.length) + " mặt còn lại");
  return lines.join("\n");
}
async function loadHistory() {
  const seq = ++historyVersion;
  const device = devices.find(d => d.id === el("device").value);
  if (!device || el("history").hidden || el("workspace").hidden) return;
  const params = new URLSearchParams({ device: device.id, limit: 26, ...filters });
  if (before) params.set("before", before);
  const rows = await api("access/events?" + params);
  if (seq !== historyVersion) return;
  nextPage = rows.length > 25 ? rows[24].id : null;
  el("older").disabled = !nextPage;
  el("pageInfo").textContent = rows.length
    ? Math.min(rows.length, 25) + " khung hình" + (before ? " · đang xem lịch sử" : " · tự cập nhật")
    : "Không có khung hình phù hợp";
  el("events").replaceChildren();
  for (const e of rows.slice(0, 25))
    cells(el("events"), [
      new Date(e.time).toLocaleString("vi-VN") + "\n#" + e.id,
      deviceName(device), historyText(e), states[e.decision],
      reasons[e.reason] || e.reason, relayText(e),
    ]);
}
function firstPage() {
  before = null;
  return loadHistory();
}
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
  msg("");
  return firstPage();
});
el("newest").onclick = action(firstPage);
el("older").onclick = action(() => {
  if (!nextPage) return;
  before = nextPage;
  return loadHistory();
});
async function refresh() {
  const seq = ++version;
  const rows = await Promise.all([api("people"), api("devices/health")]);
  if (seq !== version) return;
  [people, devices] = rows;
  signedIn(true);
  render();
  if (!before) await loadHistory();
}
function clearPreview() {
  el("preview").hidden = true;
  el("faceList").replaceChildren();
  el("frameStatus").textContent = "Đang chờ ảnh";
  el("feedback").textContent = "";
}
function drawFaces(ctx, boxes, result) {
  el("faceList").replaceChildren();
  el("frameStatus").textContent = result.count + " mặt · " + states[result.decision] +
    " · " + (reasons[result.reason] || result.reason);
  el("feedback").textContent = result.enrolling && result.count > 1
    ? "Không lưu mẫu. Chỉ để người đăng ký trong khung hình." : "";
  ctx.lineWidth = 3;
  const size = Math.max(14, Math.round(ctx.canvas.width / 38));
  ctx.font = "bold " + size + "px Segoe UI, sans-serif";
  boxes.forEach(([x, y, w, h], i) => {
    const f = result.faces[i];
    const color = !f ? "#185693" : f.reason === "permitted" ? "#096447" :
      f.person ? "#985500" : "#9b2839";
    ctx.strokeStyle = color;
    ctx.strokeRect(x, y, w, h);
    const text = f ? faceText(f) : "Thu mẫu";
    const item = document.createElement("li");
    item.textContent = text;
    item.style.color = color;
    el("faceList").append(item);
    const name = people.find(p => p.id === f?.person)?.name;
    const label = (i + 1) + " · " + (name || (f?.reason === "unknown" ? "Người lạ" : text));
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
  if (el("faces").hidden || el("workspace").hidden || !device) {
    canvas.hidden = true;
    return;
  }
  if (previewBusy) return;
  previewBusy = true;
  try {
    const response = await fetch("/api/v1/devices/" + encodeURIComponent(device) + "/preview", {cache: "no-store"});
    if (response.status !== 200) { clearPreview(); return; }
    const image = await createImageBitmap(await response.blob());
    if (el("device").value !== device || el("workspace").hidden || el("faces").hidden) { image.close(); canvas.hidden = true; return; }
    canvas.width = image.width;
    canvas.height = image.height;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0);
    image.close();
    drawFaces(ctx, JSON.parse(response.headers.get("X-Face-Boxes")),
      JSON.parse(response.headers.get("X-Face-Results")));
    canvas.hidden = false;
  } catch { clearPreview(); }
  finally { previewBusy = false; }
}, 750);
function resetForm() {
  editing = null;
  el("personForm").reset();
  el("save").textContent = "Thêm người dùng";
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
  const person = {
    code: el("code").value,
    name: el("name").value,
    consent: el("consent").checked,
  };
  if (
    editing &&
    people.find((p) => p.id === editing)?.consent &&
    !person.consent &&
    !confirm("Rút đồng ý sẽ xóa mẫu khuôn mặt và thu hồi mọi quyền. Tiếp tục?")
  )
    return;
  await api(
    editing ? "people/" + editing : "people",
    editing ? "PUT" : "POST",
    person,
  );
  resetForm();
  msg("Đã lưu hồ sơ.");
  await refresh();
});
el("cancelEdit").onclick = resetForm;
el("device").onchange = () => {
  clearPreview();
  render();
  el("events").replaceChildren();
  firstPage().catch(e => msg(e.message));
};
el("enrollForm").onsubmit = action(async () => {
  await api("enrollments", "POST", {
    device: el("device").value,
    person: Number(el("subject").value),
    samples: Number(el("count").value),
  });
  msg("Đã mở phiên thu mẫu.");
  await refresh();
});
el("cancelSession").onclick = action(async () => {
  await api("enrollments/" + el("device").value, "DELETE");
  msg("Đã hủy phiên thu.");
  await refresh();
});
el("manual").onclick = action(async () => {
  if (!confirm("Gửi lệnh mở thử cho thiết bị đang chọn?")) return;
  await api("access/manual-unlock", "POST", { device: el("device").value });
  msg("Đã yêu cầu mở thử. Xem xác nhận trong lịch sử.");
});
for (const b of document.querySelectorAll("nav button"))
  b.onclick = () => {
    for (const n of document.querySelectorAll("nav button")) {
      el(n.dataset.page).hidden = n !== b;
      n.setAttribute("aria-current", n === b ? "page" : "false");
    }
    clearPreview();
    loadHistory().catch(e => msg(e.message));
  };
document.querySelector("nav button").click();
refresh().catch(() => signedIn(false));
setInterval(() => {
  if (!el("workspace").hidden) refresh().catch((e) => msg(e.message));
}, 2000);

"""Signed, optional feedback hints. Never a source of authority for GPIO."""
from dataclasses import dataclass
from .protocol import CONFIRM_WINDOW_MS


@dataclass
class Feedback:
    boot: str
    last: int = 0
    absent: int | None = None
    arrived: bool = False
    warned: bool = False
    refused: bool = False
    waiting: frozenset[int] = frozenset()
    next_tick: int = 5
    adjusted: int | None = None
    bad_kind: str = ""
    bad_since: int | None = None
    enrollment: int | None = None
    group_since: int | None = None

    def reset_wait(self):
        self.waiting = frozenset()
        self.next_tick = 5

    def frame(self, now, result, faces, session=None):
        reason = result.reason
        if not result.waiting or not 0 <= now - self.last <= CONFIRM_WINDOW_MS:
            self.reset_wait()
        if now - self.last > CONFIRM_WINDOW_MS:
            self.absent = self.bad_since = self.group_since = None
        self.last = now
        if result.status == "ERROR":
            self.bad_since = self.absent = None
            return "none", 800

        if session:
            self.bad_since = self.absent = None
            first = self.enrollment != session["expires"]
            if first:
                self.warned = False
                self.group_since = None
            self.enrollment = session["expires"]
            if reason == "enrollment_complete":
                self.enrollment = None
                self.warned = False
                return "saved", 250
            if reason == "sample_collected":
                self.group_since = None
                return ("begin_sample" if first else "sample"), 300
            if reason in ("inconsistent_sample", "identity_conflict") and not self.warned:
                self.warned = True
                return "retry", 500
            if reason != "multiple_faces":
                self.group_since = None
            elif self.group_since is None:
                self.group_since = now
            elif self.group_since >= 0 and now - self.group_since >= 1200:
                self.group_since = -1
                return "group", 300
            return ("begin" if first else "none"), 300

        expired = self.enrollment is not None and now >= self.enrollment
        self.enrollment = None
        if reason == "auto_activated":
            self.bad_since = self.absent = None
            self.arrived = True
            return "saved", 250
        if reason in ("shadow_testing", "approved_blocked", "auto_activated_hold"):
            # Automatic check in progress / just applied without permission:
            # stay silent instead of a misleading denied beep.
            self.bad_since = None
            return "none", 350
        if result.status == "GRANTED":
            self.bad_since = self.absent = None
            self.arrived = True
            return "none", 300  # Only the actuator can signal a successful start.
        if expired:
            return "timeout", 300
        if reason == "cooldown" and result.waiting:
            self.absent = self.bad_since = None
            new_visit = self.waiting.isdisjoint(result.waiting)
            self.waiting = result.waiting
            left = result.remaining_ms
            period = 150 if left <= 5000 else 300
            if new_visit:
                self.arrived = True
                self.next_tick = min(5, (left + 999) // 1000)
                return "wait", max(250, period)
            # Older clients consume individual ticks. Current firmware schedules locally.
            if 200 <= left <= self.next_tick * 1000:
                tick = (left + 999) // 1000
                self.next_tick = tick - 1
                return f"tick{tick}", period
            return "none", period
        if reason == "no_face":
            self.bad_since = None
            if self.absent is None:
                self.absent = now
            elif now - self.absent >= 1500:
                self.arrived = self.warned = self.refused = False
            return "none", 600

        self.absent = None
        if reason in ("pulse_active", "awaiting_stop", "duplicate_frame", "camera_only", "paused_unlock", "paused_recognition"):
            return "none", 350
        permitted = reason != "liveness_retry" and any(f.reason == "permitted" for f in faces)
        kind = "denied" if faces and all(f.reason in ("unknown", "permission_denied") for f in faces) else "retry"
        if self.bad_since is None or self.bad_kind != kind:
            self.bad_since, self.bad_kind = now, kind
        if not self.arrived and (faces or reason in ("small", "blurry", "edge")):
            self.arrived = True
            return "seen", 180
        if permitted:
            self.bad_since = None
            return "none", 240
        if self.refused or not faces or reason == "calibration_required":
            return "none", 400
        if kind == "denied" and now - self.bad_since >= 1200:
            self.refused = True
            return "denied", 350
        if kind == "retry" and now - self.bad_since >= 500 and (
            self.adjusted is None or now - self.adjusted >= 4000
        ):
            self.adjusted = now
            return "retry", 350
        return "none", 300

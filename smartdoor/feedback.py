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
    next_tick: int = 3
    bad_since: int | None = None
    enrollment: int | None = None
    group_since: int | None = None

    def reset_wait(self):
        self.waiting = frozenset()
        self.next_tick = 3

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
        if result.status == "GRANTED":
            self.bad_since = self.absent = None
            self.arrived = True
            return "none", 300  # Only the actuator can signal a successful start.
        if expired:
            return "timeout", 300
        if reason == "no_face":
            self.bad_since = None
            if self.absent is None:
                self.absent = now
            elif now - self.absent >= 1500:
                self.arrived = self.warned = self.refused = False
            return "none", 600

        self.absent = None
        if reason == "small" or (faces and all(f.reason == "small" for f in faces)):
            self.bad_since = None
            return "none", 325
        if any(f.reason == "permitted" for f in faces):
            self.bad_since = None
            if reason == "cooldown" and result.waiting:
                # Legacy tick hints. V2 uses a short, renewable audio lease instead.
                new_visit = self.waiting.isdisjoint(result.waiting)
                self.waiting = result.waiting
                left = result.remaining_ms
                period = 150 if left <= 3500 else 350
                if new_visit:
                    self.arrived = True
                    self.next_tick = min(3, (left + 500) // 1000)
                    return "wait", max(period, 250)
                if 200 <= left <= self.next_tick * 1000:
                    tick = (left + 999) // 1000
                    self.next_tick = tick - 1
                    return f"tick{tick}", period
                return "none", period
            if reason == "confirm_face" and not self.arrived:
                self.arrived = True
                return "seen", 180
            return "none", 400 if reason in ("cooldown", "single_pulse") else 260

        if reason in ("calibration_required", "ai_unavailable") or not faces:
            return "none", 500
        if self.bad_since is None:
            self.bad_since = now
        denied = any(f.reason == "permission_denied" for f in faces)
        if now - self.bad_since >= 1500:
            if denied and not self.refused:
                self.refused = self.warned = True
                return "denied", 350
            if not self.warned:
                self.warned = True
                return "retry", 350
        return "none", 300

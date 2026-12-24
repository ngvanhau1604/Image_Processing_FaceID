"""Passive checks belong to one uninterrupted candidate, never to a camera globally."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import BoundedSemaphore


@dataclass(frozen=True)
class LivenessResult:
    status: str
    score: float | None = None
    reason: str | None = None
    model_version: str | None = None


_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="passive-pad")
_slots = BoundedSemaphore(12)


def _evaluate(directory, frame, box):
    from ai_pipeline.minifasnet import load_minifasnet_detector
    return load_minifasnet_detector(directory).evaluate(frame, box).status


def submit_check(directory, frame, box):
    # Drop work under load. Never hold a camera request open waiting for inference.
    if frame is None or not _slots.acquire(blocking=False):
        return None
    try:
        future = _pool.submit(_evaluate, directory, frame, box)
    except RuntimeError:
        _slots.release()
        return None
    future.add_done_callback(lambda _: _slots.release())
    return future


@dataclass
class PassiveCheck:
    started: float
    pending: object | None = None
    verdict: str = "checking"
    previous: str = ""
    last_submit: float = -1.0

    def observe(self, now, timeout, directory, frame, box):
        if self.verdict != "checking":
            return self.verdict, 0
        if self.pending is not None and self.pending.done():
            try:
                vote = self.pending.result()
            except Exception:
                vote = "unavailable"
            self.pending = None
            if vote in ("spoof", "live") and vote == self.previous:
                self.verdict = vote
                return vote, 0
            self.previous = vote
        remaining = self.started + timeout - now
        if remaining <= 0:
            self.verdict = "timeout"
            self.pending = None
            return self.verdict, 0
        if self.pending is None and now - self.last_submit >= 0.12:
            self.pending = submit_check(directory, frame, box)
            self.last_submit = now
        return "checking", max(1, round(remaining * 1000))

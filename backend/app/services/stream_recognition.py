"""Continuous multi-face attendance using fresh, independently confirmed matches."""

import base64
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import logging
import json
from time import monotonic, perf_counter

import numpy as np
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ai_pipeline.recognition import ENROLLMENT_POSES
from ai_pipeline.gallery import CompiledGallery
from ai_pipeline.streaming import FaceObservation, StaleFrameError, StreamBusyError, StreamStateStore
from backend.app.config import get_settings
from backend.app.models import AttendanceRecord, ClassEnrollment, ClassSession, ConsentStatus, FaceTemplate, Student
from backend.app.schemas import RecognitionEventCreate, StreamFaceResult, StreamScanResponse
from backend.app.services.attendance import create_recognition_event

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def stream_states(min_hits, window_seconds, min_interval=0.25, min_duration=0.5, max_gap=10):
    return StreamStateStore(min_hits, window_seconds, min_interval_seconds=min_interval,
                            min_confirmation_seconds=min_duration, max_gap_seconds=max_gap)


def _gallery(db, class_id, model_version, dimension, state=None):
    completed = (select(FaceTemplate.student_id)
                 .where(FaceTemplate.is_active.is_(True), FaceTemplate.model_version == model_version,
                        FaceTemplate.pose_label.in_(ENROLLMENT_POSES))
                 .group_by(FaceTemplate.student_id)
                 .having(func.count(func.distinct(FaceTemplate.pose_label)) >= len(ENROLLMENT_POSES)))
    # Recheck scope and consent every frame. Templates are immutable, replaced by new rows.
    eligible = (select(FaceTemplate.id, FaceTemplate.student_id, FaceTemplate.created_at,
                       FaceTemplate.pose_label, Student)
                      .join(Student, Student.id == FaceTemplate.student_id)
                      .join(ClassEnrollment, ClassEnrollment.student_id == Student.id)
                      .where(ClassEnrollment.class_id == class_id, Student.deleted_at.is_(None),
                             Student.consent_status == ConsentStatus.GRANTED.value,
                             FaceTemplate.is_active.is_(True), FaceTemplate.model_version == model_version,
                             FaceTemplate.pose_label.in_(ENROLLMENT_POSES),
                             FaceTemplate.embedding_dim == dimension,
                             FaceTemplate.student_id.in_(completed))
                      .order_by(FaceTemplate.id))
    rows = db.execute(eligible).all()
    students = {student.id: student for *_, student in rows}
    key = tuple((tid, sid, created, pose) for tid, sid, created, pose, _ in rows)
    if state is not None and state.gallery_key == key:
        return state.gallery, {sid: students[sid] for sid in state.gallery.students}
    poses = {}
    vectors = db.execute(select(FaceTemplate).where(FaceTemplate.id.in_([row[0] for row in rows]))).scalars() if rows else ()
    for template in vectors:
        if template.embedding_dim != dimension or len(template.embedding) != dimension * 4:
            continue
        vector = np.frombuffer(template.embedding, np.float32)
        if np.isfinite(vector).all():
            poses.setdefault(template.student_id, {})[template.pose_label] = vector
    templates = {sid: list(items.values()) for sid, items in poses.items() if len(items) == len(ENROLLMENT_POSES)}
    students = {sid: students[sid] for sid in templates}
    if state is None:
        return templates, students
    state.tracker.clear()
    state.gallery = CompiledGallery(templates, dimension)
    state.gallery_key = key
    return state.gallery, students


def _attendance(db, *, session_id, student_id):
    return db.scalar(select(AttendanceRecord).where(AttendanceRecord.session_id == session_id,
                                                   AttendanceRecord.student_id == student_id))


def _record(db, *, session_id, student_id, camera_id, recognizer, match, pad, idempotency_key):
    attendance = _attendance(db, session_id=session_id, student_id=student_id)
    if attendance is not None:
        return attendance, True
    identity = json.dumps([session_id, student_id, camera_id, recognizer.model_version], separators=(",", ":"))
    payload = RecognitionEventCreate(camera_id=camera_id, student_id=student_id, decision="recognized",
                                     model_version=recognizer.model_version, candidate_score=match.score,
                                     second_score=match.second_score,
                                     idempotency_key=idempotency_key or "stream-" + sha256(identity.encode()).hexdigest())
    try:
        _event, attendance = create_recognition_event(db, session_id=session_id, payload=payload, pad_status=pad)
        return attendance, False
    except IntegrityError:
        # A parallel stream/camera may have committed the unique attendance first.
        db.rollback()
        attendance = _attendance(db, session_id=session_id, student_id=student_id)
        if attendance is None:
            raise
        return attendance, True


def scan_stream_frame(db, *, session_id, payload, owner, recognizer, save_evidence,
                      localize_reason, dry_run=False, single=False, idempotency_key=None):
    started = perf_counter()
    settings = get_settings()
    class_session = db.get(ClassSession, session_id)
    if class_session is None:
        raise HTTPException(404, "Session not found")
    if class_session.status != "open":
        raise HTTPException(409, "Session is not open")
    if recognizer.distance_metric != "euclidean":
        raise HTTPException(503, "Thiếu engine Face ID. Cài engine theo README trong môi trường backend.")
    try:
        image_bytes = base64.b64decode(payload.image_base64.split(",", 1)[-1], validate=True)
    except ValueError as exc:
        raise HTTPException(400, "Invalid image data") from exc
    store = stream_states(settings.attendance_min_hits, settings.stream_confirmation_window_seconds,
                          settings.stream_min_observation_interval_seconds,
                          settings.stream_min_confirmation_seconds, settings.stream_max_observation_gap_seconds)
    key = (session_id, owner, payload.camera_id, payload.stream_id, recognizer.model_version, dry_run)
    try:
        with store.checkout(key, payload.frame_id) as state:
            digest = sha256(image_bytes).hexdigest()
            if digest in state.frame_digests:
                raise StaleFrameError("Repeated image content; capture a fresh camera frame")
            state.frame_digests.append(digest)
            inference_started = perf_counter()
            if single:
                from ai_pipeline.preprocessing import decode_bgr_image
                from ai_pipeline.recognition import FrameEmbeddingResult

                item = recognizer.extract_single_embedding(image_bytes)
                source = decode_bgr_image(image_bytes) if item.accepted else None
                height, width = source.shape[:2] if source is not None else (0, 0)
                batch = FrameEmbeddingResult((item,), width, height, item.reason, source)
            else:
                batch = recognizer.extract_frame_embeddings(
                    image_bytes, max_faces=settings.stream_max_faces_per_frame,
                    offset=payload.frame_id * settings.stream_max_faces_per_frame,
                )
            if batch.reason == "Cannot decode image":
                state.tracker.clear()
                raise HTTPException(400, "Cannot decode image")
            dimensions = (batch.width, batch.height)
            if state.dimensions != dimensions:
                state.tracker.clear()
                state.dimensions = dimensions
            faces = [face for face in batch.faces if face.face_box is not None]
            inference_ms = (perf_counter() - inference_started) * 1000
            gallery_started = perf_counter()
            dimension = 128
            gallery, students = (_gallery(db, class_session.class_id, recognizer.model_version, dimension, state)
                                 if faces else (CompiledGallery({}, dimension), {}))
            gallery_ms = (perf_counter() - gallery_started) * 1000
            matching_started = perf_counter()
            matches = gallery.match_many(
                [face.embedding if face.accepted else np.empty(0) for face in faces],
                require_support=True,
                threshold=settings.face_distance_threshold,
                margin=settings.face_distance_margin,
            )
            matching_ms = (perf_counter() - matching_started) * 1000
            counts = Counter(match.student_id for match in matches if match is not None and match.student_id is not None)
            observations = [FaceObservation(face.face_box, match.student_id if match else None,
                                             processed=face.reason != "Waiting for face processing",
                                             embedding=(face.embedding if face.accepted and face.embedding.shape == (128,)
                                                        and np.isfinite(face.embedding).all() else None))
                            for face, match in zip(faces, matches)]
            now = monotonic()
            confirmations = state.tracker.update(observations, frame_id=payload.frame_id, now=now)
            results = []
            for face, match, confirmation in zip(faces, matches, confirmations):
                base = dict(face_box=face.face_box, track_id=confirmation.track_id,
                            confirmation_hits=confirmation.hits, confirmation_required=settings.attendance_min_hits,
                            candidate_score=match.score if match else None, second_score=match.second_score if match else None)
                pad = "idle"
                if confirmation.evidence is not None:
                    pad, remaining = confirmation.evidence.observe(
                        now, settings.pad_timeout_seconds, settings.pad_model_dir, batch.source, face.face_box)
                    base.update(pad_status=pad, pad_remaining_ms=remaining)
                if face.reason == "Waiting for face processing":
                    results.append(StreamFaceResult(decision="pending", message="Đang chờ xử lý khuôn mặt", **base))
                elif not face.accepted:
                    results.append(StreamFaceResult(decision="unknown", message=localize_reason(face.reason), **base))
                elif not students:
                    results.append(StreamFaceResult(decision="unknown", message="Lớp của buổi này chưa có sinh viên nào có Face ID hợp lệ. Kiểm tra ghi danh đúng lớp và đủ 5 góc.", **base))
                elif match is None or match.student_id is None:
                    results.append(StreamFaceResult(decision="low_confidence", message="Chưa nhận diện được, vui lòng nhìn rõ camera", **base))
                elif counts[match.student_id] > 1:
                    results.append(StreamFaceResult(decision="low_confidence", message="Kết quả trùng danh tính; vui lòng nhìn rõ camera", **base))
                elif pad == "spoof":
                    results.append(StreamFaceResult(decision="spoof", message="Nghi ngờ ảnh hoặc video. Vui lòng thử trực tiếp.", **base))
                elif not confirmation.confirmed:
                    results.append(StreamFaceResult(decision="pending",
                                                    message=f"Đang xác nhận {confirmation.hits}/{settings.attendance_min_hits}", **base))
                elif pad not in ("live", "timeout"):
                    results.append(StreamFaceResult(decision="pending", message="Đang kiểm tra khuôn mặt sống", **base))
                else:
                    student = students[match.student_id]
                    identity = dict(student_id=student.id, student_code=student.student_code, full_name=student.full_name,
                                    class_label=student.class_label, class_name=class_session.class_.name if class_session.class_ else None)
                    if dry_run:
                        results.append(StreamFaceResult(decision="recognized", message="Chạy thử: không ghi điểm danh", **identity, **base))
                        continue
                    attendance, already = _record(db, session_id=session_id, student_id=student.id,
                                                   camera_id=payload.camera_id, recognizer=recognizer, match=match, pad=pad,
                                                   idempotency_key=idempotency_key)
                    if attendance is None:
                        results.append(StreamFaceResult(decision="unknown", message="Chưa lưu được điểm danh, đang thử lại", **base))
                        continue
                    if not already:
                        try:
                            save_evidence(db, attendance=attendance, image_bytes=image_bytes, face_box=face.face_box)
                        except (OSError, ValueError):
                            logger.warning("Could not save stream attendance evidence", exc_info=True)
                    needs_review = attendance.status not in {"present", "late"}
                    message = ("Đã có kết quả điều chỉnh; vui lòng liên hệ giảng viên" if needs_review else
                               "Đã điểm danh trong buổi này" if already else
                               f"Trễ {attendance.late_minutes} phút" if attendance.status == "late" else "Đúng giờ")
                    results.append(StreamFaceResult(decision="review" if needs_review else "recognized", message=message,
                                                    attendance=attendance, already_recorded=already, **identity, **base))
            recognized = sum(item.decision == "recognized" and item.attendance is not None for item in results)
            message = (f"{len(results)} khuôn mặt · {recognized} đã điểm danh · {len(results) - recognized} đang chờ"
                       if results else "Đang quét liên tục, chờ khuôn mặt vào khung hình")
            if single and not results:
                message = localize_reason(batch.reason or "No face detected")
            reasons = [item.message for item in results if item.decision in {"unknown", "review", "spoof", "low_confidence"}]
            if len(results) == 1:
                message = results[0].message
            elif reasons:
                message += " · " + reasons[0]
            return StreamScanResponse(frame_id=payload.frame_id, frame_width=batch.width, frame_height=batch.height,
                                      faces=results, message=message, processing_ms=round((perf_counter() - started) * 1000, 1),
                                      timings_ms={"inference": round(inference_ms, 2), "gallery": round(gallery_ms, 2),
                                                  "matching": round(matching_ms, 2)})
    except StaleFrameError as exc:
        raise HTTPException(409, str(exc)) from exc
    except StreamBusyError as exc:
        raise HTTPException(429, str(exc)) from exc

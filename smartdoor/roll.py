"""Run YuNet on a bounded set of views, then return source-image coordinates."""

from dataclasses import dataclass
from math import atan2, degrees

import cv2
import numpy as np

# +/-30 puts 15..45 degrees within 15 degrees of upright.
RESCUE = (30, -30, 90, -90, 180)


def rotate(frame, angle):
    h, w = frame.shape[:2]
    matrix = cv2.getRotationMatrix2D(((w - 1) / 2, (h - 1) / 2), angle, 1)
    width, height = np.ceil(np.abs(matrix[:, :2]) @ [w, h] - 1e-8).astype(int)
    matrix[:, 2] += [(width - w) / 2, (height - h) / 2]
    if angle % 90 == 0:
        view = np.rot90(frame, angle // 90).copy()
    else:
        view = cv2.warpAffine(frame, matrix, (width, height))
    return view, cv2.invertAffineTransform(matrix)


@dataclass
class Detection:
    row: np.ndarray
    side: float
    angle: int = 0
    corners: np.ndarray | None = None


def project(raw, inverse, angle, shape):
    row = np.array(raw, dtype=np.float32)
    x, y, w, h = row[:4]
    points = np.float32([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
    corners = cv2.transform(points[None], inverse)[0]
    marks = cv2.transform(row[4:14].reshape(1, 5, 2), inverse)[0]
    bounds = np.array(shape[1::-1])
    if np.any(marks < 0) or np.any(marks >= bounds):
        return None
    lo = np.maximum(0, corners.min(axis=0))
    hi = np.minimum(bounds, corners.max(axis=0))
    row[:4] = *lo, *(hi - lo)
    row[4:14] = marks.ravel()
    return Detection(row, min(w, h), angle, corners)


def same_face(left, right):
    # Require spatial agreement of both the face center and landmark cluster.
    def centers(d):
        r = d.row
        return np.array([r[:2] + r[2:4] / 2, r[4:14].reshape(5, 2).mean(axis=0)])

    return np.max(np.linalg.norm(centers(left) - centers(right), axis=1)) < 0.32 * min(
        left.side, right.side
    )


@dataclass
class Search:
    """Only remember views to try, never pixels, identities or decisions."""
    frame: int = 0
    extra: tuple = ()
    empty: int = 0


def detect(detector, frame, enrolling, search=None, thorough=False):
    rows = detector.landmark_rows(frame)
    faces = [Detection(np.asarray(row), min(row[2:4])) for row in rows]
    if enrolling and len(faces) > 1:
        return faces, 1
    angles = RESCUE if enrolling or not faces else ()
    if not enrolling and len(faces) == 1 and len(rows[0]) == 15:
        r = rows[0]
        tilt = degrees(atan2(r[7] - r[5], r[6] - r[4]))
        if 9 <= abs(tilt) <= 45:
            # The eye line gives the sign of the correction. Re-detect landmarks
            # near upright, then align once on the original JPEG pixels.
            angles = (30 if tilt > 0 else -30,)
        elif r[14] < 0.925:
            angles = (30, -30)
    original_count = len(faces)
    if search is not None and not enrolling:
        # Recheck other orientations even if an upright face was found.
        step = search.frame
        search.frame += 1
        if thorough or step == 0 or (faces and search.empty):
            angles = RESCUE
        elif not faces and search.empty >= 2:
            # One extra orientation while idle. Held and enrolling always scan
            # all views, so this cannot shorten the served-person latch.
            angles = (RESCUE[step % len(RESCUE)],)
        elif faces:
            # Spread discovery work across frames. A recovered angle runs again immediately.
            extra = (RESCUE[(step // 2) % len(RESCUE)],) if step % 2 == 0 else ()
            angles = tuple(dict.fromkeys((*angles, *search.extra, *extra)))
    passes = 1
    for angle in angles:
        view, inverse = rotate(frame, angle)
        passes += 1
        unmatched = set(range(len(faces)))
        for raw in detector.landmark_rows(view):
            candidate = project(raw, inverse, angle, frame.shape)
            if candidate is None:
                continue
            match = next((i for i in unmatched if same_face(faces[i], candidate)), None)
            if match is None:
                faces.append(candidate)
            else:
                unmatched.remove(match)  # Never collapse two detections from one pass.
                if candidate.row[14] > faces[match].row[14]:
                    faces[match] = candidate
        if enrolling and len(faces) > 1:
            break
    if search is not None and not enrolling:
        search.empty = 0 if faces else search.empty + 1
        search.extra = tuple(dict.fromkeys(f.angle for f in faces[original_count:] if f.angle))
    return faces, passes

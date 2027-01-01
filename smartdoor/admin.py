import hashlib
import secrets
import sqlite3
import unicodedata
from threading import Lock
from time import monotonic
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from .passwords import verify_password
from .storage import audit, now_ms

router = APIRouter(prefix="/api/v1")
COOKIE = "door_session"


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class Person(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    name: str = Field(min_length=1, max_length=100)
    consent: bool

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        if not value.strip():
            raise ValueError("Tên không được trống")
        return value.strip()


class Right(BaseModel):
    device: str
    allowed: bool


def cookie_digest(request):
    return hashlib.sha256(request.cookies.get(COOKIE, "").encode()).hexdigest()


def current_admin(request: Request):
    with request.app.state.store.transaction(False) as db:
        row = db.execute(
            "SELECT username FROM sessions WHERE digest=? AND expires>?", (cookie_digest(request), now_ms())
        ).fetchone()
    if not row:
        raise HTTPException(401, "Vui lòng đăng nhập")
    return row[0]


@contextmanager
def change(request):
    try:
        with request.app.state.store.transaction() as db:
            yield db
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Dữ liệu trùng hoặc đối tượng không còn tồn tại") from exc


LOGIN_FAILURE_LIMIT = 10
LOGIN_FAILURE_WINDOW = 300.0


def _login_failures(request):
    failures = getattr(request.app.state, "login_failures", None)
    if failures is None:
        failures = request.app.state.login_failures = {}
        request.app.state.login_failures_lock = Lock()
    return failures, request.app.state.login_failures_lock


@router.post("/login")
def login(payload: Login, request: Request, response: Response):
    failures, failures_lock = _login_failures(request)
    client = request.client.host if request.client else "unknown"
    key = (client, payload.username.casefold())
    now = monotonic()
    with failures_lock:
        recent = [stamp for stamp in failures.get(key, []) if now - stamp < LOGIN_FAILURE_WINDOW]
        failures[key] = recent
        if len(recent) >= LOGIN_FAILURE_LIMIT:
            retry = max(1, int(LOGIN_FAILURE_WINDOW - (now - recent[0])) + 1)
            raise HTTPException(429, "Đăng nhập sai quá nhiều lần. Thử lại sau ít phút.",
                                headers={"Retry-After": str(retry)})
    with request.app.state.store.transaction(False) as db:
        row = db.execute(
            "SELECT password_hash FROM accounts WHERE username=?", (payload.username,)
        ).fetchone()
    if not row or not verify_password(payload.password, row[0]):
        with failures_lock:
            failures.setdefault(key, []).append(monotonic())
        with change(request) as db:
            audit(db, payload.username, "login_failed", client)
        raise HTTPException(401, "Sai thông tin đăng nhập")
    with failures_lock:
        failures.pop(key, None)
    token = secrets.token_urlsafe(32)
    with change(request) as db:
        db.execute("DELETE FROM sessions WHERE expires<=?", (now_ms(),))
        db.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (hashlib.sha256(token.encode()).hexdigest(), payload.username, now_ms() + 28_800_000),
        )
        audit(db, payload.username, "login", client)
    response.set_cookie(
        COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https", max_age=28800
    )
    return {"username": payload.username}


@router.post("/logout")
def logout(request: Request, response: Response, actor=Depends(current_admin)):
    with change(request) as db:
        db.execute("DELETE FROM browser_enrollments WHERE admin_session=?", (cookie_digest(request),))
        db.execute("DELETE FROM sessions WHERE digest=?", (cookie_digest(request),))
        audit(db, actor, "logout", request.client.host if request.client else "unknown")
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/people")
def people(request: Request, actor=Depends(current_admin)):
    with request.app.state.store.transaction(False) as db:
        rows = db.execute("""SELECT p.*, (SELECT COUNT(*) FROM templates t LEFT JOIN enrollment_sessions s ON s.id=t.session WHERE t.person=p.id AND (t.session IS NULL OR s.active=1)) AS samples,
                             (SELECT COUNT(*) FROM pending_enrollments WHERE person=p.id) AS pending_sessions,
                             (SELECT MAX(created_at) FROM enrollment_sessions WHERE person=p.id) AS last_session,
                             (SELECT COUNT(*) FROM enrollment_sessions WHERE person=p.id AND active=1) AS active_sessions
                             FROM people p ORDER BY name,id""")
        return [
            dict(
                r,
                devices=[
                    v[0] for v in db.execute("SELECT device FROM permissions WHERE person=?", (r["id"],))
                ],
            )
            for r in rows
        ]


def _norm_name(text):
    return ''.join(c for c in unicodedata.normalize('NFD',text or '') if unicodedata.category(c)!='Mn').replace('đ','d').replace('Đ','D').lower().strip()

@router.post("/people", status_code=201)
def create_person(payload: Person, request: Request, actor=Depends(current_admin)):
    if not payload.consent:
        raise HTTPException(422, "Cần xác nhận đồng ý thu mẫu khuôn mặt trước khi thêm người")
    with change(request) as db:
        if any(_norm_name(r[0])==_norm_name(payload.name) or r[1]==payload.code for r in db.execute("SELECT name,code FROM people")):
            raise HTTPException(409, "Đã có người trùng tên hoặc mã. Kiểm tra danh sách trước khi thêm.")
        person = db.execute(
            "INSERT INTO people(code,name,consent) VALUES(?,?,?)",
            (payload.code, payload.name, payload.consent),
        ).lastrowid
        audit(db, actor, "create_person", f"{person}/{payload.code}/{payload.name}")
    return {"id": person}


@router.put("/people/{person}")
def update_person(person: int, payload: Person, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        if any(_norm_name(r[0])==_norm_name(payload.name) or r[1]==payload.code for r in db.execute("SELECT name,code FROM people WHERE id<>?",(person,))):
            raise HTTPException(409, "Đã có người trùng tên hoặc mã.")
        old = db.execute("SELECT code,name,consent FROM people WHERE id=?", (person,)).fetchone()
        if not old:
            raise HTTPException(404, "Không tìm thấy người dùng")
        db.execute(
            "UPDATE people SET code=?,name=?,consent=? WHERE id=?",
            (payload.code, payload.name, payload.consent, person),
        )
        if not payload.consent:
            request.app.state.gallery.clear()
            request.app.state.continuity.clear()
            request.app.state.preview.clear()
            for table in ("permissions", "templates", "enrollment_sessions", "enrollments", "browser_enrollments", "pending_enrollments", "phone_enrollment_cycles", "ambiguous_visits"):
                db.execute(f"DELETE FROM {table} WHERE person=?", (person,))
            # Candidate is the calibration identity label derived from face
            # matching; consent withdrawal must not leave it reusable.
            db.execute("UPDATE events SET candidate=NULL WHERE candidate=?", (person,))
        audit(db, actor, "update_person" if payload.consent else "withdraw_consent", f"{person}/{old['code']}/{old['name']}->{payload.code}/{payload.name}/consent:{old['consent']}->{int(payload.consent)}")
    return {"id": person}


@router.put("/people/{person}/permission")
def permission(person: int, payload: Right, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        row = db.execute("SELECT consent FROM people WHERE id=?", (person,)).fetchone()
        if not row or not db.execute("SELECT 1 FROM devices WHERE id=?", (payload.device,)).fetchone():
            raise HTTPException(404, "Không tìm thấy người dùng hoặc thiết bị")
        if payload.allowed and not row[0]:
            raise HTTPException(409, "Cần sự đồng ý trước khi cấp quyền")
        if payload.allowed:
            db.execute("INSERT OR IGNORE INTO permissions VALUES(?,?)", (person, payload.device))
        else:
            request.app.state.continuity.pop(payload.device, None)
            request.app.state.preview.pop(payload.device, None)
            db.execute("DELETE FROM permissions WHERE person=? AND device=?", (person, payload.device))
        audit(db, actor, "grant" if payload.allowed else "revoke", f"{person}/{payload.device}")
    return {"allowed": payload.allowed}


@router.delete("/people/{person}")
def delete_person(person: int, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        row = db.execute("SELECT name,code FROM people WHERE id=?", (person,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy người dùng")
        request.app.state.gallery.clear()
        request.app.state.continuity.clear()
        request.app.state.preview.clear()
        # Deleting a person removes identity data (samples, permission,
        # pending enrollment) but keeps door history: snapshot name/code/id
        # onto events first, then detach the foreign keys.
        for table in ("events", "event_faces"):
            db.execute(
                f"UPDATE {table} SET person_name=?,person_code=?,person_history_id=? WHERE person=?",
                (row["name"], row["code"], person, person),
            )
        for table in ("permissions", "templates", "enrollment_sessions", "enrollments", "browser_enrollments", "pending_enrollments", "phone_enrollment_cycles", "ambiguous_visits", "served"):
            db.execute(f"DELETE FROM {table} WHERE person=?", (person,))
        db.execute("UPDATE events SET person=NULL WHERE person=?", (person,))
        db.execute("UPDATE events SET candidate=NULL WHERE candidate=?", (person,))
        db.execute("UPDATE event_faces SET person=NULL WHERE person=?", (person,))
        db.execute("DELETE FROM people WHERE id=?", (person,))
        audit(db, actor, "delete_person", f"{person}/{row['code']}/{row['name']}")
    return {"ok": True}

@router.post("/people/{person}/suspend")
def suspend_person(person: int, request: Request, actor=Depends(current_admin)):
    with change(request) as db:
        row = db.execute("SELECT code,name FROM people WHERE id=?", (person,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy người dùng")
        db.execute("DELETE FROM permissions WHERE person=?", (person,))
        request.app.state.continuity.clear()
        request.app.state.preview.clear()
        audit(db, actor, "suspend_person", f"{person}/{row['code']}/{row['name']}")
    return {"ok": True}

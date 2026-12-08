import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse

import requests
from cryptography.fernet import Fernet
from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR.parent / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
DB_PATH = DATA_DIR / "iptv-manager.db"
SETUP_TOKEN_PATH = DATA_DIR / "setup_token"
SESSION_COOKIE = "iptv_manager_session"
SESSION_TTL = 60 * 60 * 24 * 7

DEFAULT_SETTINGS = {
    "ntfy_server": "",
    "ntfy_topic": "",
    "ntfy_token": "",
    "notifications_enabled": "true",
    "reminder_days": "30,14,7,3,1,0",
    "reminder_time": "09:00",
    "app_url": "",
    "last_notification_run": "",
    "last_notification_attempt": "",
    "session_version": "1",
}

login_attempts: dict[str, list[float]] = {}
scheduler_started = False


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                contact TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                service_name TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT '',
                host TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                password_encrypted TEXT NOT NULL DEFAULT '',
                connections INTEGER NOT NULL DEFAULT 1,
                start_date TEXT NOT NULL DEFAULT '',
                expiry_date TEXT NOT NULL,
                cost REAL,
                renewal_url TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                reminder_days TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notification_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
                expiry_date TEXT NOT NULL,
                days_before INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                UNIQUE(subscription_id, expiry_date, days_before)
            );
            CREATE INDEX IF NOT EXISTS idx_subscriptions_expiry ON subscriptions(expiry_date);
            CREATE INDEX IF NOT EXISTS idx_subscriptions_customer ON subscriptions(customer_id);
            """
        )
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, value))
        conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('session_secret', ?)",
            (secrets.token_urlsafe(48),),
        )


def secure_data_permissions() -> None:
    try:
        DATA_DIR.chmod(0o700)
    except PermissionError:
        pass
    for path in [DATA_DIR / ".data_key", SETUP_TOKEN_PATH, *DATA_DIR.glob("iptv-manager.db*")]:
        try:
            if path.exists():
                path.chmod(0o600)
        except PermissionError:
            pass


def get_setting(key: str, default: str = "") -> str:
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def all_settings() -> dict[str, str]:
    with db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = dict(DEFAULT_SETTINGS)
    data.update({row["key"]: row["value"] for row in rows})
    return data


def write_private_file(path: Path, content: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(content)


def fernet() -> Fernet:
    key = os.getenv("DATA_KEY", "").strip()
    if not key:
        key_path = DATA_DIR / ".data_key"
        if key_path.exists():
            key = key_path.read_text().strip()
        else:
            key = Fernet.generate_key().decode()
            try:
                write_private_file(key_path, key)
            except FileExistsError:
                key = key_path.read_text().strip()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(value: str) -> str:
    if not value:
        return ""
    return fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    if not value:
        return ""
    try:
        return fernet().decrypt(value.encode()).decode()
    except Exception as exc:
        raise ValueError("Stored password cannot be decrypted") from exc


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    iterations = 240_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()
    return f"pbkdf2${iterations}${salt}${digest}"


def verify_stored_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt, expected = stored.split("$", 3)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
        return hmac.compare_digest(digest, expected)
    except Exception:
        return False


def configured_admin_password() -> Optional[str]:
    value = os.getenv("ADMIN_PASSWORD")
    return value if value else None


def password_is_valid(password: str) -> bool:
    env_password = configured_admin_password()
    if env_password is not None:
        return hmac.compare_digest(password.encode("utf-8"), env_password.encode("utf-8"))
    stored = get_setting("admin_password_hash")
    return bool(stored) and verify_stored_password(password, stored)


def needs_setup() -> bool:
    return configured_admin_password() is None and not get_setting("admin_password_hash")


def ensure_setup_token() -> None:
    if not needs_setup() or os.getenv("SETUP_TOKEN") or SETUP_TOKEN_PATH.exists():
        return
    try:
        write_private_file(SETUP_TOKEN_PATH, secrets.token_urlsafe(24))
    except FileExistsError:
        pass


def setup_token_is_valid(supplied: str) -> bool:
    expected = os.getenv("SETUP_TOKEN", "").strip()
    if not expected and SETUP_TOKEN_PATH.exists():
        expected = SETUP_TOKEN_PATH.read_text().strip()
    return bool(expected and supplied) and hmac.compare_digest(
        supplied.encode("utf-8"), expected.encode("utf-8")
    )


def sign(value: str) -> str:
    secret = get_setting("session_secret")
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def session_version() -> str:
    return get_setting("session_version", "1")


def make_session() -> str:
    expiry = str(int(time.time()) + SESSION_TTL)
    payload = f"{expiry}.{session_version()}"
    return f"{payload}.{sign(payload)}"


def valid_session(token: Optional[str]) -> bool:
    if not token:
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    expiry, version, supplied_sig = parts
    if version != session_version():
        return False
    payload = f"{expiry}.{version}"
    if not hmac.compare_digest(sign(payload), supplied_sig):
        return False
    try:
        return int(expiry) > int(time.time())
    except ValueError:
        return False


def invalidate_sessions() -> None:
    try:
        version = int(session_version()) + 1
    except ValueError:
        version = int(time.time())
    set_setting("session_version", str(version))


def require_auth(session: Optional[str] = Cookie(default=None, alias=SESSION_COOKIE)) -> None:
    if not valid_session(session):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limited(key: str) -> bool:
    now = time.time()
    attempts = [t for t in login_attempts.get(key, []) if now - t < 300]
    login_attempts[key] = attempts
    return len(attempts) >= 8


def record_failed_login(key: str) -> None:
    login_attempts.setdefault(key, []).append(time.time())


class LoginIn(BaseModel):
    password: str


class SetupIn(BaseModel):
    password: str = Field(min_length=8, max_length=200)
    setup_token: str = Field(default="", max_length=200)


class CustomerIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    contact: str = ""
    notes: str = ""


class SubscriptionIn(BaseModel):
    customer_id: int
    service_name: str = Field(min_length=1, max_length=160)
    provider: str = ""
    host: str = ""
    username: str = ""
    password: Optional[str] = None
    connections: int = Field(default=1, ge=1, le=100)
    start_date: str = ""
    expiry_date: str = Field(min_length=10, max_length=10)
    cost: Optional[float] = Field(default=None, ge=0)
    renewal_url: str = ""
    notes: str = ""
    reminder_days: str = ""
    active: bool = True


class ProviderVerifyIn(BaseModel):
    host: str = Field(min_length=1, max_length=300)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class SettingsIn(BaseModel):
    ntfy_server: Optional[str] = None
    ntfy_topic: Optional[str] = None
    ntfy_token: Optional[str] = None
    notifications_enabled: Optional[bool] = None
    reminder_days: Optional[str] = None
    reminder_time: Optional[str] = None
    app_url: Optional[str] = None


def now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def row_to_customer(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in row.keys()}


def row_to_subscription(row: sqlite3.Row) -> dict:
    item = {k: row[k] for k in row.keys() if k != "password_encrypted"}
    item["active"] = bool(item["active"])
    item["has_password"] = bool(row["password_encrypted"])
    today = date.today()
    try:
        item["days_left"] = (date.fromisoformat(row["expiry_date"]) - today).days
    except ValueError:
        item["days_left"] = None
    return item


def parse_reminder_days(value: str) -> list[int]:
    days: list[int] = []
    for part in value.replace(" ", "").split(","):
        if not part:
            continue
        try:
            day = int(part)
        except ValueError:
            continue
        if 0 <= day <= 365 and day not in days:
            days.append(day)
    return sorted(days, reverse=True)


def validate_date(value: str, field: str) -> None:
    try:
        date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, f"{field} must be a valid YYYY-MM-DD date")


def normalize_provider_host(host: str) -> str:
    host = host.strip().rstrip("/")
    if host and not re.match(r"^https?://", host, re.IGNORECASE):
        host = f"http://{host}"
    return host


MAX_PROVIDER_RESPONSE = 1024 * 1024


def verify_provider_account(host: str, username: str, password: str) -> dict:
    host = normalize_provider_host(host)
    try:
        parsed = urlparse(host)
        hostname = parsed.hostname
    except ValueError:
        return {"ok": False, "error": "Host must be a valid http(s) URL"}
    if parsed.scheme not in ("http", "https") or not hostname:
        return {"ok": False, "error": "Host must be a valid http(s) URL"}
    base = f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"
    insecure = parsed.scheme == "http"
    try:
        response = requests.get(
            f"{base}/player_api.php",
            params={"username": username, "password": password},
            timeout=10,
            stream=True,
        )
    except requests.RequestException as exc:
        return {"ok": False, "host": base, "error": f"Provider unreachable ({exc.__class__.__name__})"}
    try:
        if response.status_code in (401, 403):
            return {"ok": False, "host": base, "error": f"Provider rejected the login (HTTP {response.status_code})"}
        if not 200 <= response.status_code < 300:
            return {"ok": False, "host": base, "error": f"Provider returned HTTP {response.status_code}"}
        try:
            content = response.raw.read(MAX_PROVIDER_RESPONSE + 1, decode_content=True)
        except requests.RequestException as exc:
            return {"ok": False, "host": base, "error": f"Provider response failed ({exc.__class__.__name__})"}
    finally:
        response.close()
    if len(content) > MAX_PROVIDER_RESPONSE:
        return {"ok": False, "host": base, "error": "Provider response was too large"}
    try:
        data = json.loads(content.decode("utf-8", "replace"))
    except ValueError:
        return {"ok": False, "host": base, "error": "Provider did not return Xtream-style JSON; this panel may not support verification"}
    user_info = data.get("user_info") if isinstance(data, dict) else None
    if not isinstance(user_info, dict):
        return {"ok": False, "host": base, "error": "Provider response did not include account info"}
    if str(user_info.get("auth", "0")) != "1":
        return {"ok": False, "host": base, "error": "Provider rejected these credentials"}

    expiry_date = None
    exp_raw = user_info.get("exp_date")
    if exp_raw not in (None, "", "null"):
        try:
            expiry_date = datetime.fromtimestamp(int(exp_raw)).date().isoformat()
        except (ValueError, TypeError, OSError, OverflowError):
            expiry_date = None

    def as_int(value) -> Optional[int]:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return {
        "ok": True,
        "host": base,
        "insecure": insecure,
        "status": str(user_info.get("status") or ""),
        "expiry_date": expiry_date,
        "max_connections": as_int(user_info.get("max_connections")),
        "active_connections": as_int(user_info.get("active_cons")),
        "is_trial": str(user_info.get("is_trial", "0")) == "1",
    }


def verification_warnings(result: dict, expiry_date: str, connections: int) -> list[str]:
    warnings: list[str] = []
    if not result.get("ok"):
        return warnings
    if result.get("expiry_date") and result["expiry_date"] != expiry_date:
        warnings.append(f"provider expiry {result['expiry_date']} differs from entered {expiry_date}")
    max_connections = result.get("max_connections")
    if max_connections and connections and max_connections != connections:
        warnings.append(f"provider allows {max_connections} connection(s) but {connections} entered")
    status_text = (result.get("status") or "").lower()
    if status_text and status_text != "active":
        warnings.append(f"provider account status is {result['status']}")
    return warnings


def verify_subscription_credentials(payload: SubscriptionIn, password: Optional[str]) -> Optional[dict]:
    if not (payload.host.strip() and payload.username.strip() and password):
        return None
    result = verify_provider_account(payload.host, payload.username.strip(), password)
    result["warnings"] = verification_warnings(result, payload.expiry_date, payload.connections)
    return result


def ntfy_configured(settings: dict[str, str]) -> bool:
    return bool(settings.get("ntfy_server") and settings.get("ntfy_topic"))


def publish_ntfy(title: str, message: str, priority: int = 3, tags: str = "tv") -> tuple[bool, str]:
    settings = all_settings()
    if not ntfy_configured(settings):
        return False, "ntfy server and topic are not configured"
    server = settings["ntfy_server"].rstrip("/")
    topic = quote(settings["ntfy_topic"], safe="")
    headers = {
        "Title": title,
        "Priority": str(max(1, min(5, priority))),
        "Tags": tags,
    }
    if settings.get("app_url"):
        headers["Click"] = settings["app_url"]
    if settings.get("ntfy_token"):
        headers["Authorization"] = f"Bearer {settings['ntfy_token']}"
    try:
        response = requests.post(
            f"{server}/{topic}",
            data=message.encode("utf-8"),
            headers=headers,
            timeout=12,
        )
        if 200 <= response.status_code < 300:
            return True, "Notification sent"
        return False, f"ntfy returned HTTP {response.status_code}"
    except Exception as exc:
        return False, f"ntfy request failed: {exc.__class__.__name__}"


def notification_priority(days_left: int) -> int:
    if days_left <= 0:
        return 5
    if days_left <= 3:
        return 4
    if days_left <= 14:
        return 3
    return 2


def run_due_notifications() -> dict:
    settings = all_settings()
    if settings.get("notifications_enabled", "true").lower() != "true":
        return {"sent": 0, "skipped": "notifications disabled"}
    if not ntfy_configured(settings):
        return {"sent": 0, "skipped": "ntfy not configured"}

    today = date.today()
    sent = 0
    errors: list[str] = []
    with db() as conn:
        rows = conn.execute(
            """
            SELECT s.*, c.name AS customer_name
            FROM subscriptions s JOIN customers c ON c.id = s.customer_id
            WHERE s.active = 1
            """
        ).fetchall()

    for row in rows:
        try:
            expiry = date.fromisoformat(row["expiry_date"])
        except ValueError:
            continue
        days_left = (expiry - today).days
        configured_days = row["reminder_days"] or settings["reminder_days"]
        thresholds = parse_reminder_days(configured_days)
        if days_left not in thresholds:
            continue
        with db() as conn:
            already = conn.execute(
                "SELECT 1 FROM notification_log WHERE subscription_id = ? AND expiry_date = ? AND days_before = ?",
                (row["id"], row["expiry_date"], days_left),
            ).fetchone()
        if already:
            continue
        when = "today" if days_left == 0 else f"in {days_left} day{'s' if days_left != 1 else ''}"
        title = "IPTV subscription expiring"
        message = (
            f"{row['customer_name']}'s {row['service_name']} subscription expires {when} "
            f"({expiry.isoformat()}).\n"
            f"Connections: {row['connections']}"
        )
        if row["username"]:
            message += f"\nUsername: {row['username']}"
        ok, detail = publish_ntfy(title, message, notification_priority(days_left), "warning,tv")
        if ok:
            with db() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO notification_log(subscription_id, expiry_date, days_before, sent_at) VALUES(?, ?, ?, ?)",
                    (row["id"], row["expiry_date"], days_left, now_iso()),
                )
            sent += 1
        else:
            errors.append(f"{row['customer_name']}: {detail}")
    result = {"sent": sent, "failed": len(errors)}
    if errors:
        result["errors"] = errors
    return result


def notification_scheduler() -> None:
    retry_seconds = 15 * 60
    while True:
        try:
            settings = all_settings()
            if settings.get("notifications_enabled", "true").lower() == "true" and ntfy_configured(settings):
                reminder_time = settings.get("reminder_time", "09:00")
                now = datetime.now()
                current = now.strftime("%H:%M")
                today = now.date().isoformat()
                try:
                    last_attempt = float(settings.get("last_notification_attempt") or 0)
                except ValueError:
                    last_attempt = 0
                due = current >= reminder_time and settings.get("last_notification_run") != today
                retry_due = time.time() - last_attempt >= retry_seconds
                if due and retry_due:
                    set_setting("last_notification_attempt", str(time.time()))
                    result = run_due_notifications()
                    if not result.get("errors"):
                        set_setting("last_notification_run", today)
        except Exception:
            pass
        time.sleep(30)


app = FastAPI(title="IPTV Subscription Manager", version="1.0.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.on_event("startup")
def startup() -> None:
    global scheduler_started
    init_db()
    ensure_setup_token()
    secure_data_permissions()
    if not scheduler_started:
        scheduler_started = True
        threading.Thread(target=notification_scheduler, daemon=True).start()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/auth/status")
def auth_status(session: Optional[str] = Cookie(default=None, alias=SESSION_COOKIE)) -> dict:
    return {"authenticated": valid_session(session), "setup_required": needs_setup()}


@app.post("/api/setup")
def setup(payload: SetupIn, response: Response) -> dict:
    if not needs_setup():
        raise HTTPException(409, "Setup is already complete")
    if not setup_token_is_valid(payload.setup_token):
        raise HTTPException(403, "Incorrect setup code")
    set_setting("admin_password_hash", hash_password(payload.password))
    try:
        SETUP_TOKEN_PATH.unlink(missing_ok=True)
    except PermissionError:
        pass
    secure_data_permissions()
    response.set_cookie(
        SESSION_COOKIE,
        make_session(),
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
    )
    return {"ok": True}


@app.post("/api/login")
def login(payload: LoginIn, request: Request, response: Response) -> dict:
    key = client_key(request)
    if rate_limited(key):
        raise HTTPException(429, "Too many attempts; wait a few minutes")
    if password_is_valid(payload.password):
        login_attempts.pop(key, None)
    else:
        record_failed_login(key)
        raise HTTPException(401, "Incorrect password")
    response.set_cookie(
        SESSION_COOKIE,
        make_session(),
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
    )
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response, _: None = Depends(require_auth)) -> dict:
    invalidate_sessions()
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/customers")
def list_customers(_: None = Depends(require_auth)) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            """
            SELECT c.*, COUNT(s.id) AS subscription_count
            FROM customers c LEFT JOIN subscriptions s ON s.customer_id = c.id
            GROUP BY c.id ORDER BY lower(c.name)
            """
        ).fetchall()
    return [row_to_customer(row) for row in rows]


@app.post("/api/customers", status_code=201)
def create_customer(payload: CustomerIn, _: None = Depends(require_auth)) -> dict:
    ts = now_iso()
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO customers(name, contact, notes, created_at, updated_at) VALUES(?, ?, ?, ?, ?)",
            (payload.name.strip(), payload.contact.strip(), payload.notes.strip(), ts, ts),
        )
        row = conn.execute("SELECT *, 0 AS subscription_count FROM customers WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_customer(row)


@app.put("/api/customers/{customer_id}")
def update_customer(customer_id: int, payload: CustomerIn, _: None = Depends(require_auth)) -> dict:
    with db() as conn:
        cur = conn.execute(
            "UPDATE customers SET name = ?, contact = ?, notes = ?, updated_at = ? WHERE id = ?",
            (payload.name.strip(), payload.contact.strip(), payload.notes.strip(), now_iso(), customer_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Customer not found")
        row = conn.execute(
            """
            SELECT c.*, COUNT(s.id) AS subscription_count
            FROM customers c LEFT JOIN subscriptions s ON s.customer_id = c.id
            WHERE c.id = ? GROUP BY c.id
            """,
            (customer_id,),
        ).fetchone()
    return row_to_customer(row)


@app.delete("/api/customers/{customer_id}")
def delete_customer(customer_id: int, _: None = Depends(require_auth)) -> dict:
    with db() as conn:
        cur = conn.execute("DELETE FROM customers WHERE id = ?", (customer_id,))
    if cur.rowcount == 0:
        raise HTTPException(404, "Customer not found")
    return {"ok": True}


@app.get("/api/subscriptions")
def list_subscriptions(_: None = Depends(require_auth)) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            """
            SELECT s.*, c.name AS customer_name
            FROM subscriptions s JOIN customers c ON c.id = s.customer_id
            ORDER BY s.expiry_date ASC
            """
        ).fetchall()
    return [row_to_subscription(row) for row in rows]


def validate_subscription_payload(payload: SubscriptionIn) -> None:
    validate_date(payload.expiry_date, "expiry_date")
    if payload.start_date:
        validate_date(payload.start_date, "start_date")
    if payload.reminder_days.strip() and not parse_reminder_days(payload.reminder_days):
        raise HTTPException(422, "reminder_days must contain comma-separated numbers from 0 to 365")


def insert_subscription(payload: SubscriptionIn) -> int:
    validate_subscription_payload(payload)
    ts = now_iso()
    with db() as conn:
        customer = conn.execute("SELECT id FROM customers WHERE id = ?", (payload.customer_id,)).fetchone()
        if not customer:
            raise HTTPException(422, "Customer does not exist")
        cur = conn.execute(
            """
            INSERT INTO subscriptions(
                customer_id, service_name, provider, host, username, password_encrypted,
                connections, start_date, expiry_date, cost, renewal_url, notes, reminder_days,
                active, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.customer_id,
                payload.service_name.strip(),
                payload.provider.strip(),
                payload.host.strip(),
                payload.username.strip(),
                encrypt_secret(payload.password or ""),
                payload.connections,
                payload.start_date,
                payload.expiry_date,
                payload.cost,
                payload.renewal_url.strip(),
                payload.notes.strip(),
                payload.reminder_days.strip(),
                1 if payload.active else 0,
                ts,
                ts,
            ),
        )
        return int(cur.lastrowid)


@app.post("/api/provider/verify")
def provider_verify(payload: ProviderVerifyIn, _: None = Depends(require_auth)) -> dict:
    return verify_provider_account(payload.host, payload.username.strip(), payload.password)


@app.post("/api/subscriptions", status_code=201)
def create_subscription(payload: SubscriptionIn, _: None = Depends(require_auth)) -> dict:
    subscription_id = insert_subscription(payload)
    with db() as conn:
        row = conn.execute(
            """
            SELECT s.*, c.name AS customer_name FROM subscriptions s
            JOIN customers c ON c.id = s.customer_id WHERE s.id = ?
            """,
            (subscription_id,),
        ).fetchone()
    item = row_to_subscription(row)
    verification = verify_subscription_credentials(payload, payload.password)
    if verification:
        item["verification"] = verification
    return item


@app.put("/api/subscriptions/{subscription_id}")
def update_subscription(subscription_id: int, payload: SubscriptionIn, _: None = Depends(require_auth)) -> dict:
    validate_subscription_payload(payload)
    with db() as conn:
        customer = conn.execute("SELECT id FROM customers WHERE id = ?", (payload.customer_id,)).fetchone()
        if not customer:
            raise HTTPException(422, "Customer does not exist")
        existing = conn.execute("SELECT password_encrypted FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
        if not existing:
            raise HTTPException(404, "Subscription not found")
        password_encrypted = (
            existing["password_encrypted"]
            if payload.password is None
            else encrypt_secret(payload.password)
        )
        cur = conn.execute(
            """
            UPDATE subscriptions SET
                customer_id = ?, service_name = ?, provider = ?, host = ?, username = ?,
                password_encrypted = ?, connections = ?, start_date = ?, expiry_date = ?, cost = ?,
                renewal_url = ?, notes = ?, reminder_days = ?, active = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                payload.customer_id,
                payload.service_name.strip(),
                payload.provider.strip(),
                payload.host.strip(),
                payload.username.strip(),
                password_encrypted,
                payload.connections,
                payload.start_date,
                payload.expiry_date,
                payload.cost,
                payload.renewal_url.strip(),
                payload.notes.strip(),
                payload.reminder_days.strip(),
                1 if payload.active else 0,
                now_iso(),
                subscription_id,
            ),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Subscription not found")
        row = conn.execute(
            """
            SELECT s.*, c.name AS customer_name FROM subscriptions s
            JOIN customers c ON c.id = s.customer_id WHERE s.id = ?
            """,
            (subscription_id,),
        ).fetchone()
    item = row_to_subscription(row)
    verify_password = payload.password
    if verify_password is None and password_encrypted:
        try:
            verify_password = decrypt_secret(password_encrypted)
        except ValueError:
            verify_password = None
    verification = verify_subscription_credentials(payload, verify_password)
    if verification:
        item["verification"] = verification
    return item


@app.delete("/api/subscriptions/{subscription_id}")
def delete_subscription(subscription_id: int, _: None = Depends(require_auth)) -> dict:
    with db() as conn:
        cur = conn.execute("DELETE FROM subscriptions WHERE id = ?", (subscription_id,))
    if cur.rowcount == 0:
        raise HTTPException(404, "Subscription not found")
    return {"ok": True}


@app.get("/api/subscriptions/{subscription_id}/password")
def reveal_password(subscription_id: int, _: None = Depends(require_auth)) -> dict:
    with db() as conn:
        row = conn.execute("SELECT password_encrypted FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Subscription not found")
    try:
        password = decrypt_secret(row["password_encrypted"])
    except ValueError as exc:
        raise HTTPException(409, "Stored password cannot be decrypted with the configured DATA_KEY") from exc
    return {"password": password}


@app.get("/api/dashboard")
def dashboard(_: None = Depends(require_auth)) -> dict:
    subscriptions = list_subscriptions(_)
    active = [s for s in subscriptions if s["active"]]
    expiring = [s for s in active if s["days_left"] is not None and 0 <= s["days_left"] <= 30]
    expired = [s for s in active if s["days_left"] is not None and s["days_left"] < 0]
    with db() as conn:
        customers = conn.execute("SELECT COUNT(*) AS count FROM customers").fetchone()["count"]
    return {
        "customers": customers,
        "active_subscriptions": len(active),
        "expiring_30_days": len(expiring),
        "expired": len(expired),
        "connections": sum(int(s["connections"] or 0) for s in active),
        "upcoming": sorted(expiring + expired, key=lambda item: item["days_left"] if item["days_left"] is not None else 9999)[:12],
    }


@app.get("/api/settings")
def get_settings(_: None = Depends(require_auth)) -> dict:
    settings = all_settings()
    return {
        "ntfy_server": settings.get("ntfy_server", ""),
        "ntfy_topic": settings.get("ntfy_topic", ""),
        "ntfy_token_configured": bool(settings.get("ntfy_token")),
        "notifications_enabled": settings.get("notifications_enabled", "true").lower() == "true",
        "reminder_days": settings.get("reminder_days", DEFAULT_SETTINGS["reminder_days"]),
        "reminder_time": settings.get("reminder_time", "09:00"),
        "app_url": settings.get("app_url", ""),
    }


def validate_settings(values: dict) -> None:
    for key in ("ntfy_server", "app_url"):
        value = values.get(key)
        if value and not re.match(r"^https?://", value):
            raise HTTPException(422, f"{key} must start with http:// or https://")
    topic = values.get("ntfy_topic")
    if topic and not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", topic):
        raise HTTPException(422, "ntfy topic must be 4-128 letters, numbers, underscores, or hyphens")
    reminder_time = values.get("reminder_time")
    if reminder_time is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", reminder_time):
        raise HTTPException(422, "reminder_time must be HH:MM")
    reminder_days = values.get("reminder_days")
    if reminder_days is not None and not parse_reminder_days(reminder_days):
        raise HTTPException(422, "reminder_days must contain at least one number from 0 to 365")


@app.put("/api/settings")
def update_settings(payload: SettingsIn, _: None = Depends(require_auth)) -> dict:
    values = payload.model_dump(exclude_unset=True)
    validate_settings(values)
    mapping = {
        "ntfy_server": str,
        "ntfy_topic": str,
        "ntfy_token": str,
        "reminder_days": str,
        "reminder_time": str,
        "app_url": str,
    }
    for key, caster in mapping.items():
        if key in values and values[key] is not None:
            set_setting(key, caster(values[key]).strip())
    if "notifications_enabled" in values and values["notifications_enabled"] is not None:
        set_setting("notifications_enabled", "true" if values["notifications_enabled"] else "false")
    return get_settings(_)


@app.post("/api/notifications/test")
def test_notification(_: None = Depends(require_auth)) -> dict:
    ok, detail = publish_ntfy(
        "IPTV Manager test",
        "Your IPTV Subscription Manager ntfy notifications are configured correctly.",
        3,
        "white_check_mark,tv",
    )
    if not ok:
        raise HTTPException(502, detail)
    return {"ok": True, "message": detail}


@app.post("/api/notifications/run")
def run_notifications_now(_: None = Depends(require_auth)) -> dict:
    return run_due_notifications()

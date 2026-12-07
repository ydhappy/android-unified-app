#!/usr/bin/env python3
"""
통합 운영 콘솔 — GKD 규칙 · v2rayNG 프로필 · Termux 태스크 · 노트/파일을 한 화면에서 관리한다.

이 파일은 두 가지 방식으로 동작한다.
  1) Pickle 미니앱 백엔드 (Flask, api/...)
  2) `python app.py` 로 직접 실행하는 단독 웹서버 (Render/VPS/Docker)

저장은 모두 현재 작업 디렉터리(DATA_DIR)의 SQLite 파일(platform.db)에 한다.
요청마다 프로세스가 새로 뜰 수 있으므로 전역 메모리에 의존하지 않는다.
"""
from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file, send_from_directory

APP_NAME = "통합 운영 콘솔"
APP_VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path.cwd()).resolve()
DB_PATH = DATA_DIR / "platform.db"
UPLOAD_DIR = DATA_DIR / "uploads"

MAX_FILE_BYTES = 96 * 1024          # 96KB — Base64 로 감싸도 180KB 요청 한도 안에 들어온다
MAX_UPLOAD_BYTES = 180 * 1024       # Flask 가 거부하는 요청 본문 상한
MAX_BODY_CHARS = 8000
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"
TETRIS_WS_URL = os.environ.get("TETRIS_WS_URL", "")  # 예: ws://127.0.0.1:3001 (N-Tetris packages/server)

# 슬라이딩 윈도우(60초) 요청 한도. 환경 변수로 조정하고, 테스트는 configure_rate_limits 로 낮춘다.
RATE_LIMITS = {
    "read": int(os.environ.get("RATE_READ_PER_MIN", "120")),
    "write": int(os.environ.get("RATE_WRITE_PER_MIN", "30")),
}

# 업로드 허용 확장자 → 저장·전송에 사용할 정식 MIME. SVG/HTML/JS 는 실행 가능성이 있어 제외한다.
ALLOWED_UPLOADS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
}
INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ALLOWED_TASK_STATUS = ("queued", "running", "done", "failed", "canceled")
PROTOCOLS = ("vless", "vmess", "trojan", "ss")

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
app.json.ensure_ascii = False
app.json.sort_keys = True


@app.before_request
def enforce_rate_limit():
    blocked = check_rate_limit()
    if blocked is None:
        return None
    key, retry = blocked
    ip = client_ip()
    record_security_event(ip, request.path, request.method, "rate_limit", key)
    response = jsonify(
        error={
            "code": "rate_limited",
            "message": f"요청이 너무 많습니다. {retry}초 후 다시 시도하세요.",
            "retry_after": retry,
        }
    )
    response.status_code = 429
    response.headers["Retry-After"] = str(retry)
    return response


# ──────────────────────────────────────────────────────────────
#  기본 유틸
# ──────────────────────────────────────────────────────────────
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def error(message: str, status: int = 400, code: str = "invalid_request"):
    return jsonify(error={"code": code, "message": message}), status


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def safe_filename(name: str) -> str:
    """경로 탐색·제어문자·과도한 길이를 제거한다. 저장 경로는 별도 id 로 만들고 이 이름은 표시/다운로드에만 쓴다."""
    name = (name or "file").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    name = name.replace("..", ".").strip().lstrip(".")
    name = re.sub(r"[^\w.\-가-힣 ()\[\]]+", "_", name, flags=re.UNICODE)
    name = name.strip() or "file"
    stem, suffix = os.path.splitext(name)
    stem = stem[:80].strip() or "file"
    return (stem + suffix.lower())[:120]


def canonical_mime(filename: str) -> str | None:
    suffix = os.path.splitext(filename)[1].lower()
    return ALLOWED_UPLOADS.get(suffix)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)


# ──────────────────────────────────────────────────────────────
#  보안 · 레이트 리밋
# ──────────────────────────────────────────────────────────────
def configure_rate_limits(read: int | None = None, write: int | None = None) -> None:
    """테스트/운영에서 한도를 조정한다."""
    if read is not None:
        RATE_LIMITS["read"] = max(1, int(read))
    if write is not None:
        RATE_LIMITS["write"] = max(1, int(write))


def mask_ip(ip: str) -> str:
    if not ip:
        return "-"
    if ":" in ip:
        return ":".join(ip.split(":")[:2]) + ":…"
    parts = ip.split(".")
    if len(parts) == 4:
        return ".".join(parts[:2] + ["***", "***"])
    return "***"


def client_ip() -> str:
    if TRUST_PROXY:
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64] or "unknown"
    return (request.remote_addr or "unknown")[:64]


def request_kind() -> str:
    return "read" if request.method in ("GET", "HEAD", "OPTIONS") else "write"


def record_security_event(ip: str, path: str, method: str, reason: str, detail: str = "") -> None:
    try:
        conn = connect()
        try:
            conn.execute(
                "INSERT INTO security_events (ts,ip,path,method,reason,detail) VALUES (?,?,?,?,?,?)",
                (now_iso(), ip, path[:200], method[:10], reason[:40], detail[:300]),
            )
            conn.execute(
                "DELETE FROM security_events WHERE id NOT IN (SELECT id FROM security_events ORDER BY id DESC LIMIT 500)"
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def consume_rate(conn: sqlite3.Connection, bucket: str, limit: int) -> tuple[bool, int]:
    """60초 슬라이딩 윈도우. (허용 여부, Retry-After 초)"""
    now = time.time()
    cutoff = now - 60
    conn.execute("DELETE FROM rate_events WHERE ts<?", (now - 300,))
    conn.execute("DELETE FROM rate_events WHERE bucket=? AND ts<?", (bucket, cutoff))
    row = conn.execute(
        "SELECT COUNT(*) AS c, MIN(ts) AS oldest FROM rate_events WHERE bucket=? AND ts>=?",
        (bucket, cutoff),
    ).fetchone()
    if row["c"] >= limit:
        oldest = row["oldest"] or now
        return False, max(1, int(60 - (now - oldest)))
    conn.execute("INSERT INTO rate_events (bucket, ts) VALUES (?,?)", (bucket, now))
    return True, 0


def check_rate_limit() -> tuple[str, int] | None:
    if not request.path.startswith("/api/"):
        return None
    if request.path == "/api/health":
        return None
    init_db()  # 최초 요청에서도 rate_events/security_events 가 존재하도록  # 헬스체크가 한도를 소모하지 않게 한다.
    kind = request_kind()
    keys = [f"ip:{client_ip()}:{kind}"]
    user = request.headers.get("X-User", "").strip()[:64]
    if user:
        keys.append(f"user:{user}:{kind}")
    conn = connect()
    try:
        for key in keys:
            allowed, retry = consume_rate(conn, key, RATE_LIMITS[kind])
            if not allowed:
                return key, retry
        conn.commit()
        return None
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  스키마 · 시드
# ──────────────────────────────────────────────────────────────
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS rules (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        package_name TEXT NOT NULL,
        app_name TEXT NOT NULL DEFAULT '',
        group_name TEXT NOT NULL DEFAULT '기본',
        category TEXT NOT NULL DEFAULT '기본',
        selector TEXT NOT NULL,
        action_max INTEGER NOT NULL DEFAULT 1,
        match_time INTEGER NOT NULL DEFAULT 10000,
        enabled INTEGER NOT NULL DEFAULT 1,
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS proxies (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        protocol TEXT NOT NULL,
        address TEXT NOT NULL,
        port INTEGER NOT NULL,
        uuid TEXT NOT NULL DEFAULT '',
        password TEXT NOT NULL DEFAULT '',
        security TEXT NOT NULL DEFAULT 'tls',
        sni TEXT NOT NULL DEFAULT '',
        network TEXT NOT NULL DEFAULT 'ws',
        path TEXT NOT NULL DEFAULT '',
        host TEXT NOT NULL DEFAULT '',
        tags TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS tasks (
        id TEXT PRIMARY KEY,
        device_id TEXT NOT NULL DEFAULT '*',
        title TEXT NOT NULL,
        command TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        output TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS logs (
        id TEXT PRIMARY KEY,
        rule_name TEXT NOT NULL DEFAULT '',
        package_name TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'success',
        detail TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS posts (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '',
        author TEXT NOT NULL DEFAULT '예링',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS files (
        id TEXT PRIMARY KEY,
        post_id TEXT,
        filename TEXT NOT NULL,
        mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
        size_bytes INTEGER NOT NULL,
        stored_name TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS rate_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        bucket TEXT NOT NULL,
        ts REAL NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_rate_bucket_ts ON rate_events (bucket, ts)""",
    """CREATE TABLE IF NOT EXISTS security_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        ip TEXT NOT NULL,
        path TEXT NOT NULL,
        method TEXT NOT NULL,
        reason TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS rooms (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        host TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'waiting',
        max_players INTEGER NOT NULL DEFAULT 6,
        players INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS scores (
        id TEXT PRIMARY KEY,
        room_id TEXT NOT NULL DEFAULT '',
        player TEXT NOT NULL,
        score INTEGER NOT NULL,
        lines INTEGER NOT NULL DEFAULT 0,
        level INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS ai_status (
        id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL DEFAULT 0,
        speed INTEGER NOT NULL DEFAULT 220,
        moves INTEGER NOT NULL DEFAULT 0,
        score INTEGER NOT NULL DEFAULT 0,
        last_command TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )""",
]

SEED_RULES = [
    {
        "id": "rule_seed_skip",
        "name": "인스타그램 스토리 광고 건너뛰기",
        "package_name": "com.instagram.android",
        "app_name": "인스타그램",
        "group_name": "광고 닫기",
        "category": "광고·팝업",
        "selector": '[text="건너뛰기"][clickable=true]',
        "action_max": 3,
        "match_time": 10000,
        "enabled": 1,
        "notes": "스토리 상단의 건너뛰기 버튼. 최대 3회.",
        "created_at": "2026-12-07T08:01:00+09:00",
    },
    {
        "id": "rule_seed_popup",
        "name": "쿠팡 앱 팝업 닫기",
        "package_name": "com.coupang.mobile",
        "app_name": "쿠팡",
        "group_name": "광고 닫기",
        "category": "광고·팝업",
        "selector": '[vid="popup_close"] < [vid="popup_container"]',
        "action_max": 1,
        "match_time": 8000,
        "enabled": 1,
        "notes": "실행 직후 뜨는 이벤트 팝업의 X 버튼.",
        "created_at": "2026-12-07T08:02:00+09:00",
    },
    {
        "id": "rule_seed_agree",
        "name": "카카오T 약관 전체 동의",
        "package_name": "com.kakaomobility.kakaot",
        "app_name": "카카오 T",
        "group_name": "가입·약관",
        "category": "가입 흐름",
        "selector": '[text="모두 동의"][clickable=true]',
        "action_max": 1,
        "match_time": 15000,
        "enabled": 0,
        "notes": "약관 화면이 다시 나올 때만 켠다.",
        "created_at": "2026-12-07T08:03:00+09:00",
    },
]

SEED_PROXIES = [
    {
        "id": "prx_seed_seoul",
        "name": "서울-01 · VLESS",
        "protocol": "vless",
        "address": "seoul1.example.net",
        "port": 443,
        "uuid": "6f0f6a1e-3d7a-4a1f-9a41-5b1c2d3e4f50",
        "password": "",
        "security": "tls",
        "sni": "seoul1.example.net",
        "network": "ws",
        "path": "/ws",
        "host": "seoul1.example.net",
        "tags": "kr,primary",
        "enabled": 1,
        "created_at": "2026-12-07T08:04:00+09:00",
    },
    {
        "id": "prx_seed_tokyo",
        "name": "도쿄-01 · VMess",
        "protocol": "vmess",
        "address": "tokyo1.example.net",
        "port": 443,
        "uuid": "b3c8d9e0-1f2a-4b3c-8d4e-5f6a7b8c9d01",
        "password": "",
        "security": "tls",
        "sni": "tokyo1.example.net",
        "network": "ws",
        "path": "/ray",
        "host": "tokyo1.example.net",
        "tags": "jp,backup",
        "enabled": 1,
        "created_at": "2026-12-07T08:05:00+09:00",
    },
]

SEED_TASKS = [
    {
        "id": "tsk_seed_packages",
        "device_id": "pixel-8",
        "title": "설치된 패키지 목록 저장",
        "command": "pm list packages | sort > ~/packages.txt",
        "status": "done",
        "output": "417 packages",
        "created_at": "2026-12-07T07:10:00+09:00",
        "updated_at": "2026-12-07T07:10:30+09:00",
    },
    {
        "id": "tsk_seed_storage",
        "device_id": "pixel-8",
        "title": "저장공간 사용량 확인",
        "command": "du -sh ~ 2>/dev/null | cut -f1",
        "status": "running",
        "output": "",
        "created_at": "2026-12-07T07:40:00+09:00",
        "updated_at": "2026-12-07T07:40:05+09:00",
    },
    {
        "id": "tsk_seed_battery",
        "device_id": "*",
        "title": "Termux 배터리 최적화 예외 확인",
        "command": "dumpsys deviceidle whitelist | grep -i termux || echo 'not-whitelisted'",
        "status": "queued",
        "output": "",
        "created_at": "2026-12-07T07:45:00+09:00",
        "updated_at": "2026-12-07T07:45:00+09:00",
    },
]

SEED_LOGS = [
    ("log_seed_1", "인스타그램 스토리 광고 건너뛰기", "com.instagram.android", "success", "건너뛰기 버튼 클릭 (1/3)", "2026-12-07T07:48:00+09:00"),
    ("log_seed_2", "쿠팡 앱 팝업 닫기", "com.coupang.mobile", "success", "팝업 닫기 완료", "2026-12-07T07:31:00+09:00"),
    ("log_seed_3", "카카오T 약관 전체 동의", "com.kakaomobility.kakaot", "disabled", "규칙이 꺼져 있음", "2026-12-07T07:12:00+09:00"),
    ("log_seed_4", "인스타그램 스토리 광고 건너뛰기", "com.instagram.android", "skipped", "이미 사라진 노드", "2026-12-07T06:58:00+09:00"),
]

SEED_POSTS = [
    {
        "id": "post_seed_1",
        "title": "이번 주 운영 점검 메모",
        "body": "1. GKD 규칙 3종 중 '카카오T 약관'은 꺼 둔 상태 — 앱 업데이트 후 다시 확인.\n2. 프록시는 서울 노드를 기본으로, 도쿄는 백업.\n3. Termux 태스크는 배터리 최적화 예외부터 처리.",
        "author": "예링",
        "created_at": "2026-12-07T07:20:00+09:00",
    },
    {
        "id": "post_seed_2",
        "title": "GKD 선택자 정리",
        "body": "[text=\"건너뛰기\"][clickable=true] → 글자와 클릭 가능 여부를 함께 본다.\n[vid=\"popup_close\"] < [vid=\"popup_container\"] → 부모 컨테이너 안의 닫기 버튼.",
        "author": "예링",
        "created_at": "2026-12-07T07:05:00+09:00",
    },
]

SEED_FILE_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAUAAAAC0CAIAAABqhmJGAAAG6ElEQVR42u3dbWzU9QHA8V+vJ2sLDISigMQNWtCY+QCFSlzAOCeBiYFJhAyzoUF9QUx84d6w7CGYjG0vTHyzZW4mLluWLT4xBj5AeNig2zKMOqMMFFpKS/oAvIAaRim9u71ovZTrWUof7u5//XxenXfXu//9/ve93+//72FLJlZOD0A0xQwBCBgQMCBgEDAgYEDAgIBBwICAAQGDgAEBAwIGBAwCBgQMCBgQMBSH+HB+eMvW5/O13T/5wbN2HsSjGFIePzjAEhoQMAjYEICAAQEDAgYBAwIGBAwIGAQMCBgQMAgYEDAgYEDAIGCgYMUNQdFYcuhng7/zwdrNRkzARKbYgX9WzwImAt1e9TGVLGDy1m3//Hp+KuP6AR5KyQImd+kOLbPB9Jy1fATMcNMd8aj6PmDGM8pYwBRuul/0FDIWMCOWbu7LST9j342RcQHyRY6Crvdg7eb8BtN/A0bjHDhm4CJMt3C2LWNdbSo2AxOZer9oq0zFAiazhLyvma9pRa1hAY/1dDPqjcRmZzQsYwFbNkfskNJyWsDqjcay2XJawAxUb6Rfi4YFrN6gYQSsXg0LmJy/470iBByl6bdY3+tZv0HNqBruVym3bH3eIF7r4nmMvF5zcg6UTKycbhSK+NA3999bLtbjfEtoxsQbWrQCdujrYBgBO/Q1AgLGwtLrFbDF89j9zDIJCxgQsOnXJCxgQMCmX5MwAgYBMxrTL0ZGwMWwejQOBkHAgIBztUo07WSdhK2iBQwIGARM1vUzRknAxXDIhzERMCBgEDAg4CLk3IyxEnAxcLbGyAgYEDAIGBAwIGDgc3FDMOIK8Hckfm1jBgbMwGNAQf22M/d/XtRawAwMCBgEDAgYEHAUOE9jZAQcPf6pjbESMCBgEDAg4LHI2RpjIuDocW7GKAkYEDAImCGvDx3yZT0Atn4WMCDgHE47xsEgCDh6q2iMjIABAedpqrF6dPpKwICATcKmXwEDAjYJm34RcATfzV4vAo7eJGwEELCFtMUzAraw9BoFzNCWkcX9/u776ky/AnYo6PUiYAfDDn0FjANFh74CNgkX4Tveoa+ANaxeBKxh9QqYHDccxYwzNlu9Ah67DUduKs7YWvUKeIw2HMXldMbEq14Bm4qjsZy2bBYwUV1OWzYXoLghKKiG05H0XCiQSKRrBmaIU3F+Z+P+G6BeMzDXMBWHfHzHOOunhnQFzNAzzs26WroCJhcZj2BaA6zSpStgRiXjrO0NsrfBHFdLNxJKJlZONwrRMqqntXQrYKJXsm4FTJR6VqyAgTzzRQ4QMCBgQMAgYEDAgIABAYOAAQEDAgYBAwIGBAwIGAQMCBgQMCBgEDCQb6VfqphgFArB5h//tO7v+zIu/+i5X1RVzfvP++9mXJ++8MMtP6+aO29+zaL5NYsqKiqam04OcFPvNQsWLaxdnEqm2lpb0s8+v6Z29Zq182tqaxff092d6Lkpff+aRXefbm/9rKNjxsxZDz/ynQU1d99514LGhvpLlzrtuPzylxkKWnd3dywW++qcqsaG+qx3SCQSL//2V4O8KX3NuHHj1n93Y9flrsMffRhCqJ57y4KFtb976dednRfLysof3bCxo+N8w/FP0/e/cfqM1WvWvfjLF1avWffH37/Ucf78bV+7Y9m3Hnr1T3+wjyyhGci+ve984/7lI/uYXV1du9/ZsfieJT3/+fWl9+1+e2dn58UQQmfnxd1v71yy9L6+929va518/ZQQwvgJE+Lx60IInxw5fOhf/7B3BMxVnKg/HkKYPad6ZB+2va11ytTKnsvTpt3Y2nIqfVNry6lpN1zxfwufUzW3Z1G9d9dbG596etWadTd/ZfbJxgZ7xxKawU3C31x+4jfHs5zDKC19/MlNPZd3bHvt7NnTWW/as+ut5qbGKz65Y7FkIpn16UpKSlIhlX6EklDSeeni9jdeCSF88P67R498fOttt69YufrI4Y/2791l7wiYEEJIpVKxWCyZTMZisWQy0femxob6VDI1u6p6mMfAfd006+b29taey2dOt82YOStd+IyZs860t/V/hPHjJ0yZWtnc1PjBe4c+PfrfTc98X8CW0PRqOdU0p3peCKF67i0tp5pH9Ui4vLz8geUr6w70nvSuO/i3ZStWlpWVhRDKysofWP5g3YH9WT5iQmrt+u9NmjQ5hFBeUXH+3Dl7zQxMrzd3bFv17bVL770/hLB92ysZt5480ZBIJOLxa9hffZfQzU0n9+x6s/eaVIiVxuoO7Euf2a4/9smkL0967IlNiUR3aWnpv/9Z11B/rP8D/u/Chb9ue3Xt+g3dly8nU8m/vP5ney3v/HEzsIQGBAwIGAQMCBgQMCBgEDAgYGC4/g947QNnz2LW8gAAAABJRU5ErkJggg=="
)


def seed_database(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO rules (id,name,package_name,app_name,group_name,category,selector,action_max,match_time,enabled,notes,created_at)"
        " VALUES (:id,:name,:package_name,:app_name,:group_name,:category,:selector,:action_max,:match_time,:enabled,:notes,:created_at)",
        SEED_RULES,
    )
    conn.executemany(
        "INSERT INTO proxies (id,name,protocol,address,port,uuid,password,security,sni,network,path,host,tags,enabled,created_at)"
        " VALUES (:id,:name,:protocol,:address,:port,:uuid,:password,:security,:sni,:network,:path,:host,:tags,:enabled,:created_at)",
        SEED_PROXIES,
    )
    conn.executemany(
        "INSERT INTO tasks (id,device_id,title,command,status,output,created_at,updated_at)"
        " VALUES (:id,:device_id,:title,:command,:status,:output,:created_at,:updated_at)",
        SEED_TASKS,
    )
    conn.executemany(
        "INSERT INTO logs (id,rule_name,package_name,status,detail,created_at) VALUES (?,?,?,?,?,?)",
        SEED_LOGS,
    )
    conn.executemany(
        "INSERT INTO posts (id,title,body,author,created_at) VALUES (:id,:title,:body,:author,:created_at)",
        SEED_POSTS,
    )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored_name = "seed-topology.png"
    seed_bytes = base64.b64decode(SEED_FILE_PNG_B64)
    (UPLOAD_DIR / stored_name).write_bytes(seed_bytes)
    conn.execute(
        "INSERT INTO files (id,post_id,filename,mime_type,size_bytes,stored_name,created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (
            "file_seed_topology",
            "post_seed_1",
            "unified-topology.png",
            "image/png",
            len(seed_bytes),
            stored_name,
            "2026-12-07T07:21:00+09:00",
        ),
    )

    conn.executemany(
        "INSERT INTO rooms (id,name,host,status,max_players,players,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [
            ("room_seed_ai", "AI 연습실", "예링", "waiting", 6, 1, "2026-12-07T08:06:00+09:00", "2026-12-07T08:06:00+09:00"),
            ("room_seed_duo", "2인 대전", "게스트", "waiting", 2, 0, "2026-12-07T08:07:00+09:00", "2026-12-07T08:07:00+09:00"),
        ],
    )
    conn.executemany(
        "INSERT INTO scores (id,room_id,player,score,lines,level,created_at) VALUES (?,?,?,?,?,?,?)",
        [
            ("score_seed_1", "room_seed_ai", "예링", 12800, 24, 3, "2026-12-07T07:55:00+09:00"),
            ("score_seed_2", "room_seed_ai", "AI-튜터", 9600, 18, 2, "2026-12-07T07:40:00+09:00"),
            ("score_seed_3", "room_seed_duo", "게스트", 5400, 11, 2, "2026-12-07T07:22:00+09:00"),
        ],
    )
    conn.execute(
        "INSERT INTO ai_status (id,enabled,speed,moves,score,last_command,updated_at) VALUES (?,?,?,?,?,?,?)",
        ("global", 0, 220, 0, 0, "", "2026-12-07T08:08:00+09:00"),
    )
    conn.execute("INSERT INTO meta (key,value) VALUES ('seed_version','1')")
    conn.execute("INSERT INTO meta (key,value) VALUES ('created_at', ?)", ("2026-12-07T08:00:00+09:00",))
    conn.commit()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        for statement in SCHEMA:
            conn.execute(statement)
        seeded = conn.execute("SELECT value FROM meta WHERE key='seed_version'").fetchone()
        if not seeded:
            seed_database(conn)
        conn.commit()
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  조회 · 직렬화
# ──────────────────────────────────────────────────────────────
def fetch_all(conn: sqlite3.Connection) -> dict:
    rules = [row_to_dict(r) for r in conn.execute("SELECT * FROM rules ORDER BY created_at ASC, id ASC")]
    proxies = [row_to_dict(r) for r in conn.execute("SELECT * FROM proxies ORDER BY created_at ASC, id ASC")]
    tasks = [row_to_dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY created_at DESC, id DESC")]
    logs = [row_to_dict(r) for r in conn.execute("SELECT * FROM logs ORDER BY created_at DESC, id DESC LIMIT 50")]
    posts = [row_to_dict(r) for r in conn.execute("SELECT * FROM posts ORDER BY created_at DESC, id DESC")]
    files = [row_to_dict(r) for r in conn.execute("SELECT * FROM files ORDER BY created_at ASC, id ASC")]

    for rule in rules:
        rule["enabled"] = bool(rule["enabled"])
    for proxy in proxies:
        proxy["enabled"] = bool(proxy["enabled"])
        proxy["tags"] = [tag for tag in (proxy.get("tags") or "").split(",") if tag]

    files_by_post: dict[str, list] = {}
    for item in files:
        files_by_post.setdefault(item.get("post_id") or "", []).append(
            {
                "id": item["id"],
                "filename": item["filename"],
                "mime_type": item["mime_type"],
                "size_bytes": item["size_bytes"],
                "created_at": item["created_at"],
                "is_image": item["mime_type"].startswith("image/"),
            }
        )
    for post in posts:
        post["files"] = files_by_post.get(post["id"], [])

    stats = {
        "rules": len(rules),
        "rules_enabled": sum(1 for rule in rules if rule["enabled"]),
        "proxies": len(proxies),
        "proxies_enabled": sum(1 for proxy in proxies if proxy["enabled"]),
        "tasks": len(tasks),
        "tasks_queued": sum(1 for task in tasks if task["status"] == "queued"),
        "tasks_running": sum(1 for task in tasks if task["status"] == "running"),
        "tasks_done": sum(1 for task in tasks if task["status"] == "done"),
        "posts": len(posts),
        "files": len(files),
        "logs": len(logs),
    }

    modules = [
        {"id": "gkd", "name": "GKD 접근성", "detail": "AccessibilityService · 규칙 구독", "state": "ready"},
        {"id": "proxy", "name": "v2rayNG 프록시", "detail": "VpnService · Base64 구독", "state": "ready" if stats["proxies_enabled"] else "idle"},
        {"id": "termux", "name": "Termux 런타임", "detail": "RUN_COMMAND · 태스크 큐", "state": "ready"},
        {"id": "notes", "name": "노트 · 파일", "detail": "SQLite · uploads", "state": "ready"},
    ]

    rooms = [row_to_dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY created_at ASC, id ASC")]
    leaderboard = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM scores ORDER BY score DESC, created_at ASC LIMIT 10"
    )]
    ai_row = conn.execute("SELECT * FROM ai_status WHERE id='global'").fetchone()
    ai_status = row_to_dict(ai_row) if ai_row else {
        "id": "global", "enabled": 0, "speed": 220, "moves": 0, "score": 0,
        "last_command": "", "updated_at": now_iso(),
    }
    ai_status["enabled"] = bool(ai_status["enabled"])

    return {
        "app": {"name": APP_NAME, "version": APP_VERSION, "modules": modules},
        "rules": rules,
        "proxies": proxies,
        "tasks": tasks,
        "logs": logs,
        "posts": posts,
        "stats": stats,
        "limits": {
            "file_bytes": MAX_FILE_BYTES,
            "body_chars": MAX_BODY_CHARS,
            "upload_bytes": MAX_UPLOAD_BYTES,
            "upload_extensions": sorted(ALLOWED_UPLOADS),
            "rate_read_per_min": RATE_LIMITS["read"],
            "rate_write_per_min": RATE_LIMITS["write"],
        },
        "tetris": {
            "rooms": rooms,
            "leaderboard": leaderboard,
            "ai_status": ai_status,
            "upstream": {"ws_url": TETRIS_WS_URL, "enabled": bool(TETRIS_WS_URL), "protocol": "ntetris-ws"},
        },
    }


def gkd_document(conn: sqlite3.Connection) -> dict:
    rows = [row_to_dict(r) for r in conn.execute("SELECT * FROM rules ORDER BY created_at ASC, id ASC")]
    categories: dict[str, int] = {}
    apps: dict[str, dict] = {}
    group_keys: dict[tuple[str, str], int] = {}
    rule_keys: dict[tuple[str, str], int] = {}

    for rule in rows:
        category = rule["category"] or "기본"
        if category not in categories:
            categories[category] = len(categories) + 1
        if not rule["enabled"]:
            continue
        app = apps.setdefault(
            rule["package_name"],
            {"id": rule["package_name"], "name": rule["app_name"] or rule["package_name"], "groups": {}},
        )
        group_key = (rule["package_name"], rule["group_name"])
        if group_key not in group_keys:
            group_keys[group_key] = len(group_keys) + 1
        group = app["groups"].setdefault(
            rule["group_name"],
            {"key": group_keys[group_key], "name": rule["group_name"], "enable": True, "rules": []},
        )
        rule_keys[group_key] = rule_keys.get(group_key, 0) + 1
        group["rules"].append(
            {
                "key": rule_keys[group_key],
                "name": rule["name"],
                "matches": rule["selector"],
                "fastQuery": True,
                "actionMaximum": rule["action_max"],
                "resetMatch": "app",
                "matchTime": rule["match_time"],
                "category": categories[category],
            }
        )

    return {
        "id": 2026120701,
        "name": "통합 운영 콘솔 규칙",
        "version": 1 + len(rows),
        "author": "yeling",
        "updateUrl": "/subscribe/rules.json",
        "checkUpdateUrl": "/subscribe/rules.version.json",
        "categories": [{"key": key, "name": name} for name, key in categories.items()],
        "globalGroups": [],
        "apps": [
            {"id": app["id"], "name": app["name"], "groups": list(app["groups"].values())}
            for app in apps.values()
        ],
    }


def proxy_uri(proxy: dict) -> str:
    protocol = proxy["protocol"]
    name = proxy["name"]
    address = proxy["address"]
    port = int(proxy["port"])
    if protocol == "vmess":
        payload = {
            "v": "2",
            "ps": name,
            "add": address,
            "port": str(port),
            "id": proxy["uuid"],
            "aid": "0",
            "scy": "auto",
            "net": proxy["network"] or "tcp",
            "type": "none",
            "host": proxy["host"],
            "path": proxy["path"],
            "tls": "tls" if proxy["security"] == "tls" else "",
            "sni": proxy["sni"],
        }
        return "vmess://" + b64(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    if protocol == "vless":
        params = [
            ("encryption", "none"),
            ("security", proxy["security"] or "tls"),
            ("sni", proxy["sni"]),
            ("type", proxy["network"] or "tcp"),
            ("host", proxy["host"]),
            ("path", proxy["path"]),
        ]
        query = "&".join(f"{key}={quote(value)}" for key, value in params if value)
        return f"vless://{proxy['uuid']}@{address}:{port}?{query}#{quote(name)}"
    if protocol == "trojan":
        params = [
            ("security", proxy["security"] or "tls"),
            ("sni", proxy["sni"]),
            ("type", proxy["network"] or "tcp"),
            ("path", proxy["path"]),
        ]
        query = "&".join(f"{key}={quote(value)}" for key, value in params if value)
        return f"trojan://{quote(proxy['password'] or proxy['uuid'])}@{address}:{port}?{query}#{quote(name)}"
    if protocol == "ss":
        userinfo = b64(f"aes-256-gcm:{proxy['password'] or proxy['uuid']}")
        return f"ss://{userinfo}@{address}:{port}#{quote(name)}"
    raise ValueError(f"지원하지 않는 프로토콜: {protocol}")


def quote(value: str) -> str:
    from urllib.parse import quote as _quote

    return _quote(str(value), safe="")


# ──────────────────────────────────────────────────────────────
#  페이지 · 상태
# ──────────────────────────────────────────────────────────────
def render_index() -> Response:
    """Flask 가 서빙할 때는 페이지에 '백엔드 있음' 표식을 넣어 준다.
    정적 호스팅에서는 표식이 static 으로 남아, 존재하지 않는 API 를 찔러 404 를 만들지 않는다."""
    html = (BASE_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace('<meta name="ua-backend" content="static" />', '<meta name="ua-backend" content="server" />')
    return Response(html, mimetype="text/html; charset=utf-8")


@app.get("/")
def index():
    return render_index()


@app.get("/index.html")
def index_file():
    return render_index()


@app.get("/api/health")
def health():
    return jsonify(ok=True, app=APP_NAME, version=APP_VERSION, storage="sqlite")


@app.get("/api/security/status")
def security_status():
    init_db()
    conn = connect()
    try:
        events = []
        for row in conn.execute("SELECT * FROM security_events ORDER BY id DESC LIMIT 50"):
            event = row_to_dict(row)
            event["ip"] = mask_ip(event.get("ip", ""))
            events.append(event)
        totals = {
            row["reason"]: row["c"]
            for row in conn.execute("SELECT reason, COUNT(*) AS c FROM security_events GROUP BY reason")
        }
        blocked = sum(totals.values())
        return jsonify(
            ok=True,
            limits=RATE_LIMITS,
            trust_proxy=TRUST_PROXY,
            max_body_bytes=MAX_UPLOAD_BYTES,
            max_file_bytes=MAX_FILE_BYTES,
            allowed_extensions=sorted(ALLOWED_UPLOADS),
            inline_image_types=sorted(INLINE_IMAGE_TYPES),
            headers={
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "SAMEORIGIN",
                "Referrer-Policy": "no-referrer",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
                "Content-Security-Policy": "default-src 'self' ...",
            },
            blocked_total=blocked,
            totals=totals,
            events=events,
        )
    finally:
        conn.close()


@app.get("/api/load")
def load():
    init_db()
    conn = connect()
    try:
        return jsonify(fetch_all(conn))
    finally:
        conn.close()


@app.get("/api/dashboard")
def dashboard():
    init_db()
    conn = connect()
    try:
        data = fetch_all(conn)
        data["server"] = {"time": now_iso(), "mode": "sqlite"}
        return jsonify(data)
    finally:
        conn.close()


@app.get("/api/rules/export")
def rules_export():
    init_db()
    conn = connect()
    try:
        document = gkd_document(conn)
        if request.args.get("download") == "1":
            response = jsonify(document)
            response.headers["Content-Disposition"] = 'attachment; filename="gkd-rules.json"'
            return response
        return jsonify(document)
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  GKD 규칙
# ──────────────────────────────────────────────────────────────
def read_rule_payload() -> dict:
    body = request.get_json(silent=True) or {}
    name = _text(body, "name", 120, required=True)
    package_name = _text(body, "package_name", 200) or _text(body, "packageName", 200)
    selector = _text(body, "selector", 400) or _text(body, "matches", 400)
    if not name:
        raise ValueError("규칙 이름을 입력하세요.")
    if len(name) > 120:
        raise ValueError("규칙 이름은 120자까지 가능합니다.")
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$", package_name):
        raise ValueError("패키지명은 com.example.app 형식이어야 합니다.")
    if not selector:
        raise ValueError("GKD 선택자를 입력하세요.")
    if len(selector) > 400:
        raise ValueError("선택자는 400자까지 가능합니다.")
    if selector.count("[") != selector.count("]"):
        raise ValueError("선택자의 대괄호 짝이 맞지 않습니다.")
    action_max = int(body.get("action_max") or body.get("actionMaximum") or 1)
    match_time = int(body.get("match_time") or body.get("matchTime") or 10000)
    if not 0 <= action_max <= 50:
        raise ValueError("최대 실행 횟수는 0~50 사이여야 합니다.")
    if not 1000 <= match_time <= 60000:
        raise ValueError("인식 시간은 1000~60000ms 사이여야 합니다.")
    return {
        "name": name,
        "package_name": package_name,
        "app_name": str(body.get("app_name") or body.get("appName") or "")[:80].strip(),
        "group_name": str(body.get("group_name") or body.get("group") or "광고 닫기")[:80].strip() or "기본",
        "category": str(body.get("category") or "광고·팝업")[:80].strip() or "기본",
        "selector": selector,
        "action_max": action_max,
        "match_time": match_time,
        "notes": str(body.get("notes") or "")[:400].strip(),
        "enabled": 0 if body.get("enabled") is False else 1,
    }


@app.get("/api/rules")
def list_rules():
    init_db()
    conn = connect()
    try:
        rules = [row_to_dict(r) for r in conn.execute("SELECT * FROM rules ORDER BY created_at DESC, id DESC")]
        for rule in rules:
            rule["enabled"] = bool(rule["enabled"])
        return jsonify(rules=rules, total=len(rules))
    finally:
        conn.close()


@app.post("/api/rules")
def create_rule():
    init_db()
    try:
        payload = read_rule_payload()
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        duplicate = conn.execute(
            "SELECT 1 FROM rules WHERE name=? AND package_name=?", (payload["name"], payload["package_name"])
        ).fetchone()
        if duplicate:
            return error("같은 앱에 동일한 이름의 규칙이 이미 있습니다.", 409, "duplicate_rule")
        rule_id = new_id("rule")
        payload["id"] = rule_id
        payload["created_at"] = now_iso()
        conn.execute(
            "INSERT INTO rules (id,name,package_name,app_name,group_name,category,selector,action_max,match_time,enabled,notes,created_at)"
            " VALUES (:id,:name,:package_name,:app_name,:group_name,:category,:selector,:action_max,:match_time,:enabled,:notes,:created_at)",
            payload,
        )
        conn.commit()
        rule = row_to_dict(conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone())
        rule["enabled"] = bool(rule["enabled"])
        return jsonify(ok=True, rule=rule), 201
    finally:
        conn.close()


@app.post("/api/rules/<rule_id>/toggle")
def toggle_rule(rule_id: str):
    init_db()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
        if not row:
            return error("규칙을 찾을 수 없습니다.", 404, "not_found")
        body = request.get_json(silent=True) or {}
        enabled = body.get("enabled")
        new_value = (0 if row["enabled"] else 1) if enabled is None else (1 if enabled else 0)
        conn.execute("UPDATE rules SET enabled=? WHERE id=?", (new_value, rule_id))
        conn.commit()
        rule = row_to_dict(conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone())
        rule["enabled"] = bool(rule["enabled"])
        return jsonify(ok=True, rule=rule)
    finally:
        conn.close()


@app.delete("/api/rules/<rule_id>")
def delete_rule(rule_id: str):
    init_db()
    conn = connect()
    try:
        cursor = conn.execute("DELETE FROM rules WHERE id=?", (rule_id,))
        conn.commit()
        if cursor.rowcount == 0:
            return error("규칙을 찾을 수 없습니다.", 404, "not_found")
        return jsonify(ok=True, deleted=rule_id)
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  프록시
# ──────────────────────────────────────────────────────────────
def read_proxy_payload() -> dict:
    body = request.get_json(silent=True) or {}
    name = _text(body, "name", 80, required=True)
    protocol = _text(body, "protocol", 20) or "vless"
    address = _text(body, "address", 253)
    if not name:
        raise ValueError("프로필 이름을 입력하세요.")
    if len(name) > 80:
        raise ValueError("프로필 이름은 80자까지 가능합니다.")
    if protocol not in PROTOCOLS:
        raise ValueError("프로토콜은 vless, vmess, trojan, ss 중 하나여야 합니다.")
    if not re.match(r"^[A-Za-z0-9._:[\]-]{1,253}$", address):
        raise ValueError("서버 주소 형식이 올바르지 않습니다.")
    raw_port = body.get("port")
    if isinstance(raw_port, bool):
        raise ValueError("포트는 숫자여야 합니다.")
    try:
        port = int(raw_port or 443)
    except (TypeError, ValueError):
        raise ValueError("포트는 숫자여야 합니다.")
    if not 1 <= port <= 65535:
        raise ValueError("포트는 1~65535 사이여야 합니다.")
    uuid = _text(body, "uuid", 120)
    password = _text(body, "password", 200)
    if protocol in ("vless", "vmess") and not uuid:
        raise ValueError("VLESS/VMess 프로필에는 UUID가 필요합니다.")
    if protocol in ("trojan", "ss") and not password and not uuid:
        raise ValueError("이 프로토콜에는 비밀번호가 필요합니다.")
    tags = body.get("tags") or []
    if isinstance(tags, str):
        tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("tags 는 문자열 목록이어야 합니다.")
    return {
        "name": name,
        "protocol": protocol,
        "address": address,
        "port": port,
        "uuid": uuid[:120],
        "password": password[:200],
        "security": _text(body, "security", 20) or "tls",
        "sni": _text(body, "sni", 253),
        "network": _text(body, "network", 20) or "ws",
        "path": _text(body, "path", 200),
        "host": _text(body, "host", 253),
        "tags": ",".join(tag[:24] for tag in tags[:10]),
        "enabled": 0 if body.get("enabled") is False else 1,
    }


@app.get("/api/proxies")
def list_proxies():
    init_db()
    conn = connect()
    try:
        proxies = [row_to_dict(r) for r in conn.execute("SELECT * FROM proxies ORDER BY created_at DESC, id DESC")]
        for proxy in proxies:
            proxy["enabled"] = bool(proxy["enabled"])
            proxy["tags"] = [tag for tag in (proxy["tags"] or "").split(",") if tag]
        return jsonify(proxies=proxies, total=len(proxies))
    finally:
        conn.close()


@app.post("/api/proxies")
def create_proxy():
    init_db()
    try:
        payload = read_proxy_payload()
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        proxy_id = new_id("prx")
        payload["id"] = proxy_id
        payload["created_at"] = now_iso()
        conn.execute(
            "INSERT INTO proxies (id,name,protocol,address,port,uuid,password,security,sni,network,path,host,tags,enabled,created_at)"
            " VALUES (:id,:name,:protocol,:address,:port,:uuid,:password,:security,:sni,:network,:path,:host,:tags,:enabled,:created_at)",
            payload,
        )
        conn.commit()
        proxy = row_to_dict(conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone())
        proxy["enabled"] = bool(proxy["enabled"])
        proxy["tags"] = [tag for tag in (proxy["tags"] or "").split(",") if tag]
        return jsonify(ok=True, proxy=proxy, uri=proxy_uri(proxy)), 201
    finally:
        conn.close()


@app.post("/api/proxies/<proxy_id>/toggle")
def toggle_proxy(proxy_id: str):
    init_db()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
        if not row:
            return error("프로필을 찾을 수 없습니다.", 404, "not_found")
        body = request.get_json(silent=True) or {}
        enabled = body.get("enabled")
        new_value = (0 if row["enabled"] else 1) if enabled is None else (1 if enabled else 0)
        conn.execute("UPDATE proxies SET enabled=? WHERE id=?", (new_value, proxy_id))
        conn.commit()
        proxy = row_to_dict(conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone())
        proxy["enabled"] = bool(proxy["enabled"])
        return jsonify(ok=True, proxy=proxy)
    finally:
        conn.close()


@app.delete("/api/proxies/<proxy_id>")
def delete_proxy(proxy_id: str):
    init_db()
    conn = connect()
    try:
        cursor = conn.execute("DELETE FROM proxies WHERE id=?", (proxy_id,))
        conn.commit()
        if cursor.rowcount == 0:
            return error("프로필을 찾을 수 없습니다.", 404, "not_found")
        return jsonify(ok=True, deleted=proxy_id)
    finally:
        conn.close()


@app.get("/api/proxies/subscribe")
def subscribe_proxies():
    init_db()
    conn = connect()
    try:
        proxies = [row_to_dict(r) for r in conn.execute("SELECT * FROM proxies WHERE enabled=1 ORDER BY created_at ASC")]
        lines = []
        for proxy in proxies:
            proxy["tags"] = []
            lines.append(proxy_uri(proxy))
        raw = "\n".join(lines)
        payload = {"count": len(lines), "raw": raw, "base64": b64(raw)}
        if request.args.get("format") == "raw":
            return app.response_class(raw, mimetype="text/plain")
        return jsonify(payload)
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  Termux 태스크
# ──────────────────────────────────────────────────────────────
@app.get("/api/tasks")
def list_tasks():
    init_db()
    conn = connect()
    try:
        status = request.args.get("status")
        if status and status in ALLOWED_TASK_STATUS:
            rows = conn.execute("SELECT * FROM tasks WHERE status=? ORDER BY created_at DESC, id DESC", (status,))
        else:
            rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC, id DESC")
        tasks = [row_to_dict(r) for r in rows]
        return jsonify(tasks=tasks, total=len(tasks))
    finally:
        conn.close()


@app.post("/api/tasks")
def create_task():
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        title = _text(body, "title", 120, required=True)
        command = _text(body, "command", 2000, required=True)
        device_id = _text(body, "device_id", 64) or _text(body, "deviceId", 64) or "*"
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        task_id = new_id("tsk")
        timestamp = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,device_id,title,command,status,output,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (task_id, device_id, title, command, "queued", "", timestamp, timestamp),
        )
        conn.commit()
        task = row_to_dict(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        return jsonify(ok=True, task=task), 201
    finally:
        conn.close()


@app.post("/api/tasks/<task_id>/status")
def update_task_status(task_id: str):
    init_db()
    body = request.get_json(silent=True) or {}
    status = str(body.get("status") or "").strip()
    if status not in ALLOWED_TASK_STATUS:
        return error("상태는 queued, running, done, failed, canceled 중 하나여야 합니다.")
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return error("태스크를 찾을 수 없습니다.", 404, "not_found")
        output = body.get("output")
        timestamp = now_iso()
        if output is None:
            conn.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (status, timestamp, task_id))
        else:
            conn.execute(
                "UPDATE tasks SET status=?, output=?, updated_at=? WHERE id=?",
                (status, str(output)[:4000], timestamp, task_id),
            )
        conn.commit()
        task = row_to_dict(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        return jsonify(ok=True, task=task)
    finally:
        conn.close()


@app.delete("/api/tasks/<task_id>")
def delete_task(task_id: str):
    init_db()
    conn = connect()
    try:
        cursor = conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        conn.commit()
        if cursor.rowcount == 0:
            return error("태스크를 찾을 수 없습니다.", 404, "not_found")
        return jsonify(ok=True, deleted=task_id)
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  로그
# ──────────────────────────────────────────────────────────────
@app.get("/api/logs")
def list_logs():
    init_db()
    try:
        limit = max(1, min(200, int(request.args.get("limit", "50"))))
    except ValueError:
        return error("limit 은 정수여야 합니다.")
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM logs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
        )
        logs = [row_to_dict(row) for row in rows]
        total = conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
        return jsonify(logs=logs, total=total)
    finally:
        conn.close()


@app.post("/api/logs")
def create_log():
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        status = _text(body, "status", 20) or "success"
        rule_name = _text(body, "rule_name", 120) or _text(body, "ruleName", 120)
        package_name = _text(body, "package_name", 200) or _text(body, "packageName", 200)
        detail = _text(body, "detail", 300)
    except ValueError as exc:
        return error(str(exc))
    if status not in ("success", "skipped", "failed", "disabled", "blocked"):
        return error("로그 상태 값이 올바르지 않습니다.")
    conn = connect()
    try:
        log_id = new_id("log")
        conn.execute(
            "INSERT INTO logs (id,rule_name,package_name,status,detail,created_at) VALUES (?,?,?,?,?,?)",
            (
                log_id,
                rule_name,
                package_name,
                status,
                detail,
                now_iso(),
            ),
        )
        conn.commit()
        log = row_to_dict(conn.execute("SELECT * FROM logs WHERE id=?", (log_id,)).fetchone())
        return jsonify(ok=True, log=log), 201
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  노트 · 파일
# ──────────────────────────────────────────────────────────────
@app.get("/api/posts")
def list_posts():
    init_db()
    conn = connect()
    try:
        payload = fetch_all(conn)
        return jsonify(posts=payload["posts"], total=len(payload["posts"]))
    finally:
        conn.close()


@app.post("/api/posts")
def create_post():
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        title = _text(body, "title", 120, required=True)
        text = _text(body, "body", MAX_BODY_CHARS)
        author = _text(body, "author", 40) or "예링"
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        post_id = new_id("post")
        timestamp = now_iso()
        conn.execute(
            "INSERT INTO posts (id,title,body,author,created_at) VALUES (?,?,?,?,?)",
            (post_id, title, text, author, timestamp),
        )
        conn.commit()
        post = row_to_dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())
        post["files"] = []
        return jsonify(ok=True, post=post), 201
    finally:
        conn.close()


@app.delete("/api/posts/<post_id>")
def delete_post(post_id: str):
    init_db()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not row:
            return error("글을 찾을 수 없습니다.", 404, "not_found")
        files = conn.execute("SELECT * FROM files WHERE post_id=?", (post_id,)).fetchall()
        for item in files:
            try:
                (UPLOAD_DIR / item["stored_name"]).unlink(missing_ok=True)
            except OSError:
                pass
        conn.execute("DELETE FROM files WHERE post_id=?", (post_id,))
        conn.execute("DELETE FROM posts WHERE id=?", (post_id,))
        conn.commit()
        return jsonify(ok=True, deleted=post_id, files_removed=len(files))
    finally:
        conn.close()


@app.post("/api/files")
def upload_file():
    init_db()
    filename = ""
    mime_type = ""
    raw = b""
    post_id = None

    if "file" in request.files:
        upload = request.files["file"]
        filename = safe_filename(upload.filename or "file")
        raw = upload.read()
        post_id = request.form.get("post_id") or None
    else:
        body = request.get_json(silent=True) or {}
        raw_name = body.get("filename")
        if raw_name is not None and not isinstance(raw_name, str):
            return error("filename 은 문자열이어야 합니다.")
        filename = safe_filename(raw_name or "file")
        encoded = body.get("content_b64") or ""
        if not isinstance(encoded, str):
            return error("content_b64 는 문자열이어야 합니다.")
        post_id = body.get("post_id") or None
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return error("파일 내용(Base64)을 해석할 수 없습니다.")

    # 화이트리스트에 있는 확장자만 허용하고, MIME 은 클라이언트 주장이 아니라 확장자에서 정한다.
    mime_type = canonical_mime(filename)
    if mime_type is None:
        allowed = ", ".join(sorted(ALLOWED_UPLOADS))
        record_security_event(client_ip(), request.path, request.method, "blocked_upload", filename)
        return error(f"허용되지 않는 파일 형식입니다. 허용: {allowed}", 415, "unsupported_file_type")

    if not raw:
        return error("빈 파일은 업로드할 수 없습니다.")
    if len(raw) > MAX_FILE_BYTES:
        return error(
            f"파일은 {MAX_FILE_BYTES // 1024}KB까지 업로드할 수 있습니다. (현재 {len(raw) // 1024}KB)",
            413,
            "file_too_large",
        )
    if len(raw) * 4 / 3 > MAX_UPLOAD_BYTES:
        return error("파일이 요청 한도에 가깝습니다. 조금 더 작은 파일을 선택하세요.", 413, "file_too_large")

    conn = connect()
    try:
        if post_id:
            exists = conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone()
            if not exists:
                return error("연결할 글을 찾을 수 없습니다.", 404, "not_found")
        file_id = new_id("file")
        suffix = os.path.splitext(filename)[1].lower()
        stored_name = f"{file_id}{suffix}"
        (UPLOAD_DIR / stored_name).write_bytes(raw)
        timestamp = now_iso()
        conn.execute(
            "INSERT INTO files (id,post_id,filename,mime_type,size_bytes,stored_name,created_at) VALUES (?,?,?,?,?,?,?)",
            (file_id, post_id, filename, mime_type, len(raw), stored_name, timestamp),
        )
        conn.commit()
        return (
            jsonify(
                ok=True,
                file={
                    "id": file_id,
                    "post_id": post_id,
                    "filename": filename,
                    "mime_type": mime_type,
                    "size_bytes": len(raw),
                    "created_at": timestamp,
                    "is_image": mime_type in INLINE_IMAGE_TYPES,
                },
            ),
            201,
        )
    except OSError:
        return error("파일을 저장하지 못했습니다. 저장 공간을 확인하세요.", 500, "storage_error")
    finally:
        conn.close()


@app.get("/api/files/<file_id>")
def download_file(file_id: str):
    init_db()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            return error("파일을 찾을 수 없습니다.", 404, "not_found")
        path = UPLOAD_DIR / row["stored_name"]
        if not path.exists():
            return error("파일 본문이 없습니다.", 410, "file_missing")
        inline = request.args.get("inline") == "1" and row["mime_type"] in INLINE_IMAGE_TYPES
        safe_name = safe_filename(row["filename"])
        response = send_file(
            path,
            mimetype=row["mime_type"],
            as_attachment=not inline,
            download_name=safe_name,
            max_age=0,
        )
        if not inline:
            response.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(safe_name)}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    finally:
        conn.close()


@app.delete("/api/files/<file_id>")
def delete_file(file_id: str):
    init_db()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            return error("파일을 찾을 수 없습니다.", 404, "not_found")
        try:
            (UPLOAD_DIR / row["stored_name"]).unlink(missing_ok=True)
        except OSError:
            pass
        conn.execute("DELETE FROM files WHERE id=?", (file_id,))
        conn.commit()
        return jsonify(ok=True, deleted=file_id)
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  테트리스 방 · 점수 · AI 텔레메트리
# ──────────────────────────────────────────────────────────────
def _text(body: dict, key: str, max_len: int, required: bool = False, default: str = "") -> str:
    value = body.get(key)
    if value is None:
        if required:
            raise ValueError(f"{key} 값이 필요합니다.")
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} 는 문자열이어야 합니다.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{key} 값이 필요합니다.")
    if len(value) > max_len:
        raise ValueError(f"{key} 는 {max_len}자까지 가능합니다.")
    return value


def _int(body: dict, key: str, minimum: int, maximum: int, default: int) -> int:
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} 는 정수여야 합니다.")
    if not minimum <= value <= maximum:
        raise ValueError(f"{key} 는 {minimum}~{maximum} 사이여야 합니다.")
    return value


def _tetris_upstream() -> dict:
    return {"ws_url": TETRIS_WS_URL, "enabled": bool(TETRIS_WS_URL), "protocol": "ntetris-ws"}


@app.get("/api/tetris/rooms")
def tetris_rooms():
    init_db()
    conn = connect()
    try:
        rooms = [row_to_dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY created_at ASC, id ASC")]
        return jsonify(rooms=rooms, total=len(rooms), upstream=_tetris_upstream())
    finally:
        conn.close()


@app.post("/api/tetris/rooms")
def tetris_create_room():
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        name = _text(body, "name", 60, required=True)
        host = _text(body, "host", 40) or "예링"
        max_players = _int(body, "max_players", 2, 6, 6)
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        if conn.execute("SELECT 1 FROM rooms WHERE name=?", (name,)).fetchone():
            return error("같은 이름의 방이 이미 있습니다.", 409, "duplicate_room")
        room_id = new_id("room")
        timestamp = now_iso()
        conn.execute(
            "INSERT INTO rooms (id,name,host,status,max_players,players,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (room_id, name, host, "waiting", max_players, 1, timestamp, timestamp),
        )
        conn.commit()
        room = row_to_dict(conn.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone())
        return jsonify(ok=True, room=room), 201
    finally:
        conn.close()


@app.post("/api/tetris/rooms/<room_id>/join")
def tetris_join_room(room_id: str):
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        player = _text(body, "player", 40) or "게스트"
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        room = conn.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        if not room:
            return error("방을 찾을 수 없습니다.", 404, "not_found")
        if room["players"] >= room["max_players"]:
            return error("방이 가득 찼습니다.", 409, "room_full")
        conn.execute(
            "UPDATE rooms SET players=players+1, updated_at=? WHERE id=?",
            (now_iso(), room_id),
        )
        conn.commit()
        updated = row_to_dict(conn.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone())
        return jsonify(ok=True, room=updated, player=player)
    finally:
        conn.close()


@app.get("/api/tetris/score")
def tetris_scores():
    init_db()
    room_id = request.args.get("room_id", "")
    try:
        limit = max(1, min(50, int(request.args.get("limit", "10"))))
    except ValueError:
        return error("limit 은 정수여야 합니다.")
    conn = connect()
    try:
        if room_id:
            rows = conn.execute(
                "SELECT * FROM scores WHERE room_id=? ORDER BY score DESC, created_at ASC LIMIT ?",
                (room_id, limit),
            )
        else:
            rows = conn.execute(
                "SELECT * FROM scores ORDER BY score DESC, created_at ASC LIMIT ?", (limit,)
            )
        leaderboard = [row_to_dict(r) for r in rows]
        best = leaderboard[0]["score"] if leaderboard else 0
        return jsonify(leaderboard=leaderboard, best=best, room_id=room_id)
    finally:
        conn.close()


@app.post("/api/tetris/score")
def tetris_submit_score():
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        player = _text(body, "player", 40, required=True)
        room_id = _text(body, "room_id", 64)
        score = _int(body, "score", 0, 100_000_000, 0)
        lines = _int(body, "lines", 0, 100_000, 0)
        level = _int(body, "level", 1, 100, 1)
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        if room_id and not conn.execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone():
            return error("방을 찾을 수 없습니다.", 404, "not_found")
        score_id = new_id("score")
        conn.execute(
            "INSERT INTO scores (id,room_id,player,score,lines,level,created_at) VALUES (?,?,?,?,?,?,?)",
            (score_id, room_id, player, score, lines, level, now_iso()),
        )
        conn.commit()
        rank = conn.execute("SELECT COUNT(*)+1 FROM scores WHERE score > ?", (score,)).fetchone()[0]
        return jsonify(ok=True, id=score_id, rank=rank, best=score), 201
    finally:
        conn.close()


@app.get("/api/tetris/ai-status")
def tetris_ai_status():
    init_db()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM ai_status WHERE id='global'").fetchone()
        status = row_to_dict(row) if row else {
            "id": "global", "enabled": 0, "speed": 220, "moves": 0, "score": 0,
            "last_command": "", "updated_at": now_iso(),
        }
        status["enabled"] = bool(status["enabled"])
        return jsonify(ai_status=status, upstream=_tetris_upstream())
    finally:
        conn.close()


@app.post("/api/tetris/ai-status")
def tetris_update_ai_status():
    init_db()
    body = request.get_json(silent=True) or {}
    try:
        enabled = body.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError("enabled 는 true/false 여야 합니다.")
        speed = _int(body, "speed", 50, 2000, 220)
        moves = _int(body, "moves", 0, 10_000_000, 0)
        score = _int(body, "score", 0, 100_000_000, 0)
        last_command = _text(body, "last_command", 40)
    except ValueError as exc:
        return error(str(exc))
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO ai_status (id,enabled,speed,moves,score,last_command,updated_at)"
            " VALUES ('global',?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled, speed=excluded.speed,"
            " moves=excluded.moves, score=excluded.score, last_command=excluded.last_command,"
            " updated_at=excluded.updated_at",
            (1 if enabled else 0, speed, moves, score, last_command, now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM ai_status WHERE id='global'").fetchone()
        status = row_to_dict(row)
        status["enabled"] = bool(status["enabled"])
        return jsonify(ok=True, ai_status=status)
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────
#  오류 처리
# ──────────────────────────────────────────────────────────────
@app.errorhandler(413)
def too_large(_):
    return error("요청이 너무 큽니다. 파일은 96KB까지 업로드할 수 있습니다.", 413, "payload_too_large")


@app.errorhandler(404)
def not_found(_):
    return error("요청한 경로를 찾을 수 없습니다.", 404, "not_found")


@app.errorhandler(405)
def method_not_allowed(_):
    return error("이 경로에서 지원하지 않는 메서드입니다.", 405, "method_not_allowed")


@app.errorhandler(500)
def server_error(_):
    return error("서버 내부 오류가 발생했습니다.", 500, "internal_error")


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cache-Control", "no-store")
    if response.mimetype == "text/html":
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'self'; form-action 'self'",
        )
    if response.mimetype in INLINE_IMAGE_TYPES or response.headers.get("Content-Disposition", "").startswith("attachment"):
        response.headers.setdefault("X-Download-Options", "noopen")
    return response


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT") or 5000)
    # 개발/로컬 단독 실행용. 운영에서는 gunicorn app:app 을 사용한다.
    app.run(host=os.environ.get("HOST", "0.0.0.0"), port=port, debug=False)

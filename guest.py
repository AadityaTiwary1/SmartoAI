"""Guest identities and atomic lifetime quotas. Never store guest prompt text here."""

import asyncio
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException, Request, Response

from supabase import ORIGIN, SECRET, URL

LIMIT = 3
DAILY = max(0, int(os.getenv("GUEST_DAILY_LIMIT", "60")))
REMOTE = os.getenv("GUEST_STORE", "supabase" if ORIGIN.startswith("https://") else "sqlite")
LOCAL_FILE = Path(os.getenv("GUEST_DB", ".local/guests.db"))
SIGNING = (os.getenv("GUEST_SECRET") or SECRET or secrets.token_hex(32)).encode()
COOKIE = "sm_guest"
TTL = 1800
if REMOTE not in ("supabase", "sqlite"):
    raise ValueError("GUEST_STORE must be supabase or sqlite")


def signature(token):
    return hmac.new(SIGNING, ("smarto-guest-v1:" + token).encode(), hashlib.sha256).hexdigest()


def identity(request: Request, response: Response | None = None):
    raw = request.cookies.get(COOKIE, "")
    token, _, mac = raw.partition(".")
    if len(token) != 64 or not hmac.compare_digest(mac.encode(), signature(token).encode()):
        if response is None:
            raise HTTPException(403, "Open the guest workspace and allow cookies to run a task.")
        token = secrets.token_hex(32)
        response.set_cookie(
            COOKIE,
            token + "." + signature(token),
            max_age=34560000,
            httponly=True,
            secure=ORIGIN.startswith("https://"),
            samesite="lax",
            path="/",
        )
    return hashlib.sha256(token.encode()).hexdigest()


def local_quota(key, take):
    LOCAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(LOCAL_FILE, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS budget (id TEXT PRIMARY KEY, used INTEGER, updated INTEGER)")
        db.execute("BEGIN IMMEDIATE")
        today = int(time.time()) // 86400

        def used(bucket):
            row = db.execute("SELECT used FROM budget WHERE id=?", (bucket,)).fetchone()
            return row[0] if row else 0

        left = LIMIT - used(key)
        if take and left > 0:
            daily_key = f"day-{today}"
            if used(daily_key) >= DAILY:
                return -2
            for bucket in (key, daily_key):
                db.execute(
                    "INSERT INTO budget VALUES(?,1,?) ON CONFLICT(id) DO UPDATE SET used=used+1,updated=excluded.updated",
                    (bucket, today),
                )
            db.execute("DELETE FROM budget WHERE updated < ?", (today - 401,))
            return left - 1
        return -1 if take else left


async def quota(request, key, take=False):
    if REMOTE == "supabase":
        if not URL or not SECRET:
            raise HTTPException(503, "Guest access needs Supabase configuration.")
        r = await request.app.state.http.post(
            URL + "/rest/v1/rpc/smarto_guest_quota",
            headers={"apikey": SECRET},
            json={"guest_key": key, "consume": take, "daily_max": DAILY},
        )
        if not r.is_success:
            raise HTTPException(
                503, "Guest access unavailable. Check the latest schema.sql and backend credentials."
            )
        left = r.json()
    else:
        left = await asyncio.to_thread(local_quota, key, take)
    if left == -2:
        raise HTTPException(429, "Today's guest capacity is used up. Sign in to continue.")
    if left == -1:
        raise HTTPException(429, "You've used all three guest prompts. Sign in to continue.")
    return left

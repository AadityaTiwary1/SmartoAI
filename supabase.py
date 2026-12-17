"""GoTrue sessions, JWKS validation and owner-scoped PostgREST access."""

import asyncio
import os
import time
from dataclasses import dataclass
from uuid import UUID

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field

from providers import now

URL = os.getenv("SUPABASE_URL", "").rstrip("/")
AUTH = URL + "/auth/v1"
JWKS = os.getenv("SUPABASE_JWKS_URL") or AUTH + "/.well-known/jwks.json"
ORIGIN = (os.getenv("APP_ORIGIN") or os.getenv("RENDER_EXTERNAL_URL") or "http://127.0.0.1:8000").rstrip("/")
PUBLIC = os.getenv("SUPABASE_PUBLISHABLE_KEY", "")
SECRET = os.getenv("SUPABASE_SECRET_KEY", "")
router = APIRouter(prefix="/api/auth")
keys = {}
key_time = -1000
key_lock = asyncio.Lock()


@dataclass
class User:
    id: str
    email: str
    token: str


async def verify(client, token):
    global keys, key_time
    denied = HTTPException(401, "Sign in again to continue.")
    if not token or len(token) > 8192:
        raise denied
    try:
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header["alg"] not in ("RS256", "ES256") or not isinstance(kid, str):
            raise denied
        async with key_lock:
            age = time.monotonic() - key_time
            if age > 300 or (kid not in keys and age > 5):
                r = await client.get(JWKS)
                if not r.is_success:
                    raise HTTPException(503, "Supabase signing keys are unavailable.")
                keys = {
                    k["kid"]: jwt.PyJWK(k) for k in r.json()["keys"] if k.get("alg") in ("RS256", "ES256")
                }
                key_time = time.monotonic()
        if kid not in keys or keys[kid].algorithm_name != header["alg"]:
            raise denied
        claims = jwt.decode(
            token,
            keys[kid].key,
            algorithms=[header["alg"]],
            issuer=AUTH,
            audience="authenticated",
            options={"require": ["exp", "sub", "iat", "role"]},
        )
        if claims["role"] != "authenticated" or claims.get("is_anonymous"):
            raise denied
        return User(str(UUID(claims["sub"])), claims.get("email", ""), token)
    except (jwt.PyJWTError, KeyError, ValueError, TypeError, AttributeError):
        raise denied from None


async def current(request: Request):
    bearer = request.headers.get("authorization", "")
    token = bearer[7:] if bearer.startswith("Bearer ") else request.cookies.get("sm_access")
    return await verify(request.app.state.http, token)


async def auth(client, endpoint, body, token=None, method="POST", redirect=False):
    if not URL or not PUBLIC:
        raise HTTPException(503, "Configure Supabase in the backend .env and restart.")
    headers = {"apikey": PUBLIC}
    if token:
        headers["Authorization"] = "Bearer " + token
    r = await client.request(
        method,
        AUTH + "/" + endpoint,
        headers=headers,
        params={"redirect_to": ORIGIN + "/"} if redirect else None,
        json=body,
    )
    if not r.is_success:
        errors = {
            "email_not_confirmed": "Confirm your email before signing in.",
            "invalid_credentials": "Incorrect email or password.",
            "user_already_exists": "This email is already registered.",
            "weak_password": "Use a stronger password.",
            "same_password": "Choose a different password.",
            "signup_disabled": "Registration is disabled for this project.",
        }
        try:
            code = r.json().get("error_code")
        except (ValueError, AttributeError):
            code = ""
        if r.status_code == 429:
            raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
        raise HTTPException(
            400,
            errors.get(code, "Supabase could not complete this request. Check your details and try again."),
        )
    return r.json() if r.content else {}


class Email(BaseModel):
    email: EmailStr


class Login(Email):
    password: str = Field(min_length=1, max_length=256)
    remember: bool = False


class Callback(BaseModel):
    access_token: str = Field(max_length=8192)
    refresh_token: str = Field(max_length=4096)


class Password(BaseModel):
    password: str = Field(min_length=8, max_length=256)


@router.get("/session")
async def session_present(request: Request):
    # Only a hint for the sign-in screen. All workspace routes still validate the JWT.
    return {"present": bool(request.cookies.get("sm_access") or request.cookies.get("sm_refresh"))}


def clear(response):
    for key in ("access", "refresh", "remember"):
        response.delete_cookie("sm_" + key, path="/")


async def session(client, response, data, remember=False):
    user = await verify(client, data.get("access_token"))
    for k, value in {
        "access": user.token,
        "refresh": data["refresh_token"],
        "remember": str(int(remember)),
    }.items():
        response.set_cookie(
            "sm_" + k,
            value,
            httponly=True,
            samesite="lax",
            secure=ORIGIN.startswith("https:"),
            max_age=2592000 if remember else None,
        )
    return {"email": user.email}


@router.post("/login")
async def login(item: Login, request: Request, response: Response):
    client = request.app.state.http
    data = await auth(client, "token?grant_type=password", item.model_dump(exclude={"remember"}))
    return await session(client, response, data, item.remember)


@router.post("/signup")
async def signup(item: Login, request: Request, response: Response):
    if len(item.password) < 8:
        raise HTTPException(400, "Choose a password with at least 8 characters.")
    client = request.app.state.http
    data = await auth(client, "signup", item.model_dump(exclude={"remember"}), redirect=True)
    if not data.get("access_token"):
        return {"confirm": True}
    return await session(client, response, data, item.remember)


@router.post("/callback")
async def callback(item: Callback, request: Request, response: Response):
    return await session(request.app.state.http, response, item.model_dump())


@router.post("/refresh")
async def refresh(request: Request, response: Response):
    token = request.cookies.get("sm_refresh")
    if not token:
        raise HTTPException(401, "Please sign in.")
    client = request.app.state.http
    data = await auth(client, "token?grant_type=refresh_token", {"refresh_token": token})
    return await session(client, response, data, request.cookies.get("sm_remember") == "1")


@router.post("/logout")
async def logout(request: Request, response: Response):
    clear(response)
    token = request.cookies.get("sm_access")
    if token:
        try:
            await auth(request.app.state.http, "logout?scope=local", {}, token)
        except (httpx.HTTPError, HTTPException):
            return {"local_only": True}
    return {"ok": True}


@router.post("/recover")
async def recover(item: Email, request: Request):
    await auth(request.app.state.http, "recover", item.model_dump(), redirect=True)
    return {"ok": True}


@router.post("/password")
async def password(item: Password, request: Request):
    user = await current(request)
    await auth(request.app.state.http, "user", item.model_dump(), user.token, "PUT")
    return {"ok": True}


class Store:
    def __init__(self, http, user):
        self.http = http
        self.user = user

    async def request(self, method, path, params=None, body=None):
        if not SECRET:
            raise HTTPException(503, "Set SUPABASE_SECRET_KEY in .env.")
        headers = {"apikey": SECRET, "Prefer": "return=representation"}
        if method == "GET":
            headers = {"apikey": PUBLIC, "Authorization": "Bearer " + self.user.token}
        r = await self.http.request(
            method, URL + "/rest/v1/" + path, params=params, json=body, headers=headers
        )
        if r.status_code in (404, 405):
            raise HTTPException(503, "Run schema.sql in your Supabase SQL Editor, then reload this page.")
        if r.status_code == 401:
            raise HTTPException(
                401 if method == "GET" else 503,
                "Supabase rejected the request. Check your session and backend keys.",
            )
        if r.status_code == 409:
            raise HTTPException(409, "This change conflicts with another record. Refresh and try again.")
        if not r.is_success:
            raise HTTPException(
                502, "Database request failed. Check the SmartoAI schema and Supabase permissions."
            )
        return r.json() if r.content else None

    async def rpc(self, name, **data):
        return await self.request("POST", "rpc/smarto_" + name, body={"owner_id": self.user.id, **data})

    async def rows(self, table, order="created_at.asc", select="*", limit=1000, offset=0, **filters):
        filters["user_id"] = self.user.id
        return await self.request(
            "GET",
            table,
            dict(
                order=order,
                select=select,
                limit=limit,
                offset=offset,
                **{k: "eq." + str(v) for k, v in filters.items()},
            ),
        )

    async def one(self, table, identifier):
        rows = await self.rows(table, id=identifier)
        if not rows:
            raise HTTPException(404, "Record not found.")
        return rows[0]

    async def insert(self, table, body):
        rows = await self.request("POST", table, body={**body, "user_id": self.user.id})
        return rows[0]

    async def modify(self, table, identifier, body=None):
        rows = await self.request(
            "DELETE" if body is None else "PATCH",
            table,
            {"id": "eq." + str(identifier), "user_id": "eq." + self.user.id},
            None if body is None else {**body, "updated_at": now()},
        )
        if not rows:
            raise HTTPException(404, "Record not found.")
        return rows[0]

    async def snapshot(self, identifier):
        workflow = await self.one("workflows", identifier)
        tasks, deps, logs, executions, messages, usage = await asyncio.gather(
            *(
                self.rows(
                    t,
                    order="position.asc" if t == "workflow_tasks" else "created_at.asc",
                    workflow_id=identifier,
                )
                for t in (
                    "workflow_tasks",
                    "task_dependencies",
                    "execution_logs",
                    "agent_executions",
                    "agent_messages",
                    "provider_usage",
                )
            )
        )
        for task in tasks:
            task["deps"] = [d["depends_on"] for d in deps if d["task_id"] == task["id"]]
        return {
            "workflow": workflow,
            "tasks": tasks,
            "logs": logs,
            "executions": executions,
            "messages": messages,
            "usage": usage,
        }

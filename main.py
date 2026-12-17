"""SmartoAI local application. Run a single Uvicorn worker."""

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

import guest
from engine import SAMPLE, TEAMS, Run, presets, select_agents
from providers import ProviderError, Providers, now, uid
from response_cache import ResponseCache
from supabase import Store, User, current, router

STATIC = Path(__file__).with_name("static")
MAX_AGENTS = max(7, min(1000, int(os.getenv("MAX_AGENTS", "100"))))
MAX_CALLS = max(3, min(100, int(os.getenv("MAX_CALLS", "24"))))
MAX_SECONDS = max(10, min(1800, int(os.getenv("MAX_SECONDS", "300"))))
markdown = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
active = {}
trials = {}
trial_gate = asyncio.Lock()
gate = asyncio.Lock()
started = now()


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(timeout=20) as http:
        app.state.http = http
        app.state.providers = Providers(http)
        app.state.cache = ResponseCache.configured()
        yield
        trial_jobs = [run.job for run in trials.values()]
        for job in trial_jobs:
            job.cancel()
        await asyncio.gather(*trial_jobs, return_exceptions=True)
        trials.clear()
        runs = list(active.values())
        for run in runs:
            if run.job and not run.job.done():
                run.job.cancel()
        if runs:
            _, pending = await asyncio.wait([run.monitor for run in runs], timeout=8)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        await app.state.cache.close()


app = FastAPI(title="SmartoAI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
hosts = ["localhost", "127.0.0.1", "testserver"]
for address in (guest.ORIGIN, os.getenv("RENDER_EXTERNAL_URL", "")):
    if hostname := urlsplit(address).hostname:
        hosts.append(hostname)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
app.include_router(router)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.method not in ("GET", "HEAD") and request.headers.get("x-smarto") != "1":
        return JSONResponse({"detail": "Missing same-origin request header."}, 403)
    response = await call_next(request)
    response.headers.update(
        {
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store" if not request.url.path.startswith("/static/") else "no-cache",
        }
    )
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    bad = exc.errors()[0]
    field = str(bad["loc"][-1]).replace("_", " ").capitalize()
    return JSONResponse({"detail": f"{field} is invalid. Check the required format and limits."}, 422)


@app.exception_handler(httpx.HTTPError)
async def offline(request, exc):
    return JSONResponse({"detail": "Cannot reach Supabase. Check the connection and try again."}, 503)


@app.get("/")
async def home():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
async def health():
    return {"status": "ok", "cache": await app.state.cache.status()}


@app.get("/favicon.ico")
async def favicon():
    return FileResponse(STATIC / "favicon.ico", media_type="image/x-icon")


def store(request: Request, user: Annotated[User, Depends(current)]):
    return Store(request.app.state.http, user)


DB = Annotated[Store, Depends(store)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Model(Form):
    provider: Name
    model: str = Field(min_length=1, max_length=160)


class Agent(Model):
    name: Name
    role: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    system_prompt: str = Field(min_length=1, max_length=5000)
    temperature: float = Field(ge=0, le=1, allow_inf_nan=False)
    max_tokens: int = Field(ge=128, le=4096)


class Member(Form):
    agent_id: UUID
    responsibility: str = Field(default="", max_length=600)
    provider: str | None = None
    model: str | None = None


class Team(Form):
    name: Name
    description: str = Field(default="", max_length=500)
    members: list[Member] = Field(min_length=1, max_length=8)


class Start(Form):
    prompt: str = Field(min_length=3, max_length=6000)
    mode: Literal["sequential", "parallel", "hierarchical", "conditional", "consensus"]
    agent_ids: list[UUID] = Field(default_factory=list, max_length=8)
    team_id: UUID | None = None
    seconds: int = Field(default=MAX_SECONDS, ge=10, le=MAX_SECONDS)
    calls: int = Field(default=MAX_CALLS, ge=3, le=MAX_CALLS)
    fallback: bool = True
    approved: Literal[True]


def permitted(catalog, p, model):
    if model not in catalog.get(p, {}).get("models", []):
        raise HTTPException(422, "Select an available free-tier model in Providers.")


async def history(db, offset=0):
    return await db.rows(
        "workflows",
        order="created_at.desc",
        select="id,prompt,mode,status,created_at,finished_at",
        offset=offset,
        limit=30,
    )


@app.get("/api/workspace")
async def workspace(db: DB):
    catalog = await app.state.providers.catalog()
    agents, groups = presets(catalog)
    await db.rpc("init", presets=agents, groups_list=groups)
    await db.rpc("recover", before_time=started)
    agents, teams, members, runs, stats = await asyncio.gather(
        db.rows("agents", order="name.asc"),
        db.rows("teams", order="name.asc"),
        db.rows("team_members", order="position.asc"),
        history(db),
        db.rpc("stats"),
    )
    for team in teams:
        team["members"] = [m for m in members if m["team_id"] == team["id"]]
    return {
        "email": db.user.email,
        "agents": agents,
        "teams": teams,
        "workflows": runs,
        "stats": stats,
        "providers": catalog,
        "sample": SAMPLE,
        "limits": {"agents": MAX_AGENTS, "calls": MAX_CALLS, "seconds": MAX_SECONDS},
    }


@app.get("/api/providers")
async def providers(db: DB, refresh: bool = False):
    return await app.state.providers.catalog(refresh)


@app.post("/api/providers/test")
async def test_provider(item: Model, db: DB):
    client = app.state.providers
    permitted(await client.catalog(), item.provider, item.model)
    usage = []
    try:
        await client.attempt(
            usage, None, item.provider, item.model, False, "Connection check.", "Reply with OK.", 0.1, 256
        )
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from None
    finally:
        if usage:
            await db.insert("provider_usage", usage[0])
    return usage[0]


@app.post("/api/agents")
async def create_agent(item: Agent, db: DB):
    permitted(await app.state.providers.catalog(), item.provider, item.model)
    async with gate:
        if len(await db.rows("agents", select="id")) >= MAX_AGENTS:
            raise HTTPException(409, "Agent limit reached. Increase MAX_AGENTS or remove an agent.")
        return await db.insert("agents", item.model_dump())


@app.put("/api/agents/{identifier}")
async def edit_agent(identifier: UUID, item: Agent, db: DB):
    permitted(await app.state.providers.catalog(), item.provider, item.model)
    return await db.modify("agents", identifier, item.model_dump())


@app.delete("/api/agents/{identifier}")
async def delete_agent(identifier: UUID, db: DB):
    async with gate:
        if any(owner == db.user.id and str(identifier) in run.by_id for (owner, _), run in active.items()):
            raise HTTPException(409, "Wait until the agent finishes its current workflow.")
        return await db.modify("agents", identifier)


async def save_team(item, db, identifier=None):
    if identifier:
        await db.one("teams", identifier)
    ids = {a["id"] for a in await db.rows("agents", select="id")}
    seen = set()
    catalog = await app.state.providers.catalog()
    for m in item.members:
        if str(m.agent_id) not in ids or m.agent_id in seen:
            raise HTTPException(422, "Choose distinct agents from this workspace.")
        seen.add(m.agent_id)
        if m.provider is not None or m.model is not None:
            permitted(catalog, m.provider, m.model)
    data = item.model_dump(mode="json")
    if identifier:
        data["id"] = str(identifier)
    return {"id": await db.rpc("team", item=data)}


@app.post("/api/teams")
async def create_team(item: Team, db: DB):
    return await save_team(item, db)


@app.put("/api/teams/{identifier}")
async def update_team(identifier: UUID, item: Team, db: DB):
    return await save_team(item, db, identifier)


@app.delete("/api/teams/{identifier}")
async def delete_team(identifier: UUID, db: DB):
    return await db.modify("teams", identifier)


async def choose(db, item):
    agents = await db.rows("agents")
    by_id = {a["id"]: a for a in agents}
    if item.team_id:
        if item.agent_ids:
            raise HTTPException(422, "Choose a team or individual agents.")
        await db.one("teams", item.team_id)
        selected = []
        for m in await db.rows("team_members", order="position.asc", team_id=item.team_id):
            if a := by_id.get(m["agent_id"]):
                a["responsibility"] = m["responsibility"]
                if m["provider"]:
                    a.update(provider=m["provider"], model=m["model"])
                selected.append(a)
    elif item.agent_ids:
        if len(set(item.agent_ids)) != len(item.agent_ids) or any(
            str(i) not in by_id for i in item.agent_ids
        ):
            raise HTTPException(422, "Invalid agent selection.")
        selected = [by_id[str(i)] for i in item.agent_ids]
    else:
        selected = select_agents(agents, item.prompt)
    if not selected:
        raise HTTPException(422, "Choose at least one agent.")
    return selected


def view(data):
    result = data["workflow"].get("result")
    return {**data, "html": markdown.render(result) if result else ""}


async def monitor(db, key, run):
    # Coalesce closely spaced transitions, checkpoint final state before removing the live run.
    while True:
        await run.changed.wait()
        await asyncio.sleep(0.15)
        run.changed.clear()
        finished = run.job.done()
        for attempt in range(3):
            try:
                await db.rpc("save", run_id=key[1], snapshot=run.data)
                run.data.pop("storage_error", None)
                break
            except (httpx.HTTPError, HTTPException):
                run.data["storage_error"] = "Checkpoint failed. Keep this tab open while storage reconnects."
                run.version += 1
                await asyncio.sleep(2**attempt)
        if finished:
            if "storage_error" in run.data:
                await asyncio.sleep(15)
                run.changed.set()
                continue
            active.pop(key, None)
            return


@app.post("/api/workflows")
async def start(item: Start, db: DB):
    catalog = await app.state.providers.catalog()
    if not any(p["models"] for p in catalog.values()):
        raise HTTPException(503, "No approved models available. Check Providers.")
    async with gate:
        if sum(k[0] == db.user.id for k in active) >= 3:
            raise HTTPException(429, "Wait for a workflow to finish. Three runs can execute at once.")
        selected = await choose(db, item)
        if not item.fallback:
            for agent in selected:
                permitted(catalog, agent["provider"], agent["model"])
        workflow = await db.insert(
            "workflows",
            {
                "prompt": item.prompt,
                "mode": item.mode,
                "status": "pending",
                "team_id": str(item.team_id) if item.team_id else None,
                "budget": {"seconds": item.seconds, "calls": item.calls, "fallback": item.fallback},
            },
        )
        key = (db.user.id, workflow["id"])
        run = active[key] = Run(
            workflow, selected, app.state.providers, app.state.cache, "user:" + db.user.id
        )
        run.job = asyncio.create_task(run.execute())
        run.monitor = asyncio.create_task(monitor(db, key, run))
        # Let the engine enter its cancellation handler before exposing the ID.
        await asyncio.sleep(0)
    return {"id": workflow["id"]}


@app.get("/api/workflows")
async def list_runs(db: DB, offset: int = Query(0, ge=0)):
    return await history(db, offset)


@app.get("/api/workflows/{identifier}")
async def get_run(identifier: UUID, db: DB):
    run = active.get((db.user.id, str(identifier)))
    return view(run.data if run else await db.snapshot(identifier))


@app.post("/api/workflows/{identifier}/cancel")
async def cancel(identifier: UUID, db: DB):
    run = active.get((db.user.id, str(identifier)))
    if not run or run.job.done():
        raise HTTPException(404, "No active workflow found.")
    run.job.cancel()
    return {"ok": True}


@app.get("/api/workflows/{identifier}/events")
async def events(identifier: UUID, db: DB, request: Request):
    run = active.get((db.user.id, str(identifier)))
    snapshot = None if run else await db.snapshot(identifier)
    return event_stream(request, run, snapshot)


def event_stream(request, run, snapshot=None):
    async def stream():
        version = -1
        last = time.monotonic()
        while not await request.is_disconnected():
            if (
                run
                and run.job.done()
                and getattr(run, "monitor", None)
                and not run.monitor.done()
                and "storage_error" not in run.data
            ):
                await asyncio.sleep(0.1)
                continue
            if not run or version != run.version:
                version = run.version if run else 0
                yield "data: " + json.dumps(view(run.data if run else snapshot)) + "\n\n"
                last = time.monotonic()
            if not run or run.job.done():
                return
            if time.monotonic() - last > 12:
                yield ": heartbeat\n\n"
                last = time.monotonic()
            await asyncio.sleep(0.2)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


class Trial(Form):
    prompt: str = Field(min_length=3, max_length=2400, pattern=r"^[^\x00]+$")
    team: str = "auto"
    mode: Literal["parallel", "sequential", "hierarchical", "conditional", "consensus"] = "parallel"
    approved: Literal[True]


def owned_trial(request, identifier):
    run = trials.get((guest.identity(request), str(identifier)))
    if not run:
        raise HTTPException(404, "This guest task is unavailable or has expired.")
    return run


@app.get("/api/guest")
async def guest_info(request: Request, response: Response):
    owner = guest.identity(request, response)
    remaining = await guest.quota(request, owner)
    return {
        "remaining": remaining,
        "limit": guest.LIMIT,
        "teams": list(TEAMS),
        "workflows": [run.w for (key, _), run in trials.items() if key == owner],
    }


@app.post("/api/guest/workflows")
async def trial_start(item: Trial, request: Request):
    owner = guest.identity(request)
    if item.team != "auto" and item.team not in TEAMS:
        raise HTTPException(422, "Choose an available team.")
    if not await guest.quota(request, owner):
        raise HTTPException(429, "You've used all three guest prompts. Sign in to continue.")
    providers = request.app.state.providers
    agents, _ = presets(await providers.catalog())
    if not agents:
        raise HTTPException(503, "No approved model is available. Try again later.")
    by_role = {a["role"]: a for a in agents}
    selected = (
        select_agents(agents, item.prompt)
        if item.team == "auto"
        else [by_role[role] for role in TEAMS[item.team]]
    )
    for agent in selected:
        agent["max_tokens"] = 1024
    workflow = {
        "id": uid(),
        "created_at": now(),
        "prompt": item.prompt,
        "status": "pending",
        "mode": item.mode,
        "team": item.team,
        "budget": {"calls": min(MAX_CALLS, 12), "seconds": min(MAX_SECONDS, 150), "fallback": True},
    }
    async with trial_gate:
        pending = [key[0] for key, r in trials.items() if not r.job.done()]
        if owner in pending or len(pending) >= 5:
            raise HTTPException(409, "A task is still running. Try again in a moment.")
        remaining = await guest.quota(request, owner, take=True)
        key = (owner, workflow["id"])
        run = trials[key] = Run(workflow, selected, providers, app.state.cache, "guest:" + owner)
        loop = asyncio.get_running_loop()
        run.job = asyncio.create_task(run.execute())
        run.job.add_done_callback(lambda _: loop.call_later(guest.TTL, trials.pop, key, None))
        await asyncio.sleep(0)
    return {"id": workflow["id"], "remaining": remaining}


@app.get("/api/guest/workflows/{identifier}")
async def trial_view(identifier: UUID, request: Request):
    return view(owned_trial(request, identifier).data)


@app.get("/api/guest/workflows/{identifier}/events")
async def trial_events(identifier: UUID, request: Request):
    return event_stream(request, owned_trial(request, identifier))


@app.post("/api/guest/workflows/{identifier}/cancel")
async def trial_cancel(identifier: UUID, request: Request):
    run = owned_trial(request, identifier)
    if not run.job.done():
        run.job.cancel()
    return {"ok": True}

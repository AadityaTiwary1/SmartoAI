"""Offline regression tests. Do not call real accounts or mutate Supabase."""

import asyncio
import json
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException

import main
import providers
import supabase as sb
from engine import Run, WorkflowError, plan_parts, presets, select_agents, validate_dag
from providers import ProviderError, Providers, uid


def arun(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def offline_cache(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)


class Fake(Providers):
    def __init__(self, fail=0, wait=0.002, review=True, retry=None):
        super().__init__(None)
        self.health = {
            p: {"models": [p + "-approved"]} for p in ["groq", "gemini", "cloudflare", "openrouter"]
        }
        self.fail, self.wait, self.review, self.retry = fail, wait, review, retry
        self.concurrent = self.peak = 0
        self.expiry = time.monotonic() + 60

    async def complete(self, p, model, system, prompt, temp, limit):
        self.concurrent += 1
        self.peak = max(self.peak, self.concurrent)
        try:
            await asyncio.sleep(self.wait)
            if self.fail:
                self.fail -= 1
                raise ProviderError("Test outage", self.retry)
            assignment = prompt.split("Assignment:\n")[-1]
            if "Decompose" in assignment:
                return json.dumps(
                    {
                        "review": self.review,
                        "assignments": [{"worker": i, "task": f"Deliver part {i}"} for i in range(8)],
                    }
                ), 10
            if "Start with PASS" in assignment:
                return "REVISE: fix spelling", 9
            if "Start with VOTE" in assignment:
                return "VOTE 2", 7
            return "Text from " + p, 6
        finally:
            self.concurrent -= 1


def make(mode="parallel", fake=None, **limits):
    client = fake or Fake()
    agents, _ = presets(client.health)
    w = {
        "id": uid(),
        "mode": mode,
        "prompt": "Research and draft a story",
        "budget": {"calls": 24, "seconds": 10, "fallback": True, **limits},
    }
    return Run(w, [agents[i] for i in [0, 1, 2, 5, 6]], client)


@pytest.mark.parametrize("mode", ["parallel", "sequential", "hierarchical", "conditional", "consensus"])
def test_modes(mode):
    r = make(mode, Fake(review=mode != "conditional"))
    arun(r.execute())
    assert r.w["status"] == "completed" and r.w["result"]
    assert r.calls == len(r.data["usage"])
    assert r.providers.peak == (1 if mode == "sequential" else 2)
    assert r.tasks[1]["assignment"].endswith("Deliver part 0")
    assert r.tasks[1]["output"].startswith("Live web access is unavailable")
    assert len([t for t in r.tasks if t["kind"] == "Revise"]) == 1
    if mode == "sequential":
        assert r.tasks[1]["output"] in r.tasks[2]["input"]
    if mode == "hierarchical":
        assert any(t["kind"] == "Supervise" for t in r.tasks)
    if mode == "conditional":
        assert [t["kind"] for t in r.tasks if t["status"] == "skipped"] == ["Review", "Revise"]
    else:
        assert "fix spelling" in r.tasks[-2]["input"]
    if mode == "consensus":
        assert "Vote counts in proposal order: [0, 2]" in r.tasks[-1]["input"]
    assert all(m["content"] for m in r.data["messages"])


def test_cycle_missing_and_duplicate():
    for tasks in [
        [{"id": 1, "deps": [2]}, {"id": 2, "deps": [1]}],
        [{"id": 1, "deps": [2]}],
        [{"id": 1, "deps": []}] * 2,
    ]:
        with pytest.raises(WorkflowError):
            validate_dag(tasks)


def test_capabilities_and_bad_planner():
    a, teams = presets(Fake().health)
    assert len(a) == 7 and len(teams) == 5
    assert select_agents(a, "write code in python")[1]["role"] == "Coding"
    parts, review = plan_parts('{"assignments":[{"worker":23}]}', a)
    assert len(parts) == len(a) and review


@pytest.mark.parametrize(
    "fail,retry,expected", [(1, None, "Fallback"), (1, 0, "Retrying"), (3, None, "reassigned")]
)
def test_resilience(fail, retry, expected):
    r = make(fake=Fake(fail=fail, retry=retry))
    arun(r.execute())
    assert r.w["status"] == "completed"
    assert any(expected in log["message"] for log in r.data["logs"])
    assert sum(not row["success"] for row in r.data["usage"]) == fail


@pytest.mark.parametrize("budget", [{"calls": 2}, {"seconds": 0.001}, {"fallback": False}])
def test_budgets_and_failure(budget):
    r = make(fake=Fake(fail=int("fallback" in budget)), **budget)
    arun(r.execute())
    assert r.w["status"] == "failed" and r.w["error"]
    assert r.calls <= r.w["budget"]["calls"]
    assert not any(t["status"] in ("pending", "running", "retrying") for t in r.tasks)
    if "fallback" in budget:
        assert r.calls == 1


def test_cancel():
    async def check():
        r = make(fake=Fake(wait=5))
        job = asyncio.create_task(r.execute())
        await asyncio.sleep(0.01)
        job.cancel()
        await job
        assert r.w["status"] == "cancelled" and r.providers.concurrent == 0
        assert all(t["status"] == "cancelled" for t in r.tasks)
        assert r.data["usage"][0]["error"] == "Interrupted"

    arun(check())


def test_catalog_rejects_paid(monkeypatch):
    for name in ("OPENROUTER_MODELS", "GROQ_MODELS", "GEMINI_MODELS", "CLOUDFLARE_MODELS"):
        with monkeypatch.context() as patch:
            patch.setenv(name, "example/paid")
            with pytest.raises(ValueError):
                providers.config()
    with pytest.raises(ProviderError) as err:
        providers.checked(httpx.Response(429, headers={"Retry-After": "7"}))
    assert err.value.retry == 7


def test_auth_verification(monkeypatch):
    private = ec.generate_private_key(ec.SECP256R1())
    kid = "localhost"
    key = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
    key.update(alg="ES256", kid=kid)
    monkeypatch.setattr(sb, "keys", {kid: jwt.PyJWK(key)})
    monkeypatch.setattr(sb, "key_time", time.monotonic())
    claims = {
        "aud": "authenticated",
        "sub": uid(),
        "role": "authenticated",
        "iss": sb.AUTH,
        "iat": int(time.time()),
        "exp": int(time.time()) + 1000,
    }

    def signed(k=private, **changes):
        return jwt.encode({**claims, **changes}, k, algorithm="ES256", headers={"kid": kid})

    assert arun(sb.verify(None, signed())).id == claims["sub"]
    for bad in [
        signed(k=ec.generate_private_key(ec.SECP256R1())),
        signed(exp=1),
        signed(role="service_role"),
        signed(iss="https://example.org"),
        signed(aud="anon"),
        signed(sub="invalid"),
        "bad-token",
        None,
    ]:
        with pytest.raises(HTTPException) as err:
            arun(sb.verify(None, bad))
        assert err.value.status_code == 401


def test_store_ownership(monkeypatch):
    monkeypatch.setattr(sb, "URL", "https://test.example")
    monkeypatch.setattr(sb, "SECRET", "test-server-key")
    me = sb.User(uid(), "user@example.org", "test-session")

    def check(req):
        assert req.url.params["user_id"] == "eq." + me.id
        if req.method == "GET":
            assert req.headers["Authorization"] == "Bearer test-session"
            assert req.headers["apikey"] != "test-server-key"
        return httpx.Response(200, json=[])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(check)) as http:
            db = sb.Store(http, me)
            for call in [db.one("agents", uid()), db.modify("agents", uid()), db.modify("teams", uid(), {})]:
                with pytest.raises(HTTPException) as err:
                    await call
                assert err.value.status_code == 404

    arun(run())


def test_workflow_stream_and_saved_history():
    """Run the real scheduler, storage monitor, HTTP routes and SSE serialization together."""
    client = Fake()
    agents, _ = presets(client.health)

    class Memory:
        user = sb.User(uid(), "test@example.org", "jwt")
        saved = None

        async def rows(self, table):
            assert table == "agents"
            return agents

        async def insert(self, table, body):
            assert table == "workflows"
            return {**body, "id": uid()}

        async def rpc(self, name, run_id, snapshot):
            assert name == "save" and run_id == snapshot["workflow"]["id"]
            self.saved = json.loads(json.dumps(snapshot))

        async def snapshot(self, identifier):
            if self.saved and self.saved["workflow"]["id"] == str(identifier):
                return self.saved
            raise HTTPException(404, "Record not found.")

    async def checks():
        owner = Memory()
        app = main.app
        async with (
            main.lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
                headers={"X-Smarto": "1"},
            ) as http,
        ):
            app.state.providers = client
            app.dependency_overrides[main.store] = lambda: owner
            try:
                data = {
                    "approved": True,
                    "prompt": "Draft a story",
                    "mode": "parallel",
                    "agent_ids": [agents[i]["id"] for i in [1, 4, 5, 6]],
                }
                invalid = await http.post("/api/workflows", json={**data, "agent_ids": [uid()]})
                assert invalid.status_code == 422
                response = await http.post("/api/workflows", json=data)
                path = "/api/workflows/" + response.json()["id"]
                sse = await http.get(path + "/events")
                assert sse.headers["content-type"].startswith("text/event-stream")
                events = [json.loads(row[6:]) for row in sse.text.splitlines() if row.startswith("data: ")]
                assert events[-1]["workflow"]["status"] == "completed"
                assert events[-1]["html"].startswith("<p>")
                assert owner.saved["usage"] == events[-1]["usage"]
                assert (await http.get(path)).json() == events[-1]
                assert not main.active
            finally:
                app.dependency_overrides.clear()

    arun(checks())


def test_routing_and_validation():
    arun(routing_checks())


async def routing_checks():
    async with (
        main.lifespan(main.app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver"
        ) as client,
    ):
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/.env")).status_code == 404
        assert (await client.get("/static/../.env")).status_code == 404
        assert (await client.get("/api/workspace")).status_code == 401
        assert (await client.post("/api/workflows", json={})).status_code == 403
        headers = {"X-Smarto": "1"}
        assert (await client.post("/api/workflows", json={}, headers=headers)).status_code == 401
        secret = "private-password"
        r = await client.post("/api/auth/login", json={"email": "bad", "password": secret}, headers=headers)
        assert r.status_code == 422 and secret not in r.text
        main.app.dependency_overrides[sb.current] = lambda: sb.User(uid(), "test@example.org", "jwt")
        try:
            for body in [
                {"mode": "parallel", "prompt": "test"},
                {"approved": True, "mode": "invalid", "prompt": "test"},
            ]:
                assert (await client.post("/api/workflows", json=body, headers=headers)).status_code == 422
            assert (await client.post(f"/api/workflows/{uid()}/cancel", headers=headers)).status_code == 404
        finally:
            main.app.dependency_overrides.clear()


def test_markdown_security_and_schema():
    html = main.view(
        {
            "workflow": {
                "result": "<script>alert(1)</script>\n![x](https://example.org/x)\n[x](javascript:alert(1))"
            }
        }
    )["html"]
    assert "<script>" not in html and "<img" not in html and 'href="javascript:' not in html
    assert Path("database.sql").read_bytes() == Path("schema.sql").read_bytes()
    for name in (
        "SUPABASE_SECRET_KEY",
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "GROQ_API_KEY",
    ):
        value = providers.os.getenv(name)
        if value and len(value) > 12:
            assert all(
                value.encode() not in f.read_bytes() for f in [*Path("static").glob("*"), Path("schema.sql")]
            )


def test_session_routes(monkeypatch):
    """Ensure GoTrue calls use the right grant and keep credentials out of JSON."""
    secret = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(secret.public_key()))
    jwk.update(alg="ES256", kid="test")
    base = "https://local.example"
    monkeypatch.setattr(sb, "URL", base)
    monkeypatch.setattr(sb, "AUTH", base + "/auth/v1")
    monkeypatch.setattr(sb, "PUBLIC", "public-test")
    monkeypatch.setattr(sb, "keys", {"test": jwt.PyJWK(jwk)})
    monkeypatch.setattr(sb, "key_time", time.monotonic())
    email = "example@example.org"
    token = jwt.encode(
        {
            "sub": uid(),
            "iss": sb.AUTH,
            "aud": "authenticated",
            "role": "authenticated",
            "email": email,
            "iat": int(time.time()),
            "exp": int(time.time()) + 120,
        },
        secret,
        algorithm="ES256",
        headers={"kid": "test"},
    )
    grants = []

    def goto(req):
        assert req.headers["apikey"] == "public-test"
        kind = req.url.path.split("/")[-1]
        if kind == "token":
            grants.append(req.url.params["grant_type"])
            return httpx.Response(200, json={"access_token": token, "refresh_token": "fake-rotation"})
        if kind in ("signup", "recover"):
            assert req.url.params.get("redirect_to") == sb.ORIGIN + "/"
        if kind in ("user", "logout"):
            assert req.headers["authorization"] == "Bearer " + token
        return httpx.Response(200, json={})

    async def check():
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(goto)) as upstream,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://testserver",
                headers={"X-Smarto": "1"},
            ) as client,
        ):
            main.app.state.http = upstream
            info = {"email": email, "password": "testpassword", "remember": True}
            assert (await client.post("/api/auth/signup", json=info)).json()["confirm"]
            assert (await client.post("/api/auth/recover", json={"email": email})).is_success
            r = await client.post("/api/auth/login", json=info)
            assert r.json() == {"email": email} and token not in r.text
            assert all("HttpOnly" in h for h in r.headers.get_list("set-cookie"))
            assert (await client.get("/api/auth/session")).json()["present"]
            assert (await client.post("/api/auth/refresh")).is_success
            assert grants == ["password", "refresh_token"]
            assert (await client.post("/api/auth/password", json={"password": "replacement"})).is_success
            assert (await client.post("/api/auth/logout")).is_success
            assert not (await client.get("/api/auth/session")).json()["present"]

    arun(check())


@pytest.mark.parametrize("provider", ["gemini", "groq", "openrouter", "cloudflare"])
def test_text_apis(monkeypatch, provider):
    model = providers.ALLOW[provider][0]
    monkeypatch.setitem(providers.MODELS, provider, [model])
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    key = "CLOUDFLARE_API_TOKEN" if provider == "cloudflare" else provider.upper() + "_API_KEY"
    monkeypatch.setenv(key, "test-key")

    def send(req):
        assert req.url.scheme == "https" and "test-key" not in str(req.url)
        assert "tools" not in json.loads(req.content)
        if provider == "gemini":
            assert req.headers["x-goog-api-key"] == "test-key"
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Response"}]}}]})
        if provider == "cloudflare":
            return httpx.Response(200, json={"result": {"response": "Response"}})
        if provider == "openrouter":
            assert json.loads(req.content)["provider"]["max_price"]["prompt"] == 0
        return httpx.Response(200, json={"choices": [{"message": {"content": "Response"}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            client = Providers(http)
            client.health[provider] = {"models": [model]}
            assert await client.complete(provider, model, "role", "brief", 0.5, 300) == ("Response", None)
            with pytest.raises(ProviderError):
                await client.complete(provider, "paid", "role", "brief", 0.5, 300)

    arun(run())


def test_guest_quota_race_and_cap(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import guest

    monkeypatch.setattr(guest, "LOCAL_FILE", tmp_path / "allowances.db")
    monkeypatch.setattr(guest, "DAILY", 3)
    assert guest.local_quota("a", False) == 3
    with ThreadPoolExecutor(6) as pool:
        counts = list(pool.map(lambda _: guest.local_quota("a", True), range(6)))
    assert sorted(counts) == [-1, -1, -1, 0, 1, 2]
    assert guest.local_quota("b", True) == -2
    assert guest.local_quota("b", False) == 3
    assert guest.local_quota("a", False) == 0


def test_guest_api_and_isolation(tmp_path, monkeypatch):
    import guest

    monkeypatch.setattr(guest, "LOCAL_FILE", tmp_path / "guests.db")
    monkeypatch.setattr(guest, "REMOTE", "sqlite")
    monkeypatch.setattr(guest, "DAILY", 60)
    monkeypatch.setattr(guest, "TTL", 0.6)

    async def submit():
        app = main.app
        opts = {
            "transport": httpx.ASGITransport(app=app),
            "base_url": "https://testserver",
            "headers": {"X-Smarto": "1"},
        }
        async with (
            main.lifespan(app),
            httpx.AsyncClient(**opts) as browser,
            httpx.AsyncClient(**opts) as other,
        ):
            app.state.providers = Fake(wait=0.05)
            api = "/api/guest/workflows"
            trial = {
                "prompt": "Draft three lines",
                "team": "Content generation",
                "mode": "parallel",
                "approved": True,
            }
            assert (await browser.get("/healthz")).status_code == 200
            assert (await browser.post(api, json=trial)).status_code == 403
            response = await browser.get("/api/guest")
            assert "HttpOnly" in response.headers["set-cookie"] and response.json()["remaining"] == 3
            assert (await browser.get("/api/workspace")).status_code == 401
            for changes in [{"approved": False}, {"prompt": "  "}, {"team": "nonexistent"}, {"calls": 999}]:
                assert (await browser.post(api, json={**trial, **changes})).status_code == 422
            assert (await browser.get("/api/guest")).json()["remaining"] == 3
            saved = browser.cookies.get(guest.COOKIE)
            other.cookies.set(guest.COOKIE, saved[:-2] + "xx")
            assert (await other.post(api, json=trial)).status_code == 403
            other.cookies.clear()
            assert (await other.get("/api/guest")).json()["remaining"] == 3
            for left in (2, 1, 0):
                res = await browser.post(api, json=trial)
                assert res.json()["remaining"] == left
                path = api + "/" + res.json()["id"]
                assert (await other.get(path)).status_code == 404
                assert (await other.get(path + "/events")).status_code == 404
                assert (await other.post(path + "/cancel")).status_code == 404
                if left == 2:
                    assert (await browser.post(api, json=trial)).status_code == 409
                    events = await browser.get(path + "/events")
                    assert "text/event-stream" in events.headers["content-type"]
                    assert (await browser.get(path)).json()["workflow"]["status"] == "completed"
                else:
                    assert (await browser.post(path + "/cancel")).is_success
                    await asyncio.sleep(0.02)
                    assert (await browser.get(path)).json()["workflow"]["status"] == "cancelled"
            assert (await browser.post(api, json=trial)).status_code == 429
            assert (await other.get("/api/guest")).json()["workflows"] == []
            await asyncio.sleep(0.65)
            assert (await browser.get(path)).status_code == 404
            assert (await browser.get("/api/guest")).json()["remaining"] == 0

    arun(submit())


def test_remote_guest_quota_fails_closed(monkeypatch):
    from types import SimpleNamespace

    import guest

    monkeypatch.setattr(guest, "REMOTE", "supabase")
    monkeypatch.setattr(guest, "SECRET", "test-only")
    monkeypatch.setattr(guest, "URL", "https://mock.local")

    def upstream(req):
        assert req.url.path.endswith("/rpc/smarto_guest_quota")
        assert req.headers["apikey"] == "test-only"
        assert json.loads(req.content)["consume"]
        return httpx.Response(404, json={})

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(http=http)))
            with pytest.raises(HTTPException) as err:
                await guest.quota(req, "a" * 64, True)
            assert err.value.status_code == 503

    arun(check())


def test_cached_requests_are_private_and_coalesced():
    from response_cache import ResponseCache

    class Storage:
        def __init__(self):
            self.values = {}

        async def get(self, key):
            return self.values.get(key)

        async def set(self, key, value, ex):
            assert ex == 600 and "sample brief" not in key
            self.values[key] = value

    async def check():
        storage = Storage()
        cache = ResponseCache(storage)
        calls = 0

        async def generate():
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.01)
            return f"reply {calls}"

        request = ("sample brief", "groq", 0.5)
        replies = await asyncio.gather(*(cache.resolve("a", request, generate) for _ in range(4)))
        assert calls == 1 and sum(hit for _, hit in replies) == 3
        assert await cache.resolve("b", request, generate) == ("reply 2", False)
        assert await cache.resolve("a", (*request, 42), generate) == ("reply 3", False)
        run = make()
        run.cache = cache
        run.owner = "a"
        await run.execute()
        repeat = make()
        repeat.cache = cache
        repeat.owner = "a"
        await repeat.execute()
        assert repeat.w["status"] == "completed" and repeat.w["result"] == run.w["result"]
        assert repeat.calls == 0 and not repeat.data["usage"]
        assert any(entry["message"].startswith("Cached response") for entry in repeat.data["logs"])

    arun(check())


def test_cache_outage_never_repeats_generation():
    from redis.exceptions import ConnectionError as RedisOffline

    from response_cache import ResponseCache

    class Broken:
        async def get(self, key):
            return None

        async def set(self, *args, **kwargs):
            raise RedisOffline()

    async def check():
        calls = []

        async def generate():
            calls.append(1)
            return "response"

        assert await ResponseCache(Broken()).resolve("a", "test", generate) == ("response", False)
        assert len(calls) == 1

    arun(check())

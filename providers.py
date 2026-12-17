"""Free-tier chat adapters. No tool calls, external retrieval or arbitrary endpoints."""

import asyncio
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))
ALLOW = {
    "groq": ["openai/gpt-oss-20b", "openai/gpt-oss-120b"],
    "gemini": ["gemini-3.1-flash-lite"],
    "cloudflare": ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/meta/llama-4-scout-17b-16e-instruct"],
    "openrouter": ["openrouter/free", "google/gemma-4-31b-it:free"],
}
LIMIT = max(1, int(os.getenv("PROVIDER_TIMEOUT", "40")))
BASE = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "cloudflare": "https://api.cloudflare.com/client/v4/accounts/"
    + os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
    + "/ai",
    "openrouter": "https://openrouter.ai/api/v1",
}


def now():
    return datetime.now(UTC).isoformat()


def uid():
    return str(uuid4())


def config():
    enabled = os.getenv("ENABLED_PROVIDERS", ",".join(ALLOW)).split(",")
    catalog = {}
    for p, ids in ALLOW.items():
        candidates = os.getenv(p.upper() + "_MODELS", ",".join(ids)).split(",")
        for model in candidates:
            free_variant = p == "openrouter" and re.fullmatch(r"[\w.~-]+/[\w.~-]+:free", model)
            if model not in ids and not free_variant:
                raise ValueError(f"Unapproved model in {p.upper()}_MODELS")
        catalog[p] = list(dict.fromkeys(candidates)) if p in enabled else []
    return catalog


MODELS = config()


class ProviderError(Exception):
    def __init__(self, detail, retry=None):
        super().__init__(detail)
        self.retry = retry


def checked(response):
    code = response.status_code
    if code == 429 or code >= 500 or code == 408:
        wait = response.headers.get("Retry-After", "1")
        reason = "Rate limit reached" if code == 429 else "Provider temporarily unavailable"
        raise ProviderError(reason, float(wait) if wait.isdecimal() else 1)
    if code in (401, 403):
        raise ProviderError("Provider rejected the credentials or permissions")
    if code >= 400:
        raise ProviderError(f"Provider rejected the model or request (HTTP {code})")
    return response.json()


class Providers:
    def __init__(self, http):
        self.http = http
        self.health = {}
        self.expiry = 0
        self.lock = asyncio.Lock()

    def headers(self, p):
        key = os.getenv("CLOUDFLARE_API_TOKEN" if p == "cloudflare" else p.upper() + "_API_KEY")
        if not key or (p == "cloudflare" and not os.getenv("CLOUDFLARE_ACCOUNT_ID")):
            raise ProviderError("Credentials missing in .env")
        return {"x-goog-api-key": key} if p == "gemini" else {"Authorization": "Bearer " + key}

    async def discover(self, p):
        info = self.health.setdefault(p, {})
        info.update(models=[], checked_at=now(), error=None)
        if not MODELS[p]:
            info["error"] = "Disabled in .env"
            return
        try:
            path = {"gemini": "/models?pageSize=500", "cloudflare": "/models/search?per_page=100"}.get(
                p, "/models"
            )
            data = checked(await self.http.get(BASE[p] + path, headers=self.headers(p), timeout=12))
            if p == "gemini":
                available = {
                    m["name"].removeprefix("models/")
                    for m in data["models"]
                    if "generateContent" in m.get("supportedGenerationMethods", [])
                }
            elif p == "cloudflare":
                available = {m["name"] for m in data["result"]}
            elif p == "openrouter":
                available = {
                    m["id"]
                    for m in data["data"]
                    if all(float(m["pricing"].get(k, 1)) == 0 for k in ["prompt", "completion"])
                }
            else:
                available = {m["id"] for m in data["data"] if m.get("active", True)}
            info["models"] = [m for m in MODELS[p] if m in available]
            if not info["models"]:
                info["error"] = "No approved model found in the provider catalog"
        except ProviderError as exc:
            info["error"] = str(exc)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            info["error"] = "Could not verify model availability"

    async def catalog(self, refresh=False):
        async with self.lock:
            if refresh or time.monotonic() >= self.expiry:
                await asyncio.gather(*(self.discover(p) for p in ALLOW))
                self.expiry = time.monotonic() + 300
        return self.health

    async def complete(self, provider, model, system, prompt, temperature, max_tokens):
        if model not in MODELS.get(provider, []) or model not in self.health.get(provider, {}).get(
            "models", []
        ):
            raise ProviderError("Model is unavailable or outside the free list")
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        base = BASE[provider]
        if provider == "gemini":
            url = f"{base}/models/{model}:generateContent"
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": temperature,
                    "maxOutputTokens": max_tokens,
                    "thinkingConfig": {"thinkingLevel": "minimal"},
                },
            }
        else:
            body = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens}
            if provider == "cloudflare":
                url = base + "/run/" + model
            else:
                url = base + "/chat/completions"
                body["model"] = model
                if provider == "groq":
                    body["reasoning_effort"] = "low"
                else:
                    body["provider"] = {"max_price": {"prompt": 0, "completion": 0, "request": 0}}
        try:
            async with asyncio.timeout(LIMIT):
                data = checked(
                    await self.http.post(url, headers=self.headers(provider), json=body, timeout=LIMIT)
                )
            if provider == "gemini":
                parts = data["candidates"][0]["content"]["parts"]
                text = "".join(x.get("text", "") for x in parts if not x.get("thought"))
                tokens = data.get("usageMetadata", {}).get("totalTokenCount")
            elif provider == "cloudflare":
                result = data["result"]
                text = result["response"]
                tokens = result.get("usage", {}).get("total_tokens")
            else:
                text = data["choices"][0]["message"]["content"]
                tokens = data.get("usage", {}).get("total_tokens")
            if not isinstance(text, str) or not text.strip():
                raise ProviderError("Model returned no text. Try a larger output limit.")
            return text.strip().replace("\x00", ""), tokens if isinstance(
                tokens, int
            ) and tokens >= 0 else None
        except (TimeoutError, httpx.TimeoutException):
            raise ProviderError("Provider timed out", 1) from None
        except httpx.HTTPError:
            raise ProviderError("Provider network error", 1) from None
        except (KeyError, ValueError, IndexError, TypeError, AttributeError):
            raise ProviderError("Provider returned no usable answer") from None

    async def attempt(self, records, execution_id, p, model, fallback, *args):
        start = time.monotonic()
        row = {
            "id": uid(),
            "execution_id": execution_id,
            "provider": p,
            "model": model,
            "fallback": fallback,
            "created_at": now(),
            "success": False,
            "tokens": None,
        }
        try:
            answer, row["tokens"] = await self.complete(p, model, *args)
            row["success"] = True
            return answer
        except ProviderError as exc:
            row["error"] = str(exc)
            raise
        except asyncio.CancelledError:
            row["error"] = "Interrupted"
            raise
        finally:
            row["duration_ms"] = round((time.monotonic() - start) * 1000)
            records.append(row)
            self.health[p].update(last_call=now(), last_error=row.get("error"), latency=row["duration_ms"])

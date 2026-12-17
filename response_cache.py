"""Redis request fingerprints and short-lived per-owner model responses."""

import asyncio
import hashlib
import json
import os
from weakref import WeakValueDictionary

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError


class ResponseCache:
    def __init__(self, client=None, ttl=600):
        self.client = client
        self.ttl = ttl
        self.locks = WeakValueDictionary()

    @classmethod
    def configured(cls):
        url = os.getenv("REDIS_URL")
        if not url:
            return cls()
        return cls(
            Redis.from_url(
                url,
                decode_responses=True,
                protocol=2,
                socket_connect_timeout=1,
                socket_timeout=1,
                retry=Retry(NoBackoff(), 0),
            ),
            max(1, min(1800, int(os.getenv("RESPONSE_CACHE_SECONDS", "600")))),
        )

    async def status(self):
        if self.client is None:
            return "disabled"
        try:
            return "connected" if await self.client.ping() else "unavailable"
        except (RedisError, OSError):
            return "unavailable"

    async def close(self):
        if self.client is not None:
            await self.client.aclose()

    async def resolve(self, owner, request, generate):
        if not owner or self.client is None:
            return await generate(), False
        encoded = json.dumps([owner, request], ensure_ascii=False, separators=(",", ":")).encode()
        key = "smarto:v1:reply:" + hashlib.sha256(encoded).hexdigest()
        # One scheduler per deployment. Concurrent identical requests share the first response.
        async with self.locks.setdefault(key, asyncio.Lock()):
            try:
                value = await self.client.get(key)
            except (RedisError, OSError, UnicodeError):
                return await generate(), False
            if value:
                return value, True
            answer = await generate()
            if answer and answer.strip():
                try:
                    await self.client.set(key, answer, ex=self.ttl)
                except (RedisError, OSError):
                    pass  # A cache outage must not trigger a second billable request.
            return answer, False

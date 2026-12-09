"""Redis client with safe in-process fallback for locks, rate limits, tickets, and pub/sub."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import redis.asyncio as aioredis

from oas.observability import get_logger

logger = get_logger(__name__)

_LUA_RELEASE_LOCK = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

_LUA_LEADER_LEASE = """
local current = redis.call("get", KEYS[1])
if not current or current == ARGV[1] then
    redis.call("set", KEYS[1], ARGV[1], "EX", tonumber(ARGV[2]))
    return 1
end
return 0
"""


class EventBusClient:
    """Provides distributed Redis locks/pub-sub/rate-limits or local asyncio fallbacks."""

    def __init__(self, redis_url: str | None = None) -> None:
        self._redis_url = redis_url
        self._redis: aioredis.Redis | None = (
            aioredis.from_url(redis_url, decode_responses=True) if redis_url else None
        )
        self._local_locks: dict[str, asyncio.Lock] = {}
        self._local_rate_buckets: dict[str, deque[float]] = defaultdict(deque)
        self._local_tickets: dict[str, tuple[str, float]] = {}
        self._local_subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    @property
    def redis_enabled(self) -> bool:
        return self._redis is not None

    async def ping(self) -> bool:
        """Check Redis connectivity; returns True if Redis responds, False if unavailable."""
        if self._redis is None:
            return False
        try:
            return bool(await self._redis.ping())
        except Exception as exc:
            logger.warning("redis_ping_failed", error=str(exc))
            return False

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()

    @asynccontextmanager
    async def distributed_lock(
        self, key: str, *, ttl_seconds: int = 15, wait_timeout: float = 10.0
    ) -> AsyncIterator[None]:
        """Acquire a Redis lock (with local asyncio.Lock fallback when Redis is unset)."""
        if self._redis is None:
            lock = self._local_locks.setdefault(key, asyncio.Lock())
            await asyncio.wait_for(lock.acquire(), timeout=wait_timeout)
            try:
                yield
            finally:
                lock.release()
            return

        token = secrets.token_urlsafe(16)
        deadline = time.monotonic() + wait_timeout
        acquired = False
        while time.monotonic() < deadline:
            if await self._redis.set(key, token, nx=True, ex=ttl_seconds):
                acquired = True
                break
            await asyncio.sleep(0.05)

        if not acquired:
            raise TimeoutError(f"Timed out waiting for Redis lock '{key}'")

        try:
            yield
        finally:
            try:
                await self._redis.eval(_LUA_RELEASE_LOCK, 1, key, token)
            except Exception as exc:
                logger.warning("redis_lock_release_failed", key=key, error=str(exc))

    async def allow_rate_limit(
        self, bucket_key: str, *, limit: int, window_seconds: int
    ) -> bool:
        """Check and increment a true sliding-window rate limit bucket."""
        if limit <= 0:
            return False
        if self._redis is not None:
            try:
                now_ms = int(time.time() * 1000)
                window_ms = max(1, int(window_seconds)) * 1000
                cutoff_ms = now_ms - window_ms
                member = f"{now_ms}:{time.monotonic_ns()}"
                lua_script = (
                    "redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', tonumber(ARGV[1]))\n"
                    "local current = redis.call('ZCARD', KEYS[1])\n"
                    "if current >= tonumber(ARGV[2]) then return 0 end\n"
                    "redis.call('ZADD', KEYS[1], tonumber(ARGV[3]), ARGV[4])\n"
                    "redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[5]))\n"
                    "return 1\n"
                )
                allowed_num = await self._redis.eval(
                    lua_script,
                    1,
                    bucket_key,
                    cutoff_ms,
                    limit,
                    now_ms,
                    member,
                    window_ms,
                )
                return int(allowed_num) == 1
            except Exception as exc:
                logger.warning("redis_rate_limit_fallback", bucket=bucket_key, error=str(exc))

        now = time.monotonic()
        dq = self._local_rate_buckets[bucket_key]
        cutoff = now - window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)
        return True

    async def store_one_time_ticket(self, key: str, payload: dict[str, Any], ttl_seconds: int = 30) -> None:
        raw = json.dumps(payload)
        if self._redis is not None:
            await self._redis.set(f"oas:ticket:{key}", raw, ex=ttl_seconds)
            return
        self._purge_expired_local_tickets()
        self._local_tickets[key] = (raw, time.monotonic() + ttl_seconds)

    async def consume_one_time_ticket(self, key: str) -> dict[str, Any] | None:
        if self._redis is not None:
            full_key = f"oas:ticket:{key}"
            raw = await self._redis.getdel(full_key)
            if raw is None:
                return None
            return dict(json.loads(raw))

        self._purge_expired_local_tickets()
        entry = self._local_tickets.pop(key, None)
        if entry is None:
            return None
        raw, expires_at = entry
        if time.monotonic() > expires_at:
            return None
        return dict(json.loads(raw))

    def _purge_expired_local_tickets(self) -> None:
        now = time.monotonic()
        expired = [k for k, (_, exp) in self._local_tickets.items() if now > exp]
        for k in expired:
            self._local_tickets.pop(k, None)

    async def publish(self, channel: str, message: dict[str, Any]) -> None:
        """Publish JSON event to Redis channel and/or local subscribers."""
        if self._redis is not None:
            try:
                await self._redis.publish(channel, json.dumps(message, default=str))
            except Exception as exc:
                logger.warning("redis_publish_failed", channel=channel, error=str(exc))
        for q in list(self._local_subscribers.get(channel, ())):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                pass

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """Subscribe to channel events (bridging Redis pub/sub when available)."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._local_subscribers[channel].add(queue)
        bridge_task: asyncio.Task[None] | None = None

        if self._redis is not None:
            pubsub = self._redis.pubsub()
            await pubsub.subscribe(channel)

            async def _pump() -> None:
                try:
                    async for msg in pubsub.listen():
                        if msg.get("type") != "message":
                            continue
                        try:
                            data = json.loads(str(msg["data"]))
                            if isinstance(data, dict):
                                await queue.put(data)
                        except ValueError:
                            continue
                except asyncio.CancelledError:
                    pass
                finally:
                    await pubsub.unsubscribe(channel)
                    await pubsub.aclose()

            bridge_task = asyncio.create_task(_pump())

        try:
            yield queue
        finally:
            self._local_subscribers[channel].discard(queue)
            if bridge_task is not None:
                bridge_task.cancel()
                await asyncio.gather(bridge_task, return_exceptions=True)

    async def delete_prefix(self, prefix: str) -> int:
        """Delete cached keys matching prefix (for site cache purge)."""
        if self._redis is None:
            return 0
        deleted = 0
        async for key in self._redis.scan_iter(match=f"{prefix}*"):
            deleted += int(await self._redis.delete(key))
        return deleted

    async def try_acquire_or_renew_leader(
        self,
        key: str,
        token: str,
        *,
        ttl_seconds: int = 45,
    ) -> bool:
        """Acquire or renew an exclusive Redis leader lease (fail-closed on Redis errors)."""
        if self._redis is None:
            return True
        try:
            res = await self._redis.eval(_LUA_LEADER_LEASE, 1, key, token, int(ttl_seconds))
            return int(res) == 1
        except Exception as exc:
            logger.warning("redis_leader_lease_failed", key=key, error=str(exc))
            return False

    async def release_leader(self, key: str, token: str) -> bool:
        """Release Redis leader lease only if still owned by token."""
        if self._redis is None:
            return True
        try:
            res = await self._redis.eval(_LUA_RELEASE_LOCK, 1, key, token)
            return int(res) == 1
        except Exception as exc:
            logger.warning("redis_leader_release_failed", key=key, error=str(exc))
            return False

    async def set_hermes_last_seen(self, iso_ts: str, *, ttl_seconds: int = 86400) -> bool:
        """Store passive Hermes MCP heartbeat timestamp in Redis if configured."""
        if self._redis is None:
            return False
        try:
            await self._redis.set("oas:hermes:last_seen", iso_ts, ex=ttl_seconds)
            return True
        except Exception as exc:
            logger.warning("redis_hermes_heartbeat_write_failed", error=str(exc))
            return False

    async def get_hermes_last_seen(self) -> datetime | None:
        """Read passive Hermes MCP heartbeat timestamp from Redis if configured."""
        if self._redis is None:
            return None
        try:
            raw = await self._redis.get("oas:hermes:last_seen")
            if not raw:
                return None
            return datetime.fromisoformat(str(raw).strip()).replace(tzinfo=None)
        except Exception as exc:
            logger.warning("redis_hermes_heartbeat_read_failed", error=str(exc))
            return None

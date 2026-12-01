"""Flagship validation engine.

A key is only exported as WORKING after a real completion came back from one of
the strict flagship models (qwen4-max, kimi-k3.1-pro, glm-5.3).  Region probing
is sequential because a key is bound to exactly one region; model probes are
also sequential per key to avoid triggering account TPM limits.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Iterable

import httpx

from .classifier import Outcome, classify
from .config import ModelSpec, Region, Settings
from .db import Database
from .proxies import ProxyPool
from .util import after, atomic_write, iso, iso_ms, mask_key, sha

log = logging.getLogger("dashforge.validator")


class Validator:
    def __init__(self, settings: Settings, db: Database, proxies: ProxyPool, stats=None):
        self.settings = settings
        self.db = db
        self.proxies = proxies
        self.stats = stats
        self.workers = int(settings.validation_cfg.get("workers", 12))
        self.global_concurrency = int(settings.validation_cfg.get("global_concurrency", 40))
        self._sem = asyncio.Semaphore(self.global_concurrency)
        self.timeout = float(settings.validation_cfg.get("timeout", 45))
        self.connect_timeout = float(settings.validation_cfg.get("connect_timeout", 15))
        self.max_tokens = int(settings.validation_cfg.get("request_max_tokens", 8))
        self.prompt = settings.validation_cfg.get("probe_prompt", "Reply with exactly: FORGE_OK")
        self.temperature = float(settings.validation_cfg.get("probe_temperature", 0))
        self.accept_reasoning = bool(settings.validation_cfg.get("accept_reasoning_only", True))
        self._clients: dict[str | None, httpx.AsyncClient] = {}
        self._closed = False

    # ------------------------------------------------------------- clients
    def _client(self, proxy: str | None) -> httpx.AsyncClient:
        key = proxy
        c = self._clients.get(key)
        if c is None:
            kwargs = dict(
                timeout=httpx.Timeout(self.timeout, connect=self.connect_timeout),
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                follow_redirects=True,
            )
            if proxy:
                kwargs["proxy"] = proxy
            c = httpx.AsyncClient(**kwargs)
            self._clients[key] = c
        return c

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        for c in self._clients.values():
            await c.aclose()
        self._clients.clear()

    # --------------------------------------------------------------- probe
    async def _call(
        self,
        key: str,
        region: Region,
        spec: ModelSpec,
        alias: str,
        route: str | None,
        *,
        max_tokens: int | None = None,
        drop_extra: bool = False,
    ) -> Outcome:
        default_mt = 64 if alias.startswith(("kimi", "glm")) else 16
        body: dict = {
            "model": alias,
            "messages": [{"role": "user", "content": self.prompt}],
            "max_tokens": max_tokens or default_mt,
            "stream": False,
        }
        # Kimi K3 fixes temperature at 1.0 and rejects any other value.
        if "kimi" not in alias.lower():
            body["temperature"] = self.temperature
        if not drop_extra:
            body.update(spec.extra)
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "dashforge/1.0",
        }
        started = time.perf_counter()
        self.proxies.acquire(route)
        try:
            async with self._sem:
                resp = await self._client(route).post(region.chat_url, json=body, headers=headers)
            latency = int((time.perf_counter() - started) * 1000)
            outcome = classify(
                resp.status_code,
                {k.lower(): v for k, v in resp.headers.items()},
                resp.text,
                latency_ms=latency,
            )
            if outcome.category == "ip_blocked":
                self.proxies.report(route, False, latency, "ip_blocked")
            else:
                self.proxies.report(route, True, latency)
        except (httpx.HTTPError, asyncio.TimeoutError, OSError) as exc:
            latency = int((time.perf_counter() - started) * 1000)
            outcome = classify(
                None, None, "", latency_ms=latency, exception=f"{type(exc).__name__}: {exc}"
            )
            self.proxies.report(route, False, latency, type(exc).__name__)
        finally:
            self.proxies.release(route)
        outcome.region = region.name
        outcome.model = spec.id
        outcome.alias = alias
        outcome.proxy = route
        if self.stats:
            self.stats.inc("checks")
            if outcome.ok:
                self.stats.inc("checks_ok")
            elif outcome.category == "invalid_key":
                self.stats.inc("checks_invalid")
            elif outcome.category == "rate_limited":
                self.stats.inc("checks_rate_limited")
            elif outcome.category == "transient":
                self.stats.inc("checks_error")
        return outcome

    async def probe_model(
        self,
        key: str,
        region: Region,
        spec: ModelSpec,
        routes: list[str | None],
    ) -> Outcome:
        last: Outcome | None = None
        for alias in spec.alias_list:
            alias_missing = False
            for route in routes[:3]:
                out = await self._call(key, region, spec, alias, route)
                last = out

                if out.http_status is None or out.category == "ip_blocked":
                    # egress failure / IP restriction – try next route
                    continue

                if out.category == "model_missing":
                    alias_missing = True
                    break

                if out.category == "bad_request":
                    msg = (out.message or "").lower()
                    if any(x in msg for x in ("enable_thinking", "thinking", "temperature", "reasoning_effort", "top_p", "parameter")):
                        retry = await self._call(key, region, spec, alias, route, drop_extra=True)
                        if retry.http_status is not None:
                            out = retry
                            last = out

                if out.category == "empty_output":
                    retry = await self._call(
                        key, region, spec, alias, route, max_tokens=512, drop_extra=True
                    )
                    if retry.ok or retry.category not in ("empty_output",):
                        out = retry
                        last = out

                return out

            if alias_missing:
                continue
        if last is None:
            last = Outcome(category="transient", code="no_route", message="no egress candidate")
            last.region = region.name
            last.model = spec.id
        return last

    # ---------------------------------------------------------- validation
    def _record(self, key: str, region: Region | None, out: Outcome) -> None:
        self.db.record_check(
            key,
            region.name if region else out.region,
            out.model,
            out.alias,
            region.chat_url if region else None,
            out.http_status,
            out.code,
            out.message,
            out.category,
            out.ok,
            out.content,
            out.usage,
            out.latency_ms,
            out.proxy,
            out.request_id,
        )

    def _next_check(self, status: str) -> str:
        cfg = self.settings.validation_cfg
        if status in ("working", "working_basic"):
            return after(hours=float(cfg.get("recheck_working_hours", 6)))
        if status in ("arrearage", "no_access", "exhausted", "auth_only"):
            return after(hours=float(cfg.get("recheck_auth_hours", 24)))
        if status == "dead":
            return after(days=float(cfg.get("recheck_dead_days", 7)))
        if status == "rate_limited":
            return after(minutes=float(cfg.get("retry_rate_limit_minutes", 15)))
        if status in ("transient", "ip_blocked", "error"):
            return after(minutes=float(cfg.get("retry_transient_minutes", 30)))
        return after(minutes=30)

    def _save_evidence(self, key: str, payload: dict) -> str:
        path = self.settings.evidence_dir / f"{sha(key, 32)}.json"
        atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=1, default=str))
        return str(path.relative_to(self.settings.home)) if path.is_relative_to(self.settings.home) else str(path)

    async def validate_key(self, row) -> str:
        key = row["key"]
        kind = row["kind"]
        if kind == "aliyun_ak":
            return await self._validate_aliyun_ak(row)
        if kind == "gateway" and row["endpoint"]:
            regions = [
                Region(
                    name="gateway",
                    label="Leaked gateway",
                    region_id="custom",
                    base_url=row["endpoint"],
                    key_kinds=("gateway",),
                    order=0,
                )
            ]
        else:
            regions = self.settings.regions_for(kind) or self.settings.regions_for("standard")
        models = self.settings.flagships()
        primary = self.settings.primary_model

        routes = self.proxies.route_candidates(key, 3)
        if kind == "openrouter":
            # OpenRouter blocks datacentre IPs; prefer proxy egress.
            routes = [r for r in routes if r is not None] or [None]
        results: dict[str, Outcome] = {}
        all_categories: set[str] = set()
        best_region: Region | None = None
        best_models: dict[str, Outcome] = {}
        last_primary: Outcome | None = None
        auth_regions: list[Region] = []

        def _proof(region: Region, spec: ModelSpec, out: Outcome, region_models: dict) -> dict:
            return {
                "key": key,
                "model": spec.label,
                "model_id": out.alias,
                "region": region.name,
                "region_id": region.region_id,
                "endpoint": region.chat_url,
                "http_status": out.http_status,
                "content": (out.content or "")[:500],
                "reasoning": (out.reasoning or "")[:500],
                "usage": out.usage,
                "request_id": out.request_id,
                "latency_ms": out.latency_ms,
                "proxy": _proxy_id(out.proxy),
                "checked_at": iso_ms(),
                "source": {"repo": row["repo"], "path": row["path"], "url": row["url"]},
                "matrix": {m: _mini(o) for m, o in region_models.items()},
                "request": {
                    "endpoint": region.chat_url,
                    "model": out.alias,
                    "max_tokens": self.max_tokens,
                    "enable_thinking": spec.extra.get("enable_thinking"),
                },
                "raw_response": json.dumps(out.raw, ensure_ascii=False)[:4000] if out.raw else None,
            }

        def _win(region: Region, spec: ModelSpec, out: Outcome, region_models: dict, status: str = "working") -> str:
            proof = _proof(region, spec, out, region_models)
            proof["status"] = status
            evidence_path = self._save_evidence(key, proof)
            self.db.finish_key(
                key, status, region=region.name, best_model=spec.id,
                models={m: _mini(o) for m, o in region_models.items()},
                error_code=None, latency_ms=out.latency_ms,
                next_check=self._next_check(status), proof=proof,
            )
            self.db.kv_set("last_working_key", key)
            self.db.kv_set("last_working_at", iso())
            log.info("%s %s via %s/%s in %sms proof=%s", status.upper(), mask_key(key), spec.id, region.name, out.latency_ms, evidence_path)
            if self.stats:
                self.stats.inc("keys_working" if status == "working" else "keys_basic")
            return status

        # ---- iterate EVERY region; a key may auth on several platforms and
        # ---- generate on a different one than the first auth hit.
        for region in regions:
            out = await self.probe_model(key, region, primary, routes)
            self._record(key, region, out)
            all_categories.add(out.category)
            last_primary = out
            region_models: dict[str, Outcome] = {primary.id: out}

            if out.ok:
                return _win(region, primary, out, region_models)
            if not out.auth_valid:
                continue
            auth_regions.append(region)

            if best_region is None:
                best_region = region
                best_models = dict(region_models)
                results = dict(region_models)

            for spec in models:
                if spec.id == primary.id:
                    continue
                use_routes = routes
                if out.proxy in routes:
                    use_routes = [out.proxy] + [r for r in routes if r != out.proxy]
                o = await self.probe_model(key, region, spec, use_routes)
                self._record(key, region, o)
                if o.retryable and not o.ok and o.http_status is not None:
                    await asyncio.sleep(1.0)
                    retry = await self.probe_model(key, region, spec, use_routes)
                    self._record(key, region, retry)
                    if retry.ok or not retry.retryable:
                        o = retry
                region_models[spec.id] = o
                all_categories.add(o.category)
                if o.ok:
                    return _win(region, spec, o, region_models)
            if best_region is region:
                best_models = dict(region_models)
                results = dict(region_models)

        # ---- verdict across all regions
        categories = all_categories
        if not categories or categories <= {"invalid_key"}:
            status = "dead"
        elif "quota_exhausted" in categories:
            status = "exhausted"
        elif "arrearage" in categories:
            status = "arrearage"
        elif "no_model_access" in categories or "access_denied" in categories:
            status = "no_access"
        elif "rate_limited" in categories:
            status = "rate_limited"
        elif "ip_blocked" in categories:
            status = "ip_blocked"
        elif "empty_output" in categories:
            status = "auth_only"
        elif "transient" in categories:
            status = "transient"
        else:
            status = "error"

        # ---- last resort: the key still *generates*, just not on a flagship.
        # For DashScope/QwenCloud regions we also try the cheap general models so
        # live keys are not thrown away just because flagships are not activated.
        if auth_regions and self.settings.validation_cfg.get("allow_basic_fallback", True):
            fallbacks = self.settings.validation_cfg.get(
                "fallback_models", ["qwen-plus", "qwen-turbo", "qwen-flash", "qwen3.8-flash"]
            )
            for region in auth_regions:
                for mid in fallbacks:
                    spec = ModelSpec(id=mid, label=mid, aliases=(mid,), extra={"enable_thinking": False})
                    out = await self.probe_model(key, region, spec, routes)
                    self._record(key, region, out)
                    if out.ok:
                        return _win(region, spec, out, {spec.id: out}, status="working_basic")

        self.db.finish_key(
            key,
            status,
            region=best_region.name if best_region else None,
            models={m: _mini(o) for m, o in (best_models or {primary.id: last_primary}).items() if o},
            error_code=next((o.code for o in (best_models or {}).values() if o and o.code), None),
            latency_ms=last_primary.latency_ms if last_primary else None,
            next_check=self._next_check(status),
        )
        if status == "dead":
            self.db.record_check(key, None, None, None, None, 401, "invalid_api_key", "invalid in all regions", "invalid_key", False)
            if self.stats:
                self.stats.inc("keys_dead")
        log.debug("key %s -> %s (%s)", mask_key(key), status, categories)
        return status

    async def _validate_aliyun_ak(self, row) -> str:
        key = row["key"]
        try:
            ak_id, secret = key.split(":", 1)
        except ValueError:
            self.db.finish_key(key, "dead", next_check=self._next_check("dead"))
            return "dead"
        from .aliyun_openapi import billing_overview, query_balance, validate_and_create

        res = await validate_and_create(ak_id, secret, create=True)
        if not res.get("valid"):
            self.db.finish_key(key, "dead", error_code="invalid_access_key", next_check=self._next_check("dead"))
            return "dead"
        balance = await query_balance(ak_id, secret)
        overview = await billing_overview(ak_id, secret)
        new_key = res.get("created_key")
        proof = {
            "key": key,
            "type": "aliyun_ak",
            "list_api_keys": res.get("list_response"),
            "balance": balance,
            "billing_overview": overview,
            "create_response": res.get("create_response"),
            "created_key": new_key,
            "checked_at": iso_ms(),
        }
        if new_key:
            self.db.add_key(
                new_key,
                "standard",
                source="aliyun_createapi",
                repo=row["repo"],
                path=row["path"],
                url=row["url"],
                confidence=1.0,
            )
            self._save_evidence(key, proof)
            self.db.finish_key(key, "working", error_code=None, next_check=self._next_check("working"), proof=proof)
            log.info("ALIBABA AK working -> created fresh DashScope key %s", mask_key(new_key))
            # validate the freshly minted key on the flagships immediately
            fresh = self.db.get_key(new_key)
            if fresh is not None:
                await self.validate_key(fresh)
            return "working"
        self.db.finish_key(key, "auth_only", next_check=self._next_check("auth_only"), proof=proof)
        return "auth_only"


def _mini(out: Outcome) -> dict:
    return {
        "category": out.category,
        "ok": out.ok,
        "http": out.http_status,
        "code": out.code,
        "alias": out.alias,
        "latency_ms": out.latency_ms,
        "request_id": out.request_id,
        "usage": out.usage,
        "content": (out.content or "")[:200],
        "reasoning": (out.reasoning or "")[:200],
        "proxy": _proxy_id(out.proxy),
        "ts": iso(),
    }


def _proxy_id(proxy: str | None) -> str | None:
    if not proxy:
        return "direct"
    return proxy.rsplit("@", 1)[-1]

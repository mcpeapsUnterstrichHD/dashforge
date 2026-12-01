"""Alibaba Cloud OpenAPI (ACS1 HMAC-SHA1) client for ModelStudio.

Leaked AccessKey pairs (LTAI… + AccessKeySecret) can call ModelStudio
`ListApiKeys` / `CreateApiKey` (2026-02-10) to mint fresh DashScope keys.
Docs: https://next.api.aliyun.com/api/ModelStudio/2026-02-10
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

ENDPOINTS = [
    "https://modelstudio.cn-beijing.aliyuncs.com/",
    "https://bailian.cn-beijing.aliyuncs.com/",
]
VERSION = "2026-02-10"


def _pe(s: str) -> str:
    return (
        quote(str(s), safe="~")
        .replace("+", "%20")
        .replace("*", "%2A")
        .replace("%7E", "~")
    )


def sign(method: str, params: dict[str, Any], secret: str) -> str:
    canonical = "&".join(f"{_pe(k)}={_pe(params[k])}" for k in sorted(params))
    string_to_sign = f"{method.upper()}&{_pe('/')}&{_pe(canonical)}"
    digest = hmac.new((secret + "&").encode(), string_to_sign.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


async def rpc(
    action: str,
    ak_id: str,
    secret: str,
    params: dict | None = None,
    endpoint: str | None = None,
    version: str | None = None,
) -> dict:
    base = {
        "Action": action,
        "Version": version or VERSION,
        "Format": "JSON",
        "AccessKeyId": ak_id,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureVersion": "1.0",
        "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "SignatureNonce": uuid.uuid4().hex,
    }
    if params:
        base.update(params)
    endpoints = [endpoint] if endpoint else ENDPOINTS
    last: dict = {}
    for ep in endpoints:
        body = dict(base)
        body["Signature"] = sign("POST", body, secret)
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.post(ep, data=body)
            txt = r.text
            try:
                data = json.loads(txt)
            except Exception:
                data = {"_raw": txt[:800], "_status": r.status_code}
            data["_http_status"] = r.status_code
            data["_endpoint"] = ep
            return data
        except Exception as exc:
            last = {"_error": f"{type(exc).__name__}: {exc}"}
    return last


def is_auth_error(resp: dict) -> bool:
    code = str(resp.get("Code") or resp.get("code") or "")
    msg = str(resp.get("Message") or resp.get("message") or "")
    auth_tokens = (
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "SignatureMethod",
        "AccessKey",
        "Unauthorized",
        "Forbidden",
        "Authentication",
        "InvalidCredential",
        "NoPermission",
    )
    if any(t.lower() in (code + " " + msg).lower() for t in auth_tokens):
        return True
    if resp.get("_http_status") in (401, 403):
        return True
    return False


def extract_api_key(resp: dict) -> str | None:
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(v, str) and v.startswith("sk-") and len(v) > 16:
                    return v
                got = walk(v)
                if got:
                    return got
        elif isinstance(o, list):
            for v in o:
                got = walk(v)
                if got:
                    return got
        return None

    return walk(resp)


def _sdk_client(ak_id: str, secret: str, region: str = "cn-beijing"):
    from alibabacloud_modelstudio20260210.client import Client
    from alibabacloud_tea_openapi import models as open_models

    return Client(
        open_models.Config(
            access_key_id=ak_id,
            access_key_secret=secret,
            region_id=region,
        )
    )


async def validate_and_create(ak_id: str, secret: str, create: bool = True, region: str = "cn-beijing") -> dict:
    """Validate an AccessKey pair via the official ModelStudio SDK (ROA).

    ListApiKeys -> CreateApiKey.  `apiKeyValue` is the fresh DashScope key.
    """
    import asyncio

    from alibabacloud_modelstudio20260210 import models

    client = _sdk_client(ak_id, secret, region)
    try:
        resp = await asyncio.to_thread(
            client.list_api_keys, models.ListApiKeysRequest(max_results=10)
        )
        list_map = resp.to_map() if hasattr(resp, "to_map") else {}
    except Exception as exc:
        return {
            "valid": False,
            "stage": "ListApiKeys",
            "error": str(exc)[:600],
            "code": getattr(exc, "code", None),
        }

    result: dict = {"valid": True, "list_response": list_map}
    if not create:
        return result

    try:
        resp = await asyncio.to_thread(
            client.create_api_key,
            models.CreateApiKeyRequest(description="dashforge-openapi"),
        )
        m = resp.to_map() if hasattr(resp, "to_map") else {}
        key = extract_api_key(m)
        result["create_response"] = m
        if key:
            result["created_key"] = key
    except Exception as exc:
        result["create_error"] = str(exc)[:600]
        result["create_code"] = getattr(exc, "code", None)
    return result


async def billing_overview(ak_id: str, secret: str, region: str = "cn-beijing") -> dict:
    """ModelStudio billing overview (spend / free quota) via the SDK."""
    import asyncio

    from alibabacloud_modelstudio20260210 import models

    client = _sdk_client(ak_id, secret, region)
    try:
        req = models.GetBillingOverviewRequest(region_id=region, granularity="DAILY", top_num=10)
        resp = await asyncio.to_thread(client.get_billing_overview, req)
        return resp.to_map() if hasattr(resp, "to_map") else {}
    except Exception as exc:
        return {"error": str(exc)[:400]}


async def query_balance(ak_id: str, secret: str) -> dict:
    """Query Alibaba Cloud account balance (BssOpenApi QueryAccountBalance)."""
    for ep in (
        "https://business.aliyuncs.com/",
        "https://business.ap-southeast-1.aliyuncs.com/",
    ):
        resp = await rpc(
            "QueryAccountBalance",
            ak_id,
            secret,
            {},
            endpoint=ep,
            version="2017-12-14",
        )
        if not is_auth_error(resp):
            return resp
    return resp

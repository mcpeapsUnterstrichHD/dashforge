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


async def validate_and_create(ak_id: str, secret: str, create: bool = True) -> dict:
    """Validate an AccessKey pair; optionally create a fresh DashScope key."""
    probe = await rpc("ListApiKeys", ak_id, secret, {"MaxResults": 10, "PageSize": 10})
    if is_auth_error(probe):
        return {"valid": False, "stage": "ListApiKeys", "response": probe}

    result: dict = {"valid": True, "list_response": probe}
    if not create:
        return result

    name = "dashforge-" + uuid.uuid4().hex[:12]
    create_resp = await rpc(
        "CreateApiKey",
        ak_id,
        secret,
        {"Name": name, "Description": "created via OpenAPI", "WorkspaceId": "default"},
    )
    key = extract_api_key(create_resp)
    if key:
        result["created_key"] = key
        result["create_response"] = create_resp
    else:
        create_resp = await rpc(
            "CreateApiKey", ak_id, secret, {"Name": name, "Description": "created via OpenAPI"}
        )
        key = extract_api_key(create_resp)
        result["create_response"] = create_resp
        if key:
            result["created_key"] = key
    return result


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

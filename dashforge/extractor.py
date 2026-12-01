"""Extract DashScope-looking keys from arbitrary text / commit patches.

The extractor is deliberately conservative about shape (sk- + 32 lowercase hex,
or sk-sp- plan keys) and context-aware (DASHSCOPE/QWEN/BAILIAN/aliyun nearby),
but broad enough to catch keys in .env, YAML, JSON, notebooks, README and code.
"""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from urllib.parse import unquote

KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_\-])sk-(sp-)?([A-Za-z0-9][A-Za-z0-9_\-]{14,120})(?![A-Za-z0-9_\-])"
)
VAR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]{1,48})\s*[:=]\s*[\"']?\s*$")
ZHIPU_RE = re.compile(r"(?<![A-Za-z0-9])([0-9a-f]{32}\.[A-Za-z0-9_\-]{16,})(?![A-Za-z0-9])")
LTAI_RE = re.compile(r"(?<![A-Za-z0-9])LTAI[A-Za-z0-9]{20}(?![A-Za-z0-9])")
AK_SECRET_RE = re.compile(
    r"(?i)(accesskeysecret|access_key_secret|secretaccesskey|secretkey|ak_secret|access_key_secret_key|secret)"
    r"\s*[:=]\s*[\"']?([A-Za-z0-9]{20,60})"
)

# --- decoding patterns (base64 / hex / Basic / concatenation / escapes) ------
B64_RE = re.compile(r"(?<![A-Za-z0-9+/])([A-Za-z0-9+/]{20,}={0,2})(?![A-Za-z0-9+/=])")
HEX_RE = re.compile(r"(?<![0-9a-fA-F])((?:[0-9a-fA-F]{2}){12,})(?![0-9a-fA-F])")
BASIC_RE = re.compile(r"Basic\s+([A-Za-z0-9+/=]{16,})", re.I)
CONCAT_RE = re.compile(r"[\"']sk-[\"']\s*\+\s*[\"']([A-Za-z0-9_\-]{16,})[\"']")
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}")


def _try_b64(s: str) -> str | None:
    try:
        pad = s + "=" * (-len(s) % 4)
        raw = base64.b64decode(pad, validate=False)
    except (binascii.Error, ValueError):
        return None
    if not raw or len(raw) > 400:
        return None
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    printable = sum(1 for ch in txt if ch.isprintable() or ch in "\n\r\t")
    if printable / max(1, len(txt)) < 0.9:
        return None
    return txt


def _try_hex(s: str) -> str | None:
    try:
        raw = bytes.fromhex(s)
    except ValueError:
        return None
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return txt if txt.isprintable() else None


def _keyish(s: str) -> bool:
    return "sk-" in s or bool(ZHIPU_RE.search(s)) or bool(KEY_RE.search(s))


def _decode_variants(text: str) -> list[str]:
    """Produce decoded/normalised variants of text so encoded keys are found."""
    if len(text) > 300_000:
        return []
    variants: list[str] = []
    if "\\x" in text or "\\u" in text:
        try:
            variants.append(text.encode("utf-8", "ignore").decode("unicode_escape"))
        except (UnicodeDecodeError, UnicodeEncodeError):
            pass
    if "%" in text:
        u = unquote(text)
        if u != text:
            variants.append(u)
    if "\\\n" in text:
        variants.append(text.replace("\\\n", ""))

    changed = False
    out_lines: list[str] = []
    for line in text.splitlines():
        new = line
        for m in B64_RE.finditer(line):
            dec = _try_b64(m.group(1))
            if dec and _keyish(dec):
                new = new.replace(m.group(1), dec.strip())
                changed = True
        for m in HEX_RE.finditer(line):
            dec = _try_hex(m.group(1))
            if dec and _keyish(dec):
                new = new.replace(m.group(1), dec)
                changed = True
        for m in BASIC_RE.finditer(line):
            dec = _try_b64(m.group(1))
            if dec:
                new = new.replace(m.group(0), dec.split(":", 1)[0])
                changed = True
        for m in CONCAT_RE.finditer(line):
            new = new.replace(m.group(0), "sk-" + m.group(1))
            changed = True
        out_lines.append(new)
    if changed:
        variants.append("\n".join(out_lines))
    # JWT payloads may embed an api_key/token claim
    for jm in JWT_RE.finditer(text):
        parts = jm.group(0).split(".")
        if len(parts) >= 2:
            dec = _try_b64(parts[1].replace("-", "+").replace("_", "/"))
            if dec and _keyish(dec):
                variants.append(dec)
    return variants

DASHSCOPE_HINTS = ("dashscope", "aliyun", "bailian", "tongyi", "qwen", "百炼", "通义")
OTHER_PROVIDERS = (
    "deepseek",
    "moonshot",
    "zhipu",
    "bigmodel",
    "openai",
    "anthropic",
    "claude",
    "gemini",
    "google",
    "groq",
    "together",
    "openrouter",
    "siliconflow",
    "volcengine",
    "ark",
    "minimax",
    "mistral",
    "cohere",
)
NON_DASHSCOPE_PREFIXES = (
    "sk-ant-",
    "sk-proj-",
    "sk-live-",
    "sk-test-",
    "sk-svcacct-",
    "sk-admin-",
    "sk-rev-",
    "sk-sess-",
    "sk-org-",
    "sk-pt-",
    "sk-lt-",
    "sk-sb-",
)
PLACEHOLDER_RE = re.compile(
    r"(xxxx|your|here|replace|placeholder|example|dummy|todo|changeme|change_me|"
    r"insert|none|null|secret|api[_-]?key|token|dashscope|qwen|bailian|aliyun|"
    r"test|demo|sample|fake|mock|foobar|abcdefgh|1234567890)",
    re.I,
)


@dataclass
class Extracted:
    key: str
    kind: str
    confidence: float
    var: str | None
    context: str
    score: float

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "kind": self.kind,
            "confidence": self.confidence,
            "var": self.var,
            "context": self.context,
            "score": self.score,
        }


def _valid_body(raw: str, kind: str) -> tuple[bool, str | None]:
    if kind == "openrouter":
        body = raw.split("sk-or-", 1)[-1]
        if len(body) >= 20 and re.fullmatch(r"[A-Za-z0-9_\-]{20,120}", body) and not PLACEHOLDER_RE.search(body):
            return True, "or"
        return False, "shape"
    if kind == "plan":
        body = raw[len("sk-sp-") :]
    else:
        body = raw[3:]
    if len(body) < 16:
        return False, "short"
    if PLACEHOLDER_RE.search(body):
        return False, "placeholder"
    if len(set(body.lower())) < 6:
        return False, "low-entropy"
    if kind == "standard":
        if re.fullmatch(r"[0-9a-f]{32}", body):
            return True, "hex32"
        if re.fullmatch(r"[0-9a-f]{40,64}", body):
            return True, "hex-long"
        if re.fullmatch(r"[A-Za-z0-9]{24,64}", body):
            return True, "alnum"
        return False, "shape"
    if re.fullmatch(r"[A-Za-z0-9_\-]{16,120}", body):
        return True, "plan"
    return False, "shape"


def _line_context(text: str, start: int, end: int, radius: int = 2) -> tuple[str, str, str]:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end]
    # surrounding window
    before_lines = text[:line_start].splitlines()[-radius:]
    after_lines = text[line_end + 1 :].splitlines()[:radius]
    window = "\n".join([*before_lines, line, *after_lines])
    prefix = text[line_start:start]
    m = VAR_RE.search(prefix)
    var = m.group(1) if m else None
    return line, window, var or ""


def extract_from_text(text: str, path: str = "", _allow_decode: bool = True) -> list[Extracted]:
    if not text:
        return []
    low_file = text.lower()
    file_has_dashscope = any(h in low_file for h in DASHSCOPE_HINTS)
    file_has_ai = file_has_dashscope or any(
        h in low_file
        for h in (
            "moonshot", "kimi", "qwencloud", "bigmodel", "zhipu", "glm-",
            "one-api", "new-api", "litellm", "dify", "fastgpt", "lobechat",
            "nextchat", "open-webui", "ragflow", "maxkb", "mcp", "anthropic",
            "deepseek", "langfuse", "portkey", "helicone", "openrouter",
            "siliconflow", "novita", "deepinfra", "together", "fireworks",
        )
    )
    out: list[Extracted] = []
    seen: set[str] = set()

    for m in KEY_RE.finditer(text):
        raw = "sk-" + (("sp-" if m.group(1) else "") + m.group(2))
        raw = raw.rstrip("-_.,;:)]}\"'")
        if raw in seen:
            continue
        if raw.startswith("sk-or-"):
            kind = "openrouter"
        else:
            kind = "plan" if m.group(1) else "standard"
        if kind == "standard" and raw.startswith(NON_DASHSCOPE_PREFIXES):
            continue
        ok, shape = _valid_body(raw, kind)
        if not ok:
            continue

        line, window, var = _line_context(text, m.start(), m.end())
        low_line = line.lower()
        low_window = window.lower()
        low_var = (var or "").lower()
        context = " ".join(window.split())[:400]

        score = 0.0
        moonshot_var = bool(re.search(r"moonshot|kimi", low_var))
        moonshot_ctx = any(h in low_window for h in ("moonshot", "kimi", "platform.kimi", "api.moonshot"))
        zhipu_var = bool(re.search(r"bigmodel|zhipu|glm_api|zai", low_var))
        if re.search(r"dashscope|bailian|qwen|tongyi|alibaba", low_var):
            score += 0.62
        if any(h in low_window for h in ("dashscope", "aliyun", "bailian", "tongyi")):
            score += 0.28
        if file_has_dashscope:
            score += 0.08
        if moonshot_var:
            score += 0.7
        elif moonshot_ctx:
            score += 0.35
        if zhipu_var:
            score += 0.6
        if kind == "openrouter":
            score += 0.5
        if re.search(r"openrouter|siliconflow|novita|deepinfra|one-api|new-api|litellm|portkey", low_var + " " + low_window):
            score += 0.3
        if kind == "plan":
            score += 0.08
        if shape == "hex-long":
            score += 0.05

        var_is_other = any(p in low_var for p in OTHER_PROVIDERS) and not moonshot_var and not zhipu_var and kind != "openrouter"
        line_has_dashscope = any(h in low_line for h in DASHSCOPE_HINTS)
        window_has_dashscope = any(h in low_window for h in DASHSCOPE_HINTS)
        if var_is_other and not line_has_dashscope and not window_has_dashscope and not moonshot_ctx:
            score -= 0.8
        if "deepseek" in low_window and not line_has_dashscope and not window_has_dashscope and not moonshot_ctx:
            score -= 0.25

        # A generic key inside a DashScope-heavy file (base_url + DASHSCOPE var)
        # is still worth validating; the validator is the final arbiter.
        generic_var = (var or "").upper() in {
            "API_KEY",
            "APIKEY",
            "KEY",
            "TOKEN",
            "OPENAI_API_KEY",
            "LLM_API_KEY",
            "MODEL_API_KEY",
            "ACCESS_KEY",
        }
        if generic_var and file_has_ai:
            score += 0.27

        threshold = 0.5
        if kind == "plan":
            threshold = 0.45
        if kind == "openrouter":
            threshold = 0.3
        if shape == "hex-long":
            threshold = 0.75
        if shape == "alnum":
            threshold = 0.6
        # Exact DashScope-shaped secrets are worth validating even with weak
        # context: many real keys sit in generic API_KEY= slots.  The validator
        # is the final arbiter (401 on every provider => dead).  Never override
        # an explicit other-provider variable (DEEPSEEK_API_KEY=...).
        if shape == "hex32":
            threshold = 0.3
            if not var_is_other and score < 0.3:
                score = 0.3
        if score < threshold:
            continue

        seen.add(raw)
        out.append(
            Extracted(
                key=raw,
                kind=kind,
                confidence=round(min(1.0, max(0.05, score)), 3),
                var=var or None,
                context=context,
                score=score,
            )
        )

    # Zhipu / BigModel / Z.ai keys: {32-hex-id}.{secret}
    for m in ZHIPU_RE.finditer(text):
        raw = m.group(1)
        if raw in seen:
            continue
        secret = raw.split(".", 1)[1]
        if PLACEHOLDER_RE.search(secret) or len(set(secret.lower())) < 6:
            continue
        line, window, var = _line_context(text, m.start(), m.end())
        low_var = (var or "").lower()
        low_window = window.lower()
        if not (
            re.search(r"bigmodel|zhipu|glm|zai", low_var)
            or any(h in low_window for h in ("bigmodel", "zhipu", "z.ai", "glm"))
        ):
            continue
        seen.add(raw)
        out.append(
            Extracted(
                key=raw,
                kind="zhipu",
                confidence=0.9,
                var=var or None,
                context=" ".join(window.split())[:400],
                score=0.9,
            )
        )

    # Alibaba Cloud AccessKey pairs: LTAI… + AccessKeySecret.  These can be used
    # with ModelStudio OpenAPI CreateApiKey to mint fresh DashScope keys.
    for m in LTAI_RE.finditer(text):
        ak = m.group(0)
        line, window, var = _line_context(text, m.start(), m.end(), radius=4)
        sm = AK_SECRET_RE.search(window)
        if not sm:
            continue
        secret = sm.group(2)
        if PLACEHOLDER_RE.search(secret) or len(set(secret)) < 8:
            continue
        combined = f"{ak}:{secret}"
        if combined in seen:
            continue
        seen.add(combined)
        out.append(
            Extracted(
                key=combined,
                kind="aliyun_ak",
                confidence=0.95,
                var="AccessKeyId",
                context=" ".join(window.split())[:400],
                score=0.95,
            )
        )

    # Decoded / normalised variants (base64, hex, Basic, concatenation, escapes).
    if _allow_decode:
        for variant in _decode_variants(text):
            for ex in extract_from_text(variant, path, _allow_decode=False):
                if ex.key not in seen:
                    seen.add(ex.key)
                    out.append(ex)
    return out


URL_RE = re.compile(r"https?://[A-Za-z0-9._\-]+(?:\:[0-9]+)?(?:/[A-Za-z0-9._\-/%{}]*)?")
GATEWAY_HINTS = (
    "/v1", "/compatible-mode", "/api/paas", "/api/coding", "/api/v1", "/openai",
    "/anthropic", "maas.", "dashscope", "moonshot", "bigmodel", "z.ai",
    "openrouter", "siliconflow", "novita", "deepinfra", "together", "fireworks",
    "groq", "perplexity", "x.ai", "mistral", "cohere", "one-api", "new-api",
    "litellm", "portkey", "helicone", "braintrust", "langfuse", "azure",
    "cognitiveservices", "qwencloud", "aliyuncs",
)


def _normalise_endpoint(url: str) -> str | None:
    u = url.rstrip("/").rstrip(".,;:)\"'")
    low = u.lower()
    if not any(h in low for h in GATEWAY_HINTS):
        return None
    for suffix in ("/chat/completions", "/messages", "/responses", "/completions", "/embeddings"):
        if low.endswith(suffix):
            u = u[: -len(suffix)]
            break
    return u


def extract_pairs(text: str, path: str = "") -> list[dict]:
    """Find (base_url, api_key) pairs in leaked gateway/proxy configs.

    These are high-value: a one-api/new-api/LiteLLM/custom proxy key often has
    real balance and routes to DashScope/Qwen/Kimi/GLM upstreams.
    """
    if not text or len(text) > 300_000:
        return []
    lines = text.splitlines()
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for i, line in enumerate(lines):
        for um in URL_RE.finditer(line):
            ep = _normalise_endpoint(um.group(0))
            if not ep:
                continue
            window = "\n".join(lines[max(0, i - 4) : i + 5])
            for ex in extract_from_text(window, path, _allow_decode=False):
                k = (ep, ex.key)
                if k in seen:
                    continue
                seen.add(k)
                out.append(
                    {
                        "endpoint": ep,
                        "key": ex.key,
                        "kind": "gateway",
                        "confidence": max(0.6, ex.confidence),
                        "context": " ".join(window.split())[:400],
                    }
                )
    return out


def extract_from_patch(patch: str) -> list[Extracted]:
    """Extract keys from the added lines of a unified diff only."""
    if not patch:
        return []
    added: list[str] = []
    for line in patch.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
    if not added:
        return []
    return extract_from_text("\n".join(added))


def extract_from_json_like(obj, path: str = "") -> list[Extracted]:
    """Walk a decoded JSON object and join string values for extraction."""
    parts: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str):
                parts.append(f"{k}={v}")
            else:
                parts.extend(e.key for e in extract_from_json_like(v, path))
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, str):
                parts.append(v)
            else:
                parts.extend(e.key for e in extract_from_json_like(v, path))
    return extract_from_text("\n".join(parts), path)

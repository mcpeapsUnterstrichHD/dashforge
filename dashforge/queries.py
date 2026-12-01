"""Query corpus and adaptive sharding.

GitHub code search caps every query at ~1000 results (10 pages).  We start with
high-yield phrases, then recursively split any query that saturates the cap by
language / path / filename so that the long tail is still reachable.

Priority is critical: real `.env` / config files contain 10-100x more real keys
than READMEs, so they are always processed before broad phrases.
"""
from __future__ import annotations

# (query, priority) – priority controls backfill order.
BASE_CODE_QUERIES: list[tuple[str, int]] = [
    # --- explicit assignments (highest precision) ---------------------------
    ('"DASHSCOPE_API_KEY=sk-" -filename:example -filename:readme -filename:sample -filename:template', 700),
    ('"DASHSCOPE_API_KEY = sk-" -filename:example -filename:readme -filename:sample -filename:template', 695),
    ('"DASHSCOPE_API_KEY":"sk-" -filename:example -filename:readme', 690),
    ('"DASHSCOPE_API_KEY": "sk-" -filename:example -filename:readme', 689),
    ('"dashscope_api_key=sk-" -filename:example -filename:readme -filename:sample -filename:template', 685),
    ('"dashscope_api_key = sk-" -filename:example -filename:readme', 684),
    # --- highest density: real (non-example) env files ----------------------
    ('"dashscope-intl" "sk-" -filename:example -filename:readme -filename:docs', 650),
    ('"dashscope-intl" "DASHSCOPE_API_KEY" -filename:example -filename:readme', 645),
    ('"ap-southeast-1" "DASHSCOPE_API_KEY" -filename:example -filename:readme', 640),
    ('"dashscope-intl.aliyuncs.com/compatible-mode/v1" "sk-" -filename:example', 635),
    ('"modelstudio.console.alibabacloud.com/ap-southeast-1" "sk-"', 630),
    ('"DASHSCOPE_API_KEY" filename:.env -filename:example -filename:sample -filename:template -filename:readme', 600),
    ('"dashscope" "sk-" filename:.env -filename:example -filename:sample -filename:template -filename:readme', 590),
    ('"DASHSCOPE_API_KEY" "sk-" -filename:example -filename:readme -path:docs -path:test', 550),
    ('"DASHSCOPE_API_KEY" -filename:example -filename:readme', 520),
    ('"OPENAI_API_KEY" "dashscope.aliyuncs.com" -filename:example -filename:readme', 515),
    ('"OPENAI_API_KEY" "dashscope-intl.aliyuncs.com" -filename:example -filename:readme', 514),
    # --- highest density: real .env / config files -------------------------
    ('"DASHSCOPE_API_KEY" filename:.env', 500),
    ('"DASHSCOPE_API_KEY" filename:.env.example', 495),
    ('"DASHSCOPE_API_KEY" filename:.env_template', 494),
    ('"DASHSCOPE_API_KEY" filename:.env.sample', 493),
    ('"DASHSCOPE_API_KEY" filename:.env.local', 492),
    ('"DASHSCOPE_API_KEY" filename:.env.dev', 491),
    ('"DASHSCOPE_API_KEY" filename:.env.deploy', 490),
    ('"DASHSCOPE_API_KEY" filename:example.env', 489),
    ('"DASHSCOPE_API_KEY" filename:config', 480),
    ('"DASHSCOPE_API_KEY" filename:settings', 479),
    ('"DASHSCOPE_API_KEY" filename:credentials', 478),
    ('"DASHSCOPE_API_KEY" filename:secrets', 477),
    ('"DASHSCOPE_API_KEY" path:config', 470),
    ('"DASHSCOPE_API_KEY" path:settings', 469),
    ('"DASHSCOPE_API_KEY" path:src', 468),
    ('"DASHSCOPE_API_KEY" path:app', 467),
    ('"DASHSCOPE_API_KEY" extension:env', 466),
    ('"DASHSCOPE_API_KEY" language:jupyter-notebook', 465),
    ('"dashscope" "sk-" language:jupyter-notebook', 464),
    ('"DASHSCOPE_API_KEY" path:notebooks', 463),
    ('"dashscope" "sk-" filename:.env', 460),
    ('"dashscope" "sk-" filename:config', 459),
    ('"dashscope" "sk-" path:config', 458),
    ('"sk-" "DASHSCOPE" filename:.env', 457),
    # --- files that use the strict flagships -------------------------------
    ('"qwen4-max" "sk-"', 300),
    ('"kimi-k3.1" "sk-"', 299),
    ('"glm-5.3" "sk-"', 298),
    ('"kimi-k3.1-pro" "sk-"', 297),
    ('"qwen4-max" dashscope', 296),
    ('"kimi-k3.1" dashscope', 295),
    ('"glm-5.3" dashscope', 294),
    ('"qwen4-max" "DASHSCOPE_API_KEY"', 293),
    ('"kimi-k3.1" "DASHSCOPE_API_KEY"', 292),
    ('"glm-5.3" "DASHSCOPE_API_KEY"', 291),
    # --- broad phrases ------------------------------------------------------
    ('"DASHSCOPE_API_KEY" "sk-"', 200),
    ('"dashscope_api_key" "sk-"', 199),
    ('"DASHSCOPE_API_KEY=sk-"', 198),
    ('"DASHSCOPE_API_KEY = sk-"', 197),
    ('"DASHSCOPE_API_KEY: sk-"', 196),
    ('"DASHSCOPE_API_KEY"', 195),
    ('"dashscope" "sk-"', 194),
    ('"dashscope.aliyuncs.com" "sk-"', 193),
    ('"dashscope-intl.aliyuncs.com" "sk-"', 192),
    ('"bailian" "sk-"', 191),
    ('"QWEN_API_KEY" "sk-"', 190),
    ('"ALIBABA_API_KEY" "sk-"', 189),
    ('"DASHSCOPE_BASE_URL" "sk-"', 188),
    ('"sk-sp-" dashscope', 187),
    ('"sk-sp-"', 186),
    ('"coding-intl.dashscope.aliyuncs.com"', 185),
    ('"coding.dashscope.aliyuncs.com"', 184),
    ('"token-plan.ap-southeast-1.maas.aliyuncs.com"', 183),
    ('"dashscope" "api_key" "sk-"', 179),
    ('"dashscope" "apikey" "sk-"', 178),
    ('"openai_api_key" "sk-" "dashscope"', 168),
    ('"OPENAI_BASE_URL" "dashscope" "sk-"', 167),
    ('"Qwen" "sk-" "compatible-mode"', 166),
    ('"sk-" "bailian.console.aliyun.com"', 165),
    ('"sk-" "dashscope.console.aliyun.com"', 164),
    ('"百炼" "sk-"', 160),
    ('"通义千问" "sk-"', 159),
    # --- international / plan ----------------------------------------------
    ('"dashscope-intl.aliyuncs.com"', 120),
    ('"dashscope-intl" "API_KEY"', 119),
    ('"dashscope-intl" "sk-"', 118),
    ('"modelstudio.console.alibabacloud.com" "sk-"', 117),
    ('"Alibaba Cloud Model Studio" "sk-"', 116),
    ('"ap-southeast-1" "dashscope" "sk-"', 115),
    ('"dashscope-us.aliyuncs.com" "sk-"', 114),
    ('"token-plan" "sk-sp-"', 113),
    ('"coding plan" dashscope "sk-sp-"', 112),
    ('"sk-sp-" "kimi"', 111),
]

# Freshness polling uses only the highest-yield queries, page 1, sorted by index time.
POLL_CODE_QUERIES: list[str] = [
    '"DASHSCOPE_API_KEY=sk-" -filename:example -filename:readme -filename:sample -filename:template',
    '"DASHSCOPE_API_KEY" filename:.env -filename:example -filename:sample -filename:template -filename:readme',
    '"dashscope-intl" "sk-" -filename:example -filename:readme -filename:docs',
    '"DASHSCOPE_API_KEY" filename:.env',
    '"DASHSCOPE_API_KEY" "sk-"',
    '"dashscope_api_key" "sk-"',
    '"dashscope" "sk-"',
    '"DASHSCOPE_API_KEY=sk-"',
    '"sk-sp-" dashscope',
    '"dashscope.aliyuncs.com" "sk-"',
    '"qwen4-max" "sk-"',
    '"kimi-k3.1" "sk-"',
    '"glm-5.3" "sk-"',
]

LANG_PARTITIONS = [
    "python",
    "jupyter-notebook",
    "javascript",
    "typescript",
    "java",
    "go",
    "php",
    "ruby",
    "csharp",
    "shell",
    "yaml",
    "json",
    "dockerfile",
    "markdown",
    "html",
    "vue",
    "kotlin",
    "swift",
    "rust",
    "cpp",
    "c",
    "r",
    "lua",
    "powershell",
    "sql",
    "dart",
    "scala",
    "elixir",
    "haskell",
    "objective-c",
]

PATH_PARTITIONS = [
    "config",
    "src",
    "app",
    "scripts",
    "notebooks",
    "notebook",
    "docs",
    "examples",
    "example",
    "test",
    "tests",
    "backend",
    "frontend",
    "deploy",
    "docker",
    "settings",
    "api",
    "server",
    "client",
    "data",
    "utils",
    "demo",
    "sample",
    "tutorial",
    "agents",
    "llm",
    "rag",
    "workflow",
    "services",
    "env",
]

FILENAME_PARTITIONS = [
    ".env",
    ".env.example",
    ".env.local",
    ".env.production",
    ".env.docker",
    ".env.dev",
    ".env.template",
    ".env.sample",
    "example.env",
    "config.yaml",
    "config.yml",
    "config.json",
    "settings.py",
    "application.yml",
    "application.yaml",
    "docker-compose.yml",
    "README.md",
    "requirements.txt",
    "pyproject.toml",
    "package.json",
]

# Commit search only scans commit messages, but people do paste keys in messages.
COMMIT_KEYWORDS = [
    "DASHSCOPE_API_KEY",
    "dashscope api key",
    "dashscope key",
    "sk-sp-",
    "bailian key",
    "qwen4-max",
    "kimi-k3.1",
    "glm-5.3",
]

ISSUE_KEYWORDS = [
    "DASHSCOPE_API_KEY",
    "dashscope api key",
    "dashscope sk-",
    "sk-sp-",
    "qwen4-max",
    "kimi-k3.1",
    "glm-5.3",
]

# Repository search is not capped at 1000 and supports pushed: dates.
REPO_SEARCH_QUERIES = [
    "dashscope pushed:>2026-09-01",
    "qwen4-max pushed:>2026-09-01",
    "qwen dashscope pushed:>2026-09-01",
    "bailian pushed:>2026-09-01",
    "kimi-k3.1 pushed:>2026-09-01",
    "glm-5.3 pushed:>2026-09-01",
    "model-studio qwen pushed:>2026-09-01",
    "dashscope-intl pushed:>2026-09-01",
]


def seed_queries() -> list[tuple[str, str, int, int, str | None]]:
    """(q, kind, priority, depth, parent).

    Density boost: real non-example .env files are worth ~10x a generic code hit,
    so they are pulled ahead of everything else.
    """
    out: list[tuple[str, str, int, int, str | None]] = []
    for q, prio in BASE_CODE_QUERIES:
        low = q.lower()
        if "filename:.env" in low and "-filename:example" in low:
            prio += 600
        elif "filename:.env" in low and "example" not in low:
            prio += 500
        elif "filename:.env" in low:
            prio += 300
        elif "path:config" in low or "filename:config" in low or "path:settings" in low:
            prio += 200
        elif "dashscope-intl" in low or "ap-southeast-1" in low:
            prio += 150
        elif "-filename:example -filename:readme -filename:sample" in low:
            prio += 80
        out.append((q, "code", prio, 0, None))
    return out


def shard_query(q: str, priority: int, total: int) -> list[tuple[str, str, int, int, str]]:
    """Create child queries for a saturated query (max 1000 reachable results)."""
    children: list[tuple[str, str, int, int, str]] = []
    if total <= 1000:
        return children
    # If the query already has a partition qualifier, do not split further.
    if " language:" in q or " path:" in q:
        return children
    child_priority = max(10, priority - 40)
    for lang in LANG_PARTITIONS:
        children.append((f"{q} language:{lang}", "code", child_priority, 1, q))
    for path in PATH_PARTITIONS:
        children.append((f"{q} path:{path}", "code", child_priority, 1, q))
    for name in FILENAME_PARTITIONS:
        children.append((f"{q} filename:{name}", "code", child_priority, 1, q))
    return children

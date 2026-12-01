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
    # --- broadest high-density: any sk- in real .env files ------------------
    ('"sk-" filename:.env -filename:example -filename:sample -filename:template -filename:readme', 1500),
    ('"MOONSHOT_API_KEY" filename:.env -filename:example -filename:sample -filename:template', 1450),
    ('"KIMI_API_KEY" filename:.env -filename:example -filename:sample -filename:template', 1448),
    ('"ZHIPU_API_KEY" filename:.env -filename:example -filename:sample -filename:template', 1446),
    ('"BIGMODEL_API_KEY" filename:.env -filename:example -filename:sample -filename:template', 1444),
    ('"GLM_API_KEY" filename:.env -filename:example -filename:sample -filename:template', 1442),
    ('"MOONSHOT_API_KEY" "sk-" -filename:example -filename:readme -path:docs', 1440),
    ('"ZHIPU_API_KEY" -filename:example -filename:readme -path:docs', 1438),
    ('"BIGMODEL_API_KEY" -filename:example -filename:readme -path:docs', 1436),
    # --- fork-only corpus (code search normally de-prioritises/omits forks) --
    ('"DASHSCOPE_API_KEY" filename:.env fork:true -filename:example -filename:sample -filename:template', 480),
    ('"dashscope" "sk-" filename:.env fork:true -filename:example -filename:sample -filename:template', 475),
    ('"DASHSCOPE_API_KEY" "sk-" fork:true -filename:example -filename:readme', 450),
    ('"DASHSCOPE_API_KEY=sk-" fork:true -filename:example -filename:readme', 445),
    # --- 2026 hotspots: MCP / agent configs (GitGuardian: 2.1k valid) -------
    ('"DASHSCOPE_API_KEY" filename:mcp.json', 1400),
    ('"DASHSCOPE_API_KEY" filename:claude_desktop_config.json', 1398),
    ('"DASHSCOPE_API_KEY" filename:.claude.json', 1396),
    ('"DASHSCOPE_API_KEY" path:.claude', 1394),
    ('"DASHSCOPE_API_KEY" path:.codex', 1392),
    ('"DASHSCOPE_API_KEY" path:.qwen', 1390),
    ('"DASHSCOPE_API_KEY" filename:auth.json', 1388),
    ('"DASHSCOPE_API_KEY" filename:opencode.json', 1386),
    ('"sk-" filename:mcp.json', 1384),
    ('"sk-" filename:claude_desktop_config.json', 1382),
    ('"sk-" filename:.claude.json', 1380),
    ('"sk-" path:.claude', 1378),
    ('"sk-" filename:auth.json', 1376),
    ('"sk-" filename:opencode.json', 1374),
    ('"MOONSHOT_API_KEY" filename:mcp.json', 1372),
    # --- LLM gateways / infra (leak 5x faster than providers) ---------------
    ('"sk-" "one-api"', 1360),
    ('"sk-" "new-api"', 1358),
    ('"sk-" filename:litellm_config.yaml', 1356),
    ('"DASHSCOPE_API_KEY" path:dify', 1354),
    ('"DASHSCOPE_API_KEY" path:fastgpt', 1352),
    ('"sk-" "lobechat"', 1350),
    ('"sk-" "nextchat"', 1348),
    ('"sk-" "open-webui"', 1346),
    ('"DASHSCOPE_API_KEY" filename:config.yaml', 1344),
    # --- Streamlit / notebooks / demos --------------------------------------
    ('"DASHSCOPE_API_KEY" filename:secrets.toml', 1340),
    ('"sk-" filename:secrets.toml', 1338),
    ('"MOONSHOT_API_KEY" filename:secrets.toml', 1336),
    ('"DASHSCOPE_API_KEY" extension:ipynb', 1334),
    ('"sk-" "dashscope" extension:ipynb', 1332),
    # --- CI/CD, Docker, IaC --------------------------------------------------
    ('"DASHSCOPE_API_KEY" path:.github/workflows', 1320),
    ('"DASHSCOPE_API_KEY" filename:docker-compose.yml', 1318),
    ('"DASHSCOPE_API_KEY" filename:Dockerfile', 1316),
    ('"sk-" filename:terraform.tfvars', 1314),
    ('"sk-" extension:tfstate', 1312),
    ('"DASHSCOPE_API_KEY" filename:values.yaml', 1310),
    # --- backups / key dumps -------------------------------------------------
    ('"DASHSCOPE_API_KEY" filename:.env.bak', 1300),
    ('"DASHSCOPE_API_KEY" filename:.env.old', 1298),
    ('"sk-" filename:keys.txt', 1296),
    ('"sk-" filename:api_keys.txt', 1294),
    # --- mobile / frontend / java -------------------------------------------
    ('"DASHSCOPE_API_KEY" filename:local.properties', 1290),
    ('"DASHSCOPE_API_KEY" filename:gradle.properties', 1288),
    ('"DASHSCOPE_API_KEY" filename:appsettings.json', 1286),
    ('"DASHSCOPE_API_KEY" filename:.env.production', 1284),
    ('"sk-" filename:.env.production', 1282),
    ('"sk-" filename:.env.local', 1280),
    ('"DASHSCOPE_API_KEY" filename:application.yml', 1278),
    ('"DASHSCOPE_API_KEY" filename:application.properties', 1276),
    # --- Moonshot / Kimi native keys ---------------------------------------
    ('"MOONSHOT_API_KEY" "sk-" -filename:example -filename:readme', 1320),
    ('"KIMI_API_KEY" "sk-" -filename:example -filename:readme', 1315),
    ('"api.moonshot" "sk-" -filename:example -filename:readme -path:docs', 1310),
    ('"MOONSHOT_API_KEY=sk-" -filename:example -filename:readme', 1305),
    ('"platform.kimi" "sk-" -filename:example -filename:readme', 1302),
    # --- QwenCloud (new Singapore free-quota platform) ----------------------
    ('"qwencloudapi.com" "sk-" -filename:example -filename:readme -filename:docs', 1300),
    ('"qwencloudapi.com" "DASHSCOPE_API_KEY" -filename:example -filename:readme', 1290),
    ('"qwencloudapi.com" filename:.env', 1280),
    ('"maas.qwencloudapi.com" "sk-" -filename:example -filename:readme', 1270),
    ('"qwencloud" "DASHSCOPE_API_KEY" -filename:example -filename:readme', 1260),
    ('"qwencloud" "sk-" -filename:example -filename:readme', 1250),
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
    '"sk-" filename:.env -filename:example -filename:sample -filename:template -filename:readme',
    '"DASHSCOPE_API_KEY" filename:.env -filename:example -filename:sample -filename:template -filename:readme',
    '"DASHSCOPE_API_KEY=sk-" -filename:example -filename:readme -filename:sample -filename:template',
    '"DASHSCOPE_API_KEY" "sk-"',
    '"dashscope_api_key" "sk-"',
    '"dashscope" "sk-"',
    '"sk-sp-" dashscope',
    '"dashscope.aliyuncs.com" "sk-"',
    '"dashscope-intl" "sk-" -filename:example -filename:readme -filename:docs',
    '"qwencloudapi.com" "sk-" -filename:example -filename:readme -filename:docs',
    '"qwen4-max" "sk-"',
    '"kimi-k3.1" "sk-"',
    '"glm-5.3" "sk-"',
    '"MOONSHOT_API_KEY" filename:.env -filename:example -filename:sample -filename:template',
    '"KIMI_API_KEY" filename:.env -filename:example -filename:sample -filename:template',
    '"MOONSHOT_API_KEY" "sk-" -filename:example -filename:readme -path:docs',
    '"api.moonshot" "sk-" -filename:example -filename:readme -path:docs',
    '"ZHIPU_API_KEY" filename:.env -filename:example -filename:sample -filename:template',
    '"BIGMODEL_API_KEY" filename:.env -filename:example -filename:sample -filename:template',
    '"DASHSCOPE_API_KEY" filename:mcp.json',
    '"sk-" filename:mcp.json',
    '"sk-" filename:claude_desktop_config.json',
    '"DASHSCOPE_API_KEY" filename:.claude.json',
    '"sk-" filename:auth.json',
    '"DASHSCOPE_API_KEY" filename:secrets.toml',
    '"sk-" filename:secrets.toml',
    '"DASHSCOPE_API_KEY" extension:ipynb',
    '"sk-" filename:.env.production',
    '"sk-" filename:.env.local',
    '"DASHSCOPE_API_KEY" filename:application.yml',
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
    "config", "src", "app", "scripts", "notebooks", "notebook", "docs",
    "examples", "example", "test", "tests", "backend", "frontend", "deploy",
    "docker", "settings", "api", "server", "client", "data", "utils", "demo",
    "sample", "tutorial", "agents", "llm", "rag", "workflow", "services",
    "env", "prod", "production", "staging", "dev", "development", "secret",
    "secrets", "credentials", "k8s", "kubernetes", "helm", "terraform",
    "ansible", "ci", ".github", ".claude", ".cursor", ".qwen", ".codex",
    "mcp", "gateway", "proxy", "chat", "bot", "ai", "model", "models",
]

FILENAME_PARTITIONS = [
    ".env", ".env.example", ".env.local", ".env.production", ".env.docker",
    ".env.dev", ".env.template", ".env.sample", ".env.bak", ".env.old",
    "example.env", "config.yaml", "config.yml", "config.json", "config.toml",
    "config.ini", "config.py", "settings.py", "settings.json", "settings.yaml",
    "application.yml", "application.yaml", "application.properties",
    "appsettings.json", "docker-compose.yml", "Dockerfile", "README.md",
    "requirements.txt", "pyproject.toml", "package.json", "main.py", "app.py",
    "secrets.toml", "mcp.json", "auth.json", ".claude.json", "opencode.json",
    "claude_desktop_config.json", "values.yaml", "terraform.tfvars",
    "local.properties", "gradle.properties", "wp-config.php", "config.php",
    "keys.txt", "api_keys.txt", "credentials.json", "serviceAccountKey.json",
    ".npmrc", ".pypirc", ".netrc", ".git-credentials", "Rocket.toml",
    "next.config.js", "nuxt.config.ts", "vite.config.ts", "config.js",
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
REPO_SEARCH_KEYWORDS = [
    # Alibaba / Qwen / DashScope
    "dashscope", "qwen", "qwen4", "qwen-max", "qwen-plus", "qwen-flash", "qwen-vl",
    "qwen-code", "qwen-agent", "bailian", "tongyi", "alibaba", "aliyun", "modelstudio",
    "model-studio", "modelscope", "dashscope-intl", "qwencloud", "qwen-api",
    "tongyi-qianwen", "qianwen", "cosyvoice", "funasr", "paraformer", "wan2.7",
    # Moonshot / Kimi / Zhipu
    "moonshot", "kimi", "kimi-k3", "kimi-code", "zhipu", "bigmodel", "glm", "glm-5",
    "z.ai", "zai-sdk", "glm-coding", "zhipuai",
    # LLM apps / agents / RAG
    "llm", "ai-agent", "agent", "agents", "rag", "retrieval", "langchain",
    "llamaindex", "autogen", "crewai", "metagpt", "agentscope", "semantic-kernel",
    "haystack", "dspy", "promptflow", "flowise", "langflow",
    # Chinese AI platforms / wrappers
    "dify", "fastgpt", "lobechat", "nextchat", "open-webui", "one-api", "new-api",
    "litellm", "ragflow", "maxkb", "bisheng", "chatbox", "cherry-studio",
    "chatgpt", "openai", "claude", "claude-code", "codex", "openclaw", "autoclaw",
    "qoder", "zcode", "cursor", "continue", "aider", "cline", "roo", "kilo",
    "windsurf", "codeium", "tabnine", "copilot", "mcp", "model-context-protocol",
    "mcp-server", "opencode", "aider-chat",
    # Infra / gateways / routers
    "openrouter", "siliconflow", "novita", "deepinfra", "together", "fireworks",
    "groq", "perplexity", "xai", "mistral", "cohere", "portkey", "helicone",
    "langfuse", "braintrust", "litellm-proxy", "api-gateway", "llm-gateway",
    "ai-gateway", "model-proxy", "llm-proxy", "openai-proxy", "claude-proxy",
    # ML / speech / vision / notebooks
    "huggingface", "gradio", "streamlit", "ollama", "vllm", "text-generation",
    "speech-to-text", "text-to-speech", "tts", "asr", "embedding", "vector",
    "faiss", "milvus", "chroma", "qdrant", "weaviate", "pinecone", "notebook",
    "jupyter", "colab", "kaggle", "deepseek", "minimax", "stepfun", "baichuan",
    "spark", "hunyuan", "ernie", "doubao", "volcengine", "ark",
]


def repo_search_queries() -> list[str]:
    from datetime import datetime, timedelta, timezone

    since = (datetime.now(timezone.utc) - timedelta(days=150)).strftime("%Y-%m-%d")
    out = []
    for kw in REPO_SEARCH_KEYWORDS:
        out.append(f"{kw} pushed:>{since}")
        out.append(f"topic:{kw} pushed:>{since}")
        out.append(f"{kw} in:readme pushed:>{since}")
    return out


REPO_SEARCH_QUERIES = repo_search_queries()


def generate_dorks() -> list[str]:
    """Combinatorial provider/var/file dorks for deep backfill (broad coverage)."""
    providers = [
        "DASHSCOPE", "QWEN", "BAILIAN", "ALIBABA", "ALIYUN", "TONGYI",
        "MOONSHOT", "KIMI", "ZHIPU", "BIGMODEL", "GLM", "QWENCLOUD",
    ]
    suffixes = ["_API_KEY", "_KEY", "API_KEY", "api_key", "apiKey", "_TOKEN", "_SECRET", "_ACCESS_KEY"]
    files = [
        ".env", ".env.local", ".env.production", ".env.development", ".env.docker",
        ".env.dev", ".env.deploy", ".env.test", ".env.staging", ".env.bak", ".env.old",
        "config.py", "settings.py", "constants.py", "conf.py", "config.yaml",
        "config.yml", "config.json", "config.toml", "config.ini", "config.cfg",
        "settings.yaml", "settings.yml", "settings.json", "settings.toml",
        "application.yml", "application.yaml", "application.properties",
        "application-dev.yml", "application-prod.yml", "bootstrap.yml",
        "appsettings.json", "secrets.toml", "mcp.json", "auth.json",
        ".claude.json", "claude_desktop_config.json", "opencode.json",
        "Dockerfile", "docker-compose.yml", "docker-compose.yaml",
        "local.properties", "gradle.properties", "Info.plist", "strings.xml",
        "wp-config.php", "config.php", "database.php", "Rocket.toml",
        "next.config.js", "nuxt.config.ts", "vite.config.ts", "config.js",
        "keys.txt", "api_keys.txt", "secrets.txt", "credentials.json",
        "serviceAccountKey.json", "values.yaml", "terraform.tfvars",
        ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    ]
    domains = [
        "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
        "maas.qwencloudapi.com", "api.moonshot.ai", "api.moonshot.cn",
        "open.bigmodel.cn", "api.z.ai", "bailian.console.aliyun.com",
        "dashscope.console.aliyun.com", "compatible-mode",
    ]
    models = ["qwen4-max", "qwen3.8-max", "qwen3.7-max", "kimi-k3.1-pro", "kimi-k3", "glm-5.3"]
    out: list[str] = []
    seen: set[str] = set()

    def add(q: str):
        if q not in seen:
            seen.add(q)
            out.append(q)

    for p in providers:
        for s in suffixes:
            v = f"{p}{s}"
            add(f'"{v}" "sk-" -filename:example -filename:readme')
            add(f'"{v}=sk-" -filename:example -filename:readme')
            add(f'"{v}: sk-" -filename:example -filename:readme')
            add(f'"{v} = sk-" -filename:example -filename:readme')
    for f in files:
        add(f'"sk-" filename:{f} -filename:example -filename:sample -filename:template')
    for d in domains:
        add(f'"sk-" "{d}" -filename:example -filename:readme')
        add(f'"Bearer sk-" "{d}"')
    for m in models:
        add(f'"sk-" "{m}" -filename:example -filename:readme')
        add(f'"{m}" "DASHSCOPE_API_KEY"')
    # encoded / wrapped secrets
    add('"c2st" "dashscope"')
    add('"c2st" "qwen"')
    add('"c2st" "moonshot"')
    add('"Basic" "dashscope" "sk-"')
    add('"!!binary" "dashscope"')
    add('"base64" "DASHSCOPE_API_KEY"')
    add('"atob" "sk-"')
    add('"b64decode" "sk-"')
    # Zhipu id.secret style
    for v in ("ZHIPU_API_KEY", "BIGMODEL_API_KEY", "GLM_API_KEY", "ZAI_API_KEY"):
        add(f'"{v}" -filename:example -filename:readme -path:docs')
    # leaked gateway / proxy configs (base_url + key pairs)
    add('"base_url" "sk-" "dashscope"')
    add('"BASE_URL" "sk-" "dashscope"')
    add('"api_base" "sk-" "dashscope"')
    add('"OPENAI_BASE_URL" "sk-" "dashscope"')
    add('"OPENAI_BASE_URL" "sk-" "qwen"')
    add('"one-api" "sk-"')
    add('"new-api" "sk-"')
    add('"litellm" "sk-" "qwen"')
    add('"channel" "sk-" "qwen"')
    add('"tokens" "sk-" "dashscope"')
    add('"sk-" "compatible-mode/v1" -filename:example -filename:readme')
    add('"sk-" "maas.qwencloudapi.com"')
    add('"sk-or-v1-" "qwen"')
    add('"sk-or-v1-" "kimi"')
    add('"sk-or-v1-" "glm"')
    # Alibaba / DashScope focused
    for v in ("DASHSCOPE_API_KEY", "DASHSCOPE_KEY", "QWEN_API_KEY", "BAILIAN_API_KEY",
              "ALIYUN_API_KEY", "TONGYI_API_KEY", "DASHSCOPE_ACCESS_KEY"):
        add(f'"{v}" "sk-" -filename:example -filename:readme')
    add('"dashscope.api_key" "sk-"')
    add('"dashscope" "api_key" "sk-" -filename:example -filename:readme')
    add('"X-DashScope-WorkSpace" "sk-"')
    add('"bailian" "apiKey" "sk-"')
    add('"modelscope" "dashscope" "sk-"')
    add('"sk-" "dashscope" "workspace"')
    add('"sk-" "百炼" -filename:example -filename:readme')
    add('"sk-" "通义" -filename:example -filename:readme')
    # Non-partner aggregators with current flagships (no GitHub auto-revoke)
    for v in ("SILICONFLOW_API_KEY", "SF_API_KEY", "NOVITA_API_KEY", "DEEPINFRA_API_KEY", "NOVITA_KEY", "DEEPINFRA_KEY"):
        add(f'"{v}" "sk-" -filename:example -filename:readme')
        add(f'"{v}=sk-" -filename:example -filename:readme')
    for d in ("api.siliconflow.cn", "siliconflow.cn", "novita.ai", "api.novita.ai", "deepinfra.com", "api.deepinfra.com"):
        add(f'"sk-" "{d}" -filename:example -filename:readme')
    add('"sk-" "SiliconFlow"')
    add('"sk-" "Novita"')
    add('"sk-" "DeepInfra"')
    # logs / dumps / exports that accidentally contain keys
    for f in ("debug.log", "error.log", "app.log", "nohup.out", "output.log",
              "dump.sql", "backup.sql", "data.sql", "channels.json", "tokens.json",
              "config.json", "backup.json", "export.csv", "data.csv", "keys.csv"):
        add(f'"sk-" filename:{f}')
    add('"sk-" extension:sql "dashscope"')
    add('"sk-" extension:ipynb "dashscope"')
    add('"sk-" extension:tfstate')
    add('"sk-" extension:log "dashscope"')
    # Students / courses / bootcamps / archived repos / devcontainers
    for kw in ("assignment", "homework", "lab", "course", "student", "final-project", "capstone", "bootcamp", "cs50", "internship"):
        add(f'"DASHSCOPE_API_KEY" "{kw}"')
        add(f'"sk-" "{kw}" "dashscope"')
    add('"DASHSCOPE_API_KEY" archived:true')
    add('"sk-" archived:true "dashscope"')
    add('"DASHSCOPE_API_KEY" filename:devcontainer.json')
    add('"sk-" path:.devcontainer')
    add('"sk-" path:.github/workflows')
    # Chat histories / agent transcripts / logs / terminal dumps
    for f in (
        ".aider.chat.history.md", "chat_history.json", "conversation.json",
        "history.json", "messages.json", "sessions.json", "transcript.md",
        "conversation.md", "chat.md", "chat.log", "debug.log", "error.log",
        "trace.log", "app.log", "server.log", "output.log", "access.log",
        "npm-debug.log", "yarn-error.log", "terminal.log", "session.log",
        "commands.txt", "history.txt", "console.log", "build.log",
    ):
        add(f'"sk-" filename:{f}')
        add(f'"DASHSCOPE_API_KEY" filename:{f}')
    for ext in ("log", "har", "cast", "txt", "md"):
        add(f'"sk-" extension:{ext} "dashscope"')
        add(f'"sk-" extension:{ext} "qwen"')
        add(f'"sk-" extension:{ext} "moonshot"')
    for p in (".aider", ".continue", ".cline", ".openclaw", ".cursor", ".windsurf", ".qwen", ".codex", ".claude"):
        add(f'"sk-" path:{p}')
        add(f'"DASHSCOPE_API_KEY" path:{p}')
    add('"sk-" "chatgpt.com/share"')
    add('"sk-" "claude.ai/share"')
    add('"sk-" "pastebin.com" "dashscope"')
    add('"sk-" "paste.ee"')
    add('"sk-" "dpaste"')
    add('"sk-" "rentry.co"')
    add('"sk-" "stackoverflow.com" "dashscope"')
    add('"sk-" "reddit.com" "dashscope"')
    add('"sk-" "notion.site" "dashscope"')
    # Shai-Hulud / infostealer exfil dumps (valid secrets at rest)
    add('"Sha1-Hulud: The Second Coming"')
    add('"shai-hulud" "sk-"')
    add('filename:environment.json "sk-"')
    add('filename:cloud.json "sk-"')
    add('filename:contents.json "sk-"')
    add('filename:truffleSecrets.json "sk-"')
    add('filename:actionsSecrets.json')
    add('"environment.json" "DASHSCOPE_API_KEY"')
    add('"environment.json" "MOONSHOT_API_KEY"')
    add('"environment.json" "QWEN"')
    add('"cloud.json" "LTAI"')
    # Alibaba Cloud AccessKey pairs (can mint fresh DashScope keys via OpenAPI)
    add('"LTAI" "AccessKeySecret"')
    add('"LTAI" "AccessKeyId"')
    add('"LTAI" "dashscope"')
    add('"LTAI" "aliyun"')
    add('"LTAI" filename:.env')
    add('"LTAI" filename:config.json')
    add('"LTAI" filename:credentials')
    add('"LTAI" extension:tfvars')
    add('"LTAI" path:.aliyun')
    add('"LTAI" path:.github')
    add('"ALIBABA_CLOUD_ACCESS_KEY_ID"')
    add('"ALIBABA_CLOUD_ACCESS_KEY_SECRET"')
    add('"ALIBABA_ACCESS_KEY_ID"')
    add('"ALIBABA_ACCESS_KEY_SECRET"')
    add('"ALICLOUD_ACCESS_KEY"')
    add('"ALICLOUD_SECRET_KEY"')
    add('"ALIYUN_ACCESSKEYID"')
    add('"ALIYUN_ACCESSKEYSECRET"')
    add('"accessKeyId" "accessKeySecret" "dashscope"')
    add('"aliyun" "accessKeyId" "accessKeySecret"')
    # key pools / aggregator repos
    add('"free" "DASHSCOPE_API_KEY"')
    add('"free" "qwen" "sk-"')
    add('"api key pool" "qwen"')
    add('"qwen keys" "sk-"')
    add('"moonshot keys" "sk-"')
    add('"glm keys"')
    add('"one-api" "free" "key"')
    return out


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
    existing = {q for q, _, _, _, _ in out}
    for q in generate_dorks():
        if q not in existing:
            existing.add(q)
            out.append((q, "code", 900, 0, None))
    return out


SIZE_PARTITIONS = ["<200", "200..500", "500..1000", "1000..2000", "2000..5000", ">5000"]


def shard_query(q: str, priority: int, total: int) -> list[tuple[str, str, int, int, str]]:
    """Create child queries for a saturated query (max 1000 reachable results).

    Each dimension is added only if not already present, so we never produce
    useless queries like ``filename:.env filename:.env``.
    """
    children: list[tuple[str, str, int, int, str]] = []
    if total <= 1000:
        return children
    child_priority = max(10, priority - 20)
    if " language:" not in q:
        for lang in LANG_PARTITIONS:
            children.append((f"{q} language:{lang}", "code", child_priority, 1, q))
    if " path:" not in q:
        for path in PATH_PARTITIONS:
            children.append((f"{q} path:{path}", "code", child_priority, 1, q))
    if " filename:" not in q:
        for name in FILENAME_PARTITIONS:
            children.append((f"{q} filename:{name}", "code", child_priority, 1, q))
    if " size:" not in q:
        for size in SIZE_PARTITIONS:
            children.append((f"{q} size:{size}", "code", child_priority, 1, q))
    return children

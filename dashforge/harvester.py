"""Harvest pipeline: backfill, freshness polling, commits and issues."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from typing import Iterable
from urllib.parse import quote, unquote

import httpx

from .config import Settings
from .db import Database
from .events import EventHarvester
from .extractor import Extracted, extract_from_patch, extract_from_text, extract_pairs
from .github_client import GitHubError, GitHubPool
from .queries import (
    COMMIT_KEYWORDS,
    ISSUE_KEYWORDS,
    POLL_CODE_QUERIES,
    REPO_SEARCH_QUERIES,
    seed_queries,
    shard_query,
)
from .util import chunked, iso, utcnow

log = logging.getLogger("dashforge.harvest")

SKIP_PATH_PARTS = (
    "node_modules/",
    "vendor/",
    "site-packages/",
    ".venv/",
    "venv/",
    "dist/",
    "build/",
    ".next/",
    ".nuxt/",
    "target/",
    "pods/",
    ".gradle/",
    "coverage/",
    "__pycache__/",
    ".git/",
    ".idea/",
    "third_party/",
    "third-party/",
)
CONFIG_EXTS = (".py", ".yaml", ".yml", ".json", ".toml", ".ini", ".conf", ".cfg", ".env", ".js", ".ts", ".go", ".java", ".php", ".rb", ".cs", ".properties", ".xml", ".plist")
CONFIG_NAMES = (
    "config", "settings", "credentials", "secret", "secrets", "application",
    "appsettings", "environment", "variables", "llm", "providers", "model",
    "constants", "conf", "apikey", "api_key", "keys",
)

# 2026 leak hotspots (GitGuardian State of Secrets Sprawl 2026, CSA/Apiiro,
# Truffle Security): MCP/agent configs, LLM gateways, Streamlit secrets,
# CI/CD, IaC state, API-client exports, notebooks, logs and backups.
MCP_AUTH_NAMES = {
    "mcp.json", "claude_desktop_config.json", "cline_mcp_settings.json",
    "settings.json", ".claude.json", "auth.json", "opencode.json",
    "openclaw.json", "config.json", "mcp_settings.json", "servers.json",
}
MCP_AUTH_PATHS = (
    ".claude/", ".codex/", ".qwen/", ".gemini/", ".continue/", ".cursor/",
    ".vscode/mcp", ".roo/", ".windsurf/", ".openclaw/", ".config/opencode/",
    ".config/github-copilot/", ".aider", ".codeium/", ".tabnine/",
)
BACKUP_NAMES = {
    "env.txt", "keys.txt", "api_keys.txt", "secrets.txt", "credentials.json",
    "serviceaccountkey.json", "google-credentials.json", "secrets.json",
    "apikey.txt", "api_key.txt", "token.txt", "tokens.txt",
}
CONFIG_FILE_NAMES = {
    "config.py", "settings.py", "constants.py", "conf.py", "config.yaml",
    "config.yml", "config.json", "config.toml", "config.ini", "config.cfg",
    "settings.yaml", "settings.yml", "settings.json", "settings.toml",
    "application.yml", "application.yaml", "application.properties",
    "bootstrap.yml", "bootstrap.yaml", "appsettings.json", "web.config",
    "wp-config.php", "config.php", "database.php", "local.properties",
    "gradle.properties", "info.plist", "strings.xml", "rocket.toml",
    "next.config.js", "nuxt.config.ts", "vite.config.ts", "config.js",
    "secrets.toml", "litellm_config.yaml", "config2.yaml",
}
CI_PATHS = (
    ".github/workflows/", ".gitlab-ci.yml", "jenkinsfile", "azure-pipelines.yml",
    ".travis.yml", ".circleci/", "bitbucket-pipelines.yml", ".drone.yml",
    "cloudbuild.yaml", ".woodpecker/",
)
IAC_NAMES = {
    "terraform.tfvars", "variables.tf", "values.yaml", "values-secret.yaml",
    "secret.yaml", "secrets.yaml", "vars.yml", "vault.yml",
}
API_CLIENT_SUFFIX = (
    ".postman_collection.json", ".postman_environment.json", ".bru", ".http", ".rest",
)


def _path_rank(low: str, name: str) -> int:
    if name == ".env":
        return 10 if "/" not in low else 11
    if name.startswith(".env") or name.endswith(".env"):
        if any(x in name for x in ("example", "sample", "template", "dist")):
            return 50
        if any(x in name for x in ("bak", "old", "save", "copy", "~", "backup")):
            return 16
        return 12
    if name == "secrets.toml" or ".streamlit/secrets.toml" in low:
        return 13
    if name in MCP_AUTH_NAMES and any(p in low for p in MCP_AUTH_PATHS):
        return 14
    if name in ("mcp.json", "claude_desktop_config.json", "cline_mcp_settings.json", ".claude.json", "auth.json", "opencode.json"):
        return 14
    if name in BACKUP_NAMES:
        return 16
    if name.endswith((".db", ".sqlite", ".sqlite3")):
        return 18
    if name in CONFIG_FILE_NAMES or name.startswith("application-") or name.startswith("appsettings."):
        return 20
    if name.startswith("docker-compose") or name.startswith("dockerfile") or "docker/.env" in low:
        return 22
    if any(p in low for p in CI_PATHS):
        return 24
    if name in IAC_NAMES or name.endswith(".tfvars") or name.endswith(".tfstate") or "group_vars/" in low:
        return 26
    if name.endswith(API_CLIENT_SUFFIX) or name.startswith("insomnia") or name.startswith("apidog") or name.startswith("apifox"):
        return 28
    if name.endswith(".ipynb"):
        return 30
    if any(n in name for n in CONFIG_NAMES) and name.endswith(CONFIG_EXTS):
        return 32
    if name in (
        ".aider.chat.history.md", "chat_history.json", "conversation.json",
        "history.json", "messages.json", "sessions.json", "transcript.md",
        "conversation.md", "chat.md", "commands.txt", "history.txt",
        "terminal.log", "session.log", "console.log", "build.log",
    ):
        return 36
    if name.endswith((".har", ".cast")):
        return 37
    if name.endswith(".gz"):
        return 42
    if name.endswith(".log") or name in ("nohup.out", ".bash_history", ".zsh_history", "npm-debug.log", "yarn-error.log"):
        return 40
    if name == "readme.md":
        return 60
    return 0


def repo_priority(query: str) -> int:
    q = (query or "").lower()
    if any(x in q for x in ("qwen4-max", "kimi-k3.1", "glm-5.3")):
        return 100
    if "dashscope-intl" in q or "ap-southeast-1" in q or "qwencloud" in q:
        return 100
    if "moonshot" in q or "kimi" in q:
        return 95
    if "filename:.env" in q or "path:config" in q or "path:settings" in q or "extension:env" in q:
        return 80
    if "mcp" in q or "claude" in q or "secrets.toml" in q or "one-api" in q or "new-api" in q or "litellm" in q or "dify" in q:
        return 75
    if "dashscope" in q or "bailian" in q:
        return 50
    return 10


def candidate_paths(tree: dict, limit: int = 40) -> list[tuple[int, str, str, int]]:
    entries: list[tuple[int, str, str, int]] = []
    for t in (tree or {}).get("tree", []):
        if t.get("type") != "blob":
            continue
        path = t.get("path") or ""
        low = path.lower()
        if any(part in low for part in SKIP_PATH_PARTS):
            continue
        name = low.rsplit("/", 1)[-1]
        rank = _path_rank(low, name)
        if rank:
            entries.append((rank, path, t.get("sha") or "", int(t.get("size") or 0)))
    entries.sort(key=lambda x: (x[0], len(x[1])))
    return entries[:limit]


def decode_k8s_secret(text: str) -> str:
    """Decode base64 `data:` values in a Kubernetes Secret YAML."""
    if "kind: secret" not in text.lower() or "data:" not in text.lower():
        return ""
    import base64
    import re as _re

    out: list[str] = []
    for m in _re.finditer(r"^\s{2,}([A-Za-z0-9_.\-]+):\s*([A-Za-z0-9+/=]{16,})\s*$", text, _re.M):
        try:
            decoded = base64.b64decode(m.group(2)).decode("utf-8", "ignore")
        except Exception:
            continue
        if decoded:
            out.append(f"{m.group(1)}={decoded}")
    return "\n".join(out)



class Harvester:
    def __init__(self, settings: Settings, db: Database, pool: GitHubPool, stats=None):
        self.settings = settings
        self.db = db
        self.pool = pool
        self.stats = stats
        cfg = settings.harvest_cfg
        self.fetch_concurrency = int(settings.gh.get("fetch_concurrency", 16))
        self.max_pages = int(settings.gh.get("max_pages", 10))
        self.max_candidates = int(cfg.get("max_candidates_per_file", 50))
        self.max_file_bytes = int(cfg.get("max_file_bytes", 900_000))
        self.fresh_interval = int(cfg.get("fresh_interval", 60))
        self._stop = asyncio.Event()
        self._event_harvester: EventHarvester | None = None

    def stop(self) -> None:
        self._stop.set()
        if self._event_harvester:
            self._event_harvester.stop()

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # ----------------------------------------------------------- candidates
    def _store(self, ex: Extracted, repo: str, path: str, url: str, query: str) -> int:
        new = self.db.add_key(
            ex.key,
            ex.kind,
            source="github",
            repo=repo,
            path=path,
            url=url,
            context=ex.context,
            confidence=ex.confidence,
            query=query,
        )
        if self.stats:
            self.stats.inc("keys_extracted")
            self.stats.inc("keys_new" if new else "keys_duplicate")
        return 1 if new else 0

    def _store_pairs(self, text: str, repo: str, path: str, url: str, query: str) -> int:
        n = 0
        for pair in extract_pairs(text, path):
            new = self.db.add_key(
                pair["key"],
                "gateway",
                source="github",
                repo=repo,
                path=path,
                url=url,
                context=pair["context"],
                confidence=pair["confidence"],
                query=query,
                endpoint=pair["endpoint"],
            )
            if self.stats:
                self.stats.inc("keys_extracted")
                self.stats.inc("keys_new" if new else "keys_duplicate")
            n += 1 if new else 0
        return n

    async def _process_item(self, item: dict, query: str) -> int:
        repo = (item.get("repository") or {}).get("full_name") or ""
        path = item.get("path") or ""
        blob_sha = item.get("sha") or ""
        if repo:
            self.db.add_repo(repo, query, repo_priority(query))
        if not blob_sha or not self.db.mark_blob(blob_sha, repo, path):
            return 0
        text = await self.pool.fetch_blob(item, self.max_file_bytes)
        if not text:
            self.db.update_blob(blob_sha, 0)
            return 0
        if self.stats:
            self.stats.inc("files_fetched")
        extracted = extract_from_text(text, path)[: self.max_candidates]
        found_new = 0
        html_url = item.get("html_url") or ""
        for ex in extracted:
            found_new += self._store(ex, repo, path, html_url, query)
        found_new += self._store_pairs(text, repo, path, html_url, query)
        self.db.update_blob(blob_sha, len(extracted))
        return found_new

    async def _process_items(self, items: Iterable[dict], query: str) -> int:
        sem = asyncio.Semaphore(self.fetch_concurrency)
        total = 0

        async def one(it):
            nonlocal total
            async with sem:
                try:
                    total += await self._process_item(it, query)
                except Exception as exc:  # never kill the harvest on one file
                    log.debug("item failed %s: %s", it.get("path"), exc)

        await asyncio.gather(*[one(it) for it in items])
        return total

    # ----------------------------------------------------------- repo mining
    async def mine_repo(self, row) -> int:
        full = row["full_name"]
        token = self.db.get_repo_token(full)
        if token:
            info = await self.pool.get_repo_auth(full, token)
            tree = await self.pool.get_tree_auth(full, info.get("default_branch") or "main", token) if info else None
        else:
            info = await self.pool.get_repo(full)
            tree = await self.pool.get_tree(full, (info or {}).get("default_branch") or "main") if info else None
        if not info:
            self.db.finish_repo(full, 0, 0, "error")
            return 0
        branch = info.get("default_branch") or "main"
        entries = candidate_paths(tree or {}, limit=40)
        if not entries:
            self.db.finish_repo(full, 0, 0, "done", branch)
            return 0
        found = 0
        fetched = 0
        sem = asyncio.Semaphore(6)

        async def one(entry):
            nonlocal found, fetched
            _rank, path, sha, size = entry
            if size and size > self.max_file_bytes:
                return
            if sha and not self.db.mark_blob(sha, full, path):
                return
            raw_url = f"https://raw.githubusercontent.com/{full}/{quote(branch, safe='')}/{quote(path, safe='/')}"
            if path.lower().endswith((".db", ".sqlite", ".sqlite3")):
                data = await self.pool.fetch_bytes(raw_url, token=token)
                if data:
                    fetched += 1
                    found += self._mine_sqlite(data, full, path, raw_url)
                return
            if path.lower().endswith(".gz"):
                data = await self.pool.fetch_bytes(raw_url, token=token)
                if data:
                    import gzip as _gzip

                    try:
                        raw = _gzip.decompress(data).decode("utf-8", "ignore")
                    except Exception:
                        return
                    fetched += 1
                    for ex in extract_from_text(raw, path)[: self.max_candidates]:
                        found += self._store(ex, full, path, raw_url, "repo-mining-gz")
                    found += self._store_pairs(raw, full, path, raw_url, "repo-mining-gz")
                return
            async with sem:
                raw = await self.pool.fetch_raw(raw_url, self.max_file_bytes, token=token)
            if not raw:
                return
            fetched += 1
            if self.stats:
                self.stats.inc("files_fetched")
            if path.lower().endswith((".yaml", ".yml")):
                decoded = decode_k8s_secret(raw)
                if decoded:
                    raw = raw + "\n" + decoded
            extracted = extract_from_text(raw, path)[: self.max_candidates]
            for ex in extracted:
                found += self._store(
                    ex, full, path, f"https://github.com/{full}/blob/{branch}/{quote(path, safe='/')}", "repo-mining"
                )
            found += self._store_pairs(
                raw, full, path, f"https://github.com/{full}/blob/{branch}/{quote(path, safe='/')}", "repo-mining"
            )

        await asyncio.gather(*[one(e) for e in entries])
        prio = row["priority"] or 0
        if self.settings.harvest_cfg.get("history_mining", True) and prio >= 50:
            found += await self._mine_history(full, token)
        if prio >= 80:
            if self.settings.harvest_cfg.get("release_assets_enabled", True):
                found += await self._mine_release_assets(full, token)
            if self.settings.harvest_cfg.get("actions_mining", True):
                found += await self._mine_actions(full, token)
            if self.settings.harvest_cfg.get("branch_mining", True):
                found += await self._mine_extra_branches(full, branch, token)
            if self.settings.harvest_cfg.get("pages_mining", True):
                found += await self._mine_pages(full, token)
        self.db.finish_repo(full, fetched, found, "done", branch)
        if self.stats:
            self.stats.inc("repos_scanned")
        if found:
            log.info("repo mined %s: files=%s new_keys=%s", full, fetched, found)
        return found

    def _scan_text(self, text: str, repo: str, path: str, url: str, source: str) -> int:
        n = 0
        for ex in extract_from_text(text, path)[: self.max_candidates]:
            n += self._store(ex, repo, path, url, source)
        n += self._store_pairs(text, repo, path, url, source)
        return n

    def _scan_zip(self, data: bytes, repo: str, name: str, url: str, source: str) -> int:
        import io
        import zipfile

        n = 0
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist()[:400]:
                    if info.is_dir() or info.file_size > self.max_file_bytes:
                        continue
                    low = info.filename.lower()
                    if not low.endswith((".env", ".json", ".yaml", ".yml", ".py", ".txt", ".log", ".md", ".toml", ".ini", ".cfg", ".properties", ".har", ".xml")):
                        continue
                    try:
                        text = z.read(info).decode("utf-8", "ignore")
                    except Exception:
                        continue
                    n += self._scan_text(text, repo, info.filename, url, source)
        except Exception:
            return 0
        return n

    def _scan_tar_gz(self, data: bytes, repo: str, name: str, url: str, source: str) -> int:
        import io
        import tarfile

        n = 0
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
                for i, member in enumerate(t):
                    if i > 400:
                        break
                    if not member.isfile() or member.size > self.max_file_bytes:
                        continue
                    low = member.name.lower()
                    if not low.endswith((".env", ".json", ".yaml", ".yml", ".py", ".txt", ".log", ".md", ".toml", ".ini", ".cfg", ".properties")):
                        continue
                    fh = t.extractfile(member)
                    if not fh:
                        continue
                    text = fh.read().decode("utf-8", "ignore")
                    n += self._scan_text(text, repo, member.name, url, source)
        except Exception:
            return 0
        return n

    async def _mine_release_assets(self, full: str, token: str | None) -> int:
        n = 0
        releases = await self.pool.get_json(f"/repos/{full}/releases?per_page=5")
        if not isinstance(releases, list):
            return 0
        for rel in releases[:5]:
            for asset in rel.get("assets", []) or []:
                name = asset.get("name") or ""
                size = int(asset.get("size") or 0)
                if size > 12_000_000:
                    continue
                low = name.lower()
                if not low.endswith((".zip", ".tar.gz", ".tgz", ".json", ".env", ".txt", ".yaml", ".yml", ".log", ".har", ".db", ".sqlite", ".md")):
                    continue
                url = asset.get("browser_download_url")
                if not url:
                    continue
                data = await self.pool.fetch_bytes(url, token=token, max_bytes=12_000_000)
                if not data:
                    continue
                if low.endswith((".zip",)):
                    n += self._scan_zip(data, full, name, url, "release-asset")
                elif low.endswith((".tar.gz", ".tgz")):
                    n += self._scan_tar_gz(data, full, name, url, "release-asset")
                else:
                    n += self._scan_text(data.decode("utf-8", "ignore"), full, name, url, "release-asset")
        return n

    async def _mine_actions(self, full: str, token: str | None) -> int:
        """Scan public CI artifacts and run logs (zips) for printed env/keys."""
        n = 0
        artifacts = await self.pool.get_json(f"/repos/{full}/actions/artifacts?per_page=10")
        for art in ((artifacts or {}).get("artifacts") or [])[:10]:
            url = art.get("archive_download_url")
            if not url:
                continue
            data = await self.pool.fetch_bytes(url, token=token, max_bytes=12_000_000)
            if data:
                n += self._scan_zip(data, full, art.get("name") or "artifact", url, "actions-artifact")
        runs = await self.pool.get_json(f"/repos/{full}/actions/runs?per_page=5")
        for run in ((runs or {}).get("workflow_runs") or [])[:5]:
            rid = run.get("id")
            if not rid:
                continue
            data = await self.pool.fetch_bytes(f"https://api.github.com/repos/{full}/actions/runs/{rid}/logs", token=token, max_bytes=20_000_000)
            if data:
                n += self._scan_zip(data, full, f"run-{rid}-logs", run.get("html_url", ""), "actions-logs")
        return n

    async def _mine_extra_branches(self, full: str, default_branch: str, token: str | None) -> int:
        n = 0
        branches = await self.pool.get_json(f"/repos/{full}/branches?per_page=100")
        if not isinstance(branches, list):
            return 0
        extra = [
            b.get("name")
            for b in branches
            if b.get("name") and b.get("name") != default_branch
            and re.search(r"dev|develop|test|stage|staging|prod|production|beta|alpha|feature|hotfix|release|demo", b.get("name"), re.I)
        ][:3]
        for br in extra:
            tree = await self.pool.get_tree(full, br) if not token else await self.pool.get_tree_auth(full, br, token)
            entries = candidate_paths(tree or {}, limit=15)
            for rank, path, sha, size in entries:
                if size and size > self.max_file_bytes:
                    continue
                if sha and not self.db.mark_blob(sha, full, path):
                    continue
                raw_url = f"https://raw.githubusercontent.com/{full}/{quote(br, safe='')}/{quote(path, safe='/')}"
                raw = await self.pool.fetch_raw(raw_url, self.max_file_bytes, token=token)
                if raw:
                    n += self._scan_text(raw, full, path, raw_url, "branch-mining")
        return n

    async def _mine_pages(self, full: str, token: str | None) -> int:
        """GitHub Pages deployed frontends often ship config.json / env.js with keys."""
        owner, _, repo = full.partition("/")
        base = f"https://{owner}.github.io/{repo}"
        n = 0
        for path in ("config.json", "config.js", "env.js", "settings.json", "runtime.json", "index.html"):
            url = f"{base}/{path}"
            raw = await self.pool.fetch_raw(url, self.max_file_bytes, token=token)
            if raw:
                n += self._scan_text(raw, full, path, url, "github-pages")
        return n

    async def _mine_history(self, full: str, token: str | None) -> int:
        """Keys committed and later deleted still exist in git history."""
        n = 0
        paths = [
            ".env", ".env.local", ".env.production", "config.py", "config.yaml",
            "config.json", "settings.py", "application.yml", "secrets.toml", "mcp.json",
        ]
        for p in paths:
            try:
                commits = await self.pool.get_json(f"/repos/{full}/commits?path={quote(p)}&per_page=4")
            except Exception:
                continue
            if not isinstance(commits, list):
                continue
            for c in commits[:4]:
                sha = c.get("sha")
                if not sha:
                    continue
                if not self.db.mark_commit(sha, full, (c.get("commit", {}).get("committer") or {}).get("date", "")):
                    continue
                detail = await self.pool.get_commit(full, sha)
                if not detail:
                    continue
                for f in detail.get("files", []) or []:
                    patch = f.get("patch") or ""
                    for ex in extract_from_patch(patch):
                        n += self._store(ex, full, f.get("filename", ""), c.get("html_url", ""), "history-mining")
                    n += self._store_pairs(patch, full, f.get("filename", ""), c.get("html_url", ""), "history-mining")
        if n:
            log.info("history mined %s: new_keys=%s", full, n)
        return n

    def _mine_sqlite(self, data: bytes, repo: str, path: str, url: str) -> int:
        """Scan leaked SQLite dumps (one-api/new-api channel keys, etc.)."""
        import sqlite3

        try:
            conn = sqlite3.connect(":memory:")
            conn.deserialize(data)
        except Exception:
            return 0
        n = 0
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tables[:30]:
                try:
                    rows = conn.execute(f'SELECT * FROM "{t}" LIMIT 300').fetchall()
                except Exception:
                    continue
                for row in rows:
                    for val in row:
                        if isinstance(val, str) and len(val) > 8:
                            for ex in extract_from_text(val, path)[: self.max_candidates]:
                                n += self._store(ex, repo, path, url, "db-mining")
                            n += self._store_pairs(val, repo, path, url, "db-mining")
        finally:
            conn.close()
        if n:
            log.info("sqlite mined %s/%s: new_keys=%s", repo, path, n)
        return n

    async def run_repos(self, workers: int = 3) -> None:
        async def worker(i: int):
            while not self._stop.is_set():
                row = self.db.claim_repo()
                if row is None:
                    await self._sleep(5)
                    continue
                try:
                    await self.mine_repo(row)
                except Exception as exc:
                    log.debug("repo mining failed %s: %s", row["full_name"], exc)
                    self.db.finish_repo(row["full_name"], 0, 0, "error")

        await asyncio.gather(*[worker(i) for i in range(max(1, workers))])

    # --------------------------------------------------------- owned private
    async def poll_owned_repos_once(self) -> int:
        added = 0
        for token in self.settings.github_tokens:
            repos = await self.pool.user_repos(token)
            for item in repos:
                full = item.get("full_name")
                if not full:
                    continue
                self.db.add_repo(full, "owned", 200)
                if item.get("private"):
                    self.db.set_repo_token(full, token)
                added += 1
        return added

    async def run_owned(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_owned_repos_once()
                log.info("owned repos: seen=%s", n)
            except Exception as exc:
                log.debug("owned repo poll failed: %s", exc)
            await self._sleep(1800)

    # -------------------------------------------------------------- backfill
    async def ensure_seeded(self) -> None:
        added = self.db.enqueue_queries(seed_queries())
        if added:
            log.info("seeded %s new backfill queries", added)

    async def backfill_once(self) -> int:
        row = self.db.claim_query(["code"])
        if row is None:
            return -1
        q = row["q"]
        page = int(row["page"] or 1)
        try:
            data = await self.pool.search_code(q, page=page, per_page=100)
        except GitHubError as exc:
            log.warning("search failed %s: %s", q[:80], exc)
            self.db.update_query(row["id"], cooldown_s=45)
            return 0
        total = int(data.get("total_count", 0))
        items = data.get("items", [])
        found = await self._process_items(items, q)
        next_page = page + 1
        done = next_page > self.max_pages or (page * 100) >= total or not items
        self.db.update_query(
            row["id"],
            page=next_page,
            total=total,
            done=done,
            found_inc=found,
        )
        if done and int(row["depth"] or 0) == 0 and total > 1000:
            children = shard_query(q, int(row["priority"] or 50), total)
            added = self.db.enqueue_queries(children, depth=1)
            log.info("sharded saturated query %r (+%s children, total=%s)", q[:70], added, total)
        if found >= 3:
            # adaptive: only genuinely productive dorks get boosted (avoid
            # flooding the queue with tiny zero-yield shards).
            with self.db.lock:
                self.db.conn.execute(
                    "UPDATE queries SET priority=MIN(1600, priority+40) WHERE id=?", (row["id"],)
                )
                self.db.conn.commit()
        log.info("backfill %r page=%s/%s total=%s new=%s", q[:70], page, self.max_pages, total, found)
        return found

    async def run_backfill(self) -> None:
        await self.ensure_seeded()
        workers = int(self.settings.harvest_cfg.get("backfill_workers", 10))

        async def worker(i: int):
            while not self._stop.is_set():
                try:
                    n = await self.backfill_once()
                except Exception as exc:
                    log.exception("backfill worker error: %s", exc)
                    await self._sleep(5)
                    continue
                if n < 0:
                    await self._sleep(2)

        await asyncio.gather(*[worker(i) for i in range(max(1, workers))])

    # ------------------------------------------------------------- freshness
    async def poll_fresh_once(self) -> int:
        sem = asyncio.Semaphore(8)

        async def one(q: str) -> int:
            async with sem:
                if self._stop.is_set():
                    return 0
                try:
                    data = await self.pool.search_code(q, page=1, sort="indexed", order="desc")
                except GitHubError as exc:
                    log.warning("fresh search failed %s: %s", q, exc)
                    return 0
                return await self._process_items(data.get("items", [])[:60], q)

        results = await asyncio.gather(*[one(q) for q in POLL_CODE_QUERIES])
        return sum(results)

    async def run_fresh(self) -> None:
        while not self._stop.is_set():
            try:
                found = await self.poll_fresh_once()
                log.info("freshness poll: new=%s", found)
            except Exception as exc:
                log.exception("freshness loop error: %s", exc)
            await self._sleep(self.fresh_interval)

    # --------------------------------------------------------------- commits
    async def poll_commits_once(self) -> int:
        cfg = self.settings.harvest_cfg
        lookback = int(cfg.get("commit_lookback_minutes", 10080))
        overlap = int(cfg.get("commit_overlap_minutes", 45))
        since = self.db.kv_get("commit_since")
        if not since:
            since = iso(utcnow() - timedelta(minutes=lookback))
        scan_until = iso(utcnow() - timedelta(minutes=overlap))
        found_total = 0
        for kw in COMMIT_KEYWORDS:
            q = f'{kw} committer-date:>{since}'
            try:
                data = await self.pool.search_commits(q, page=1, per_page=50)
            except GitHubError as exc:
                log.debug("commit search failed: %s", exc)
                continue
            for item in data.get("items", [])[:25]:
                sha = item.get("sha")
                repo = (item.get("repository") or {}).get("full_name")
                if not sha or not repo:
                    continue
                if not self.db.mark_commit(sha, repo, item.get("commit", {}).get("committer", {}).get("date", "")):
                    continue
                if self.stats:
                    self.stats.inc("commits_scanned")
                self.db.add_repo(repo, q, repo_priority(q))
                found = 0
                # message leaks
                message = (item.get("commit", {}).get("message") or "")
                for ex in extract_from_text(message, "commit-message"):
                    found += self._store(ex, repo, "commit-message", item.get("html_url", ""), q)
                # fetch the diff when the search response does not include files
                files = item.get("files")
                if not files:
                    detail = await self.pool.get_commit(repo, sha)
                    files = (detail or {}).get("files", []) if detail else []
                for f in files or []:
                    patch = f.get("patch") or ""
                    for ex in extract_from_patch(patch):
                        found += self._store(
                            ex, repo, f.get("filename", ""), item.get("html_url", ""), q
                        )
                self.db.mark_commit(sha, repo, item.get("commit", {}).get("committer", {}).get("date", ""), found)
                self.db.set_commit_found(sha, found)
                found_total += found
        self.db.kv_set("commit_since", scan_until)
        return found_total

    async def run_commits(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_commits_once()
                log.info("commit poll: new=%s", n)
            except Exception as exc:
                log.exception("commit poll error: %s", exc)
            await self._sleep(120)

    # ---------------------------------------------------------------- issues
    async def poll_issues_once(self) -> int:
        cfg = self.settings.harvest_cfg
        days = int(cfg.get("issue_lookback_days", 3))
        since = self.db.kv_get("issue_since") or iso(utcnow() - timedelta(days=days))
        scan_until = iso(utcnow() - timedelta(hours=2))
        found_total = 0
        for kw in ISSUE_KEYWORDS:
            q = f'{kw} created:>{since}'
            try:
                data = await self.pool.search_issues(q, page=1, per_page=50)
            except GitHubError as exc:
                log.debug("issue search failed: %s", exc)
                continue
            for item in data.get("items", [])[:50]:
                if self.stats:
                    self.stats.inc("issues_scanned")
                body = (item.get("body") or "")
                repo = (item.get("repository_url") or "").replace("https://api.github.com/repos/", "")
                url = item.get("html_url", "")
                if repo:
                    self.db.add_repo(repo, q, repo_priority(q))
                for ex in extract_from_text(body, "issue-body")[: self.max_candidates]:
                    found_total += self._store(ex, repo, f"issue:{item.get('number')}", url, q)
                # comments often contain pasted configs after a bug report
                low = body.lower()
                if repo and ("sk-" in low or "dashscope" in low):
                    comments = await self.pool.get_json(
                        f"/repos/{repo}/issues/{item.get('number')}/comments?per_page=100"
                    )
                    if isinstance(comments, list):
                        for c in comments:
                            cbody = c.get("body") or ""
                            for ex in extract_from_text(cbody, "issue-comment")[: self.max_candidates]:
                                found_total += self._store(
                                    ex, repo, f"issue-comment:{item.get('number')}", url, q
                                )
        self.db.kv_set("issue_since", scan_until)
        return found_total

    async def run_issues(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_issues_once()
                log.info("issue poll: new=%s", n)
            except Exception as exc:
                log.exception("issue poll error: %s", exc)
            await self._sleep(900)

    # ----------------------------------------------------------- repo search
    async def poll_repo_search_once(self) -> int:
        added = 0
        pages = int(self.settings.harvest_cfg.get("repo_search_pages", 10))
        sem = asyncio.Semaphore(8)

        async def one(q: str, page: int) -> int:
            async with sem:
                if self._stop.is_set():
                    return 0
                try:
                    data = await self.pool.search_repos(q, page=page, per_page=100)
                except GitHubError as exc:
                    log.debug("repo search failed %s p%s: %s", q, page, exc)
                    return 0
                n = 0
                for item in data.get("items", [])[:100]:
                    full = item.get("full_name")
                    if full and self.db.add_repo(full, q, 120):
                        n += 1
                return n

        tasks = []
        for q in REPO_SEARCH_QUERIES:
            for page in range(1, pages + 1):
                tasks.append(one(q, page))
        results = await asyncio.gather(*tasks)
        added = sum(results)
        return added

    async def run_repo_search(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_repo_search_once()
                log.info("repo search: new_repos=%s", n)
            except Exception as exc:
                log.exception("repo search error: %s", exc)
            await self._sleep(600)

    # ---------------------------------------------------------------- gists
    async def poll_gists_once(self) -> int:
        since = self.db.kv_get("gist_since") or iso(utcnow() - timedelta(hours=6))
        found_total = 0
        gists: list[dict] = []
        for page in (1, 2, 3):
            try:
                chunk = await self.pool.public_gists(since=since, page=page)
            except GitHubError as exc:
                log.debug("gist fetch failed: %s", exc)
                break
            if not chunk:
                break
            gists.extend(chunk)
        for gist in gists[:300]:
            if self.stats:
                self.stats.inc("gists_scanned")
            for name, meta in (gist.get("files") or {}).items():
                low = (name or "").lower()
                if not (
                    low.startswith(".env")
                    or low.endswith(".env")
                    or "config" in low
                    or "settings" in low
                    or "secret" in low
                    or low.endswith((".py", ".yaml", ".yml", ".json", ".md", ".txt"))
                ):
                    continue
                raw_url = meta.get("raw_url")
                if not raw_url:
                    continue
                text = await self.pool.fetch_raw(raw_url, self.max_file_bytes)
                if not text:
                    continue
                for ex in extract_from_text(text, name)[: self.max_candidates]:
                    found_total += self._store(
                        ex, "gist:" + str(gist.get("id")), name, gist.get("html_url", ""), "gists"
                    )
        self.db.kv_set("gist_since", iso(utcnow()))
        return found_total

    async def run_gists(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_gists_once()
                log.info("gist poll: new=%s", n)
            except Exception as exc:
                log.exception("gist poll error: %s", exc)
            await self._sleep(300)

    # ------------------------------------------------------------------ web
    WEB_QUERIES = [
        '"DASHSCOPE_API_KEY=sk-"',
        '"DASHSCOPE_API_KEY" "sk-" site:blog.csdn.net',
        '"DASHSCOPE_API_KEY" "sk-" site:juejin.cn',
        '"DASHSCOPE_API_KEY" "sk-" site:developer.aliyun.com',
        '"sk-" "dashscope" site:cnblogs.com',
        '"MOONSHOT_API_KEY" "sk-"',
        '"api.moonshot" "sk-"',
        '"sk-" "百炼" "api"',
        '"sk-" "dashscope.aliyuncs.com" -site:github.com',
        '"BIGMODEL_API_KEY" "glm"',
        # public AI-chat shares / pastes / Q&A where people paste configs
        'site:chatgpt.com/share "sk-" "dashscope"',
        'site:chatgpt.com/share "DASHSCOPE_API_KEY"',
        'site:claude.ai/share "sk-" "dashscope"',
        'site:claude.ai/share "MOONSHOT_API_KEY"',
        'site:pastebin.com "sk-" "dashscope"',
        'site:paste.ee "sk-" "dashscope"',
        'site:dpaste.org "sk-"',
        'site:rentry.co "sk-" "dashscope"',
        'site:stackoverflow.com "DASHSCOPE_API_KEY"',
        'site:ask.csdn.net "DASHSCOPE_API_KEY"',
        'site:zhuanlan.zhihu.com "sk-" "dashscope"',
        'site:reddit.com "sk-" "dashscope"',
        'site:notion.site "sk-" "dashscope"',
        'site:51cto.com "sk-" "dashscope"',
        'site:oschina.net "sk-" "dashscope"',
        'site:gist.github.com "DASHSCOPE_API_KEY"',
        'site:gist.github.com "sk-" "dashscope"',
        'site:gist.github.com "MOONSHOT_API_KEY"',
    ]

    async def poll_web_once(self) -> int:
        found_total = 0
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) dashforge/1.0"}
        async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers=headers) as c:
            for q in self.WEB_QUERIES:
                if self._stop.is_set():
                    break
                try:
                    r = await c.get("https://html.duckduckgo.com/html/", params={"q": q})
                except httpx.HTTPError:
                    continue
                if r.status_code != 200:
                    continue
                links = re.findall(r'class="result__a"[^>]*href="([^"]+)"', r.text)
                urls: list[str] = []
                for href in links[:8]:
                    if "uddg=" in href:
                        real = unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
                    else:
                        real = href
                    if real.startswith("http") and "duckduckgo.com" not in real:
                        urls.append(real)
                if not urls:
                    # Bing fallback (DDG sometimes serves a bot challenge)
                    try:
                        br = await c.get("https://www.bing.com/search", params={"q": q, "count": 10})
                        if br.status_code == 200:
                            for href in re.findall(r'<li class="b_algo".*?<a href="(http[^"]+)"', br.text, re.S)[:8]:
                                if "bing.com" not in href and "microsoft" not in href:
                                    urls.append(href)
                    except httpx.HTTPError:
                        pass
                for url in urls:
                    try:
                        pr = await c.get(url)
                    except httpx.HTTPError:
                        continue
                    if pr.status_code != 200:
                        continue
                    if self.stats:
                        self.stats.inc("web_pages")
                    text = pr.text
                    for ex in extract_from_text(text, url)[: self.max_candidates]:
                        domain = re.sub(r"^https?://", "", url).split("/", 1)[0]
                        found_total += self._store(ex, "web:" + domain, url, url, q)
                    await asyncio.sleep(0.4)
                await asyncio.sleep(1.0)
        return found_total

    async def run_web(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_web_once()
                log.info("web poll: new=%s", n)
            except Exception as exc:
                log.debug("web poll error: %s", exc)
            await self._sleep(1800)

    # ------------------------------------------------------- HuggingFace
    HF_TERMS = ["qwen", "dashscope", "bailian", "tongyi", "kimi", "glm", "zhipu"]
    HF_FILES = ["app.py", ".env", "README.md", "config.py", "settings.py", "config.json", "config.yaml"]

    async def poll_hf_once(self) -> int:
        found = 0
        headers = {"User-Agent": "dashforge/1.0"}
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers=headers) as c:
            for term in self.HF_TERMS:
                if self._stop.is_set():
                    break
                try:
                    r = await c.get(
                        "https://huggingface.co/api/spaces",
                        params={"search": term, "limit": 40, "full": "true"},
                    )
                except httpx.HTTPError:
                    continue
                if r.status_code != 200:
                    continue
                try:
                    spaces = r.json()
                except Exception:
                    continue
                for sp in spaces[:30]:
                    sid = sp.get("id")
                    if not sid:
                        continue
                    if self.stats:
                        self.stats.inc("hf_spaces")
                    for fname in self.HF_FILES:
                        url = f"https://huggingface.co/spaces/{sid}/raw/main/{fname}"
                        try:
                            pr = await c.get(url)
                        except httpx.HTTPError:
                            continue
                        if pr.status_code != 200:
                            continue
                        text = pr.text
                        for ex in extract_from_text(text, fname)[: self.max_candidates]:
                            found += self._store(ex, "hf:" + sid, fname, url, "huggingface")
                        found += self._store_pairs(text, "hf:" + sid, fname, url, "huggingface")
                        await asyncio.sleep(0.15)
        return found

    async def run_hf(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_hf_once()
                log.info("huggingface poll: new=%s", n)
            except Exception as exc:
                log.debug("hf poll error: %s", exc)
            await self._sleep(1800)

    # ------------------------------------------------------- Discussions
    DISCUSSION_TERMS = ["DASHSCOPE_API_KEY", "dashscope sk-", "MOONSHOT_API_KEY", "qwen api key", "glm-5.3", "LTAI"]

    async def poll_discussions_once(self) -> int:
        found = 0
        query = """
        query($q:String!) {
          search(query:$q, type:DISCUSSION, first:50) {
            nodes { ... on Discussion { title body url repository { nameWithOwner } } }
          }
        }
        """
        for term in self.DISCUSSION_TERMS:
            if self._stop.is_set():
                break
            data = await self.pool.graphql(query, {"q": term})
            nodes = ((data or {}).get("data") or {}).get("search", {}).get("nodes", []) if data else []
            for node in nodes:
                body = (node or {}).get("body") or ""
                repo = ((node or {}).get("repository") or {}).get("nameWithOwner", "")
                url = (node or {}).get("url", "")
                for ex in extract_from_text(body, "discussion")[: self.max_candidates]:
                    found += self._store(ex, repo, "discussion", url, "discussions")
                found += self._store_pairs(body, repo, "discussion", url, "discussions")
        return found

    async def run_discussions(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_discussions_once()
                log.info("discussions poll: new=%s", n)
            except Exception as exc:
                log.debug("discussions poll error: %s", exc)
            await self._sleep(900)

    # ------------------------------------------------------- AI org repos
    ORGS = [
        "QwenLM", "moonshotai", "zai-org", "modelscope", "dashscope", "alibaba",
        "langgenius", "lobehub", "songquanpeng", "Calcium-Ion", "BerriAI",
        "openclaw", "opencode-ai", "sst", "langchain-ai", "run-llama",
        "microsoft", "google", "google-gemini", "anthropics", "openai",
        "deepseek-ai", "siliconflow", "novita-ai", "deepinfra", "togethercomputer",
        "portkey-ai", "Helicone", "langfuse", "cherryhq", "chatbox",
        "modelcontextprotocol", "continuedev", "claude-code", "qwen-code",
    ]

    async def poll_orgs_once(self) -> int:
        n = 0
        for org in self.ORGS:
            if self._stop.is_set():
                break
            repos = await self.pool.get_json(f"/orgs/{org}/repos?per_page=100&type=public&sort=updated")
            if not isinstance(repos, list):
                continue
            for r in repos:
                full = r.get("full_name")
                if full and self.db.add_repo(full, f"org:{org}", 90):
                    n += 1
        return n

    async def run_orgs(self) -> None:
        while not self._stop.is_set():
            try:
                n = await self.poll_orgs_once()
                log.info("org repos: new=%s", n)
            except Exception as exc:
                log.debug("org poll error: %s", exc)
            await self._sleep(3600)

    # ------------------------------------------------------------------ all
    async def run(self, *, backfill: bool = True, fresh: bool = True, commits: bool = True, issues: bool = True, repos: bool = True, gists: bool = True):
        tasks = []
        if backfill and self.settings.harvest_cfg.get("backfill_enabled", True):
            tasks.append(asyncio.create_task(self.run_backfill(), name="backfill"))
        if fresh:
            tasks.append(asyncio.create_task(self.run_fresh(), name="fresh"))
        if commits and self.settings.harvest_cfg.get("commits_enabled", True):
            tasks.append(asyncio.create_task(self.run_commits(), name="commits"))
        if issues and self.settings.harvest_cfg.get("issues_enabled", True):
            tasks.append(asyncio.create_task(self.run_issues(), name="issues"))
        if repos and self.settings.harvest_cfg.get("repo_mining", True):
            tasks.append(
                asyncio.create_task(
                    self.run_repos(self.settings.harvest_cfg.get("repo_workers", 3)), name="repos"
                )
            )
        if gists and self.settings.harvest_cfg.get("gists_enabled", True):
            tasks.append(asyncio.create_task(self.run_gists(), name="gists"))
        if self.settings.harvest_cfg.get("repo_search_enabled", True):
            tasks.append(asyncio.create_task(self.run_repo_search(), name="repo-search"))
        if self.settings.harvest_cfg.get("owned_repos_enabled", True):
            tasks.append(asyncio.create_task(self.run_owned(), name="owned-repos"))
        if self.settings.harvest_cfg.get("web_enabled", True):
            tasks.append(asyncio.create_task(self.run_web(), name="web"))
        if self.settings.harvest_cfg.get("hf_enabled", True):
            tasks.append(asyncio.create_task(self.run_hf(), name="huggingface"))
        if self.settings.harvest_cfg.get("discussions_enabled", True):
            tasks.append(asyncio.create_task(self.run_discussions(), name="discussions"))
        if self.settings.harvest_cfg.get("orgs_enabled", True):
            tasks.append(asyncio.create_task(self.run_orgs(), name="orgs"))
        if self.settings.harvest_cfg.get("events_enabled", True):
            self._event_harvester = EventHarvester(self.settings, self.db, self.pool, self, self.stats)
            tasks.append(asyncio.create_task(self._event_harvester.run(), name="events"))
        if not tasks:
            return
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()

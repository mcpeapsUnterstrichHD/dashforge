"""Harvest pipeline: backfill, freshness polling, commits and issues."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Iterable
from urllib.parse import quote

from .config import Settings
from .db import Database
from .extractor import Extracted, extract_from_patch, extract_from_text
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
CONFIG_EXTS = (".py", ".yaml", ".yml", ".json", ".toml", ".ini", ".conf", ".env", ".js", ".ts", ".go", ".java")
CONFIG_NAMES = (
    "config",
    "settings",
    "credentials",
    "secret",
    "secrets",
    "application",
    "appsettings",
    "environment",
    "variables",
    "llm",
    "providers",
    "model",
)


def repo_priority(query: str) -> int:
    q = (query or "").lower()
    if any(x in q for x in ("qwen4-max", "kimi-k3.1", "glm-5.3")):
        return 100
    if "dashscope-intl" in q or "ap-southeast-1" in q:
        return 100
    if "filename:.env" in q or "path:config" in q or "path:settings" in q or "extension:env" in q:
        return 80
    if "dashscope" in q or "bailian" in q:
        return 50
    return 10


def candidate_paths(tree: dict, limit: int = 30) -> list[tuple[int, str, str, int]]:
    entries: list[tuple[int, str, str, int]] = []
    for t in (tree or {}).get("tree", []):
        if t.get("type") != "blob":
            continue
        path = t.get("path") or ""
        low = path.lower()
        if any(part in low for part in SKIP_PATH_PARTS):
            continue
        name = low.rsplit("/", 1)[-1]
        rank = 0
        if name == ".env":
            rank = 10 if "/" not in path else 11
        elif name.startswith(".env") or name.endswith(".env"):
            if any(x in name for x in ("example", "sample", "template", "dist", "bak", "old")):
                rank = 50
            else:
                rank = 12
        elif name in ("config.py", "settings.py", "config.yaml", "config.yml", "config.json",
                      "settings.yaml", "settings.yml", "settings.json", "application.yml",
                      "application.yaml", "application.properties", "appsettings.json"):
            rank = 20
        elif any(n in name for n in CONFIG_NAMES) and name.endswith(CONFIG_EXTS):
            rank = 30
        if rank:
            entries.append((rank, path, t.get("sha") or "", int(t.get("size") or 0)))
    entries.sort(key=lambda x: (x[0], len(x[1])))
    return entries[:limit]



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
        self.fresh_interval = 180
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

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
        info = await self.pool.get_repo(full)
        if not info:
            self.db.finish_repo(full, 0, 0, "error")
            return 0
        branch = info.get("default_branch") or "main"
        tree = await self.pool.get_tree(full, branch)
        entries = candidate_paths(tree or {}, limit=30)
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
            async with sem:
                raw = await self.pool.fetch_raw(
                    f"https://raw.githubusercontent.com/{full}/{quote(branch, safe='')}/{quote(path, safe='/')}",
                    self.max_file_bytes,
                )
            if not raw:
                return
            fetched += 1
            if self.stats:
                self.stats.inc("files_fetched")
            extracted = extract_from_text(raw, path)[: self.max_candidates]
            for ex in extracted:
                found += self._store(
                    ex, full, path, f"https://github.com/{full}/blob/{branch}/{quote(path, safe='/')}", "repo-mining"
                )

        await asyncio.gather(*[one(e) for e in entries])
        self.db.finish_repo(full, fetched, found, "done", branch)
        if self.stats:
            self.stats.inc("repos_scanned")
        if found:
            log.info("repo mined %s: files=%s new_keys=%s", full, fetched, found)
        return found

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

    # -------------------------------------------------------------- backfill
    async def ensure_seeded(self) -> None:
        added = self.db.enqueue_queries(seed_queries())
        if added:
            log.info("seeded %s new backfill queries", added)

    async def backfill_once(self) -> int:
        row = self.db.next_query(["code"])
        if row is None:
            return 0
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
        log.info("backfill %r page=%s/%s total=%s new=%s", q[:70], page, self.max_pages, total, found)
        return found

    async def run_backfill(self) -> None:
        await self.ensure_seeded()
        while not self._stop.is_set():
            try:
                n = await self.backfill_once()
            except Exception as exc:
                log.exception("backfill loop error: %s", exc)
                await self._sleep(10)
                continue
            if n == 0:
                await self._sleep(2)

    # ------------------------------------------------------------- freshness
    async def poll_fresh_once(self) -> int:
        found = 0
        for q in POLL_CODE_QUERIES:
            if self._stop.is_set():
                break
            try:
                data = await self.pool.search_code(q, page=1, sort="indexed", order="desc")
            except GitHubError as exc:
                log.warning("fresh search failed %s: %s", q, exc)
                continue
            found += await self._process_items(data.get("items", [])[:60], q)
        return found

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
        for q in REPO_SEARCH_QUERIES:
            try:
                data = await self.pool.search_repos(q, page=1, per_page=50)
            except GitHubError as exc:
                log.debug("repo search failed %s: %s", q, exc)
                continue
            for item in data.get("items", [])[:50]:
                full = item.get("full_name")
                if full and self.db.add_repo(full, q, 120):
                    added += 1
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
        try:
            gists = await self.pool.public_gists(since=since, page=1)
        except GitHubError as exc:
            log.debug("gist fetch failed: %s", exc)
            return 0
        for gist in gists[:100]:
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
        if not tasks:
            return
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()

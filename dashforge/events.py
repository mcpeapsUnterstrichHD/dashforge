"""Real-time GitHub event firehose harvester.

GitHub's public events stream is how secret scanners catch keys *as they are
pushed*, before rotation.  We poll /events, then:

  PublicEvent / CreateEvent / ForkEvent  -> mine the repo tree immediately
  PushEvent                              -> fetch commit diffs (AI-hint filtered)
  PullRequestEvent                       -> fetch .patch, extract added lines
  IssuesEvent / IssueCommentEvent /
  CommitCommentEvent / PR review events  -> extract bodies
  DiscussionEvent / ReleaseEvent         -> extract bodies

Docs: https://docs.github.com/en/rest/activity/events
Note: event latency can be 30s..6h; combine with code-search `sort=indexed`
freshness polling and commit search for full coverage.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re

from .config import Settings
from .db import Database
from .extractor import extract_from_patch, extract_from_text
from .github_client import GitHubError, GitHubPool
from .util import iso

log = logging.getLogger("dashforge.events")

AI_REPO_HINT = re.compile(
    r"(qwen|dashscope|bailian|tongyi|kimi|moonshot|glm|zhipu|bigmodel|llm|agent|"
    r"rag|chat|bot|ai|gpt|claude|copilot|langchain|llamaindex|dify|fastgpt|lobe|"
    r"nextchat|openwebui|one-api|new-api|litellm|mcp|openclaw|qwencloud)",
    re.I,
)
AI_MSG_HINT = re.compile(
    r"(api[_\s-]?key|secret|token|\.env|config|credential|dashscope|qwen|kimi|"
    r"moonshot|glm|zhipu|bailian|sk-)",
    re.I,
)


class EventHarvester:
    def __init__(self, settings: Settings, db: Database, pool: GitHubPool, harvester, stats=None):
        self.settings = settings
        self.db = db
        self.pool = pool
        self.harvester = harvester  # for _store / mine_repo / candidate_paths
        self.stats = stats
        self._stop = asyncio.Event()
        self.interval = int(settings.harvest_cfg.get("events_interval", 30))
        self.pages = int(settings.harvest_cfg.get("events_pages", 3))

    def stop(self) -> None:
        self._stop.set()

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def _store(self, ex, repo: str, path: str, url: str, source: str) -> int:
        return self.harvester._store(ex, repo, path, url, source)

    async def _mine_repo(self, full: str, priority: int, source: str) -> None:
        self.db.add_repo(full, source, priority)
        # mine inline for freshness (repo miner will also pick it up later)
        row = self.db.get_repo(full) if hasattr(self.db, "get_repo") else None
        if row is None:
            with self.db.lock:
                row = self.db.conn.execute(
                    "SELECT * FROM repos WHERE full_name=?", (full,)
                ).fetchone()
        if row is not None and row["status"] in ("new", "done"):
            try:
                await self.harvester.mine_repo(row)
            except Exception as exc:
                log.debug("inline mine failed %s: %s", full, exc)

    async def _push(self, event: dict) -> int:
        repo = (event.get("repo") or {}).get("name") or ""
        payload = event.get("payload") or {}
        if not repo:
            return 0
        known = self.db.repo_exists(repo) if hasattr(self.db, "repo_exists") else False
        commits = payload.get("commits") or []
        head = payload.get("head")
        # filter: only AI-looking repos/messages, or repos we already track
        hint = bool(AI_REPO_HINT.search(repo))
        if not hint and commits:
            hint = any(AI_MSG_HINT.search(c.get("message") or "") for c in commits)
        if not hint and not known:
            # sample a fraction of generic pushes: real keys often land in
            # repos whose name/message gives no AI hint at all.
            if random.random() > 0.15:
                return 0
        found = 0
        shas = [c.get("sha") for c in commits[:5] if c.get("sha")]
        if not shas and head:
            shas = [head]
        for sha in shas:
            try:
                detail = await self.pool.get_commit(repo, sha)
            except GitHubError:
                continue
            if not detail:
                continue
            for f in detail.get("files", []) or []:
                patch = f.get("patch") or ""
                if not patch:
                    continue
                for ex in extract_from_patch(patch):
                    found += self._store(
                        ex, repo, f.get("filename", ""), event.get("repo", {}).get("url", ""), "event:push"
                    )
                found += self.harvester._store_pairs(
                    patch, repo, f.get("filename", ""), event.get("repo", {}).get("url", ""), "event:push"
                )
            msg = (detail.get("commit") or {}).get("message") or ""
            for ex in extract_from_text(msg, "commit-message"):
                found += self._store(ex, repo, "commit-message", "", "event:push")
        return found

    async def _pr(self, event: dict) -> int:
        repo = (event.get("repo") or {}).get("name") or ""
        payload = event.get("payload") or {}
        pr = payload.get("pull_request") or {}
        number = payload.get("number") or pr.get("number")
        found = 0
        body = pr.get("body") or ""
        for ex in extract_from_text(body, "pr-body"):
            found += self._store(ex, repo, f"pr:{number}", pr.get("html_url", ""), "event:pr")
        patch_url = pr.get("patch_url") or (
            f"https://github.com/{repo}/pull/{number}.patch" if repo and number else None
        )
        if patch_url:
            token = self.db.get_repo_token(repo)
            text = await self.pool.fetch_raw(patch_url, token=token)
            if text:
                for ex in extract_from_patch(text):
                    found += self._store(ex, repo, f"pr:{number}", patch_url, "event:pr")
                found += self.harvester._store_pairs(text, repo, f"pr:{number}", patch_url, "event:pr")
        return found

    async def _body(self, event: dict, kind: str) -> int:
        repo = (event.get("repo") or {}).get("name") or ""
        payload = event.get("payload") or {}
        found = 0
        texts: list[tuple[str, str]] = []
        if kind == "issue":
            issue = payload.get("issue") or {}
            texts.append((issue.get("body") or "", f"issue:{issue.get('number')}"))
        elif kind == "issue_comment":
            c = payload.get("comment") or {}
            issue = payload.get("issue") or {}
            texts.append((c.get("body") or "", f"issue-comment:{issue.get('number')}"))
        elif kind == "commit_comment":
            c = payload.get("comment") or {}
            texts.append((c.get("body") or "", "commit-comment"))
        elif kind == "pr_review_comment":
            c = payload.get("comment") or {}
            texts.append((c.get("body") or "", "pr-review-comment"))
            texts.append((c.get("diff_hunk") or "", "pr-review-diff"))
        elif kind == "pr_review":
            r = payload.get("review") or {}
            texts.append((r.get("body") or "", "pr-review"))
        elif kind == "discussion":
            d = payload.get("discussion") or {}
            texts.append((d.get("body") or "", f"discussion:{d.get('number')}"))
        elif kind == "release":
            r = payload.get("release") or {}
            texts.append((r.get("body") or "", "release"))
        for text, path in texts:
            if not text:
                continue
            for ex in extract_from_text(text, path):
                found += self._store(ex, repo, path, "", "event:" + kind)
            found += self.harvester._store_pairs(text, repo, path, "", "event:" + kind)
        return found

    async def process(self, event: dict) -> int:
        etype = event.get("type") or ""
        repo = (event.get("repo") or {}).get("name") or ""
        try:
            if etype == "PublicEvent":
                await self._mine_repo(repo, 180, "event:public")
                return 0
            if etype == "CreateEvent":
                if (event.get("payload") or {}).get("ref_type") == "repository":
                    await self._mine_repo(repo, 180, "event:create")
                return 0
            if etype == "ForkEvent":
                forkee = (event.get("payload") or {}).get("forkee") or {}
                full = forkee.get("full_name")
                if full:
                    await self._mine_repo(full, 170, "event:fork")
                return 0
            if etype == "PushEvent":
                return await self._push(event)
            if etype == "PullRequestEvent":
                action = (event.get("payload") or {}).get("action")
                if action in ("opened", "synchronize", "reopened", "edited"):
                    return await self._pr(event)
                return 0
            if etype == "IssuesEvent":
                return await self._body(event, "issue")
            if etype == "IssueCommentEvent":
                return await self._body(event, "issue_comment")
            if etype == "CommitCommentEvent":
                return await self._body(event, "commit_comment")
            if etype == "PullRequestReviewCommentEvent":
                return await self._body(event, "pr_review_comment")
            if etype == "PullRequestReviewEvent":
                return await self._body(event, "pr_review")
            if etype == "DiscussionEvent":
                return await self._body(event, "discussion")
            if etype == "ReleaseEvent":
                return await self._body(event, "release")
            if etype == "GollumEvent":
                found = 0
                for page in (event.get("payload") or {}).get("pages") or []:
                    name = page.get("page_name") or page.get("title")
                    if not name:
                        continue
                    url = f"https://github.com/{repo}/wiki/{name}"
                    raw = await self.pool.fetch_raw(url)
                    if raw:
                        for ex in extract_from_text(raw, "wiki"):
                            found += self._store(ex, repo, "wiki", url, "event:wiki")
                        found += self.harvester._store_pairs(raw, repo, "wiki", url, "event:wiki")
                return found
        except Exception as exc:
            log.debug("event %s failed: %s", etype, exc)
        return 0

    async def poll_once(self) -> int:
        found = 0
        seen = 0
        for page in range(1, self.pages + 1):
            if self._stop.is_set():
                break
            try:
                events = await self.pool.get_events(page=page, per_page=100)
            except GitHubError as exc:
                log.debug("events fetch failed: %s", exc)
                break
            if not events:
                break
            for ev in events:
                eid = str(ev.get("id") or "")
                if not eid or not self.db.mark_event(eid, ev.get("type") or "", (ev.get("repo") or {}).get("name") or ""):
                    continue
                seen += 1
                if self.stats:
                    self.stats.inc("events_seen")
                found += await self.process(ev)
        if seen:
            log.info("events: new=%s keys=%s", seen, found)
        return found

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.poll_once()
            except Exception as exc:
                log.debug("events loop error: %s", exc)
            await self._sleep(self.interval)

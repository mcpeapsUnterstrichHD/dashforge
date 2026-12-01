"""Exports: full key lists, per-model lists, proofs, stats and the markdown report."""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .db import Database
from .report import build_report
from .util import atomic_write, ensure_dir

log = logging.getLogger("dashforge.export")


def _dict(row) -> dict:
    return dict(row) if row is not None else {}


def _json(row, field: str, default):
    try:
        v = row[field]
        return json.loads(v) if v else default
    except Exception:
        return default


class Exporter:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.out = settings.exports_dir

    def export_all(self, *, tokens=None, proxies=None, run_stats=None) -> dict:
        ensure_dir(self.out)
        working = [dict(r) for r in self.db.working_rows()]
        auth_only = [
            dict(r)
            for r in self.db.rows_by_status(
                ["auth_only", "arrearage", "exhausted", "no_access", "rate_limited"]
            )
        ]

        # ---- plain key lists -------------------------------------------
        atomic_write(self.out / "working_keys.txt", "\n".join(r["key"] for r in working) + ("\n" if working else ""))
        basic = [dict(r) for r in self.db.rows_by_status(["working_basic"])]
        live = working + basic
        atomic_write(self.out / "live_keys.txt", "\n".join(r["key"] for r in live) + ("\n" if live else ""))
        atomic_write(self.out / "working_basic.txt", "\n".join(r["key"] for r in basic) + ("\n" if basic else ""))
        atomic_write(
            self.out / "working_basic.jsonl",
            "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in basic),
        )

        # ---- csv --------------------------------------------------------
        csv_path = self.out / "working_keys.csv"
        fields = [
            "key",
            "kind",
            "region",
            "best_model",
            "first_working",
            "working_count",
            "provenance",
            "confidence",
            "latency_ms",
            "repo",
            "path",
            "url",
        ]
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            for r in working:
                w.writerow({k: r.get(k) for k in fields})

        # ---- jsonl full --------------------------------------------------
        jsonl = self.out / "working_keys.jsonl"
        with jsonl.open("w", encoding="utf-8") as fh:
            for r in working:
                item = dict(r)
                item["models"] = _json(r, "models", {})
                item["proof"] = _json(r, "proof", {})
                fh.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")

        # ---- auth-only / near misses -------------------------------------
        atomic_write(
            self.out / "auth_only.jsonl",
            "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in auth_only),
        )

        # ---- per-model lists ---------------------------------------------
        by_model_dir = self.out / "by_model"
        ensure_dir(by_model_dir)
        for spec in self.settings.models:
            rows = []
            for r in working:
                models = _json(r, "models", {})
                if (models.get(spec.id) or {}).get("ok"):
                    rows.append(r)
            atomic_write(
                by_model_dir / f"{spec.id}.txt",
                "\n".join(r["key"] for r in rows) + ("\n" if rows else ""),
            )

        # ---- proofs ------------------------------------------------------
        proofs = []
        for r in working:
            p = _json(r, "proof", {})
            if p:
                proofs.append(p)
        atomic_write(
            self.out / "proofs.jsonl",
            "\n".join(json.dumps(p, ensure_ascii=False, default=str) for p in proofs),
        )

        # ---- human-readable proof pack ----------------------------------
        pack: list[str] = [
            "# DashForge — proof pack",
            "",
            f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
            "",
            "Each block is a real flagship completion produced during validation.",
            "",
        ]
        if not working:
            pack.append("_No working keys in this run yet._")
        for i, r in enumerate(working, 1):
            p = _json(r, "proof", {})
            pack.append(f"## {i}. `{r.get('key')}`")
            pack.append("")
            pack.append(f"- Model: **{p.get('model', r.get('best_model'))}** (`{p.get('model_id','')}`)")
            pack.append(f"- Region: `{p.get('region', r.get('region'))}` / `{p.get('region_id','')}`")
            pack.append(f"- Endpoint: `{p.get('endpoint','')}`")
            pack.append(f"- HTTP: `{p.get('http_status')}`  latency: `{p.get('latency_ms')} ms`")
            pack.append(f"- Request ID: `{p.get('request_id')}`")
            pack.append(f"- Usage: `{json.dumps(p.get('usage') or {}, ensure_ascii=False)}`")
            src = p.get("source") or {}
            if src.get("repo"):
                pack.append(f"- Source: [{src.get('repo')}]({src.get('url')}) `{src.get('path')}`")
            pack.append("- Model output:")
            pack.append("")
            pack.append("```text")
            pack.append((p.get("content") or p.get("reasoning") or "")[:1000])
            pack.append("```")
            pack.append("")
        atomic_write(self.out / "proof_pack.md", "\n".join(pack))

        # ---- stats -------------------------------------------------------
        db_stats = self.db.stats()
        query_stats = self.db.query_stats()
        generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        stats = {
            "generated_at": generated,
            "db": db_stats,
            "queries": query_stats,
            "run": run_stats or {},
            "tokens": tokens or [],
            "proxies": proxies or [],
            "counts": {
                "working": len(working),
                "auth_only": len(auth_only),
            },
        }
        atomic_write(self.out / "stats.json", json.dumps(stats, ensure_ascii=False, indent=1, default=str))

        # ---- report ------------------------------------------------------
        report = build_report(
            db_stats,
            self.settings,
            tokens=tokens,
            proxies=proxies,
            run_stats=run_stats,
            query_stats=query_stats,
            generated_at=generated,
        )
        atomic_write(self.out / "report.md", report)
        atomic_write(
            self.out / "README.md",
            "# Exports\n\n"
            "- `working_keys.txt` — полные рабочие ключи (по одному в строке)\n"
            "- `working_keys.csv` — рабочие ключи с метаданными\n"
            "- `working_keys.jsonl` — полные карточки с матрицей моделей и proof\n"
            "- `by_model/*.txt` — ключи, подтверждённые конкретным флагманом\n"
            "- `proofs.jsonl` — только доказательства генерации\n"
            "- `proof_pack.md` — человекочитаемый proof pack с полными ключами и ответами\n"
            "- `auth_only.jsonl` — ключи, прошедшие auth, но без генерации (arrearage/quota/no access)\n"
            "- `stats.json` — машинная статистика\n"
            "- `report.md` — человеческий отчёт (ключи замаскированы)\n",
        )

        log.info("exported %s working keys -> %s", len(working), self.out)
        return {"working": len(working), "auth_only": len(auth_only), "stats": stats, "report": report}

import tempfile
from pathlib import Path

from dashforge.db import Database
from dashforge.harvester import candidate_paths, repo_priority


def test_candidate_paths():
    tree = {
        "tree": [
            {"type": "blob", "path": ".env", "sha": "a", "size": 100},
            {"type": "blob", "path": "backend/.env.local", "sha": "b", "size": 100},
            {"type": "blob", "path": "node_modules/pkg/.env", "sha": "c", "size": 100},
            {"type": "blob", "path": "config/settings.py", "sha": "d", "size": 100},
            {"type": "blob", "path": "README.md", "sha": "e", "size": 100},
            {"type": "dir", "path": "config"},
        ]
    }
    paths = [p[1] for p in candidate_paths(tree)]
    assert ".env" in paths
    assert "backend/.env.local" in paths
    assert "config/settings.py" in paths
    assert all("node_modules" not in p for p in paths)
    ranks = {p[1]: p[0] for p in candidate_paths(tree)}
    assert ranks[".env"] < ranks["config/settings.py"]


def test_repo_priority():
    assert repo_priority('"qwen4-max" "sk-"') == 100
    assert repo_priority('"DASHSCOPE_API_KEY" filename:.env') == 80
    assert repo_priority('"dashscope" "sk-"') == 50
    assert repo_priority('anything') == 10


def test_repo_claim():
    with tempfile.TemporaryDirectory() as td:
        db = Database(Path(td) / "t.db")
        assert db.add_repo("a/b", "q", 10)
        assert not db.add_repo("a/b", "q", 10)
        row = db.claim_repo()
        assert row is not None and row["full_name"] == "a/b"
        db.finish_repo("a/b", 3, 1, "done", "main")
        counts = db.repo_counts()
        assert counts["done"]["n"] == 1
        assert counts["done"]["keys"] == 1
        db.close()

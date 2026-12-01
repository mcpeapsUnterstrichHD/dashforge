from dashforge.classifier import classify
from dashforge.extractor import extract_from_text
from dashforge.harvester import _path_rank, decode_k8s_secret


def test_alnum_key_strong_context():
    key = "sk-" + "Ab3dEf9hIj2lMn5pQr8tUv1wXy4z"
    text = f"DASHSCOPE_API_KEY={key}\n"
    ks = extract_from_text(text, ".env")
    assert any(k.key == key for k in ks)


def test_zhipu_id_secret():
    key = "4806f93a9fa948b3ad0da1ec6f989261.sRf49YGloBNigTox"
    text = f'ZHIPU_API_KEY = "{key}"\n'
    ks = extract_from_text(text, "config.py")
    assert any(k.key == key and k.kind == "zhipu" for k in ks)


def test_path_rank_hotspots():
    assert _path_rank(".streamlit/secrets.toml", "secrets.toml") == 13
    assert _path_rank(".cursor/mcp.json", "mcp.json") == 14
    assert _path_rank(".claude/settings.json", "settings.json") == 14
    assert _path_rank(".env", ".env") == 10
    assert _path_rank(".env.example", ".env.example") == 50
    assert _path_rank("terraform.tfvars", "terraform.tfvars") == 26
    assert _path_rank("main.py", "main.py") == 0


def test_decode_k8s_secret():
    import base64

    val = base64.b64encode(b"sk-" + b"a" * 32).decode()
    text = f"apiVersion: v1\nkind: Secret\nmetadata:\n  name: s\ndata:\n  DASHSCOPE_API_KEY: {val}\n"
    out = decode_k8s_secret(text)
    assert "DASHSCOPE_API_KEY=" in out
    assert "sk-" in out


def test_zhipu_balance_is_arrearage():
    out = classify(429, {}, '{"error":{"code":"1113","message":"余额不足或无可用资源包,请充值。"}}')
    assert out.category == "arrearage"
    assert out.auth_valid

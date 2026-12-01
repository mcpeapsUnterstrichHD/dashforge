from dashforge.extractor import extract_from_text, extract_pairs

KEY = "sk-" + "a1b2c3d4e5f60718293a4b5c6d7e8f90"


def test_pair_dashscope_gateway():
    text = (
        "OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1\n"
        f"OPENAI_API_KEY={KEY}\n"
    )
    pairs = extract_pairs(text, ".env")
    assert any(p["endpoint"].startswith("https://dashscope.aliyuncs.com") and p["key"] == KEY for p in pairs)


def test_pair_one_api():
    text = (
        'BASE_URL="https://one-api.example.com/v1"\n'
        f'API_KEY="{KEY}"\n'
    )
    pairs = extract_pairs(text, "config.yaml")
    assert any(p["key"] == KEY for p in pairs)


def test_openrouter_key():
    k = "sk-or-v1-" + "a" * 24 + "B" * 24
    text = f"OPENROUTER_API_KEY={k}\n"
    ks = extract_from_text(text, ".env")
    assert any(x.key == k and x.kind == "openrouter" for x in ks)


def test_no_pair_without_url():
    text = f"DASHSCOPE_API_KEY={KEY}\n"
    assert extract_pairs(text, ".env") == []

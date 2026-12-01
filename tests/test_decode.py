import base64

from dashforge.extractor import extract_from_text

KEY = "sk-" + "a1b2c3d4e5f60718293a4b5c6d7e8f90"


def test_base64_encoded_key():
    enc = base64.b64encode(KEY.encode()).decode()
    text = f"DASHSCOPE_API_KEY={enc}\n"
    ks = extract_from_text(text, ".env")
    assert any(k.key == KEY for k in ks)


def test_hex_encoded_key():
    enc = KEY.encode().hex()
    text = f"DASHSCOPE_API_KEY={enc}\n"
    ks = extract_from_text(text, ".env")
    assert any(k.key == KEY for k in ks)


def test_basic_auth_key():
    enc = base64.b64encode((KEY + ":").encode()).decode()
    text = f"Authorization: Basic {enc}\n"
    ks = extract_from_text(text, "request.http")
    assert any(k.key == KEY for k in ks)


def test_concatenated_key():
    body = KEY[3:]
    text = f'api_key = "sk-" + "{body}"\n'
    ks = extract_from_text(text, "config.py")
    assert any(k.key == KEY for k in ks)


def test_unicode_escape_key():
    esc = "".join(f"\\x{ord(c):02x}" for c in KEY)
    text = f'DASHSCOPE_API_KEY = "{esc}"\n'
    ks = extract_from_text(text, "config.py")
    assert any(k.key == KEY for k in ks)


def test_moonshot_alnum_key():
    k = "sk-" + "rneB5ACQLxI9cmmcLitwOevuuIgF4DIHhYENtY8DMB5262xg"
    text = f"MOONSHOT_API_KEY={k}\n"
    ks = extract_from_text(text, ".env")
    assert any(x.key == k for x in ks)


def test_k8s_secret_base64_in_extractor():
    enc = base64.b64encode(KEY.encode()).decode()
    text = f"apiVersion: v1\nkind: Secret\ndata:\n  api-key: {enc}\n"
    ks = extract_from_text(text, "secret.yaml")
    assert any(k.key == KEY for k in ks)

from dashforge.aliyun_openapi import extract_api_key, is_auth_error, sign
from dashforge.extractor import extract_from_text


def test_ltai_pair_extraction():
    ak = "LTAI" + "5t6u7v8w9x0y1z2a3b4c"
    secret = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    text = f"accessKeyId={ak}\naccessKeySecret={secret}\n"
    ks = extract_from_text(text, "config.py")
    assert any(k.key == f"{ak}:{secret}" and k.kind == "aliyun_ak" for k in ks)


def test_sign_deterministic():
    params = {"Action": "ListApiKeys", "Version": "2026-02-10", "AccessKeyId": "LTAIabc"}
    s1 = sign("POST", params, "secret")
    s2 = sign("POST", params, "secret")
    assert s1 == s2
    assert isinstance(s1, str) and len(s1) > 20


def test_auth_error_detection():
    assert is_auth_error({"Code": "InvalidAccessKeyId.NotFound", "_http_status": 400})
    assert is_auth_error({"_http_status": 401})
    assert not is_auth_error({"Code": "InvalidParameter", "_http_status": 400})


def test_extract_api_key_nested():
    resp = {"Data": {"ApiKey": "sk-" + "a" * 32}}
    assert extract_api_key(resp) == "sk-" + "a" * 32

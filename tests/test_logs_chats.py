from dashforge.extractor import extract_from_text

KEY = "sk-" + "a1b2c3d4e5f60718293a4b5c6d7e8f90"


def test_aider_chat_history_key():
    text = f"# chat\n\nuser: my dashscope key is {KEY} please debug\n"
    ks = extract_from_text(text, ".aider.chat.history.md")
    assert any(k.key == KEY for k in ks)


def test_har_authorization_key():
    text = (
        '{"log":{"entries":[{"request":{"headers":['
        '{"name":"Authorization","value":"Bearer ' + KEY + '"},'
        '{"name":"Host","value":"dashscope.aliyuncs.com"}]}}]}}'
    )
    ks = extract_from_text(text, "capture.har")
    assert any(k.key == KEY for k in ks)


def test_plain_log_key():
    text = f"2026-12-01 ERROR dashscope request failed key={KEY}\n"
    ks = extract_from_text(text, "debug.log")
    assert any(k.key == KEY for k in ks)

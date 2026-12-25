import json
from unittest.mock import Mock

import pytest

from muse_web_cli.backends.api import ApiBackend
from muse_web_cli.model import exit_for

TOKEN = "user-supplied-token"


def _file(tmp_path, endpoints, mode=0o600):
    path = tmp_path / "muse-credential"
    path.write_text(
        json.dumps(
            {
                "base_url": "https://example.test",
                "auth": {"type": "bearer", "token": TOKEN},
                "endpoints": endpoints,
                "timeout_s": 5,
            }
        ),
        encoding="utf-8",
    )
    path.chmod(mode)
    return path


def _backend(tmp_path, endpoints, transport, **kwargs):
    return ApiBackend(_file(tmp_path, endpoints), transport=transport, **kwargs)


def test_each_capability_maps_a_sample_response(tmp_path):
    seen = []

    def transport(method, url, headers, body, timeout):
        seen.append((method, url, headers["Authorization"], body))
        samples = {
            "/status": {"state": "ok", "pending": 1, "latest_assistant_is_card": False, "headless": None, "missing": []},
            "/messages": {"name": "Muse", "lines": ["user: hi"], "messages": [{"role": "user", "text": "hi", "presentation": False}]},
            "/send": {"attempted": True, "sent": True, "reply": "ok", "presentation": False, "elapsed_ms": 3},
            "/pending": {"items": [{"title": "t", "detail": "d", "time": "now"}]},
            "/upcoming": {"groups": [{"title": "g", "items": [{"name": "n", "time": "t"}]}]},
            "/activity": {"groups": [{"title": "g", "items": [{"title": "t", "detail": "d", "time": "now"}]}]},
            "/memory": {"text": "Facts\n", "sections": ["Facts"]},
            "/chats": {"chats": [{"title": "main", "is_current": True, "kind": "main"}]},
        }
        path = url.split("?", 1)[0].rsplit(".test", 1)[-1]
        return 200, json.dumps(samples[path]).encode()

    endpoints = {
        "status": {"method": "GET", "path": "/status"},
        "messages": {"method": "GET", "path": "/messages"},
        "send": {"method": "POST", "path": "/send"},
        "pending": {"method": "GET", "path": "/pending"},
        "upcoming": {"method": "GET", "path": "/upcoming"},
        "activity": {"method": "GET", "path": "/activity"},
        "memory": {"method": "GET", "path": "/memory"},
        "chats": {"method": "GET", "path": "/chats"},
    }
    backend = _backend(tmp_path, endpoints, transport)
    status = backend.status()
    messages = backend.messages(5)
    sent = backend.send("hello", wait=False, timeout=2)
    assert status["pending"] == 1 and status["backend"] == "api"
    assert messages["messages"][0]["role"] == "user"
    assert "limit=5" in seen[1][1]
    assert sent["reply"] == "ok" and sent["text"] == "hello" and sent["sent"] is True
    assert backend.pending()["count"] == 1
    assert backend.upcoming()["groups"][0]["items"][0]["name"] == "n"
    assert backend.activity()["count"] == 1
    assert backend.memory()["chars"] == len("Facts\n")
    assert backend.chats()["count"] == 1
    assert all(item[2] == f"Bearer {TOKEN}" for item in seen)
    assert TOKEN not in json.dumps(status)


def test_missing_endpoint_is_unsupported_without_a_request(tmp_path):
    def transport(*args):
        raise AssertionError("network")

    payload = _backend(tmp_path, {}, transport).pending()
    assert payload["state"] == "unsupported"
    assert payload["items"] == []
    assert exit_for(payload["state"]) == 4


def test_auth_failure_is_session_expired(tmp_path):
    def transport(method, url, headers, body, timeout):
        return 401, b""

    payload = _backend(tmp_path, {"status": {"method": "GET", "path": "/status"}}, transport).status()
    assert payload["state"] == "session_expired"
    assert exit_for(payload["state"]) == 2
    assert TOKEN not in json.dumps(payload)


def test_server_error_is_exit_3(tmp_path):
    def transport(method, url, headers, body, timeout):
        return 503, b""

    payload = _backend(tmp_path, {"memory": {"method": "GET", "path": "/memory"}}, transport).memory()
    assert payload["state"] == "ui_changed"
    assert payload["text"] == ""
    assert exit_for(payload["state"]) == 3


def test_send_timeout_does_not_post_again(tmp_path):
    posts = []

    def transport(method, url, headers, body, timeout):
        posts.append(method)
        raise TimeoutError()

    payload = _backend(tmp_path, {"send": {"method": "POST", "path": "/send"}}, transport).send("nonce-text", wait=True, timeout=1)
    assert posts == ["POST"]
    assert payload["state"] == "timeout"
    assert payload["attempted"] is True
    assert payload["sent"] is False
    assert payload["hint"] == "nothing was sent again"
    assert payload["text"] == "nonce-text"
    assert exit_for(payload["state"]) == 3


def test_wait_polls_messages_and_does_not_resend(tmp_path):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append((method, url))
        if method == "POST":
            return 200, json.dumps({"sent": True, "attempted": True, "reply": None}).encode()
        rows = [] if len(calls) == 1 else [{"role": "user", "text": "nonce-text"}, {"role": "assistant", "text": "ok"}]
        return 200, json.dumps({"messages": rows}).encode()

    payload = _backend(
        tmp_path,
        {
            "send": {"method": "POST", "path": "/send"},
            "messages": {"method": "GET", "path": "/messages"},
        },
        transport,
        sleep=lambda seconds: None,
    ).send("nonce-text", wait=True, timeout=2)
    assert [item[0] for item in calls].count("POST") == 1
    assert payload["reply"] == "ok"
    assert payload["state"] == "ok"


def test_windows_skips_mode_and_requires_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    path = _file(home, {"status": {"method": "GET", "path": "/status"}}, mode=0o644)

    def transport(method, url, headers, body, timeout):
        return 200, json.dumps({"pending": 0, "latest_assistant_is_card": False, "missing": []}).encode()

    inside = ApiBackend(path, transport=transport, platform="nt", home=home).status()
    assert inside["state"] == "ok"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    moved = outside / "muse-credential"
    path.replace(moved)
    moved.chmod(0o644)
    blocked = ApiBackend(moved, transport=transport, platform="nt", home=home).status()
    assert blocked["state"] == "credential_permissions"
    assert "home" in blocked["error"]
    assert TOKEN not in json.dumps(blocked)


def test_server_error_text_is_scrubbed_and_cannot_claim_exit_4(tmp_path):
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.signaturevalue"

    def transport(method, url, headers, body, timeout):
        payload = {
            "state": "unsupported",
            "error": f"access_token={TOKEN} Bearer {TOKEN} {jwt}",
            "hint": f"'token': '{TOKEN}'",
            "token": TOKEN,
        }
        return 200, json.dumps(payload).encode()

    status = _backend(tmp_path, {"status": {"method": "GET", "path": "/status"}}, transport).status()
    assert status["state"] == "ui_changed"
    assert exit_for(status["state"]) == 3
    assert "token" not in status
    blob = json.dumps(status)
    assert TOKEN not in blob
    assert jwt not in blob


_WAIT_ENDPOINTS = {
    "send": {"method": "POST", "path": "/send"},
    "messages": {"method": "GET", "path": "/messages"},
}


def test_wait_ignores_reply_from_previous_identical_message(tmp_path):
    calls = []
    old = [{"role": "user", "text": "same"}, {"role": "assistant", "text": "old"}]

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        if method == "POST":
            return 200, b'{}'
        rows = old if calls.count("GET") < 3 else old + [{"role": "user", "text": "same"}, {"role": "assistant", "text": "new"}]
        return 200, json.dumps({"messages": rows}).encode()

    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport, sleep=lambda _: None).send("same", wait=True, timeout=2)
    assert result["reply"] == "new"
    assert calls == ["GET", "POST", "GET", "GET"]


def test_wait_ignores_repeated_turns_in_a_wider_poll(tmp_path):
    old = [{"role": "user", "text": "ping"}, {"role": "assistant", "text": "pong"}] * 11
    fresh = [*old, {"role": "user", "text": "ping"}, {"role": "assistant", "text": "new"}]
    transport = Mock(side_effect=[
        (200, json.dumps({"messages": old[-20:]}).encode()),
        (200, b'{}'),
        (200, json.dumps({"messages": old}).encode()),
        (200, json.dumps({"messages": fresh}).encode()),
    ])
    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport, sleep=lambda _: None).send("ping", wait=True, timeout=2)
    assert result["reply"] == "new"
    assert [call.args[0] for call in transport.call_args_list] == ["GET", "POST", "GET", "GET"]


def test_rest_poll_respects_the_same_twenty_row_limit_as_the_snapshot(tmp_path):
    history = [{"role": "user", "text": str(i)} for i in range(20)]
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        if method == "POST":
            history.extend([{"role": "user", "text": "hi"}, {"role": "assistant", "text": "reply"}])
            return 200, b'{}'
        if not url.endswith("?limit=20"):
            return 400, b""
        return 200, json.dumps({"messages": history[-20:]}).encode()

    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport).send("hi", wait=True, timeout=2)
    assert result["reply"] == "reply"
    assert calls == ["GET", "POST", "GET"]


@pytest.mark.parametrize("response", [
    (503, b""), (200, b'{"messages": null}'), (200, b'{"messages": [{"role": {}, "text": "hi"}]}'),
])
def test_wait_snapshot_failure_prevents_send(tmp_path, response):
    transport = Mock(return_value=response)
    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport).send("hi", wait=True, timeout=2)
    assert result["state"] == "ui_changed"
    assert result["attempted"] is False and result["sent"] is False
    assert [call.args[0] for call in transport.call_args_list] == ["GET"]


@pytest.mark.parametrize("response, state", [
    ((401, b""), "session_expired"),
    ((200, b'{"messages": null}'), "ui_changed"),
    ((200, b'{"messages": [{"role": {}, "text": "hi"}]}'), "ui_changed"),
])
def test_wait_poll_failure_preserves_send_confirmation(tmp_path, response, state):
    transport = Mock(side_effect=[(200, b'{"messages": []}'), (200, b'{"sent": true}'), response])
    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport).send("hi", wait=True, timeout=2)
    assert result["state"] == state
    assert result["attempted"] is True and result["sent"] is True
    assert [call.args[0] for call in transport.call_args_list] == ["GET", "POST", "GET"]


@pytest.mark.parametrize("history", [False, True])
def test_wait_returns_direct_send_reply(tmp_path, history):
    endpoints = _WAIT_ENDPOINTS if history else {"send": _WAIT_ENDPOINTS["send"]}
    responses = [(200, b'{"messages": []}')] if history else []
    transport = Mock(side_effect=[*responses, (200, b'{"reply": "direct"}')])
    result = _backend(tmp_path, endpoints, transport).send("hi", wait=True, timeout=2)
    assert result["reply"] == "direct"
    assert [call.args[0] for call in transport.call_args_list] == (["GET", "POST"] if history else ["POST"])


def test_wait_without_send_endpoint_makes_no_request(tmp_path):
    transport = Mock()
    backend = _backend(tmp_path, {"messages": _WAIT_ENDPOINTS["messages"]}, transport)
    assert backend.send("hi", wait=True, timeout=2)["state"] == "unsupported"
    transport.assert_not_called()


def test_wait_does_not_post_after_snapshot_used_the_budget(tmp_path, monkeypatch):
    clock = [0.0]
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        clock[0] += 2
        return 200, b'{"messages": []}'

    monkeypatch.setattr("muse_web_cli.backends.api.time.monotonic", lambda: clock[0])

    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport).send("hi", wait=True, timeout=1)
    assert calls == ["GET"]
    assert result["state"] == "timeout" and not result["attempted"]


def test_wait_skips_a_streaming_rest_reply(tmp_path):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        if method == "POST":
            return 200, b'{}'
        if len(calls) == 1:
            return 200, b'{"messages": []}'
        streaming = len(calls) == 3
        answer = {"role": "assistant", "text": "a" if streaming else "answer", "streaming": streaming}
        return 200, json.dumps({"messages": [{"role": "user", "text": "hi"}, answer]}).encode()

    result = _backend(tmp_path, _WAIT_ENDPOINTS, transport, sleep=lambda _: None).send("hi", wait=True, timeout=2)
    assert result["reply"] == "answer"
    assert calls == ["GET", "POST", "GET", "GET"]


def test_rest_never_sends_or_reads_a_different_chat_when_given_a_session(tmp_path):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        return 200, b'{"messages": [], "reply": "different chat"}'

    backend = _backend(tmp_path, _WAIT_ENDPOINTS, transport)
    read = backend.messages(1, session="side-1")
    sent = backend.send("hi", wait=True, timeout=2, session="side-1")
    assert calls == []
    assert read["state"] == sent["state"] == "ui_changed"
    assert not sent["attempted"] and "--session" in sent["error"]


def test_rest_dropped_response_does_not_claim_no_attempt(tmp_path):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        raise ConnectionResetError()

    backend = _backend(tmp_path, {"send": {"method": "POST", "path": "/send"}}, transport)
    out = backend.send("hi", wait=False, timeout=1)
    assert calls == ["POST"]
    assert out["attempted"] and not out["sent"]
    assert "may have been sent" in out["error"] and out["hint"] == "nothing was sent again"

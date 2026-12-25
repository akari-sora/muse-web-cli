import base64
import json
import os

from muse_web_cli.backends.api import ApiBackend
from muse_web_cli.cli import main
from muse_web_cli.model import exit_for
from muse_web_cli.output import emit

TOKEN = "unit-test-token"


class Script:
    def __init__(self, table, *, fail=None):
        self.table = table
        self.fail = fail or {}
        self.calls = []
        self.sent = False

    def call(self, service, verb, path, *, body, accept_first=False):
        key = path.split("?", 1)[0]
        self.calls.append((service, verb, key, body, accept_first, path))
        if key == "/chat/stream":
            self.sent = True
        if key in self.fail:
            raise self.fail[key]
        status, payload = self.table[key]
        if key == "/chat/history" and self.sent:
            payload = _history_after_send()
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, raw

    def close(self):
        return None


def _file(tmp_path):
    path = tmp_path / "muse-credential"
    path.write_text(
        json.dumps(
            {
                "base_url": "https://hatch.metaaivm.com",
                "vm_id": "vm-unit",
                "auth": {"type": "bearer", "token": TOKEN},
                "timeout_s": 5,
            }
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def _table():
    return {
        "/health": (200, {"ok": True}),
        "/approvals": (
            200,
            {"pending_approvals": [{"display_name": "check", "reason": "d", "requested_at_ms": 1}]},
        ),
        "/chat/history": (
            200,
            {
                "messageIds": ["a", "b"],
                "messagesById": {
                    "a": {"role": "human", "content": "nonce-text"},
                    "b": {"role": "assistant", "content": "ok", "card": True},
                },
            },
        ),
        "/chat/stream": (200, {"accepted": True}),
        "/tasks": (
            200,
            {"schedules": [{"id": "job-1", "title": "morning", "schedule_key": "daily", "next_run_at_utc": 1700000000}]},
        ),
        "/activity": (
            200,
            {"days": [{"date": "today", "activities": [{"title": "note", "type": "goal", "timestamp": "1"}]}]},
        ),
        "/fs/read": (
            200,
            {"len": 18, "data_base64": base64.b64encode(b"Facts\nPreferences").decode("ascii")},
        ),
        "/api/session/list": (
            200,
            {
                "sessions": [
                    {"session_id": "main-1", "title": "主對話", "is_primary": True},
                    {"session_id": "side-1", "title": "副對話", "is_thread": True},
                ]
            },
        ),
        "/api/chats/start": (200, {"chat_id": "side-2", "created": True, "root_agent_id": "agent-1"}),
        "/session/rename": (200, {"ok": True}),
        "/session/delete": (200, {"deleted": True}),
    }


def _history_after_send():
    return {
        "messageIds": ["a", "b", "c", "d"],
        "messagesById": {
            "a": {"role": "human", "content": "nonce-text"},
            "b": {"role": "assistant", "content": "ok", "card": True},
            "c": {"role": "human", "content": "nonce-text"},
            "d": {"role": "assistant", "content": "fresh-ok"},
        },
    }


def _backend(tmp_path, script, **kwargs):
    return ApiBackend(_file(tmp_path), gateway_session=script, sleep=lambda seconds: None, **kwargs)


def test_gateway_covers_every_ui_operation(tmp_path):
    script = Script(_table())
    backend = _backend(tmp_path, script)
    status = backend.status()
    messages = backend.messages(2)
    sent = backend.send("nonce-text", wait=True, timeout=2)
    pending = backend.pending()
    upcoming = backend.upcoming()
    activity = backend.activity()
    memory = backend.memory()
    listed = backend.chats()
    created = backend.chats(action="create", title="新聊天")
    renamed = backend.chats(action="rename", session="side-1", title="改名")
    deleted = backend.chats(action="delete", session="side-1")
    switched = backend.chats(action="switch", session="side-1")
    blob = json.dumps([status, messages, sent, pending, upcoming, activity, memory, listed, created, renamed, deleted, switched])
    assert TOKEN not in blob
    assert status["state"] == "ok" and status["pending"] == 1 and status["latest_assistant_is_card"] is True
    assert messages["messages"][0] == {"role": "user", "text": "nonce-text", "presentation": False}
    assert messages["messages"][1]["presentation"] is True
    assert sent["sent"] is True and sent["reply"] == "fresh-ok"
    assert sum(1 for item in script.calls if item[1] == "POST" and item[2] == "/chat/stream") == 1
    assert pending["count"] == 1
    assert upcoming["groups"][0]["items"][0]["name"] == "morning"
    assert "daily" in upcoming["groups"][0]["items"][0]["time"]
    assert activity["count"] == 1
    assert "Facts" in memory["sections"]
    assert listed["chats"][0]["kind"] == "main" and listed["chats"][0]["session_id"] == "main-1"
    assert created["state"] == "ok" and renamed["state"] == "ok" and deleted["state"] == "ok"
    assert switched["chats"][1]["is_current"] is True
    paths = [item[2] for item in script.calls]
    for path in (
        "/health",
        "/approvals",
        "/chat/history",
        "/chat/stream",
        "/tasks",
        "/activity",
        "/fs/read",
        "/api/session/list",
        "/api/chats/start",
        "/session/rename",
        "/session/delete",
    ):
        assert path in paths
    assert "/navigation/recents/touch" not in paths
    history = [item[5] for item in script.calls if item[2] == "/chat/history"]
    assert history and all("transcript_mode=messages" in item for item in history)
    activity = [item[5] for item in script.calls if item[2] == "/activity"]
    assert activity and "capabilities=ACTIVITY_FEED_GOALS" in activity[0]
    deleted = json.loads(next(item[3] for item in script.calls if item[2] == "/session/delete"))
    assert deleted == {"method": "/api/session/delete", "session_id": "side-1"}
    started = json.loads(next(item[3] for item in script.calls if item[2] == "/api/chats/start"))
    assert started == {}
    renamed_bodies = [json.loads(item[3]) for item in script.calls if item[2] == "/session/rename"]
    assert {"session_id": "side-2", "title": "新聊天"} in renamed_bodies
    assert {"session_id": "side-1", "title": "改名"} in renamed_bodies
    assert exit_for("ok") == 0


def test_gateway_auth_timeout_and_redaction(tmp_path):
    denied = Script({"/health": (401, b"token=unit-test-token")})
    payload = _backend(tmp_path, denied).status()
    assert payload["state"] == "session_expired"
    assert "muse-web-cli credential" in payload["hint"]
    assert "auth.token" not in payload["hint"]
    assert TOKEN not in json.dumps(payload)
    assert exit_for(payload["state"]) == 2

    stalled = Script(_table(), fail={"/chat/stream": TimeoutError()})
    sent = _backend(tmp_path, stalled).send("nonce-text", wait=True, timeout=1)
    assert [item[2] for item in stalled.calls] == ["/chat/history", "/chat/stream"]
    assert sent["state"] == "timeout"
    assert sent["attempted"] is True and sent["sent"] is False
    assert sent["hint"] == "沒有再送一次"
    assert TOKEN not in json.dumps(sent)

    messy = Script({"/health": (500, b"token=unit-test-token")})
    broken = _backend(tmp_path, messy).status()
    assert broken["state"] == "ui_changed"
    assert TOKEN not in json.dumps(broken)
    assert "gateway 拒絕這次操作" in broken["error"]


def test_switch_main_clears_the_saved_chat(tmp_path):
    script = Script(_table())
    backend = _backend(tmp_path, script)
    backend.chats(action="switch", session="side-1")
    again = backend.chats(action="switch", session="main")
    assert again["chats"][0]["is_current"] is True
    assert again["chats"][1]["is_current"] is False
    saved = tmp_path / "muse-current.json"
    assert not saved.exists()


def test_unknown_switch_names_the_next_step(tmp_path):
    script = Script(_table())
    missing = _backend(tmp_path, script).chats(action="switch", session="missing-chat")
    assert missing["state"] == "ui_changed"
    assert "chats" in missing["hint"]
    assert "--switch main" in missing["hint"]
    assert TOKEN not in json.dumps(missing)
    assert not (tmp_path / "muse-current.json").exists()
    assert exit_for(missing["state"]) == 3


def test_gateway_unwraps_result_and_chat_events(tmp_path):
    table = _table()
    table["/chat/history"] = (
        200,
        {
            "ok": True,
            "result": {
                "chat_events": [
                    {"role": "user", "event_name": "message.user", "display_text": "nonce-text"},
                    {"event_name": "message.assistant", "payload": {"display_text": "fresh-ok", "role": "assistant"}},
                ]
            },
        },
    )
    table["/tasks"] = (
        200,
        {"ok": True, "result": {"schedules": [{"id": "job-1", "title": "morning", "schedule_key": "daily"}]}},
    )
    table["/fs/read"] = (200, {"ok": True, "result": {"text": "Facts", "len": 5, "eof": True}})
    script = Script(table)
    backend = _backend(tmp_path, script)
    messages = backend.messages(5)
    assert [item["text"] for item in messages["messages"]] == ["nonce-text", "fresh-ok"]
    assert backend.upcoming()["groups"][0]["items"][0]["name"] == "morning"
    assert "Facts" in backend.memory()["text"]
    refused = Script({"/tasks": (200, {"ok": False, "error": {"message": "method must be set"}})})
    bad = _backend(tmp_path, refused).upcoming()
    assert bad["state"] == "ui_changed"
    assert bad["error"] == "gateway 拒絕這次操作"
    assert "method must be set" not in json.dumps(bad)
    assert TOKEN not in json.dumps(messages) + json.dumps(bad)


def test_browser_mutation_points_at_the_api(tmp_path, capsys):
    code = main(["chats", "--create"], home=tmp_path)
    assert code == 2
    err = capsys.readouterr().err
    assert "muse-web-cli credential" in err
    assert "--backend api" in err


def test_status_history_follows_the_switched_chat(tmp_path):
    script = Script(_table())
    backend = _backend(tmp_path, script)
    backend.chats(action="switch", session="side-1")
    script.calls.clear()
    assert backend.status()["state"] == "ok"
    history = [item[5] for item in script.calls if item[2] == "/chat/history"]
    assert history and "session_id=side-1" in history[0]


def test_switch_accepts_the_id_the_list_prints(tmp_path):
    table = _table()
    table["/api/session/list"] = (200, {"sessions": [{"id": "side-printed", "title": "副對話", "is_thread": True}]})
    script = Script(table)
    backend = _backend(tmp_path, script)
    listed = backend.chats()
    printed = next(item["session_id"] for item in listed["chats"] if item.get("session_id") == "side-printed")
    switched = backend.chats(action="switch", session=printed)
    assert switched["state"] == "ok"
    if os.name != "nt":
        assert (tmp_path / "muse-current.json").stat().st_mode & 0o777 == 0o600


def test_create_names_the_chat_it_created(tmp_path):
    created = _backend(tmp_path, Script(_table())).chats(action="create", title="新聊天")
    assert created["state"] == "ok"
    assert created["created"] == "side-2"


def test_create_without_an_id_is_not_ok(tmp_path):
    table = _table()
    table["/api/chats/start"] = (200, {"created": True})
    script = Script(table)
    created = _backend(tmp_path, script).chats(action="create", title="新聊天")
    assert created["state"] == "ui_changed"
    assert "chats" in created["hint"]
    assert not any(item[2] == "/session/rename" for item in script.calls)


def test_chat_events_role_ignores_author(tmp_path):
    table = _table()
    table["/chat/history"] = (
        200,
        {
            "chat_events": [
                {"author": "assistant", "event_name": "message.user", "text": "from-user"},
                {"role": "user", "author": "assistant", "text": "role-wins"},
            ]
        },
    )
    messages = _backend(tmp_path, Script(table)).messages(5)
    assert [item["role"] for item in messages["messages"]] == ["user", "user"]


def test_wait_does_not_return_the_old_answer(tmp_path):
    old = _table()["/chat/history"][1]
    new = _history_after_send()
    sleeps = []

    class Gate:
        def __init__(self):
            self.history = 0
            self.calls = []

        def call(self, service, verb, path, *, body, accept_first=False):
            key = path.split("?", 1)[0]
            self.calls.append(key)
            if key == "/chat/stream":
                return 200, b"{}"
            self.history += 1
            payload = old if self.history < 3 else new
            return 200, json.dumps(payload).encode()

        def close(self):
            return None

    gate = Gate()
    backend = ApiBackend(_file(tmp_path), gateway_session=gate, sleep=lambda seconds: sleeps.append(seconds))
    sent = backend.send("nonce-text", wait=True, timeout=5)
    assert sleeps
    assert sent["reply"] == "fresh-ok"
    assert sent["presentation"] is False
    assert gate.calls.count("/chat/stream") == 1


def test_wait_returns_a_bad_snapshot_without_sending(tmp_path):
    secret = TOKEN
    body = f'auth_token={secret} {{"token":"{secret}"}} Authorization: Bearer {secret}'.encode()
    script = Script({"/chat/history": (500, body)})
    sent = _backend(tmp_path, script).send("nonce-text", wait=True, timeout=2)
    assert sent["state"] == "ui_changed"
    assert "/chat/stream" not in [item[2] for item in script.calls]
    blob = json.dumps(sent)
    assert secret not in blob
    assert f"auth_token={secret}" not in blob
    assert f"Bearer {secret}" not in blob


def test_wait_returns_a_poll_error_without_sleeping(tmp_path):
    old = _table()["/chat/history"][1]
    secret = TOKEN
    secret_body = f'auth_token={secret} {{"token":"{secret}"}} Authorization: Bearer {secret}'.encode()
    sleeps = []

    class Flip:
        def __init__(self):
            self.history = 0
            self.calls = []

        def call(self, service, verb, path, *, body, accept_first=False):
            key = path.split("?", 1)[0]
            self.calls.append(key)
            if key == "/chat/stream":
                return 200, b"{}"
            self.history += 1
            if self.history == 1:
                return 200, json.dumps(old).encode()
            return 409, secret_body

        def close(self):
            return None

    flip = Flip()
    backend = ApiBackend(_file(tmp_path), gateway_session=flip, sleep=lambda seconds: sleeps.append(seconds))
    sent = backend.send("nonce-text", wait=True, timeout=5)
    assert sent["state"] == "ui_changed"
    assert sleeps == []
    assert flip.calls.count("/chat/stream") == 1
    assert secret not in json.dumps(sent)


def test_typeerror_does_not_resend_the_stream(tmp_path):
    class Once:
        def __init__(self):
            self.calls = []

        def call(self, service, verb, path, *, body):
            self.calls.append(path.split("?", 1)[0])
            if path.split("?", 1)[0] == "/chat/stream":
                return 200, b"{}"
            return 200, json.dumps(_table()["/chat/history"][1]).encode()

        def close(self):
            return None

    once = Once()
    sent = ApiBackend(_file(tmp_path), gateway_session=once, sleep=lambda seconds: None).send("hi", wait=False, timeout=1)
    assert sent["sent"] is True
    assert once.calls.count("/chat/stream") == 1


def test_error_body_secrets_stay_off_both_streams(tmp_path, capsys):
    secret = TOKEN
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.signaturevalue"
    body = f'auth_token={secret} {{"token":"{secret}"}} Authorization: Bearer {secret} {jwt}'.encode()
    payload = _backend(tmp_path, Script({"/health": (500, body)})).status()
    code = emit(payload, as_json=True)
    captured = capsys.readouterr()
    blob = captured.out + captured.err + json.dumps(payload)
    assert code == 3
    assert secret not in blob
    assert jwt not in blob
    assert f"auth_token={secret}" not in blob
    assert f'"token":"{secret}"' not in blob
    assert f"Bearer {secret}" not in blob
    assert "gateway 拒絕這次操作" in captured.out


def _long_history(count, *, tail=()):
    rows = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"old-{i}"} for i in range(count)]
    return {"messages": [*rows, *tail]}


class _Long:
    """History longer than one window. After the send, the reply shows up on the third read."""

    def __init__(self, before, after, *, quiet=0):
        self.before = before
        self.after = after
        self.quiet = quiet
        self.history = 0
        self.calls = []

    def call(self, service, verb, path, *, body, accept_first=False):
        key = path.split("?", 1)[0]
        self.calls.append((key, path))
        if key == "/chat/stream":
            return 200, b"{}"
        self.history += 1
        if self.history > 1 and self.quiet:
            self.quiet -= 1
            raise TimeoutError()
        payload = self.before if self.history < 3 else self.after
        return 200, json.dumps(payload).encode()

    def close(self):
        return None


def test_wait_finds_the_reply_when_the_chat_is_longer_than_the_window(tmp_path):
    old_turn = ({"role": "user", "content": "nonce-text"}, {"role": "assistant", "content": "old-answer"})
    new_turn = ({"role": "user", "content": "nonce-text"}, {"role": "assistant", "content": "fresh-ok"})
    gate = _Long(_long_history(40, tail=old_turn), _long_history(40, tail=(*old_turn, *new_turn)))
    sent = ApiBackend(_file(tmp_path), gateway_session=gate, sleep=lambda seconds: None).send(
        "nonce-text", wait=True, timeout=5
    )
    assert sent["state"] == "ok"
    assert sent["reply"] == "fresh-ok"
    assert [key for key, _ in gate.calls].count("/chat/stream") == 1
    assert gate.history == 3


def test_wait_keeps_going_after_a_quiet_stream_times_out(tmp_path):
    new_turn = ({"role": "user", "content": "nonce-text"}, {"role": "assistant", "content": "fresh-ok"})
    gate = _Long(_long_history(4), _long_history(4, tail=new_turn), quiet=1)
    sleeps = []
    sent = ApiBackend(_file(tmp_path), gateway_session=gate, sleep=lambda seconds: sleeps.append(seconds)).send(
        "nonce-text", wait=True, timeout=5
    )
    assert sent["state"] == "ok"
    assert sent["reply"] == "fresh-ok"
    assert sleeps
    assert [key for key, _ in gate.calls].count("/chat/stream") == 1


def test_a_reply_that_was_streaming_before_the_send_is_not_new():
    from muse_web_cli.backends.gateway import _new_reply

    prior = [{"role": "user", "text": "nonce-text"}, {"role": "assistant", "text": "hal"}]
    grown = [{"role": "user", "text": "nonce-text"}, {"role": "assistant", "text": "half done"}]
    assert _new_reply(prior, grown, "nonce-text") is None
    answered = [*grown, {"role": "user", "text": "nonce-text"}, {"role": "assistant", "text": "fresh-ok"}]
    assert _new_reply(prior, answered, "nonce-text") == ("fresh-ok", False)


def test_delete_and_rename_take_only_listed_side_chats(tmp_path):
    for action, session in (("delete", "main-1"), ("delete", "main"), ("delete", "missing"), ("rename", "missing")):
        script = Script(_table())
        payload = _backend(tmp_path, script).chats(action=action, session=session, title="x")
        assert payload["state"] == "ui_changed", (action, session)
        assert exit_for(payload["state"]) == 3
        assert "沒有送出" in payload["hint"]
        assert not any(item[2] in {"/session/delete", "/session/rename"} for item in script.calls), (action, session)


def test_broken_selection_never_falls_back_to_main(tmp_path):
    script = Script(_table())
    backend = _backend(tmp_path, script)
    saved = tmp_path / "muse-current.json"
    for data in (b"{", b"{}", b'{"session_id":"  "}', b"\xff"):
        saved.write_bytes(data)
        for wait in (False, True):
            out = backend.send("hi", wait=wait, timeout=1)
            assert out["state"] == "ui_changed" and not out["attempted"]
            assert "--switch main" in out["hint"]
        assert backend.messages(1)["state"] == "ui_changed"
        assert script.calls == []
    assert backend.chats(action="switch", session="main")["state"] == "ok"
    assert backend.send("hi", wait=False, timeout=1)["sent"]
    assert "session_id" not in json.loads(script.calls[-1][3])


def test_unreadable_selection_allows_only_explicit_chat(tmp_path):
    script = Script(_table())
    backend = _backend(tmp_path, script)
    (tmp_path / "muse-current.json").mkdir()
    out = backend.send("hi", wait=False, timeout=1)
    assert out["state"] == "ui_changed" and not out["attempted"]
    assert script.calls == []
    assert backend.send("hi", wait=False, timeout=1, session="side-1")["sent"]
    assert json.loads(script.calls[-1][3])["session_id"] == "side-1"
    for target in ("main", "side-1"):
        result = backend.chats(action="switch", session=target)
        assert result["state"] == "ui_changed" and result["hint"]
        assert str(tmp_path) not in json.dumps(result)


def test_gateway_open_failure_is_not_a_send_attempt(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from muse_web_cli.backends import noise

    for failure, state in [(ConnectionRefusedError(), "ui_changed"), (TimeoutError(), "timeout"),
                           (noise.NoiseError("handshake"), "ui_changed")]:
        opening = Mock(side_effect=failure)
        monkeypatch.setattr(noise, "open_socket", opening)
        out = ApiBackend(_file(tmp_path)).send("hi", wait=False, timeout=1)
        assert opening.call_count == 1
        assert out["state"] == state and not out["attempted"] and not out["sent"]
        assert "可能" not in out["error"]


def test_gateway_partial_frame_write_is_still_an_attempt(tmp_path):
    from unittest.mock import Mock

    from muse_web_cli.backends.noise import Session

    session = Session("https://example.test", vm_id="vm-unit", token=TOKEN,
                      app_id="test", notary_token=None, timeout=1)
    session._transport = Mock()
    session._transport.encrypt_request.return_value = [b"frame"]
    session._sock = Mock()
    session._sock.send.side_effect = ConnectionResetError()
    out = _backend(tmp_path, session).send("hi", wait=False, timeout=1)
    assert out["attempted"] and not out["sent"] and "可能" in out["error"]
    session._sock.send.assert_called_once_with(b"frame")


def test_gateway_disconnect_after_post_is_an_attempt_without_retry(tmp_path):
    from muse_web_cli.backends.noise import NoiseError

    for failure in (ConnectionResetError(), NoiseError("socket closed")):
        script = Script(_table(), fail={"/chat/stream": failure})
        out = _backend(tmp_path, script).send("hi", wait=True, timeout=1)
        assert out["state"] != "ok"
        assert out["attempted"] and not out["sent"]
        assert "可能" in out["error"] and "沒有再送一次" in out["hint"]
        assert [call[2] for call in script.calls] == ["/chat/history", "/chat/stream"]


def test_attachment_wait_losing_credential_keeps_sent_status(tmp_path):
    from time import monotonic

    script = Script(_table())
    backend = _backend(tmp_path, script)
    backend.credential.unlink()
    first = {"state": "ok", "sent": True, "attempted": True, "text": "hi", "warning": "return failed"}
    result = backend.wait_reply("hi", first=first, prior=[], session=None, timeout=1, started=monotonic())
    assert result["state"] != "ok" and result["error"]
    assert result["sent"] and result["attempted"] and result["warning"] == "return failed"
    assert not script.calls


def test_slow_gateway_history_does_not_trigger_a_late_send(tmp_path, monkeypatch):
    clock = [0.0]

    class SlowHistory(Script):
        def call(self, *args, **kwargs):
            clock[0] += 2
            return super().call(*args, **kwargs)

    monkeypatch.setattr("muse_web_cli.backends.gateway.time.monotonic", lambda: clock[0])
    script = SlowHistory(_table())
    result = _backend(tmp_path, script).send("hi", wait=True, timeout=1)
    assert [call[2] for call in script.calls] == ["/chat/history"]
    assert result["state"] == "timeout" and not result["attempted"]

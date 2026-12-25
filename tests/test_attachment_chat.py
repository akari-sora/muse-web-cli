"""The window and the reply reader must use the same chat."""

import json
from argparse import Namespace

import pytest

from muse_web_cli import cli
from muse_web_cli.backends.browser import BrowserBackend
from muse_web_cli.config import resolve_settings
from muse_web_cli.errors import PageChanged
from muse_web_cli.flow import WaitResult
from muse_web_cli.model import Message
from muse_web_cli.selectors import EDITOR_CLOSE
from tests.fakes import ok_snapshot
from tests.test_send import AttachDriver, SIDE


@pytest.mark.parametrize("target", [SIDE, "main"])
def test_upload_follows_the_switched_chat(tmp_path, monkeypatch, target):
    settings = resolve_settings(home=tmp_path, environ={}, backend="api")
    folder = settings.paths.credential.parent
    folder.mkdir()
    settings.paths.credential.touch()
    if target == SIDE:
        (folder / "muse-current.json").write_text(json.dumps({"session_id": SIDE}))
    seen = []

    class Api:
        def messages(self, limit, *, session):
            seen.append(session)
            return {"state": "ok", "messages": []}

        def wait_reply(self, text, *, session, first, **kwargs):
            seen.append(session)
            return first

    monkeypatch.setattr(cli, "ApiBackend", lambda path: Api())
    driver = AttachDriver(WaitResult(False, "sent", [Message("user", "hi")]))
    browser = BrowserBackend(driver, headless=True)
    args = Namespace(text="hi", wait=True, timeout=2, session=None)
    out = cli._send_files(settings, browser, args, [("file", "text/plain", b"data")])
    assert out["sent"] and driver.enters == 1
    assert driver.calls[0] == ("open", SIDE if target == SIDE else None)
    assert seen == [target, target]


@pytest.mark.parametrize("initial", ["blank", "editor", "login", "region", "draft"])
def test_api_attachment_waits_for_the_source_chat_before_checking_the_draft(tmp_path, monkeypatch, initial):
    settings = resolve_settings(home=tmp_path, environ={}, backend="api")
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    gate = {"login": "Log in or sign up", "region": "not available in your region"}.get(initial, "")

    class Starting(AttachDriver):
        ready = False

        def snapshot(self):
            if self.ready:
                return ok_snapshot()
            self.ready = initial in ("blank", "draft")
            return ok_snapshot(has_log=False, has_composer=False, gate_text=gate,
                               selectors={"editor": initial == "editor"})

        def click(self, selector):
            assert initial == "editor" and selector == EDITOR_CLOSE
            self.ready = True

        def check_empty_composer(self):
            if not self.ready:
                raise PageChanged("composer")
            if initial == "draft":
                raise PageChanged("composer_not_empty")

    driver = Starting(WaitResult(False, "sent", [Message("user", "hi")]))
    args = Namespace(text="hi", wait=False, timeout=2, session=None)
    out = cli._send_files(settings, BrowserBackend(driver, headless=True), args, [("file", "text/plain", b"x")])
    if initial in ("blank", "editor"):
        assert out["sent"] and driver.enters == 1
    else:
        assert not out["attempted"] and driver.calls == []
        assert out["state"] == {"login": "session_expired", "region": "region_blocked", "draft": "ui_changed"}[initial]
        if initial == "draft":
            assert "not empty" in out["error"]


def test_invalid_selection_stops_before_upload(tmp_path):
    settings = resolve_settings(home=tmp_path, environ={}, backend="api")
    folder = settings.paths.credential.parent
    folder.mkdir()
    (folder / "muse-current.json").write_text("{")
    driver = AttachDriver()
    args = Namespace(text="hi", wait=False, timeout=2, session=None)
    out = cli._send_files(settings, BrowserBackend(driver, headless=True), args, [("file", "text/plain", b"x")])
    assert out["state"] != "ok" and not out["attempted"]
    assert driver.calls == []


def test_open_main_does_not_reload_the_current_draft(monkeypatch):
    from muse_web_cli.driver import CdpPage
    from tests.test_send import _ThreadPage

    monkeypatch.setattr("muse_web_cli.driver.time.sleep", lambda _: None)
    page = _ThreadPage(lambda _: pytest.fail("reloaded the current chat"))
    page.url = "https://muse.ai/"
    CdpPage(page, None).open_thread(None)


@pytest.mark.parametrize("delay", [None, "open", "attach", "insert"])
def test_gateway_upload_uses_remaining_second_in_the_open_chat(tmp_path, monkeypatch, delay):
    from muse_web_cli.driver import CdpPage
    from tests.test_gateway import _file, _Long
    from tests.test_send import _ThreadPage

    settings = resolve_settings(home=tmp_path, environ={}, backend="api")
    settings.paths.credential.parent.mkdir()
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(cli.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cli.time, "sleep", sleep)
    reply = [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "ok"}]
    gateway = _Long({"messages": []}, {"messages": reply})
    api = cli.ApiBackend(_file(settings.paths.credential.parent), gateway_session=gateway)
    monkeypatch.setattr(cli, "ApiBackend", lambda path: api)
    page = _ThreadPage(lambda _: pytest.fail("reloaded main"))
    page.url = "https://muse.ai/"

    class Timed(AttachDriver):
        def open_thread(self, session):
            CdpPage(page, None).open_thread(session)
            if delay == "open":
                sleep(1)

        def attach_files(self, paths):
            super().attach_files(paths)
            sleep(1 if delay == "attach" else 0.5)

        def insert_text(self, text):
            super().insert_text(text)
            if delay == "insert":
                sleep(1)

        def clear_own_draft(self, text):
            self.calls.append(("clear draft", text))

    driver = Timed(WaitResult(False, "sent", [Message("user", "hi")]))
    args = Namespace(text="hi", wait=True, timeout=1, session=None)
    out = cli._send_files(settings, BrowserBackend(driver, headless=True), args, [("file", "text/plain", b"x")])
    if delay is None:
        assert out["reply"] == "ok" and driver.enters == 1 and gateway.history == 3
        assert clock[0] < 1
    else:
        assert out["state"] == "timeout" and not out["attempted"] and driver.enters == 0
        assert gateway.history == 1
        if delay == "open":
            assert driver.calls == ["snapshot"]
        else:
            assert "clear" in driver.calls
            assert (("clear draft", "hi") in driver.calls) == (delay == "insert")


@pytest.mark.parametrize("side", [False, True])
def test_browser_with_no_session_waits_in_the_open_chat(tmp_path, monkeypatch, side):
    settings = resolve_settings(home=tmp_path, environ={}, backend="browser")
    settings.paths.credential.parent.mkdir()
    settings.paths.credential.touch()
    monkeypatch.setattr(cli, "ApiBackend", lambda _: pytest.fail("wrong chat"))
    driver = AttachDriver(WaitResult(False, "reply", [Message("user", "hi"), Message("assistant", "ok", has_actions=True)]))
    if side:
        def snapshot():
            driver.calls.append("snapshot")
            return ok_snapshot(path=f"/thread/{SIDE}", selectors={"log": True, "composer": True})

        driver.snapshot = snapshot
    args = Namespace(text="hi", wait=True, timeout=2, session=None)
    out = cli._send_files(settings, BrowserBackend(driver, headless=True), args, [("file", "text/plain", b"x")])
    assert out["reply"] == "ok" and driver.enters == 1
    assert driver.calls[0] == "snapshot"
    assert not any(isinstance(call, tuple) and call[0] == "open" for call in driver.calls)


@pytest.mark.parametrize("host, path", [("muse.ai", "/"), ("other.example", f"/thread/{SIDE}")])
def test_missing_chat_controls_are_allowed_only_on_a_side_thread(host, path):
    driver = AttachDriver()
    driver.snapshot = lambda: ok_snapshot(host=host, path=path, selectors={"log": True, "composer": True})
    out = BrowserBackend(driver, headless=True).send("hi", wait=True, timeout=2, attach=["file"])
    assert out["state"] == "ui_changed" and not out["attempted"]
    assert driver.calls == []


@pytest.mark.parametrize("target", [SIDE, "main"])
def test_upload_never_navigates_away_from_an_unsent_draft(monkeypatch, target):
    from unittest.mock import Mock

    from muse_web_cli.driver import CdpPage
    from muse_web_cli.selectors import COMPOSER

    monkeypatch.setattr("muse_web_cli.driver.time.sleep", lambda _: None)
    page = Mock()
    page.url = "https://muse.ai/thread/11111111"
    page.locator.return_value.count.return_value = 1
    page.locator(COMPOSER).first.input_value.return_value = "work in progress"
    out = BrowserBackend(CdpPage(page, None), headless=True).send(
        "hi", wait=False, timeout=1, attach=["file"], session=target,
    )
    assert not out["attempted"]
    page.goto.assert_not_called()
    assert "composer" in out["error"]


def test_slow_snapshot_stops_before_upload(tmp_path, monkeypatch):
    settings = resolve_settings(home=tmp_path, environ={}, backend="api")
    settings.paths.credential.parent.mkdir()
    settings.paths.credential.touch()
    clock = [0.0]

    class Api:
        def messages(self, limit, *, session):
            clock[0] += 2
            return {"state": "ok", "messages": []}

    monkeypatch.setattr(cli, "ApiBackend", lambda path: Api())
    monkeypatch.setattr(cli.time, "monotonic", lambda: clock[0])
    driver = AttachDriver()
    args = Namespace(text="hi", wait=True, timeout=1, session=None)
    out = cli._send_files(settings, BrowserBackend(driver, headless=True), args, [("file", "text/plain", b"x")])
    assert driver.calls == []
    assert out["state"] == "timeout" and not out["attempted"]


def test_no_composer_does_not_wait_for_input_or_leave_the_page():
    from unittest.mock import Mock

    from muse_web_cli.driver import CdpPage

    page = Mock()
    page.evaluate.return_value = {"hasLog": True, "present": {"log": True}}
    page.locator.return_value.count.return_value = 0
    page.locator.return_value.first.input_value.side_effect = AssertionError("would wait for a missing input")
    out = BrowserBackend(CdpPage(page, None), headless=True).send(
        "hi", wait=False, timeout=1, attach=["file"], session=SIDE,
    )
    assert out["state"] == "ui_changed" and not out["attempted"]
    assert "not empty" not in out["error"]
    page.goto.assert_not_called()

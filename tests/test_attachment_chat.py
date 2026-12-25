"""The window and the reply reader must use the same chat."""

import json
from argparse import Namespace

import pytest

from muse_web_cli import cli
from muse_web_cli.backends.browser import BrowserBackend
from muse_web_cli.config import resolve_settings
from muse_web_cli.flow import WaitResult
from muse_web_cli.model import Message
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


def test_browser_with_no_session_waits_in_the_open_chat(tmp_path, monkeypatch):
    settings = resolve_settings(home=tmp_path, environ={}, backend="browser")
    settings.paths.credential.parent.mkdir()
    settings.paths.credential.touch()
    monkeypatch.setattr(cli, "ApiBackend", lambda _: pytest.fail("wrong chat"))
    driver = AttachDriver(WaitResult(False, "reply", [Message("user", "hi"), Message("assistant", "ok", has_actions=True)]))
    args = Namespace(text="hi", wait=True, timeout=2, session=None)
    out = cli._send_files(settings, BrowserBackend(driver, headless=True), args, [("file", "text/plain", b"x")])
    assert out["reply"] == "ok" and driver.enters == 1
    assert driver.calls[0] == "snapshot"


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
    page.locator.return_value.count.return_value = 0
    page.locator.return_value.first.input_value.side_effect = AssertionError("would wait for a missing input")
    out = BrowserBackend(CdpPage(page, None), headless=True).send(
        "hi", wait=False, timeout=1, attach=["file"], session=SIDE,
    )
    assert out["state"] == "ui_changed" and not out["attempted"]
    assert "not empty" not in out["error"]
    page.goto.assert_not_called()

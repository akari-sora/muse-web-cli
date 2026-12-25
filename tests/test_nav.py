"""Offline checks for interrupted panel navigation."""

import pytest

from muse_web_cli.errors import PageChanged
from muse_web_cli.nav import read_memory_flow, read_with_tab
from muse_web_cli.selectors import AVATAR_BUTTON, EDITOR_CLOSE, MEMORY_FILE, TAB_ACTIVITY, TAB_IDENTITY, TAB_PENDING


class Panel:
    def __init__(self, fail, *, restore_fails=False):
        self.tab = TAB_ACTIVITY
        self.fail = fail
        self.restore_fails = restore_fails
        self.clicks = []

    def click(self, selector):
        self.clicks.append(selector)
        if selector == self.fail:
            if selector in (TAB_PENDING, TAB_IDENTITY):
                self.tab = selector
            raise RuntimeError("first failure")
        if selector == TAB_ACTIVITY and self.restore_fails:
            raise RuntimeError("restore failure")
        if selector in (TAB_ACTIVITY, TAB_PENDING, TAB_IDENTITY):
            self.tab = selector

    def current(self):
        return self.tab


@pytest.mark.parametrize("restore_fails", [False, True])
def test_target_click_changes_tab_then_fails(restore_fails):
    panel = Panel(TAB_PENDING, restore_fails=restore_fails)
    with pytest.raises(RuntimeError, match="first failure"):
        read_with_tab(panel_open=lambda: True, current_tab=panel.current,
                      click=panel.click, read=lambda: {}, target=TAB_PENDING)
    assert panel.clicks == [TAB_PENDING, TAB_ACTIVITY]
    if not restore_fails:
        assert panel.tab == TAB_ACTIVITY


@pytest.mark.parametrize("fail", [TAB_IDENTITY, MEMORY_FILE])
@pytest.mark.parametrize("restore_fails", [False, True])
def test_memory_open_failure_restores_tab_without_closing_absent_editor(fail, restore_fails):
    panel = Panel(fail, restore_fails=restore_fails)
    with pytest.raises(RuntimeError, match="first failure"):
        read_memory_flow(panel_open=lambda: True, current_tab=panel.current,
                         click=panel.click, read_text=lambda: "text")
    assert panel.clicks == ([TAB_IDENTITY] if fail == TAB_IDENTITY else [TAB_IDENTITY, MEMORY_FILE]) + [TAB_ACTIVITY]
    assert EDITOR_CLOSE not in panel.clicks
    if not restore_fails:
        assert panel.tab == TAB_ACTIVITY


@pytest.mark.parametrize("editor_visible", [True, False])
def test_memory_editor_wait_failure_restores_collapsed_panel(editor_visible):
    from unittest.mock import Mock

    from muse_web_cli.driver import CdpPage

    panel = Panel(None)
    page = Mock()
    driver = CdpPage(page, None)
    visible = True
    page.locator.return_value.count.return_value = int(editor_visible)

    def click(selector):
        nonlocal visible
        panel.click(selector)
        if selector == MEMORY_FILE:
            visible = False
            raise PageChanged("editor")
        if selector == AVATAR_BUTTON:
            visible = True

    driver.click = click
    driver._panel_state = lambda: {"open": visible, "label": "Activity" if visible else None}
    with pytest.raises(PageChanged, match="editor"):
        driver.read_memory()
    close = [EDITOR_CLOSE] if editor_visible else []
    assert panel.clicks == [TAB_IDENTITY, MEMORY_FILE, *close, AVATAR_BUTTON, TAB_ACTIVITY]
    assert visible and panel.tab == TAB_ACTIVITY


def test_missing_target_does_not_click_original():
    panel = Panel(None)

    def click(selector):
        if selector == TAB_PENDING:
            raise PageChanged("pending_tab")
        panel.click(selector)

    with pytest.raises(PageChanged):
        read_with_tab(panel_open=lambda: True, current_tab=panel.current,
                      click=click, read=lambda: {}, target=TAB_PENDING)
    assert panel.clicks == []


def test_read_failure_is_not_masked_by_restore_failure():
    panel = Panel(None, restore_fails=True)

    def read():
        raise RuntimeError("read failure")

    with pytest.raises(RuntimeError, match="read failure"):
        read_with_tab(panel_open=lambda: True, current_tab=panel.current,
                      click=panel.click, read=read, target=TAB_PENDING)


def test_memory_read_failure_is_not_masked_by_close_or_restore_failure():
    panel = Panel(None, restore_fails=True)
    original_click = panel.click

    def click(selector):
        if selector == EDITOR_CLOSE:
            panel.clicks.append(selector)
            raise RuntimeError("close failure")
        original_click(selector)

    def read():
        raise RuntimeError("read failure")

    with pytest.raises(RuntimeError, match="read failure"):
        read_memory_flow(panel_open=lambda: True, current_tab=panel.current,
                         click=click, read_text=read)
    assert panel.clicks == [TAB_IDENTITY, MEMORY_FILE, EDITOR_CLOSE, TAB_ACTIVITY]


def test_restore_failure_after_a_successful_read_is_visible_inside_an_except_block():
    panel = Panel(None, restore_fails=True)
    try:
        raise ValueError("unrelated")
    except ValueError:
        with pytest.raises(RuntimeError, match="restore failure"):
            read_with_tab(panel_open=lambda: True, current_tab=panel.current,
                          click=panel.click, read=lambda: {}, target=TAB_PENDING)

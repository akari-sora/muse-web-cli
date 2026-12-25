"""Clicks are an allowlist. Panel reads always try to restore the original tab."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

from muse_web_cli.errors import PageChanged
from muse_web_cli.selectors import (
    AVATAR_BUTTON,
    COMPOSER,
    EDITOR_CLOSE,
    MEMORY_FILE,
    SIDEBAR_CLOSED_ERROR,
    SIDEBAR_CLOSED_HINT,
    SWITCHER,
    TAB_ACTIVITY,
    TAB_IDENTITY,
    TAB_PENDING,
    TAB_UPCOMING,
    switcher_selectors,
)

ALLOWED_CLICKS = frozenset(
    {
        COMPOSER,
        SWITCHER,
        *switcher_selectors(),
        TAB_PENDING,
        TAB_UPCOMING,
        TAB_ACTIVITY,
        TAB_IDENTITY,
        MEMORY_FILE,
        EDITOR_CLOSE,
        AVATAR_BUTTON,
    }
)


class SafetyError(RuntimeError):
    pass


def guard_click(selector: str) -> None:
    if selector not in ALLOWED_CLICKS:
        raise SafetyError(f"refusing to click: {selector}")


@contextmanager
def _restore_after(action: Callable[[], None]) -> Iterator[None]:
    """Surface a failed restore unless the operation itself already failed."""
    try:
        yield
    except BaseException:
        with suppress(Exception):
            action()
        raise
    else:
        action()


def read_with_tab(*, panel_open: Callable[[], bool], current_tab: Callable[[], str | None], click: Callable[[str], None], read: Callable[[], dict], target: str) -> dict:
    if not panel_open():
        click(AVATAR_BUTTON)
    original = current_tab()
    if original == target:
        return read()
    switched = False

    def restore_tab():
        # A click can change the tab before its wait fails. A missing tab needs no cleanup.
        if original and (switched or current_tab() == target):
            click(original)

    with _restore_after(restore_tab):
        click(target)
        switched = True
        return read()


def read_memory_flow(
    *,
    panel_open: Callable[[], bool],
    current_tab: Callable[[], str | None],
    click: Callable[[str], None],
    read_text: Callable[[], str],
    editor_open: Callable[[], bool] | None = None,
) -> str:
    if not panel_open():
        click(AVATAR_BUTTON)
    original = current_tab()
    switched = False
    opened = False

    def close_editor():
        # The file click can open the editor before its readiness wait fails.
        if opened or (editor_open and editor_open()):
            click(EDITOR_CLOSE)

    def restore_tab():
        if switched and not panel_open():
            click(AVATAR_BUTTON)
        if original and original != TAB_IDENTITY and (switched or current_tab() == TAB_IDENTITY):
            click(original)

    with _restore_after(restore_tab):
        click(TAB_IDENTITY)
        switched = True
        with _restore_after(close_editor):
            click(MEMORY_FILE)
            opened = True
            return read_text()


def read_chats_flow(*, is_open: Callable[[], bool], read: Callable[[], dict]) -> dict:
    """Read the chat list only when the sidebar is already open.

    A closed sidebar is not clicked open and is not closed. The caller reports
    that the list cannot be read.
    """
    if not is_open():
        raise PageChanged("side_chats", hint=SIDEBAR_CLOSED_HINT, error=SIDEBAR_CLOSED_ERROR)
    return read()

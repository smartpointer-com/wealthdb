"""Unit tests for mdsui's click helpers: the activation-strategy ordering
for Chase's MDS controls (zero-box host, open shadow root), `once`, which
counts a click that raised as made, and `role_shown`, which the waits for a
control ask. No browser: the strategies are stubbed.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mdsui  # noqa: E402


class _Inner:
    """A boxed clickable descendant inside the host's open shadow root."""

    def __init__(self, count=1, visible=True, calls=None):
        self._count = count
        self._visible = visible
        self._calls = calls

    @property
    def first(self):
        return self

    def count(self):
        return self._count

    def is_visible(self):
        return self._visible

    def click(self, timeout=None):
        if self._calls is not None:
            self._calls.append("inner-click")


class _Host:
    def __init__(self, calls, inner=None):
        self._calls = calls
        self._inner = inner if inner is not None else _Inner(count=0)

    def locator(self, selector):
        return self._inner


def test_activate_host_click_wins(monkeypatch):
    monkeypatch.setattr(mdsui, "click", lambda *a, **k: True)
    monkeypatch.setattr(mdsui, "_shadow_click",
                        lambda *a, **k: pytest.fail("should not reach shadow"))
    assert mdsui.activate(object(), "#x") is True


def test_activate_shadow_click_wins(monkeypatch):
    # The item's handler is on an element inside the open shadow — clicking it
    # (native .click()) comes before the boxed-descendant path.
    monkeypatch.setattr(mdsui, "click", lambda *a, **k: False)
    monkeypatch.setattr(mdsui, "_shadow_click", lambda *a, **k: True)
    monkeypatch.setattr(mdsui, "first_in_frames",
                        lambda *a, **k: pytest.fail("should not reach host"))
    assert mdsui.activate(object(), "#sms") is True


def test_activate_clicks_boxed_descendant(monkeypatch):
    calls = []
    monkeypatch.setattr(mdsui, "click", lambda *a, **k: False)
    monkeypatch.setattr(mdsui, "_shadow_click", lambda *a, **k: False)
    monkeypatch.setattr(mdsui, "first_in_frames",
                        lambda *a, **k: _Host(calls, _Inner(count=1, calls=calls)))
    assert mdsui.activate(object(), "#sms") is True
    assert calls == ["inner-click"]


def test_activate_none_without_host(monkeypatch):
    monkeypatch.setattr(mdsui, "click", lambda *a, **k: False)
    monkeypatch.setattr(mdsui, "_shadow_click", lambda *a, **k: False)
    monkeypatch.setattr(mdsui, "first_in_frames", lambda *a, **k: None)
    assert mdsui.activate(object(), "#x") is False


class _EvalFrame:
    def __init__(self, url, result):
        self.url = url
        self._result = result

    def evaluate(self, js, arg=None):
        return self._result


class _EvalPage:
    def __init__(self, frames):
        self.frames = frames


def test_deep_click_text_clicks_in_chase_frame():
    # The deep-click JS returns a descriptor string when it clicked; truthy
    # → True. Only chase frames are consulted.
    page = _EvalPage([_EvalFrame("https://secure05c.chase.com/x", "a[role=link]")])
    assert mdsui.deep_click_text(page, "Get a text") is True


def test_deep_click_text_skips_foreign_and_reports_miss():
    assert mdsui.deep_click_text(
        _EvalPage([_EvalFrame("https://evil.example/x", "hit")]), "t") is False
    assert mdsui.deep_click_text(
        _EvalPage([_EvalFrame("https://secure.chase.com/x", None)]), "t") is False


class _RoleFrame:
    def __init__(self, url, count):
        self.url = url
        self._count = count
        self.clicked = False

    def get_by_role(self, role, name=None, exact=False):
        return self

    @property
    def first(self):
        return self

    def count(self):
        return self._count

    def scroll_into_view_if_needed(self, timeout=None):
        pass

    def click(self, timeout=None, trial=False):
        if not trial:
            self.clicked = True


def test_click_role_real_clicks_the_anchor():
    # The first choice: a real Playwright click on get_by_role in the chase
    # frame that has a match.
    hit = _RoleFrame("https://secure05c.chase.com/x", 1)
    page = _EvalPage([_RoleFrame("https://secure.chase.com/x", 0), hit])
    assert mdsui.click_role(page, "link", "Confirm using our mobile app") is True
    assert hit.clicked is True


def test_click_role_skips_foreign_and_missing():
    assert mdsui.click_role(
        _EvalPage([_RoleFrame("https://evil.example/x", 1)]), "link", "x") is False
    assert mdsui.click_role(
        _EvalPage([_RoleFrame("https://secure.chase.com/x", 0)]), "link", "x") is False


class _Row:
    """A frame with one row of a role and a name. As Playwright does,
    get_by_role leaves a hidden row out unless it is asked for."""

    def __init__(self, url="https://secure.chase.com/x", hidden=False):
        self.url = url
        self.hidden = hidden

    def get_by_role(self, role, name=None, include_hidden=False):
        shown = ((role, name) == ("link", "Get a text")
                 and (include_hidden or not self.hidden))
        return types.SimpleNamespace(count=lambda: int(shown))


@pytest.mark.parametrize("frame, shown", [
    (_Row(), True),
    (_Row(url="https://widgets.example.net/x"), False),
    (_Row(hidden=True), False),
])
def test_role_shown_sees_a_visible_row_in_a_chase_frame(frame, shown):
    page = _EvalPage([_RoleFrame("https://secure05c.chase.com/x", 0), frame])
    assert mdsui.role_shown(page, "link", "Get a text") is shown
    assert mdsui.role_shown(page, "link", "Get a call") is False


def test_role_shown_passes_over_a_frame_that_raises():
    # A frame detached by a navigation answers with an error.
    detached = types.SimpleNamespace(url="https://secure.chase.com/x")
    assert mdsui.role_shown(_EvalPage([detached, _Row()]), "link",
                            "Get a text") is True


def test_chase_frames_filters_by_origin():
    page = _EvalPage([
        _EvalFrame("https://widgets.example.net/x", None),      # foreign
        _EvalFrame("https://secure.chase.com/x", None),         # kept
        _EvalFrame("https://secure05c.chase.com/y", None),      # kept
    ])
    hosts = [f.url for f in mdsui.chase_frames(page)]
    assert hosts == ["https://secure.chase.com/x", "https://secure05c.chase.com/y"]


# --- once: a click that raised is not followed by another -----------------

_RAISED = ("Timeout 5000ms exceeded.\nCall log:\n"
           "  - cookie: SYNTHETICSECRET")


class _RaisingClick:
    """A control that passes a trial click, then takes the click and raises,
    the way a navigation that detaches it under the click does. Counts the
    clicks that went out. `covered` fails the actionability checks instead,
    so the trial and the click both raise before anything goes out."""

    def __init__(self, count=1, covered=False):
        self._count = count
        self._covered = covered
        self.clicks = 0

    @property
    def first(self):
        return self

    def count(self):
        return self._count

    def is_visible(self):
        return True

    def scroll_into_view_if_needed(self, timeout=None):
        pass

    def click(self, timeout=None, trial=False):
        if self._covered:
            raise TimeoutError("element is covered by another element")
        if trial:
            return
        self.clicks += 1
        raise TimeoutError(_RAISED)


class _ClickFrame:
    def __init__(self, url, control):
        self.url = url
        self.control = control

    def get_by_role(self, role, name=None, exact=False):
        return self.control


def test_click_role_once_counts_a_raising_click_as_made(caplog):
    raised = _RaisingClick()
    other = _RoleFrame("https://secure05c.chase.com/x", 1)
    page = _EvalPage([_ClickFrame("https://secure.chase.com/x", raised), other])
    with caplog.at_level("WARNING", logger=mdsui.log.name):
        assert mdsui.click_role(page, "button", "Next", once=True) is True
    assert raised.clicks == 1
    assert other.clicked is False
    assert "may have gone out" in caplog.text
    assert "SYNTHETICSECRET" not in caplog.text


def test_click_role_by_default_tries_the_next_frame_after_a_raise():
    # The read-only download walk keeps its retrying behavior.
    raised = _RaisingClick()
    other = _RoleFrame("https://secure05c.chase.com/x", 1)
    page = _EvalPage([_ClickFrame("https://secure.chase.com/x", raised), other])
    assert mdsui.click_role(page, "button", "Next") is True
    assert raised.clicks == 1
    assert other.clicked is True


def test_click_role_once_passes_over_a_control_that_fails_its_trial():
    # Nothing went out on the covered match, so the next frame's match gets
    # the only click.
    covered = _RaisingClick(covered=True)
    other = _RoleFrame("https://secure05c.chase.com/x", 1)
    page = _EvalPage([_ClickFrame("https://secure.chase.com/x", covered), other])
    assert mdsui.click_role(page, "button", "Next", once=True) is True
    assert covered.clicks == 0
    assert other.clicked is True


def test_click_once_misses_a_control_that_fails_its_trial(monkeypatch):
    covered = _RaisingClick(covered=True)
    monkeypatch.setattr(mdsui, "locate", lambda *_a: covered)
    assert mdsui.click(object(), "#next-content", once=True) is False
    assert covered.clicks == 0


def test_click_once_counts_a_raising_click_as_made(monkeypatch):
    raised = _RaisingClick()
    monkeypatch.setattr(mdsui, "locate", lambda *_a: raised)
    assert mdsui.click(object(), "#next-content", once=True) is True
    assert mdsui.click(object(), "#next-content") is False
    assert raised.clicks == 2


class _Match:
    """One match of a selector; its shadow-click script raises when
    `raises`."""

    def __init__(self, calls, raises):
        self._calls = calls
        self._raises = raises

    def evaluate(self, _js):
        self._calls.append(self)
        if self._raises:
            raise RuntimeError("Execution context was destroyed")
        return True


class _Matches:
    def __init__(self, matches):
        self._matches = matches

    def count(self):
        return len(self._matches)

    def nth(self, i):
        return self._matches[i]


class _LocatorFrame:
    def __init__(self, url, matches):
        self.url = url
        self._matches = matches

    def locator(self, _selector):
        return _Matches(self._matches)


def test_shadow_click_once_stops_at_a_raising_match():
    calls = []
    first, second = _Match(calls, raises=True), _Match(calls, raises=False)
    page = _EvalPage([_LocatorFrame("https://secure.chase.com/x", [first, second])])
    assert mdsui._shadow_click(page, "#next-content", once=True) is True
    assert calls == [first]


def test_shadow_click_by_default_tries_the_next_match_after_a_raise():
    calls = []
    first, second = _Match(calls, raises=True), _Match(calls, raises=False)
    page = _EvalPage([_LocatorFrame("https://secure.chase.com/x", [first, second])])
    assert mdsui._shadow_click(page, "#next-content") is True
    assert calls == [first, second]


class _RaisingEvalFrame(_EvalFrame):
    def __init__(self, url, calls):
        super().__init__(url, "button")
        self._calls = calls

    def evaluate(self, js, arg=None):
        self._calls.append(self.url)
        raise RuntimeError("Execution context was destroyed")


def test_deep_click_text_once_stops_at_a_raising_frame():
    calls = []
    page = _EvalPage([_RaisingEvalFrame("https://secure.chase.com/x", calls),
                      _RaisingEvalFrame("https://secure05c.chase.com/x", calls)])
    assert mdsui.deep_click_text(page, "Next", once=True) is True
    assert calls == ["https://secure.chase.com/x"]
    calls.clear()
    assert mdsui.deep_click_text(page, "Next") is False
    assert len(calls) == 2


def test_activate_once_passes_once_down_and_stops_at_a_raising_inner_click(
        monkeypatch):
    seen = []
    monkeypatch.setattr(mdsui, "click",
                        lambda *_a, once=False: seen.append(once) or False)
    monkeypatch.setattr(mdsui, "_shadow_click",
                        lambda *_a, once=False: seen.append(once) or False)
    raised = _RaisingClick()
    monkeypatch.setattr(mdsui, "first_in_frames",
                        lambda *_a: types.SimpleNamespace(locator=lambda _s: raised))
    assert mdsui.activate(object(), "#next-content", once=True) is True
    assert seen == [True, True]
    assert raised.clicks == 1
    assert mdsui.activate(object(), "#next-content") is False
    assert seen[2:] == [False, False]


def test_activate_once_misses_an_inner_control_that_fails_its_trial(
        monkeypatch):
    monkeypatch.setattr(mdsui, "click", lambda *_a, once=False: False)
    monkeypatch.setattr(mdsui, "_shadow_click", lambda *_a, once=False: False)
    covered = _RaisingClick(covered=True)
    monkeypatch.setattr(mdsui, "first_in_frames",
                        lambda *_a: types.SimpleNamespace(locator=lambda _s: covered))
    assert mdsui.activate(object(), "#next-content", once=True) is False
    assert covered.clicks == 0

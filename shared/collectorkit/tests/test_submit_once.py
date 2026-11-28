"""loginform.submit_once: a sign-in or a code goes out with one gesture."""
from __future__ import annotations

import logging
import unittest

from collectorkit import loginform


class Control:
    """A stand-in for a Playwright locator: present or not, visible,
    enabled (or enabled from its `enables_after`-th probe on, or gone after
    its `gone_after`-th), and whether its gesture raises. It is its own
    page, so it also counts the waits between probes."""

    def __init__(self, name, log, *, present=True, visible=True,
                 enabled=True, enables_after=None, gone_after=None,
                 raises=False, probe_raises=False):
        self.name, self.log = name, log
        self.present, self.visible, self.enabled = present, visible, enabled
        self.enables_after, self.gone_after = enables_after, gone_after
        self.raises, self.probe_raises = raises, probe_raises
        self.page, self.probes, self.waits = self, 0, []
        self.timeouts = []

    def count(self):
        if self.probe_raises:
            raise RuntimeError("detached")
        return 1 if self.present else 0

    def is_visible(self):
        return self.visible

    def is_enabled(self, timeout=None):
        self.probes += 1
        if self.gone_after is not None and self.probes > self.gone_after:
            raise RuntimeError("Timeout 250ms exceeded")
        if self.enables_after is not None:
            return self.probes >= self.enables_after
        return self.enabled

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def click(self, timeout=None):
        self.log.append(("click", self.name))
        self.timeouts.append(timeout)
        if self.raises:
            raise RuntimeError("element was detached from the DOM\nCall log:\n"
                               "  - authorization: Bearer SYNTHETICSECRET")

    def press(self, key, timeout=None):
        self.log.append((key, self.name))
        self.timeouts.append(timeout)
        if self.raises:
            raise RuntimeError("target closed")


class SubmitOnce(unittest.TestCase):

    def setUp(self):
        self.done = []

    def control(self, name, **kw):
        return Control(name, self.done, **kw)

    def test_the_first_usable_control_gets_the_one_gesture(self):
        got = loginform.submit_once([(self.control("button"), "click"),
                                     (self.control("field"), "enter")])
        self.assertEqual(got, "click")
        self.assertEqual(self.done, [("click", "button")])

    def test_a_click_that_raises_is_not_followed_by_enter(self):
        with self.assertLogs("collectorkit.loginform", logging.WARNING) as logs:
            got = loginform.submit_once(
                [(self.control("button", raises=True), "click"),
                 (self.control("field"), "enter")], what="the sign-in")
        self.assertEqual(got, "click")
        self.assertEqual(self.done, [("click", "button")])
        text = "\n".join(logs.output)
        self.assertIn("may not have gone out", text)
        self.assertNotIn("SYNTHETICSECRET", text)

    def test_an_enter_that_raises_is_not_followed_by_a_click(self):
        got = loginform.submit_once(
            [(self.control("field", raises=True), "enter"),
             (self.control("button"), "click")])
        self.assertEqual(got, "enter")
        self.assertEqual(self.done, [("Enter", "field")])

    def test_a_control_not_there_or_unusable_is_passed_over(self):
        got = loginform.submit_once([
            (self.control("gone", present=False), "click"),
            (self.control("hidden", visible=False), "click"),
            (self.control("disabled", enabled=False), "click"),
            (self.control("detached", probe_raises=True), "click"),
            (self.control("field"), "enter")])
        self.assertEqual(got, "enter")
        self.assertEqual(self.done, [("Enter", "field")])

    def test_a_button_that_enables_after_the_fill_gets_the_click(self):
        button = self.control("button", enables_after=4)
        got = loginform.submit_once([(button, "click"),
                                     (self.control("field"), "enter")],
                                    timeout_ms=5000)
        self.assertEqual(got, "click")
        self.assertEqual(self.done, [("click", "button")])
        self.assertEqual(button.probes, 4)
        self.assertEqual(len(button.waits), 3)

    def test_a_button_that_stays_disabled_is_passed_over_in_time(self):
        button = self.control("button", enabled=False)
        got = loginform.submit_once([(button, "click"),
                                     (self.control("field"), "enter")],
                                    timeout_ms=2000)
        self.assertEqual(got, "enter")
        self.assertEqual(self.done, [("Enter", "field")])
        self.assertEqual(sum(button.waits), 2000)

    def test_a_button_that_goes_away_while_disabled_is_passed_over(self):
        button = self.control("button", enabled=False, gone_after=1)
        got = loginform.submit_once([(button, "click"),
                                     (self.control("field"), "enter")])
        self.assertEqual(got, "enter")
        self.assertEqual(len(button.waits), 1)

    def test_the_gesture_is_bounded_by_the_timeout(self):
        button, field = self.control("button"), self.control("field")
        loginform.submit_once([(button, "click")], timeout_ms=3000)
        loginform.submit_once([(field, "enter")], timeout_ms=3000)
        self.assertEqual(button.timeouts + field.timeouts, [3000, 3000])

    def test_a_disabled_field_still_takes_enter(self):
        got = loginform.submit_once(
            [(self.control("field", enabled=False), "enter")])
        self.assertEqual(got, "enter")

    def test_nothing_there_sends_nothing(self):
        got = loginform.submit_once(
            [(self.control("gone", present=False), "click")])
        self.assertIsNone(got)
        self.assertEqual(self.done, [])
        self.assertIsNone(loginform.submit_once([]))

    def test_an_unknown_gesture_is_refused(self):
        with self.assertRaises(ValueError):
            loginform.submit_once([(self.control("x"), "tap")])


if __name__ == "__main__":
    unittest.main()

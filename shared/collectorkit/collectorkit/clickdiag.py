"""What stands in a click's way, for the log line of a click that timed out.

A click times out when its control is covered, disabled, has no size, lies
outside the viewport or is gone. Playwright names the cause in its call log,
but the error guard cuts that log, since it repeats the request headers
(collectorkit.cli). :func:`describe_click_target` reads the page's structure
instead: the control's own state and the element at its centre.

Only tag names, ids and class names reach the result, never text or values,
and a run of four or more digits in an id or class reads as ``#``. So no
account data reaches a log line.
"""
from __future__ import annotations

# The probe runs in the page on the control's element. A name is the tag
# with its id and first three classes; a digit run that could be an account
# number is masked.
_PROBE = r"""el => {
  const mask = s => s.replace(/\d{4,}/g, '#');
  const name = n => {
    if (!n) return 'nothing';
    let s = n.tagName.toLowerCase();
    if (n.id) s += '#' + mask(n.id);
    const cls = typeof n.className === 'string' ? n.className.trim() : '';
    if (cls) s += '.' + cls.split(/\s+/).slice(0, 3).map(mask).join('.');
    return s;
  };
  const facts = [];
  if (el.disabled || el.getAttribute('aria-disabled') === 'true') {
    facts.push('is disabled');
  }
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) {
    facts.push('has no size');
  } else {
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) {
      facts.push('lies outside the viewport');
    } else {
      const top = document.elementFromPoint(x, y);
      if (top && top !== el && !el.contains(top)) {
        facts.push('is covered by ' + name(top));
      }
    }
  }
  return name(el) + ' ' + (facts.length ? facts.join(', ') : 'looks clickable');
}"""


def describe_click_target(locator, *, timeout_ms: int = 2000) -> str:
    """One line on why `locator` may not take a click: its first match's
    name and what is wrong with it (disabled, no size, outside the viewport,
    covered by another element), or that it looks clickable. A control not
    on the page, or a page that cannot be read, says so. Never raises."""
    try:
        if not locator.count():
            return "the control is not on the page"
        return str(locator.first.evaluate(_PROBE, timeout=timeout_ms))
    except Exception as exc:  # noqa: BLE001 - a diagnosis must never fail
        return f"the page could not be read ({type(exc).__name__})"

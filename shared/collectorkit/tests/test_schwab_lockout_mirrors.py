"""The two Schwab collectors' lockout landmarks must stay the same code.

schwab-web and schwab-api both sign in through Schwab's gateway SPA, and
both stop at once on its terminal notice page, the route an account lockout
lands on. Each collector carries its own copy of that stop: the route test,
where the notice text renders, and the markers that read it as a lockout,
in its landmarks module; the helpers that find the notice and read its
text, in its login.py. A fix that lands in one copy only would leave the
other collector retrying past a lock notice.

The copies are compared as docstring-stripped ASTs, the normalization
`collectorkit.srcfp` fingerprints parsers with, so a comment or docstring
may differ while the code may not. The login.py helpers name the
landmarks module and one launch helper by each collector's own alias; the
aliases are mapped to one name before the comparison.

This test lives in collectorkit because it is the only suite that runs on
the HOST with the whole tree in view: each collector's pytest sees only its
own directory.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from collectorkit.srcfp import strip_docstrings

REPO = Path(__file__).resolve().parents[3]
SCHWAB_WEB = REPO / "collectors/schwab-web/landmarks.py"
SCHWAB_API = REPO / "collectors/schwab-api/oauth_landmarks.py"

MIRRORED = (
    "is_gateway_notice_url",
    "NOTICE_MESSAGE_SELECTORS",
    "LOCKOUT_TEXT_MARKERS",
    "looks_locked",
)

SCHWAB_WEB_LOGIN = REPO / "collectors/schwab-web/login.py"
SCHWAB_API_LOGIN = REPO / "collectors/schwab-api/login.py"

# The gateway-notice helpers each login.py carries.
NOTICE_HELPERS = (
    "_visible_page_text",
    "_notice_scope",
    "_notice_message",
    "_notice_error",
)

# Each login.py's names for what the helpers call: the landmarks module
# (`import landmarks as schwab`, `import oauth_landmarks as lm`) and
# launch.live_url, which schwab-web reads through its `_live_url` alias.
WEB_ALIASES = {"schwab": "landmarks", "_live_url": "launch.live_url"}
API_ALIASES = {"lm": "landmarks"}


class _Unalias(ast.NodeTransformer):
    """Replace each aliased name with the dotted name it stands for."""

    def __init__(self, aliases: dict[str, str]):
        self.aliases = aliases

    def visit_Name(self, node: ast.Name) -> ast.expr:
        target = self.aliases.get(node.id)
        if target is None:
            return node
        return ast.parse(target, mode="eval").body


def _definition(path: Path, name: str,
                aliases: dict[str, str] | None = None) -> str:
    """`name`'s top-level definition in `path`, as a docstring-stripped,
    position-free AST dump, with `aliases` mapped to their targets."""
    assert path.is_file(), f"module not found at {path}"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found = node.name == name
        elif isinstance(node, ast.Assign):
            found = any(isinstance(t, ast.Name) and t.id == name
                        for t in node.targets)
        else:
            found = False
        if found:
            strip_docstrings(node)
            return ast.dump(_Unalias(aliases or {}).visit(node))
    raise AssertionError(f"{name} not defined at the top level of {path.name}")


@pytest.mark.parametrize("name", MIRRORED)
def test_the_lockout_landmark_is_the_same_code_in_both_collectors(name):
    assert _definition(SCHWAB_WEB, name) == _definition(SCHWAB_API, name), (
        f"{name} differs between {SCHWAB_WEB.relative_to(REPO)} and "
        f"{SCHWAB_API.relative_to(REPO)}: change both copies together")


@pytest.mark.parametrize("name", NOTICE_HELPERS)
def test_the_notice_helper_is_the_same_code_in_both_logins(name):
    web = _definition(SCHWAB_WEB_LOGIN, name, WEB_ALIASES)
    api = _definition(SCHWAB_API_LOGIN, name, API_ALIASES)
    assert web == api, (
        f"{name} differs between {SCHWAB_WEB_LOGIN.relative_to(REPO)} and "
        f"{SCHWAB_API_LOGIN.relative_to(REPO)}: change both copies together")


def test_the_web_live_url_alias_is_the_launch_helper():
    # WEB_ALIASES maps `_live_url` to launch.live_url; that holds only
    # while schwab-web binds it so.
    assert (_definition(SCHWAB_WEB_LOGIN, "_live_url")
            == ast.dump(ast.parse("_live_url = launch.live_url").body[0]))


def test_only_code_counts_as_a_difference(tmp_path):
    base = tmp_path / "a.py"
    base.write_text('MARKERS = ("x",)\n\n\n'
                    'def f(t):\n    """Doc."""\n    return t in MARKERS\n')
    reworded = tmp_path / "b.py"
    reworded.write_text('# A note.\nMARKERS = ("x",)  # why\n\n\n'
                        'def f(t):\n    """Other doc."""\n'
                        '    # step\n    return t in MARKERS\n')
    changed = tmp_path / "c.py"
    changed.write_text('MARKERS = ("x", "y")\n\n\n'
                       'def f(t):\n    """Doc."""\n    return t not in MARKERS\n')
    for name in ("MARKERS", "f"):
        assert _definition(base, name) == _definition(reworded, name)
        assert _definition(base, name) != _definition(changed, name)


def test_an_alias_is_not_a_difference_but_another_name_is(tmp_path):
    web = tmp_path / "web.py"
    web.write_text("def f(p):\n    return schwab.g(_live(p))\n")
    api = tmp_path / "api.py"
    api.write_text("def f(p):\n    return lm.g(launch.live(p))\n")
    other = tmp_path / "other.py"
    other.write_text("def f(p):\n    return lm.h(launch.live(p))\n")
    web_def = _definition(web, "f", {"schwab": "landmarks",
                                     "_live": "launch.live"})
    assert web_def == _definition(api, "f", {"lm": "landmarks"})
    assert web_def != _definition(other, "f", {"lm": "landmarks"})

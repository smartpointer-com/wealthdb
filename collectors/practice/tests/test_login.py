"""The practice bank's sign-in: a password check, a typed code, a session.

The code and the answers are handed in, so no test reads a terminal. The
bank's own lines are collected and held to what a person must see: the
code in one line before it is asked for, the refusal of a wrong code, and
a bounded number of tries.
"""
from __future__ import annotations

import json
import stat
from datetime import timedelta

import pytest
from collectorkit import cli

import login
from conftest import NOW

CODE = "123456"


class Terminal:
    """The person at the terminal: the answers typed, in order, and every
    line the bank printed. With no answer left, the input ends."""

    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.lines: list[str] = []
        self.prompts = 0

    def type(self, prompt: str) -> str:
        self.prompts += 1
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def show(self, line: str) -> None:
        self.lines.append(line)

    def sign_in(self, path, password: str = "any") -> int:
        return login.mint_session(path, password, now=NOW, code=CODE,
                                  input_fn=self.type, output_fn=self.show)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "secrets" / "practice-state.json"


def test_the_right_code_saves_a_session_only_its_owner_reads(path):
    term = Terminal(CODE)
    assert term.sign_in(path) == cli.EXIT_OK
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    state = json.loads(path.read_text())
    assert set(state) == {"saved_at", "expires_at", "session"}
    assert login.session_ends(path) == NOW + timedelta(days=login.SESSION_DAYS)


def test_the_code_is_shown_in_one_line_before_it_is_asked_for(path):
    term = Terminal(CODE)
    term.sign_in(path)
    shown = [line for line in term.lines if CODE in line]
    assert len(shown) == 1
    assert "A real bank sends the code to your phone" in shown[0]
    assert term.prompts == 1


def test_a_code_typed_with_spaces_is_the_same_code(path):
    assert Terminal("123 456").sign_in(path) == cli.EXIT_OK


def test_a_wrong_code_is_refused_and_asked_again(path):
    term = Terminal("000000", "111111", CODE)
    assert term.sign_in(path) == cli.EXIT_OK
    refusals = [line for line in term.lines if "that code is not right" in line]
    assert len(refusals) == 2 and term.prompts == 3
    assert path.is_file()


def test_the_tries_are_bounded(path, caplog):
    term = Terminal("000000", "111111", "222222", CODE)
    assert term.sign_in(path) == cli.EXIT_FAILED
    assert term.prompts == login.CODE_ATTEMPTS
    assert not path.exists()
    assert "practice login" in caplog.text


def test_the_one_refused_password_stops_before_any_code(path, caplog):
    term = Terminal(CODE)
    assert term.sign_in(path, login.REFUSED_PASSWORD) == cli.EXIT_FAILED
    assert term.prompts == 0
    assert not path.exists()
    assert any("password is not right" in line for line in term.lines)
    assert "PRACTICE_PASSWORD" in caplog.text
    assert str(path.with_name("practice.env")) in caplog.text


class Stdin:
    """A stand-in for sys.stdin that is a terminal or is not."""

    def __init__(self, tty: bool):
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def test_no_input_ends_the_sign_in(path, caplog, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin(False))
    assert Terminal().sign_in(path) == cli.EXIT_FAILED
    assert not path.exists()
    assert "Run this at a terminal" in caplog.text


def test_no_code_at_a_terminal_asks_for_a_new_sign_in(path, caplog,
                                                      monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin(True))
    term = Terminal("abc", "abc", "abc")
    assert term.sign_in(path) == cli.EXIT_FAILED
    assert not path.exists()
    assert "at a terminal" not in caplog.text
    assert "For a new code, run" in caplog.text


def test_a_code_of_another_length_is_asked_again_and_costs_no_try(path):
    term = Terminal("12345", CODE)
    assert term.sign_in(path) == cli.EXIT_OK
    assert term.prompts == 2
    assert any("6 digits (got 5)" in line for line in term.lines)
    assert not any("that code is not right" in line for line in term.lines)


def test_every_run_shows_a_code_of_its_own():
    codes = {login.new_code() for _ in range(20)}
    assert len(codes) > 1
    assert all(len(c) == login.CODE_DIGITS and c.isdigit() for c in codes)


def test_check_tells_a_live_session_from_an_ended_one(path, capsys):
    assert login.check_session(path, NOW) == cli.EXIT_FAILED
    assert capsys.readouterr().out == ""
    Terminal(CODE).sign_in(path)
    before = path.read_bytes()
    assert login.check_session(path, NOW + timedelta(days=29)) == cli.EXIT_OK
    assert capsys.readouterr().out == "ALIVE\n"
    assert login.check_session(path, NOW + timedelta(days=31)) == cli.EXIT_FAILED
    assert capsys.readouterr().out == "DEAD\n"
    assert path.read_bytes() == before


@pytest.mark.parametrize("content", ["not json", "[]", "{}",
                                     '{"expires_at": "soon"}'])
def test_a_state_file_that_cannot_be_read_is_no_session(path, content):
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert login.session_ends(path) is None
    assert not login.session_alive(path, NOW)
    assert login.check_session(path, NOW) == cli.EXIT_FAILED


def test_main_needs_both_credentials(path, monkeypatch):
    monkeypatch.delenv("PRACTICE_USERNAME", raising=False)
    monkeypatch.setenv("PRACTICE_PASSWORD", "any")
    assert login.main(["--state-path", str(path)]) == cli.EXIT_USAGE
    assert not path.exists()


def test_main_check_asks_for_nothing(path, monkeypatch):
    monkeypatch.delenv("PRACTICE_USERNAME", raising=False)
    monkeypatch.delenv("PRACTICE_PASSWORD", raising=False)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("asked"))
    assert login.main(["--state-path", str(path), "--check"]) == cli.EXIT_FAILED

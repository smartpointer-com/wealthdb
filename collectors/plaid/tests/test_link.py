"""Tests for the link verb: making an Item through Hosted Link, renewing
one in update mode, settling a sign-in an earlier run left behind, and
what a wait that stops leaves behind. Plaid is the scripted FakePlaid;
time moves only when the code sleeps."""
from __future__ import annotations

import json
import os
import signal
import time

import pytest
from conftest import (
    HOSTED_URL,
    LINK_TOKEN,
    LOGIN_REQUIRED,
    access_token,
    leave_pending,
    link_session,
    linked,
    no_plaid_error,
    plaid_error,
    public_token,
    store,
    will_exchange,
)

import items
import link
import login
import plaidapi


def run(secrets, *argv):
    return link.main(["--secrets-dir", str(secrets), *argv])


# ---- a new Item ----------------------------------------------------------------

def test_a_new_link_stores_the_item(plaid, secrets, capsys, caplog):
    fake = plaid()
    fake.link_docs = [{"link_sessions": []},
                      {"link_sessions": [link_session(finished=False)]},
                      linked()]
    will_exchange(fake)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    path = secrets / "plaid-token-bank.json"
    assert path.stat().st_mode & 0o777 == 0o600
    stored = json.loads(path.read_text())
    assert stored["access_token"] == access_token()
    assert stored["item_id"] == "item-synthetic-1"
    assert stored["environment"] == "sandbox"
    assert stored["institution_id"] == "ins_000"
    assert stored["institution_name"] == "Synthetic Bank"
    assert stored["linked_at"]
    # The sign-in is settled, so its record is gone, and so is the run's
    # hold on it.
    assert sorted(p.name for p in secrets.iterdir()) == ["plaid-token-bank.json"]
    # The stored token is proven with one read.
    assert fake.called("item_get") == [("item_get", access_token())]

    out = capsys.readouterr().out + caplog.text
    assert HOSTED_URL in out
    # What the page's last question means, said before it is opened.
    said = " ".join(out.split())
    assert "wealthdb on your computer is building something new" in said
    assert "you share the data with your own wealthdb, on this computer" in said
    assert ("SmartPointer AG, which publishes wealthdb, receives none of "
            "it") in said
    assert "Linked Synthetic Bank as 'bank'" in out
    assert "The rest of the page can be finished or closed" in out
    assert "Do not open the page again" in out
    for secret in (access_token(), public_token(), LINK_TOKEN):
        assert secret not in out


def test_a_new_item_plaid_reports_an_error_on_is_kept_and_fails(
        plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    fake.item_docs[access_token()] = {"item": {"error": LOGIN_REQUIRED}}
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert items.load_item(secrets, "bank").item_id == "item-synthetic-1"
    assert "bank: needs a new sign-in" in capsys.readouterr().out


def test_the_session_is_written_down_before_its_url_is_shown(
        plaid, secrets, monkeypatch):
    # From the moment the URL is out, the page can make an Item whether or
    # not this process lives to hear of it.
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    seen = {}
    real_say = link.say

    def say(text=""):
        if HOSTED_URL in text:
            seen["pending"] = json.loads(
                (secrets / "plaid-link-bank.json").read_text())
        real_say(text)

    monkeypatch.setattr(link, "say", say)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert seen["pending"]["link_token"] == LINK_TOKEN
    assert seen["pending"]["hosted_link_url"] == HOSTED_URL
    assert seen["pending"]["environment"] == "sandbox"


@pytest.mark.parametrize("argv,required", [
    ([], "transactions"),
    (["--require", "investments"], "investments"),
    (["--require", "liabilities"], "liabilities"),
])
def test_the_link_names_the_required_product(plaid, secrets, argv, required):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox", *argv) == 0
    assert fake.called("new_link") == [("new_link", required, ("US",), 3600)]


def test_the_page_lives_as_long_as_the_wait(plaid, secrets):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox", "--mfa-timeout",
               "7200", "--country-codes", "us, ca") == 0
    assert fake.called("new_link") == [
        ("new_link", "transactions", ("US", "CA"), 7200)]


def test_production_is_the_default_environment(plaid, secrets, capsys):
    fake = plaid("production")
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--new-link") == 0
    assert items.load_item(secrets, "bank").environment == "production"
    out = capsys.readouterr().out
    # A production Item is one of ten for good: the count is stated.
    assert "1 production Item(s)" in out and "does not return" in out
    assert "user_good" not in out


# ---- the question before a new production link ---------------------------------

QUESTION = (
    "This makes a new link at Plaid. On Plaid's Trial plan a team has ten\n"
    "links in all. A link counts once it is made, and removing it does not\n"
    "give its place back. {n} production link(s) are stored on this computer.\n"
    "To try wealthdb without using one, run this with --sandbox.\n")
PROMPT = "Make the new link? [y/N]: "


def a_person_answers(monkeypatch, answer):
    """A person at the terminal who answers the question with `answer`,
    or ends the input for EOFError. Returns the prompts they were shown."""
    shown = []

    def ask(prompt):
        shown.append(prompt)
        if answer is EOFError:
            raise EOFError
        return answer

    monkeypatch.setattr(link, "_on_terminal", lambda: True)
    monkeypatch.setattr(link, "_ask", ask)
    return shown


def no_question(monkeypatch, *, terminal):
    """Fail the test if the question is asked."""
    def ask(prompt):
        raise AssertionError(f"asked: {prompt}")

    monkeypatch.setattr(link, "_on_terminal", lambda: terminal)
    monkeypatch.setattr(link, "_ask", ask)


@pytest.mark.parametrize("answer", ["", "n", "N", "no", "ja", " ", "yes please",
                                    EOFError])
def test_a_new_production_link_asks_first_and_stops_without_a_yes(
        plaid, secrets, capsys, monkeypatch, answer):
    fake = plaid("production")
    shown = a_person_answers(monkeypatch, answer)

    assert run(secrets, "--item", "bank") == 0

    out = capsys.readouterr().out
    assert out.startswith(QUESTION.format(n=0))
    assert shown == [PROMPT]
    assert out.splitlines()[-1] == "No link was made."
    # Plaid was asked nothing, and nothing is left behind.
    assert fake.calls == []
    assert list(secrets.iterdir()) == []


@pytest.mark.parametrize("answer", ["y", "Y", "yes", "YES", " Yes "])
def test_a_yes_makes_the_new_production_link(plaid, secrets, capsys,
                                             monkeypatch, answer):
    fake = plaid("production")
    fake.link_docs = [linked()]
    will_exchange(fake)
    shown = a_person_answers(monkeypatch, answer)

    assert run(secrets, "--item", "bank") == 0

    assert shown == [PROMPT]
    assert len(fake.called("new_link")) == 1
    assert items.load_item(secrets, "bank").environment == "production"
    out = capsys.readouterr().out
    # The question comes before the page's address.
    assert out.startswith(QUESTION.format(n=0))
    assert HOSTED_URL in out and "No link was made." not in out


def test_the_question_counts_the_production_links_stored_here(
        plaid, secrets, capsys, monkeypatch):
    fake = plaid("production")
    store(secrets, "one", environment="production", n=1)
    store(secrets, "two", environment="production", n=2)
    store(secrets, "test", environment="sandbox", n=3)
    a_person_answers(monkeypatch, "n")

    assert run(secrets, "--item", "bank") == 0

    assert QUESTION.format(n=2) in capsys.readouterr().out
    assert fake.calls == []


def test_new_link_answers_yes_without_the_question(plaid, secrets, capsys,
                                                   monkeypatch):
    fake = plaid("production")
    fake.link_docs = [linked()]
    will_exchange(fake)
    no_question(monkeypatch, terminal=True)

    assert run(secrets, "--item", "bank", "--new-link") == 0

    assert len(fake.called("new_link")) == 1
    assert items.load_item(secrets, "bank").environment == "production"
    assert "This makes a new link" not in capsys.readouterr().out


def test_no_terminal_and_no_flag_makes_no_new_production_link(
        plaid, secrets, capsys, monkeypatch):
    fake = plaid("production")
    no_question(monkeypatch, terminal=False)

    assert run(secrets, "--item", "bank") == 2

    said = capsys.readouterr()
    assert said.err == ("plaid: a new production link needs a yes. Run this "
                        "in a terminal, or pass --new-link.\n")
    assert said.out == ""
    assert fake.calls == []
    assert list(secrets.iterdir()) == []


def test_a_renewal_in_production_asks_nothing(plaid, secrets, monkeypatch):
    fake = plaid("production")
    store(secrets, environment="production")
    fake.link_docs = [{"link_sessions": [link_session(
        public_tokens=[public_token()])]}]
    no_question(monkeypatch, terminal=True)

    assert run(secrets, "--item", "bank") == 0

    assert len(fake.called("update_link")) == 1
    assert fake.called("new_link") == []


@pytest.mark.parametrize("terminal", [True, False])
def test_a_sandbox_link_asks_nothing(plaid, secrets, capsys, monkeypatch,
                                     terminal):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    no_question(monkeypatch, terminal=terminal)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert len(fake.called("new_link")) == 1
    assert "This makes a new link" not in capsys.readouterr().out


def test_a_sandbox_institution_asks_nothing(plaid, secrets, monkeypatch):
    fake = plaid()
    will_exchange(fake)
    no_question(monkeypatch, terminal=True)

    assert run(secrets, "--item", "bank", "--sandbox-institution",
               "ins_000") == 0

    assert items.load_item(secrets, "bank").environment == "sandbox"


def test_a_production_page_left_open_is_waited_on_without_the_question(
        plaid, secrets, monkeypatch):
    # The page was opened by an earlier run: this one starts no sign-in.
    fake = plaid("production")
    leave_pending(secrets, plaid.clock, environment="production")
    fake.link_docs = [{"link_sessions": []}, linked()]
    will_exchange(fake)
    no_question(monkeypatch, terminal=False)

    assert run(secrets, "--item", "bank") == 0

    assert fake.called("new_link") == []
    assert items.load_item(secrets, "bank").environment == "production"


def test_login_settles_a_production_sign_in_without_the_question(
        plaid, secrets, monkeypatch):
    fake = plaid("production")
    leave_pending(secrets, plaid.clock, environment="production")
    fake.link_docs = [linked()]
    will_exchange(fake)
    no_question(monkeypatch, terminal=False)

    assert login.main(["--secrets-dir", str(secrets)]) == 0

    assert fake.called("new_link") == []
    assert items.load_item(secrets, "bank").environment == "production"


def test_a_closed_production_page_is_replaced_only_after_a_yes(
        plaid, secrets, capsys, monkeypatch):
    # The earlier page has closed, so a new sign-in would start: it is
    # settled first, then the question stands before the new page.
    fake = plaid("production")
    leave_pending(secrets, plaid.clock, environment="production", age=7200)
    fake.link_docs = [{"link_sessions": []}]
    shown = a_person_answers(monkeypatch, "n")

    assert run(secrets, "--item", "bank") == 0

    assert shown == [PROMPT]
    assert fake.called("new_link") == []
    assert not (secrets / "plaid-link-bank.json").exists()
    assert capsys.readouterr().out.splitlines()[-1] == "No link was made."


def test_the_sandbox_page_names_the_test_login(plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    out = capsys.readouterr().out
    assert "user_good / pass_good" in out
    assert "production Item(s)" not in out


def test_a_session_marked_finished_before_its_result_is_waited_on(
        plaid, secrets):
    # Plaid stamps a session finished before its result can be read; with
    # no exit beside it, that is not yet an answer.
    fake = plaid()
    fake.link_docs = [{"link_sessions": [link_session()]}, linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("link_get")) == 2


def test_a_later_visit_succeeds_after_an_earlier_one_was_closed(
        plaid, secrets, capsys):
    # Plaid lists a token's sessions in no fixed order: here the newer
    # visit comes first, and it is the start time that says so.
    fake = plaid()
    closed = link_session("s0", exited=True, minute=4)
    fake.link_docs = [
        {"link_sessions": [link_session("s1", finished=False, minute=9),
                           closed]},
        {"link_sessions": [link_session("s1", minute=9,
                                        public_tokens=[public_token()]),
                           closed]},
    ]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("link_get")) == 2
    assert "Plaid reports" not in capsys.readouterr().out


def test_an_exit_ends_the_wait_even_beside_a_tab_that_was_just_closed(
        plaid, secrets, capsys):
    # A closed tab never ends its session, so it cannot hold the wait
    # open once a later visit was exited on purpose.
    fake = plaid()
    fake.link_docs = [{"link_sessions": [
        link_session("s1", exited=True, minute=9),
        link_session("s0", finished=False, minute=4)]}]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "closed before the sign-in finished" in capsys.readouterr().out
    # The wait ends on its first read; the stop asks once more.
    assert len(fake.called("link_get")) == 2


def test_an_item_made_before_the_page_was_canceled_is_still_claimed(
        plaid, secrets):
    # Plaid makes the Item when the accounts are confirmed. Canceling
    # the screen after that ends the session in an exit and leaves the
    # Item made: unclaimed, it would hold a slot nothing can reach.
    fake = plaid()
    fake.link_docs = [{"link_sessions": [link_session(
        exited=True, public_tokens=[public_token()])]}]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert items.load_item(secrets, "bank").item_id == "item-synthetic-1"
    assert len(fake.called("link_get")) == 1


def test_an_item_is_claimed_while_its_session_is_still_open(plaid, secrets):
    fake = plaid()
    fake.link_docs = [{"link_sessions": [link_session(
        finished=False, public_tokens=[public_token()])]}]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("link_get")) == 1


def test_the_wait_logs_the_pages_progress_once_per_event(
        plaid, secrets, caplog, capsys):
    fake = plaid()
    opened = ("e1", "OPEN", {"view_name": "CONSENT"})
    chosen = ("e2", "SELECT_INSTITUTION", {
        "institution_id": "ins_000", "institution_name": "Synthetic Bank"})
    failed = ("e3", "ERROR", {"error_code": "INVALID_CREDENTIALS",
                              "error_message": "the credentials were not "
                                               "correct"})
    fake.link_docs = [
        {"link_sessions": [link_session(finished=False, events=[opened])]},
        {"link_sessions": [link_session(finished=False,
                                        events=[opened, chosen, failed])]},
        {"link_sessions": [link_session(events=[opened, chosen, failed],
                                        public_tokens=[public_token()])]},
    ]
    will_exchange(fake)
    with caplog.at_level("INFO"):
        assert run(secrets, "--item", "bank", "--sandbox") == 0
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("sign-in page:")]
    assert lines == ["sign-in page: OPEN (CONSENT)",
                     "sign-in page: SELECT_INSTITUTION",
                     "sign-in page: ERROR (INVALID_CREDENTIALS)"]
    # The error is said once, in Plaid's words, and the wait goes on to
    # the Item the next try made.
    out = capsys.readouterr().out
    said = ("Plaid's sign-in page shows an error: the credentials were not "
            "correct (INVALID_CREDENTIALS).\n"
            "Try again on the page; this command keeps waiting for it.\n")
    assert out.count(said) == 1


def test_passing_faults_do_not_end_the_wait(plaid, secrets, caplog):
    fake = plaid()
    fake.link_docs = [plaidapi.TransportError("URLError: reset"),
                      plaid_error("INTERNAL_SERVER_ERROR", status=500),
                      plaid_error("RATE_LIMIT_EXCEEDED", status=429),
                      no_plaid_error(),
                      linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert caplog.text.count("still waiting") == 4


# ---- a sign-in that does not make an Item ----------------------------------------

def test_an_exit_ends_the_wait_with_plaids_own_words(plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [{"link_sessions": [link_session(exit_error={
        "error_code": "INVALID_CREDENTIALS",
        "error_message": "the provided credentials were not correct",
        "display_message": "The credentials you provided were incorrect."})]}]

    assert run(secrets, "--item", "bank", "--sandbox") == 1

    out = capsys.readouterr().out
    assert "The credentials you provided were incorrect." in out
    assert "INVALID_CREDENTIALS" in out
    assert not (secrets / "plaid-token-bank.json").exists()
    assert fake.called("exchange") == []
    # The page is still good: a later visit can make an Item, which only
    # the record can claim.
    assert (secrets / "plaid-link-bank.json").exists()
    assert "Nothing was linked. The page stays open until " in out
    assert "`wealthdb collect plaid login --sandbox` claims such an Item" in out
    assert "half an hour" in out


def test_a_page_closed_without_an_error_says_so(plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [{"link_sessions": [link_session(exited=True)]}]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "Plaid reports: the page was closed before the sign-in " \
           "finished" in capsys.readouterr().out


def test_a_timeout_ends_with_the_page_and_leaves_nothing_behind(
        plaid, secrets, capsys):
    plaid()                             # no session ever starts
    start = plaid.clock.now
    assert run(secrets, "--item", "bank", "--sandbox", "--mfa-timeout",
               "600") == 1
    assert plaid.clock.now - start >= 600
    out = capsys.readouterr().out
    assert "did not finish within 10 minutes" in out
    assert "Nothing was linked, and nothing is left behind." in out
    assert list(secrets.iterdir()) == []


def test_an_item_made_as_time_ran_out_is_still_claimed(plaid, secrets):
    fake = plaid()
    polls = int(60 / link.POLL_SECONDS) + 1
    fake.link_docs = [{"link_sessions": []}] * polls + [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox", "--mfa-timeout",
               "60") == 0
    assert items.load_item(secrets, "bank").item_id == "item-synthetic-1"
    assert not (secrets / "plaid-link-bank.json").exists()


def test_a_wait_shorter_than_the_page_keeps_its_record(
        plaid, secrets, capsys):
    plaid()
    leave_pending(secrets, plaid.clock, age=60)
    assert run(secrets, "--item", "bank", "--sandbox", "--mfa-timeout",
               "600") == 1
    assert "The page stays open until " in capsys.readouterr().out
    assert (secrets / "plaid-link-bank.json").exists()


def test_a_request_plaid_refuses_is_reported_in_its_words(
        plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [plaid_error(
        "INVALID_FIELD", message="a use case must be selected")]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "INVALID_FIELD: a use case must be selected" in (
        capsys.readouterr().out)


def test_ctrl_c_keeps_the_record_while_the_page_is_open(
        plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [KeyboardInterrupt(), {"link_sessions": []}]
    assert run(secrets, "--item", "bank", "--sandbox") == 130
    out = capsys.readouterr().out
    assert "Stopped." in out
    assert "Nothing was linked. The page stays open until " in out
    assert (secrets / "plaid-link-bank.json").exists()
    assert not items.lock_path(secrets, "bank").exists()


def test_ctrl_c_after_the_page_made_an_item_claims_it(plaid, secrets):
    fake = plaid()
    fake.link_docs = [KeyboardInterrupt(), linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert items.load_item(secrets, "bank").item_id == "item-synthetic-1"
    assert not (secrets / "plaid-link-bank.json").exists()


def test_ctrl_c_after_plaid_forgot_the_sign_in_leaves_nothing_behind(
        plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [KeyboardInterrupt(), plaid_error("INVALID_LINK_TOKEN")]
    assert run(secrets, "--item", "bank", "--sandbox") == 130
    assert "nothing is left behind" in capsys.readouterr().out
    assert list(secrets.iterdir()) == []


@pytest.mark.parametrize("answer", [
    plaidapi.TransportError("URLError: reset"),
    plaid_error("INTERNAL_SERVER_ERROR", status=500)])
def test_a_stop_plaid_cannot_explain_keeps_the_record(
        plaid, secrets, capsys, answer):
    fake = plaid()
    fake.link_docs = [KeyboardInterrupt(), answer]
    assert run(secrets, "--item", "bank", "--sandbox") == 130
    out = capsys.readouterr().out
    assert "Plaid could not say how the sign-in ended" in out
    assert "`wealthdb collect plaid login --sandbox` settles it" in out
    assert (secrets / "plaid-link-bank.json").exists()


def test_a_second_ctrl_c_keeps_the_record(plaid, secrets, capsys):
    fake = plaid()
    fake.link_docs = [KeyboardInterrupt()]      # the last read too
    assert run(secrets, "--item", "bank", "--sandbox") == 130
    assert "`wealthdb collect plaid login --sandbox` settles it" in capsys.readouterr().out
    assert (secrets / "plaid-link-bank.json").exists()


def test_a_name_another_run_works_on_is_left_to_it(plaid, secrets, capsys):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    with items.held(secrets, "bank") as mine:
        assert mine
        assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "Another run is working on the sign-in of 'bank'" in (
        capsys.readouterr().out)
    assert fake.calls == []
    assert (secrets / "plaid-link-bank.json").exists()


# ---- settling a sign-in an earlier run left behind -------------------------------

def test_a_sign_in_that_finished_late_is_claimed_without_a_new_link(
        plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    fake.link_docs = [linked()]
    will_exchange(fake)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert fake.called("new_link") == []
    assert items.load_item(secrets, "bank").item_id == "item-synthetic-1"
    assert not (secrets / "plaid-link-bank.json").exists()


def test_an_open_page_is_reused_and_its_old_exit_is_not_held_against_it(
        plaid, secrets, capsys):
    fake = plaid()
    leave_pending(secrets, plaid.clock, age=600)
    closed = link_session("s0", exited=True)
    fake.link_docs = [
        {"link_sessions": [closed]},            # read when link starts
        {"link_sessions": [closed]},            # first poll: nothing new
        {"link_sessions": [closed, link_session(
            "s1", public_tokens=[public_token()])]},
    ]
    will_exchange(fake)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert fake.called("new_link") == []
    out = capsys.readouterr().out
    assert HOSTED_URL in out
    # 3600 s of lifetime less the 600 s already gone.
    assert "valid for 50 minutes" in out


def test_a_resumed_wait_does_not_replay_the_earlier_visit(
        plaid, secrets, caplog):
    fake = plaid()
    leave_pending(secrets, plaid.clock, age=600)
    closed = link_session("s0", exited=True, minute=4, events=[
        ("e1", "OPEN", {"view_name": "CONSENT"}), ("e2", "EXIT", {})])
    fake.link_docs = [
        {"link_sessions": [closed]},
        {"link_sessions": [closed, link_session(
            "s1", minute=9, public_tokens=[public_token()],
            events=[("e3", "OPEN", {"view_name": "CONSENT"})])]},
    ]
    will_exchange(fake)
    with caplog.at_level("INFO"):
        assert run(secrets, "--item", "bank", "--sandbox") == 0
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("sign-in page:")]
    assert lines == ["sign-in page: OPEN (CONSENT)"]


def test_an_expired_session_with_nothing_to_claim_is_replaced(plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock, age=4000, lifetime=3600)
    fake.link_docs = [{"link_sessions": []}, linked()]
    will_exchange(fake)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert len(fake.called("new_link")) == 1
    assert items.load_item(secrets, "bank") is not None


def test_an_expired_session_that_made_an_item_is_still_claimed(plaid, secrets):
    # Plaid serves a finished session's result for hours after its page
    # has expired; the expiry must not get in the way of claiming it.
    fake = plaid()
    leave_pending(secrets, plaid.clock, age=9000, lifetime=3600)
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert fake.called("new_link") == []


MISSING = object()

# A saved sign-in's expiry, damaged each way a hand edit can: the key gone,
# null, a text, a boolean.
DAMAGED = [pytest.param(MISSING, id="missing"), pytest.param(None, id="null"),
           pytest.param("1800003600", id="text"),
           pytest.param(True, id="bool")]


def damage_expiry(secrets, value=MISSING, name="bank"):
    """Damage a saved sign-in: its file records `value` as the page's
    expiry, or no expiry at all."""
    path = secrets / f"plaid-link-{name}.json"
    doc = json.loads(path.read_text())
    if value is MISSING:
        del doc["expires_at"]
    else:
        doc["expires_at"] = value
    path.write_text(json.dumps(doc))
    return path


def iso(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def test_a_sign_in_without_an_expiry_still_claims_its_item(plaid, secrets):
    # Plaid is asked first, so a damaged file never blocks the claim.
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    damage_expiry(secrets)
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert fake.called("new_link") == []
    assert items.load_item(secrets, "bank") is not None


@pytest.mark.parametrize("value", DAMAGED)
def test_a_sign_in_without_an_expiry_takes_plaids(plaid, secrets, capsys,
                                                   value):
    fake = plaid()
    leave_pending(secrets, plaid.clock, age=600)
    damage_expiry(secrets, value)
    closed = link_session("s0", exited=True)
    fake.link_docs = [
        {"link_sessions": [closed],
         "expiration": iso(plaid.clock.time() + 3000)},
        {"link_sessions": [closed, link_session(
            "s1", public_tokens=[public_token()])]},
    ]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert fake.called("new_link") == []
    assert "valid for 50 minutes" in capsys.readouterr().out


def test_a_sign_in_whose_stated_expiry_has_passed_is_replaced(plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    damage_expiry(secrets)
    fake.link_docs = [
        {"link_sessions": [], "expiration": iso(plaid.clock.time() - 60)},
        linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("new_link")) == 1


@pytest.mark.parametrize("stated", [None, "not a time", 1800003600])
@pytest.mark.parametrize("value", DAMAGED)
def test_a_sign_in_with_no_expiry_anywhere_changes_nothing(
        plaid, secrets, capsys, stated, value):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    path = damage_expiry(secrets, value)
    before = path.read_bytes()
    fake.link_docs = [{"link_sessions": [], "expiration": stated}]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "records no usable expiry" in capsys.readouterr().out
    assert path.read_bytes() == before
    assert fake.called("new_link") == []


def test_the_files_own_expiry_comes_before_plaids(plaid, secrets, capsys):
    fake = plaid()
    leave_pending(secrets, plaid.clock, age=600)
    fake.link_docs = [
        {"link_sessions": [], "expiration": iso(plaid.clock.time() + 600)},
        linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert "valid for 50 minutes" in capsys.readouterr().out


def test_a_sign_in_without_an_expiry_beside_its_item_is_dropped(
        plaid, secrets):
    fake = plaid()
    store(secrets)
    leave_pending(secrets, plaid.clock)
    damage_expiry(secrets)
    fake.link_docs = [{"link_sessions": []},
                      {"link_sessions": [link_session("s9", minute=9)]}]
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("update_link")) == 1
    assert not (secrets / "plaid-link-bank.json").exists()


def test_a_sign_in_without_an_expiry_plaid_no_longer_knows_is_replaced(
        plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    damage_expiry(secrets)
    fake.link_docs = [plaid_error("INVALID_LINK_TOKEN"), linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("new_link")) == 1


def test_a_session_plaid_no_longer_knows_is_replaced(plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    fake.link_docs = [plaid_error("INVALID_LINK_TOKEN"), linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("new_link")) == 1


def test_a_refusal_that_is_not_about_the_link_token_keeps_the_session(
        plaid, secrets, capsys):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    before = (secrets / "plaid-link-bank.json").read_bytes()
    fake.link_docs = [plaid_error(
        "INVALID_API_KEYS", message="invalid client_id or secret provided")]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "INVALID_API_KEYS" in capsys.readouterr().out
    assert (secrets / "plaid-link-bank.json").read_bytes() == before
    assert fake.called("new_link") == []


def test_a_passing_fault_does_not_discard_the_saved_session(
        plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    fake.link_docs = [plaid_error("INTERNAL_SERVER_ERROR", status=500)]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert (secrets / "plaid-link-bank.json").exists()
    assert fake.called("new_link") == []


def test_an_item_claimed_by_an_earlier_run_is_not_stored_twice(
        plaid, secrets):
    # The earlier run died after writing the token and before removing
    # the session's record.
    fake = plaid()
    store(secrets)
    before = (secrets / "plaid-token-bank.json").read_bytes()
    leave_pending(secrets, plaid.clock)
    fake.link_docs = [linked()]
    will_exchange(fake)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert (secrets / "plaid-token-bank.json").read_bytes() == before
    assert [i.name for i in items.list_items(secrets)] == ["bank"]
    assert not (secrets / "plaid-link-bank.json").exists()
    # Settled, not renewed: no update-mode page was opened.
    assert fake.called("update_link") == []


def test_a_public_token_plaid_refuses_ends_that_sign_in(
        plaid, secrets, capsys):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    fake.link_docs = [linked()]
    fake.exchanges[public_token()] = plaid_error(
        "INVALID_PUBLIC_TOKEN", message="the public token has expired")

    assert run(secrets, "--item", "bank", "--sandbox") == 1

    out = capsys.readouterr().out
    assert "can no longer be claimed" in out
    assert "the public token has expired" in out
    assert "Synthetic Bank" in out
    # Kept, the record would fail the same way on every later run.
    assert not (secrets / "plaid-link-bank.json").exists()
    assert not (secrets / "plaid-token-bank.json").exists()


@pytest.mark.parametrize("answer, said", [
    (plaid_error("INTERNAL_SERVER_ERROR", status=500), "Plaid reports: "),
    (plaidapi.TransportError("URLError: reset"), "No answer from Plaid: "),
    # A refusal of the app keys, and a proxy's page: neither says that the
    # public token is gone.
    (plaid_error("INVALID_API_KEYS"), "Plaid reports: "),
    (no_plaid_error(), "Plaid reports: ")])
def test_a_fault_at_the_exchange_keeps_the_session_for_a_retry(
        plaid, secrets, capsys, answer, said):
    fake = plaid()
    fake.link_docs = [linked()]
    fake.exchanges[public_token()] = answer
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert (secrets / "plaid-link-bank.json").exists()
    out = capsys.readouterr().out
    assert said in out
    assert "can no longer be claimed" not in out
    # The Item waits to be claimed, and the run says how and until when.
    assert ("The sign-in's record stays. `wealthdb collect plaid login "
            "--sandbox` settles it") in out
    assert "within half an hour of the sign-in" in out

    # The next run claims it.
    will_exchange(fake)
    assert login.main(["--secrets-dir", str(secrets), "--sandbox"]) == 0
    assert items.load_item(secrets, "bank").item_id == "item-synthetic-1"


def test_a_ctrl_c_at_the_exchange_waits_for_the_token_file(
        plaid, secrets, capsys):
    # Plaid answers the access token once. A Ctrl-C that comes with the
    # answer stops the run only after the token is stored.
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    answer = fake.exchange_public_token

    def interrupted(token):
        doc = answer(token)
        os.kill(os.getpid(), signal.SIGINT)
        return doc

    fake.exchange_public_token = interrupted
    before = signal.getsignal(signal.SIGINT)
    assert run(secrets, "--item", "bank", "--sandbox") == 130
    assert signal.getsignal(signal.SIGINT) is before
    assert items.load_item(secrets, "bank").access_token == access_token()
    assert "Stopped." in capsys.readouterr().out


def test_the_token_is_on_the_disk_before_the_record_goes(
        plaid, secrets, monkeypatch):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    synced = []
    real = os.fsync

    def fsync(fd):
        assert (secrets / "plaid-link-bank.json").exists()
        synced.append(os.fstat(fd).st_ino)
        real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    # The file first, then the folder that names it.
    assert synced == [(secrets / "plaid-token-bank.json").stat().st_ino,
                      secrets.stat().st_ino]
    assert not (secrets / "plaid-link-bank.json").exists()


# ---- more than one Item, and tokens that cannot be kept ---------------------------

def test_a_second_item_of_one_sign_in_gets_a_name_of_its_own(
        plaid, secrets, capsys):
    # One visit to the hosted page can make a second Item. Each Item is a
    # slot spent and a token that exists once, so both are kept.
    fake = plaid()
    fake.link_docs = [{"link_sessions": [link_session(
        public_tokens=[public_token(n=1), public_token(n=2)])]}]
    will_exchange(fake, 1)
    will_exchange(fake, 2)

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert {i.name: i.item_id for i in items.list_items(secrets)} == {
        "bank": "item-synthetic-1", "bank-2": "item-synthetic-2"}
    assert "Two stored Items are at the same institution" in (
        capsys.readouterr().out)


def test_one_item_reported_twice_is_stored_once(plaid, secrets):
    # The same link shows up under `results` and under the older
    # `on_success`.
    fake = plaid()
    session_doc = link_session(public_tokens=[public_token()])
    session_doc["on_success"] = {"public_token": public_token(),
                                 "metadata": {"institution": None}}
    fake.link_docs = [{"link_sessions": [session_doc]}]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert len(fake.called("exchange")) == 1
    assert [i.name for i in items.list_items(secrets)] == ["bank"]


def test_a_token_that_cannot_be_written_is_revoked(
        plaid, secrets, monkeypatch, capsys):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)

    def no_space(secrets_dir, item):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(items, "save_item", no_space)

    assert run(secrets, "--item", "bank", "--sandbox") == 1

    assert fake.called("item_remove") == [("item_remove", access_token())]
    out = capsys.readouterr().out
    assert "could not be written" in out and "No space left" in out
    assert "Plaid has revoked it" in out
    assert access_token() not in out


def test_a_failed_revoke_is_reported_too(plaid, secrets, monkeypatch, capsys):
    fake = plaid()
    fake.link_docs = [linked()]
    will_exchange(fake)
    fake.remove_answer = plaid_error("INTERNAL_SERVER_ERROR", status=500)
    monkeypatch.setattr(
        items, "save_item",
        lambda d, i: (_ for _ in ()).throw(OSError(13, "Permission denied")))
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "did not revoke it either" in capsys.readouterr().out


# ---- an Item that exists: update mode ---------------------------------------------

def test_an_existing_item_is_renewed_and_not_linked_again(
        plaid, secrets, capsys):
    fake = plaid()
    store(secrets)
    before = (secrets / "plaid-token-bank.json").read_bytes()
    # A completed renewal reports a public token, as a new link does.
    fake.link_docs = [{"link_sessions": [link_session(finished=False)]},
                      {"link_sessions": [link_session(
                          public_tokens=[public_token()])]}]

    assert run(secrets, "--item", "bank", "--sandbox") == 0

    assert fake.called("update_link") == [
        ("update_link", access_token(), ("US",), 3600)]
    assert fake.called("new_link") == []
    assert fake.called("exchange") == []
    # Update mode keeps the Item and its token.
    assert (secrets / "plaid-token-bank.json").read_bytes() == before
    assert not (secrets / "plaid-link-bank.json").exists()
    out = capsys.readouterr().out
    assert "update mode" in out and "makes no new one" in out
    assert "bank: ok" in out


def test_a_renewal_that_was_closed_reports_failure(plaid, secrets, capsys):
    fake = plaid()
    store(secrets)
    fake.link_docs = [{"link_sessions": [link_session(exited=True)]}]
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "The renewal did not finish" in capsys.readouterr().out
    assert fake.called("item_get") == []


def test_a_renewal_completed_on_a_second_visit_succeeds(plaid, secrets):
    fake = plaid()
    store(secrets)
    fake.link_docs = [{"link_sessions": [
        link_session("s1", minute=9),
        link_session("s0", exited=True, minute=4)]}]
    assert run(secrets, "--item", "bank", "--sandbox") == 0


def test_ctrl_c_during_a_renewal_names_no_record(plaid, secrets, capsys):
    # Update mode writes no sign-in record, so none stays behind.
    fake = plaid()
    store(secrets)
    fake.link_docs = [KeyboardInterrupt()]
    assert run(secrets, "--item", "bank", "--sandbox") == 130
    out = capsys.readouterr().out
    assert "Stopped." in out and "record stays" not in out


@pytest.mark.parametrize("code,hint", [
    ("ITEM_NOT_FOUND", "`wealthdb collect plaid link --item NEW-NAME --sandbox`"),
    ("INVALID_ACCESS_TOKEN", "A new link does not repair this."),
])
def test_a_renewal_plaid_refuses_says_what_to_do(plaid, secrets, capsys,
                                                 code, hint):
    fake = plaid()
    store(secrets)
    fake.update_link_answer = plaid_error(code)
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    out = capsys.readouterr().out
    assert f"Plaid reports: /synthetic: {code}" in out and hint in out
    assert fake.called("link_get") == []


def test_a_renewal_plaid_refuses_for_another_reason_shows_plaids_text(
        plaid, secrets, capsys):
    fake = plaid()
    store(secrets)
    fake.update_link_answer = plaid_error("INVALID_FIELD",
                                          message="synthetic refusal")
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert ("Plaid reports: /synthetic: INVALID_FIELD: synthetic refusal"
            in capsys.readouterr().out)


def test_a_renewed_item_plaid_still_faults_reports_failure(
        plaid, secrets, capsys):
    fake = plaid()
    store(secrets)
    fake.link_docs = [{"link_sessions": [link_session()]}]
    fake.item_docs[access_token()] = {"item": {"error": LOGIN_REQUIRED}}
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    out = capsys.readouterr().out
    assert "bank: needs a new sign-in" in out
    assert "ITEM_LOGIN_REQUIRED: the login details of this item" in out
    assert "`wealthdb collect plaid link --item bank --sandbox` renews the sign-in." in out


@pytest.mark.parametrize("argv", [
    ["--require", "investments"],
    ["--sandbox-institution", "ins_000"],
])
def test_a_new_item_flag_is_refused_for_an_existing_item(
        plaid, secrets, argv):
    fake = plaid()
    store(secrets)
    with pytest.raises(SystemExit, match="exists and keeps the products"):
        run(secrets, "--item", "bank", "--sandbox", *argv)
    assert fake.calls == []


@pytest.mark.parametrize("argv", [
    ["--require", "investments"],
    ["--sandbox-institution", "ins_000"],
])
def test_a_new_item_flag_is_refused_while_a_sign_in_is_open(
        plaid, secrets, argv):
    # The open page can still make an Item, so its record must stay, and
    # the page cannot take the flag.
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    with pytest.raises(SystemExit, match="requires transactions is open"):
        run(secrets, "--item", "bank", "--sandbox", *argv)
    assert [c[0] for c in fake.calls] == ["link_get"]
    assert (secrets / "plaid-link-bank.json").exists()


def test_an_open_sign_in_resumes_under_the_product_it_requires(
        plaid, secrets):
    fake = plaid()
    leave_pending(secrets, plaid.clock)
    fake.link_docs = [{"link_sessions": []}, linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox", "--require",
               "transactions") == 0
    assert fake.called("new_link") == []


def test_a_damaged_token_file_stops_a_new_sign_in_before_it_starts(
        plaid, secrets, capsys):
    # Storing the new Item would fail on it after the sign-in had made
    # the Item, which a public token's half hour may not outlive.
    fake = plaid()
    (secrets / "plaid-token-broker.json").write_text("{")
    assert run(secrets, "--item", "bank", "--sandbox") == 1
    assert "plaid-token-broker.json exists but cannot be read" in (
        capsys.readouterr().out)
    assert fake.calls == []
    assert not (secrets / "plaid-link-bank.json").exists()


def test_a_damaged_token_file_does_not_stop_a_renewal(plaid, secrets):
    fake = plaid()
    store(secrets)
    (secrets / "plaid-token-broker.json").write_text("{")
    fake.link_docs = [{"link_sessions": [link_session()]}]
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert fake.called("update_link")


# ---- the two environments never mix ------------------------------------------------

def test_a_sandbox_item_is_refused_without_the_sandbox_flag(plaid, secrets):
    fake = plaid("production")
    store(secrets, environment="sandbox")
    with pytest.raises(SystemExit, match="sandbox environment; pass"):
        run(secrets, "--item", "bank")
    assert fake.calls == []


def test_a_production_item_is_refused_with_the_sandbox_flag(plaid, secrets):
    fake = plaid("sandbox")
    store(secrets, environment="production")
    with pytest.raises(SystemExit, match="production environment; drop"):
        run(secrets, "--item", "bank", "--sandbox")
    assert fake.calls == []


def test_a_sandbox_run_never_reaches_for_production(plaid, secrets):
    # The fixture scripts a Sandbox Plaid only; a production client being
    # asked for would fail the test.
    fake = plaid("sandbox")
    fake.link_docs = [linked()]
    will_exchange(fake)
    assert run(secrets, "--item", "bank", "--sandbox") == 0
    assert login.main(["--secrets-dir", str(secrets), "--check",
                       "--sandbox"]) == 0


# ---- the Sandbox Item made without a browser ---------------------------------------

def test_a_sandbox_item_follows_what_the_institution_offers(plaid, secrets):
    fake = plaid()
    fake.institution = {"institution_id": "ins_000", "name": "Synthetic Bank",
                        "products": ["auth", "transactions", "investments"]}
    will_exchange(fake)

    assert run(secrets, "--item", "bank", "--sandbox-institution",
               "ins_000") == 0

    assert fake.called("sandbox_item") == [
        ("sandbox_item", "ins_000", ("transactions", "investments"))]
    assert fake.called("new_link") == [] and fake.called("link_get") == []
    assert items.load_item(secrets, "bank").institution_name == (
        "Synthetic Bank")


def test_a_sandbox_item_needs_its_required_product(plaid, secrets, capsys):
    fake = plaid()
    fake.institution = {"institution_id": "ins_000", "name": "Synthetic Bank",
                        "products": ["transactions"]}
    assert run(secrets, "--item", "bank", "--sandbox-institution", "ins_000",
               "--require", "investments") == 1
    assert "does not offer investments" in capsys.readouterr().out
    assert fake.called("sandbox_item") == []


def test_a_name_with_no_room_for_a_suffix_falls_back_to_the_item_id(
        secrets):
    # Every suffix makes a 40-character name too long. A taken one then
    # falls back to a name made from the item id, the same for the same id.
    wanted = "b" * 40
    items.token_path(secrets, wanted).write_text("{}")
    name = link._free_name(secrets, wanted, "item-synthetic-1")
    assert items.ITEM_NAME_RE.match(name) and name.startswith("item-")
    assert name == link._free_name(secrets, wanted, "item-synthetic-1")
    assert name != link._free_name(secrets, wanted, "item-synthetic-2")


# ---- the command line --------------------------------------------------------------

@pytest.mark.parametrize("argv", [
    [],                                         # no --item
    ["--check"],
    ["--item", "Bad Name"],
    ["--item", "bank", "--require", "transfer"],
    ["--item", "bank", "--mfa-timeout", "5"],
    ["--item", "bank", "--mfa-timeout", "99999999"],
    ["--item", "bank", "--country-codes", "USA"],
    ["--item", "bank", "--password", "x"],
])
def test_arguments_that_do_not_apply_are_refused(argv):
    with pytest.raises(SystemExit) as caught:
        link.parse_args(argv)
    assert caught.value.code == 2


def test_the_sandbox_institution_implies_the_sandbox():
    args = link.parse_args(["--item", "bank", "--sandbox-institution",
                            "ins_000"])
    assert args.sandbox is True


def test_country_codes_fall_back_to_the_environment(monkeypatch):
    monkeypatch.setenv("PLAID_COUNTRY_CODES", "US,CA")
    assert link.parse_args(["--item", "bank"]).country_codes == ["US", "CA"]
    assert link.parse_args(
        ["--item", "bank", "--country-codes", "ca"]).country_codes == ["CA"]
    monkeypatch.delenv("PLAID_COUNTRY_CODES")
    assert link.parse_args(["--item", "bank"]).country_codes == ["US"]

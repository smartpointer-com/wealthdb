"""`banks`: the linked banks, from the files on this computer alone."""
from __future__ import annotations

import pytest

import banks
import load
from conftest import access_token, leave_pending, store
from test_load import write_run


def run(secrets, data, *argv):
    return banks.main(["--secrets-dir", str(secrets), "--bronze-dir",
                       str(data), *argv])


def test_nothing_linked_names_the_first_link(secrets, tmp_path, capsys):
    assert run(secrets, tmp_path / "plaid", "--sandbox") == 0
    out = capsys.readouterr().out
    assert "No bank is linked through Plaid yet (sandbox)" in out
    assert "    wealthdb collect plaid link --item <name> --sandbox\n" in out


def test_an_open_sign_in_is_named_while_no_bank_is_linked(
        secrets, tmp_path, capsys, plaid):
    # A first link that stopped can hold an Item nothing has claimed yet.
    leave_pending(secrets, plaid.clock, "amex")
    assert run(secrets, tmp_path / "plaid", "--sandbox") == 0
    out = capsys.readouterr().out
    assert "No bank is linked through Plaid yet (sandbox)" in out
    assert ("A sign-in for amex is left open, started 2026-01-02. "
            "`wealthdb collect plaid login --sandbox` settles it."
            ) in out.splitlines()


@pytest.mark.parametrize("argv, stored, sentence", [
    ([], "sandbox",
     "Linked in the Sandbox: chase. To work with it, add --sandbox."),
    (["--sandbox"], "production",
     "Linked in production: chase. To work with it, drop --sandbox."),
])
def test_nothing_linked_names_the_banks_of_the_other_environment(
        secrets, tmp_path, capsys, argv, stored, sentence):
    store(secrets, "chase", environment=stored)
    assert run(secrets, tmp_path / "plaid", *argv) == 0
    out = capsys.readouterr().out
    assert "No bank is linked through Plaid yet" in out
    assert sentence in out.splitlines()


def test_each_bank_and_where_its_data_stands(secrets, tmp_path, capsys,
                                             plaid):
    clock = plaid.clock
    data = tmp_path / "plaid"
    store(secrets, "chase", n=1)
    store(secrets, "schwab", n=2)
    store(secrets, "other", n=3)
    store(secrets, "prod", environment="production", n=4)
    # chase: two runs, both loaded. schwab: one run, not loaded, and one
    # still in progress. other: nothing downloaded.
    write_run(data / "chase", "20260110T050000Z")
    write_run(data / "chase", "20260120T050000Z")
    assert load.main(["--bronze-dir", str(data), "--item", "chase"]) == 0
    write_run(data / "schwab", "20260115T050000Z", item_id="item-synthetic-2")
    write_run(data / "schwab", "20260121T050000Z", item_id="item-synthetic-2",
              status="in-progress")
    leave_pending(secrets, clock, "amex")

    assert run(secrets, data, "--sandbox") == 0

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "Banks linked through Plaid (sandbox):" in lines
    assert ("  chase   Synthetic Bank  linked 2026-01-02  "
            "downloaded 2026-01-20, loaded") in lines
    assert ("  schwab  Synthetic Bank  linked 2026-01-02  "
            "downloaded 2026-01-15, not loaded yet") in lines
    assert ("  other   Synthetic Bank  linked 2026-01-02  "
            "not downloaded yet") in lines
    assert "prod" not in out
    assert ("A sign-in for amex is left open, started 2026-01-02. "
            "`wealthdb collect plaid login --sandbox` settles it.") in lines
    assert "as in --item chase." in out
    assert "    wealthdb collect plaid login --check --sandbox" in lines
    for n in range(1, 5):
        assert access_token(n=n) not in out


def test_a_setup_of_its_own_names_its_config_in_each_command(
        secrets, tmp_path, capsys, plaid, monkeypatch):
    # The words the launcher hands a setup of its own, its path in double
    # quotes: a command pasted with them acts on that setup, never on the
    # default one.
    words = 'wealthdb -c "/x/my try/wealthdb.cfg" collect'
    monkeypatch.setenv("WEALTHDB_COLLECT", words)
    data = tmp_path / "plaid"
    assert run(secrets, data, "--sandbox") == 0
    assert (f"    {words} plaid link --item <name> --sandbox\n"
            in capsys.readouterr().out)

    store(secrets, "chase", n=1)
    leave_pending(secrets, plaid.clock, "amex")
    assert run(secrets, data, "--sandbox") == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert (f"A sign-in for amex is left open, started 2026-01-02. "
            f"`{words} plaid login --sandbox` settles it.") in lines
    assert f"    {words} plaid link --item <name> --sandbox" in lines
    assert f"    {words} plaid login --check --sandbox" in lines
    assert "wealthdb collect" not in out


def test_the_listing_writes_nothing(secrets, tmp_path):
    data = tmp_path / "plaid"
    store(secrets, "chase")
    write_run(data / "chase", "20260110T050000Z")
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert run(secrets, data, "--sandbox") == 0
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before

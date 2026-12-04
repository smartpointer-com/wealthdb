#!/usr/bin/env python3
"""
Settle the sign-ins `link` left open, or probe what is linked.

`login` opens no sign-in page and makes no new link. A `link` run that
stopped can leave a sign-in page open, and the page can still make an
Item. `login` asks Plaid once about each sign-in left open:

* it made an Item: the Item is claimed and its token stored;
* it made nothing and its page has closed: its record is removed;
* its page is still open: it is left as it is.

A sign-in that a `link` run is still waiting on is left to that run.
With no sign-in left open, `login` does nothing and asks Plaid nothing.

`--check` reads only. It asks Plaid whether it accepts the app keys, then
asks for each stored Item's state, and lists the sign-ins left open. Its
calls are free and reach no institution.

Every call belongs to one environment. Production is the default;
`--sandbox` sees only the Items and sign-ins made in the Sandbox.

Usage:
    login.py [--item NAME] [--sandbox]
    login.py --check [--item NAME] [--sandbox]
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from collectorkit import cli, envfile

import appkeys
import items
import link
import plaidapi
from appkeys import make_client
from link import say

log = logging.getLogger("plaid.login")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    appkeys.add_args(p, "login.py")
    p.add_argument(
        "--item", metavar="NAME", type=items.item_name,
        help="Settle or check only the Item of this name.")
    p.add_argument(
        "--check", action="store_true",
        help="Probe the app keys and the stored Items, and change nothing. "
             "Exit 0 when Plaid accepts the keys, an Item is linked, and "
             "every Item is healthy. Exit 3 when Plaid gives no verdict: "
             "no answer, a fault on its side or a rate limit. Exit 1 "
             "otherwise.")
    link.add_country_codes(
        p, "With --check: the countries the app-key probe asks about.")
    cli.add_standard_args(p, verb="login")
    args = p.parse_args(argv)

    if args.check:
        args.country_codes = link.country_codes(p, args.country_codes)
    elif args.country_codes:
        p.error("--country-codes applies to --check only")
    return args


def settle_all(args: argparse.Namespace, environment: str) -> int:
    """`login`: settle every sign-in `link` left open. The client is made
    only once there is a sign-in to ask about, so a deployment with none
    needs no keys for this."""
    names = [args.item] if args.item else None
    left, unreadable = items.open_sign_ins(args.secrets_dir, environment,
                                           names)
    status = 1 if unreadable else 0
    for e in unreadable:
        say(str(e))
    if not left:
        if args.item:
            say(f"No sign-in of {args.item!r} is left open. "
                f"{items.command(f'link --item {args.item}', environment)} "
                f"links or renews it.")
        else:
            say(f"No {environment} sign-in is left open.")
        return status

    client = make_client(environment, args.client_id)
    for found in left:
        name = found.name
        with items.held(args.secrets_dir, name) as mine:
            if not mine:
                say(f"{name}: a link run is waiting on this sign-in, and it "
                    f"is left to that run.")
                continue
            try:
                # Read again under the hold: a run that ended a moment ago
                # may have settled it.
                pending = items.load_pending(args.secrets_dir, name)
                if pending is None:
                    continue
                settled = link.settle(
                    client, args.secrets_dir, pending,
                    drop=items.load_item(args.secrets_dir, name) is not None)
            except (link.LinkFailed, items.ItemStoreError) as e:
                say(f"{name}: {e}")
                status = 1
                continue
            except (plaidapi.PlaidError, plaidapi.TransportError) as e:
                say(f"{name}: Plaid could not say how the sign-in ended "
                    f"({e}). Its record stays.")
                status = 1
                continue
        if settled.status is not None:
            status = max(status, settled.status)
        elif settled.pending is None:
            say(f"{name}: the sign-in made no Item. Its record is removed.")
        else:
            say(f"{name}: the sign-in page is open until "
                f"{link.clock(settled.pending.expires_at)}. An Item made "
                f"there is claimed by the next "
                f"{items.command('login', environment)}, if it runs within "
                f"half an hour of the sign-in.")
    return status


def check(args: argparse.Namespace, client: plaidapi.Client) -> int:
    """`login --check`: the app keys, then each Item, in one environment,
    then the sign-ins left open. The exit code:

    - 1 when Plaid refuses the keys or an Item, an Item has an error, no
      Item is linked, or a token file cannot be read;
    - 3 (no verdict) when none of these holds, but Plaid gave no verdict
      on the keys or an Item: no answer, a transient error, or an answer
      that is no Plaid error;
    - 0 otherwise."""
    environment = client.environment
    try:
        client.institutions_first(args.country_codes)
    except plaidapi.PlaidError as e:
        if not e.refusal:
            say(f"{environment}: no verdict from Plaid on the app keys: {e}")
            return cli.EXIT_NO_VERDICT
        say(f"{environment}: Plaid rejects the app keys: {e}")
        return cli.EXIT_FAILED
    except plaidapi.TransportError as e:
        say(f"{environment}: no answer from Plaid: {e}")
        return cli.EXIT_NO_VERDICT
    say(f"{environment}: Plaid accepts the app keys")
    names = [args.item] if args.item else None
    linked, unreadable = items.select(args.secrets_dir, environment, names)
    for e in unreadable:
        say(str(e))
    if not linked and not unreadable:
        say(f"no {environment} Item is linked; "
            f"{items.command('link --item NAME', environment)} links one")
    # Every Item is reported, including the ones after a failing one.
    verdicts = [link.report_item(client, i) for i in linked]
    # A sign-in left open is no fault of an Item, so it is listed and
    # leaves the exit status alone.
    left, damaged = items.open_sign_ins(args.secrets_dir, environment, names)
    for e in damaged:
        say(str(e))
    for pending in left:
        say(f"{pending.name}: a sign-in started {pending.created_at} is left "
            f"open; {items.command('login', environment)} settles it")
    if linked:
        collect = os.environ.get("WEALTHDB_COLLECT", "wealthdb collect")
        say(f"{items.command(f'{collect} plaid banks', environment)} "
            f"lists the linked banks and where their data stands")
    if not linked or unreadable or any(v is False for v in verdicts):
        return cli.EXIT_FAILED
    if None in verdicts:
        return cli.EXIT_NO_VERDICT
    return cli.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cli.configure_logging(args.verbose)
    envfile.load(args.env_file, env_var="PLAID_ENV_FILE", logger=log)
    environment = appkeys.environment(args)
    try:
        if args.check:
            return check(args, make_client(environment, args.client_id))
        return settle_all(args, environment)
    except items.ItemStoreError as e:
        say(str(e))
        return 1
    except KeyboardInterrupt:
        say()
        say("Stopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())

"""Tests for collectorkit.explore — the recording side of every collector's
discovery harness, driven against stub browser objects.

What is pinned is what reaches disk: that the two logs, the HAR and the DOM
snapshots carry no credential, that the HAR is scrubbed on every unwind, that
downloads cannot collide or escape the downloads dir, and that a session
starts and stops with its lifecycle recorded. Synthetic values only.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import json
import logging
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collectorkit import debugcap, explore  # noqa: E402

log = logging.getLogger("test.explore")

USERNAME = "example-user"
PASSWORD = "p@ss+word"


class _Request:
    def __init__(self, *, method="POST", url="https://www.example.com/logon",
                 headers=None, post_data=None, resource_type="xhr"):
        self.method = method
        self.url = url
        self.headers = headers or {}
        self.post_data = post_data
        self.resource_type = resource_type


class _Response:
    def __init__(self, body: bytes, *, ctype="application/json",
                 url="https://www.example.com/api"):
        self.url = url
        self.status = 200
        self.headers = {"content-type": ctype}
        self.request = _Request(method="GET", url=url)
        self._body = body

    def body(self):
        return self._body


class _Frame:
    def __init__(self, url, html):
        self.url = url
        self._html = html

    def content(self):
        return self._html


class _Page:
    def __init__(self, url="https://www.example.com/", frames=()):
        self.url = url
        self.frames = list(frames)
        self.main_frame = self.frames[0] if self.frames else None
        self.handlers = {}

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def goto(self, *args, **kwargs):
        pass

    def screenshot(self, **kwargs):
        pass


class _Context:
    def __init__(self, pages=()):
        self.pages = list(pages)
        self.handlers = {}
        self.init_scripts = []

    def on(self, event, handler):
        self.handlers[event] = handler

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def new_page(self):
        page = _Page()
        self.pages.append(page)
        self.handlers["page"](page)
        return page


class _Download:
    url = "https://www.example.com/file"

    def __init__(self, suggested):
        self.suggested_filename = suggested
        self.saved = None

    def save_as(self, path):
        self.saved = path
        Path(path).write_bytes(b"x")


def _playwright_stub():
    """A `playwright.sync_api` holding just the timeout type the wait loop
    catches; collectorkit's own venv does not install Playwright."""
    sync_api = types.ModuleType("playwright.sync_api")

    class TimeoutError(Exception):  # noqa: A001 — mirrors Playwright's name
        pass
    sync_api.TimeoutError = TimeoutError
    root = types.ModuleType("playwright")
    root.sync_api = sync_api
    return {"playwright": root, "playwright.sync_api": sync_api}


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # attach() installs a SIGTERM handler; put the runner's back.
        self._sigterm = signal.getsignal(signal.SIGTERM)

    def tearDown(self):
        signal.signal(signal.SIGTERM, self._sigterm)
        self._tmp.cleanup()


class HelpersTest(_Tmp):
    def test_skeleton_ignores_text_and_attribute_values(self):
        a = explore.dom_skeleton('<div id="opt"><span class="a">Get a text</span></div>')
        b = explore.dom_skeleton('<div id="opt"><span class="b">Confirm 12:03</span></div>')
        self.assertEqual(a, b)

    def test_skeleton_tracks_structure_and_ids(self):
        self.assertNotEqual(explore.dom_skeleton('<div id="cards"></div>'),
                            explore.dom_skeleton('<div id="accounts"></div>'))
        self.assertNotEqual(explore.dom_skeleton("<div><span></span></div>"),
                            explore.dom_skeleton("<div><span></span><span></span></div>"))

    def test_download_names_are_sequenced_so_repeats_do_not_collide(self):
        first = explore.safe_download_name("statement.pdf", 1)
        second = explore.safe_download_name("statement.pdf", 2)
        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith("statement.pdf"))

    def test_download_name_cannot_escape_the_downloads_dir(self):
        name = explore.safe_download_name("../../etc/passwd", 3)
        self.assertNotIn("/", name)
        self.assertNotIn("..", name)

    def test_download_name_survives_a_missing_or_long_suggestion(self):
        self.assertTrue(explore.safe_download_name(None, 7).startswith("07-"))
        self.assertTrue(explore.safe_download_name("", 8).startswith("08-"))
        self.assertLess(len(explore.safe_download_name("x" * 500, 1)), 140)

    def test_a_long_download_name_keeps_its_suffix(self):
        for suggested, suffix in (("x" * 500 + ".pdf", "x.pdf"),
                                  # The cut falls behind a dot.
                                  ("x" * 115 + "." + "y" * 50 + ".pdf",
                                   "x.pdf"),
                                  # A dot inside the name is no file type.
                                  ("a." + "x" * 500, "x")):
            with self.subTest(suffix=suffix):
                name = explore.safe_download_name(suggested, 1)
                self.assertTrue(name.endswith(suffix), name)
                self.assertNotIn("..", name)
                self.assertLess(len(name), 140)


class ArgsTest(unittest.TestCase):
    def _parse(self, argv, **kwargs):
        p = argparse.ArgumentParser()
        explore.add_args(p, url="https://www.example.com/",
                         env_file=Path("/secrets/example.env"), **kwargs)
        return p.parse_args(argv)

    def test_defaults(self):
        args = self._parse([], profile_dir=Path("/secrets/example-profile"),
                           dom_snapshots=True)
        self.assertEqual(args.url, "https://www.example.com/")
        self.assertEqual(args.profile_dir, Path("/secrets/example-profile"))
        self.assertEqual(args.env_file, Path("/secrets/example.env"))
        self.assertIsNone(args.debug_dir)       # a stamped /debug subdir
        self.assertIsNone(args.max_duration)    # ends with its browser
        self.assertEqual(args.chunk_interval, 30)
        self.assertEqual(args.dom_interval, 3)
        self.assertFalse(args.trace or args.no_prefill or args.fresh
                         or args.verbose)

    def test_profile_and_dom_flags_are_opt_in(self):
        args = self._parse([])
        self.assertFalse(hasattr(args, "profile_dir"))
        self.assertFalse(hasattr(args, "fresh"))
        self.assertFalse(hasattr(args, "dom_interval"))

    def test_no_password_flag_exists(self):
        # Credentials reach a harness via env only (root AGENTS.md §3).
        with self.assertRaises(SystemExit), \
                contextlib.redirect_stderr(io.StringIO()):
            self._parse(["--password", "x"])


class CredentialsTest(_Tmp):
    def test_the_first_set_name_wins_and_enables_the_fill(self):
        env = {"EXAMPLE_EMAIL": USERNAME, "EXAMPLE_PASSWORD": PASSWORD}
        with mock.patch.dict("os.environ", env, clear=True):
            got = explore.load_credentials(
                self.root / "absent.env", ("EXAMPLE_USERNAME", "EXAMPLE_EMAIL"),
                ("EXAMPLE_PASSWORD",), no_prefill=False, host="example.com",
                log=log)
        self.assertEqual(got, (USERNAME, PASSWORD, True))

    def test_a_missing_credential_disables_the_fill(self):
        with mock.patch.dict("os.environ", {"EXAMPLE_USERNAME": USERNAME},
                             clear=True):
            got = explore.load_credentials(
                self.root / "absent.env", ("EXAMPLE_USERNAME",),
                ("EXAMPLE_PASSWORD",), no_prefill=False, host="example.com",
                log=log)
        self.assertFalse(got[2])

    def test_no_prefill_refuses_credentials_that_are_there(self):
        env = {"EXAMPLE_USERNAME": USERNAME, "EXAMPLE_PASSWORD": PASSWORD}
        with mock.patch.dict("os.environ", env, clear=True):
            got = explore.load_credentials(
                None, ("EXAMPLE_USERNAME",), ("EXAMPLE_PASSWORD",),
                no_prefill=True, host="example.com", log=log)
        self.assertFalse(got[2])

    def test_the_env_file_wins_over_an_exported_credential(self):
        env_file = self.root / "example.env"
        env_file.write_text(f"EXAMPLE_PASSWORD='{PASSWORD}'\n")
        env = {"EXAMPLE_USERNAME": USERNAME, "EXAMPLE_PASSWORD": "exported"}
        with mock.patch.dict("os.environ", env, clear=True):
            got = explore.load_credentials(
                env_file, ("EXAMPLE_USERNAME",), ("EXAMPLE_PASSWORD",),
                no_prefill=False, host="example.com", log=log)
        self.assertEqual(got, (USERNAME, PASSWORD, True))

    def test_fresh_wipes_the_profile(self):
        profile = self.root / "profile"
        profile.mkdir()
        (profile / "cookies.sqlite").write_bytes(b"session")
        with mock.patch.object(explore.launch, "prepare_profile_dir") as prep:
            explore.prepare_profile(profile, fresh=True, note="n", log=log)
        self.assertFalse((profile / "cookies.sqlite").exists())
        prep.assert_called_once_with(profile)


class ReExportTest(unittest.TestCase):
    def test_explore_re_exports_the_form_fill_and_the_profile_prep(self):
        # Harnesses and logins read these through explore.
        from collectorkit import launch, loginform
        for name in ("DEFAULT_OTP_SELECTOR", "DEFAULT_PASSWORD_SELECTOR",
                     "load_credentials", "prefill_login"):
            with self.subTest(name):
                self.assertIs(getattr(explore, name),
                              getattr(loginform, name))
        self.assertIs(explore.prepare_profile, launch.prepare_profile)


class SessionTest(_Tmp):
    def _session(self, stack, *, redact=None, **kwargs):
        return explore.Session(
            stack, self.root / "debug",
            redact=redact or debugcap.secret_redactor(USERNAME, PASSWORD),
            log=log, **kwargs)

    def _network(self):
        return (self.root / "debug" / "network.jsonl").read_text()

    def _records(self):
        return [json.loads(line) for line in self._network().splitlines()]

    def _events(self):
        text = (self.root / "debug" / "clicks.jsonl").read_text()
        return [json.loads(line) for line in text.splitlines()]

    def test_the_network_log_masks_a_password_field_it_never_saw(self):
        # The --no-prefill run: the credential was typed by hand, so no
        # value-based mask can reach it. The field NAME still can.
        with contextlib.ExitStack() as stack:
            s = self._session(stack, redact=debugcap.secret_redactor())
            s._on_request(_Request(
                headers={"content-type": "application/x-www-form-urlencoded"},
                post_data="UserID=example-user&Password=p%40ss%2Bword"))
        blob = self._network()
        self.assertNotIn("p%40ss%2Bword", blob)
        self.assertIn("Password", blob)

    def test_the_network_log_masks_by_name_as_well_as_by_value(self):
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            s._on_request(_Request(
                method="GET",
                url="https://www.example.com/x?api_key=SYNTHETICKEY",
                headers={"authorization": "Bearer SYNTHETICBEARER"}))
            s._on_response(_Response(
                json.dumps({"user": USERNAME}).encode()))
        blob = self._network()
        for secret in ("SYNTHETICKEY", "SYNTHETICBEARER", USERNAME):
            self.assertNotIn(secret, blob)

    def test_the_network_log_masks_the_tokens_a_sign_in_answers_with(self):
        # An OAuth token endpoint mints the bearer and its refresh token in
        # the response body. No mask was handed either, so only the member
        # names can reach them; what diagnoses the answer stays.
        token = {"access_token": "SYNTHETICACCESS",
                 "refresh_token": "SYNTHETICREFRESH",
                 "accessToken": "SYNTHETICCAMELACCESS",
                 "refreshToken": "SYNTHETICCAMELREFRESH",
                 "token_type": "Bearer", "expires_in": 86400}
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            s._on_response(_Response(json.dumps(token).encode(),
                                     url="https://api.example.com/token/"))
        record = json.loads(self._network())
        body = json.loads(record["body_text"])
        for name in ("access_token", "refresh_token",
                     "accessToken", "refreshToken"):
            with self.subTest(name):
                self.assertEqual(body[name], debugcap.REDACTED)
        self.assertEqual(body["token_type"], "Bearer")
        self.assertEqual(body["expires_in"], 86400)

    def test_an_oversized_body_is_recorded_by_size_alone(self):
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            s._on_response(_Response(b"x" * (explore.MAX_BODY_BYTES + 1)))
        record = json.loads(self._network())
        self.assertTrue(record["body_truncated"])
        self.assertNotIn("body_text", record)

    def test_the_click_log_masks_the_credentials(self):
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            s.event({"kind": "click", "text": USERNAME,
                     "url": f"https://www.example.com/?u={USERNAME}"})
        self.assertNotIn(USERNAME, (self.root / "debug" / "clicks.jsonl")
                         .read_text())

    def test_an_error_mid_session_still_leaves_the_har_scrubbed(self):
        # The close that flushes the raw HAR runs on every unwind; the scrub
        # queued at construction has to run after it.
        har = {"log": {"entries": [{"request": {
            "method": "GET", "url": "https://www.example.com/?token=SYNTHETICTOKEN",
            "headers": [{"name": "Cookie", "value": "session=SYNTHETICJAR"}],
            "cookies": [], "queryString": []},
            "response": {"headers": [], "cookies": [], "content": {}}}]}}

        class Cam:
            def __init__(self, **kwargs):
                self.har = Path(kwargs["record_har_path"])

            def __enter__(self):
                return _Context()

            def __exit__(self, *exc):
                self.har.write_text(json.dumps(har), encoding="utf-8")
                return False

        camoufox = types.ModuleType("camoufox")
        camoufox.sync_api = types.SimpleNamespace(Camoufox=Cam)
        modules = {"camoufox": camoufox, "camoufox.sync_api": camoufox.sync_api}
        with mock.patch.dict(sys.modules, modules):
            with self.assertRaises(RuntimeError):
                with contextlib.ExitStack() as stack:
                    s = self._session(stack)
                    s.open_camoufox(stack, self.root / "profile")
                    raise RuntimeError("session died mid-flight")
        blob = (self.root / "debug" / "network.har").read_text()
        self.assertNotIn("SYNTHETICTOKEN", blob)
        self.assertNotIn("SYNTHETICJAR", blob)

    def test_dom_snapshots_keep_to_the_site_and_blank_passwords(self):
        site = _Frame("https://secure.example.com/login",
                      '<form><input type="password" value="typed-secret"></form>')
        foreign = _Frame("https://tracker.example.net/", "<div id='ad'></div>")
        page = _Page(frames=[site, foreign])
        with contextlib.ExitStack() as stack:
            s = self._session(stack, dom_interval=1,
                              observe=re.compile(r"(^|\.)example\.com$"))
            s.context = _Context(pages=[page])
            s.snapshot_dom()
            s.snapshot_dom()          # same structure: not written again
        self.assertEqual(s.screens, 1)
        snap = self.root / "debug" / "dom" / "001"
        self.assertEqual(sorted(p.name for p in snap.iterdir()),
                         ["frame0.html", "url.txt"])
        self.assertNotIn("typed-secret", (snap / "frame0.html").read_text())

    def test_snapshots_need_a_host_gate(self):
        # Without one there is no telling the site's frames from a
        # tracker's, so the session takes none.
        with contextlib.ExitStack() as stack:
            s = self._session(stack, dom_interval=3)
        self.assertEqual(s.dom_interval, 0)
        self.assertFalse((self.root / "debug" / "dom").exists())

    def test_a_download_is_saved_under_a_sequenced_name(self):
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            first, second = _Download("statement.pdf"), _Download("statement.pdf")
            s._save_download(first)
            s._save_download(second)
        self.assertNotEqual(first.saved, second.saved)
        self.assertEqual(Path(first.saved).parent,
                         self.root / "debug" / "downloads")
        self.assertEqual([e["kind"] for e in self._events()],
                         ["download", "download"])

    def test_a_failed_download_is_not_logged_as_saved(self):
        download = _Download("statement.pdf")
        download.save_as = mock.Mock(side_effect=RuntimeError("canceled"))
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            with self.assertLogs(log, "INFO") as caught:
                s._save_download(download)
        (event,) = self._events()
        self.assertIn("canceled", event["save_error"])
        (record,) = caught.records
        self.assertEqual(record.levelname, "WARNING")
        self.assertIn("01-statement.pdf not saved", record.getMessage())

    def test_a_pdf_opened_in_the_viewer_is_saved(self):
        pdf = b"%PDF-1.4 synthetic"
        with contextlib.ExitStack() as stack:
            s = self._session(stack, redact=debugcap.secret_redactor())
            for url in ("https://files.example.com/a/statement.pdf",
                        "https://files.example.com/doc-id?token=one-time-tok"):
                s._on_response(_Response(pdf, ctype="application/pdf",
                                         url=url))
        saved = sorted((self.root / "debug" / "downloads").iterdir())
        self.assertEqual([p.name for p in saved],
                         ["01-statement.pdf", "02-doc-id.pdf"])
        self.assertEqual([p.read_bytes() for p in saved], [pdf, pdf])
        self.assertEqual([e["kind"] for e in self._events()], ["pdf", "pdf"])
        self.assertNotIn("one-time-tok",
                         (self.root / "debug" / "clicks.jsonl").read_text())
        self.assertNotIn("%PDF", self._network())
        self.assertEqual([r["saved_to"] for r in self._records()],
                         [str(p) for p in saved])

    def test_a_pdf_without_its_bytes_is_not_saved(self):
        # An attachment's body cannot be read (the download hook saves the
        # file), and an error page can carry a PDF's content type.
        attachment = _Response(b"", ctype="application/pdf")
        attachment.body = mock.Mock(side_effect=RuntimeError("no body"))
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            s._on_response(attachment)
            s._on_response(_Response(b"<html>", ctype="application/pdf"))
        self.assertEqual(
            list((self.root / "debug" / "downloads").iterdir()), [])
        unread, error_page = self._records()
        self.assertIn("no body", unread["body_error"])
        self.assertNotIn("body_error", error_page)
        self.assertEqual(self._events(), [])

    def test_a_pdf_that_cannot_be_written_keeps_its_network_line(self):
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            s.downloads_dir = self.root / "absent"
            with self.assertLogs(log, "WARNING"):
                s._on_response(_Response(b"%PDF-1.4 synthetic",
                                         ctype="application/pdf"))
        (record,) = self._records()
        self.assertIn("save_error", record)
        self.assertNotIn("saved_to", record)
        self.assertEqual(self._events(), [])

    def test_event_urls_mask_credential_query_parameters(self):
        # A download link or a sign-in hop can carry a one-time token in its
        # query string; the click log masks it by name, as the network log
        # does.
        download = _Download("statement.pdf")
        download.url = "https://www.example.com/file?id=7&token=one-time-tok"
        with contextlib.ExitStack() as stack:
            s = self._session(stack, redact=debugcap.secret_redactor())
            context = _Context()
            s.attach(context)
            page = context.new_page()
            page.main_frame = types.SimpleNamespace(
                url="https://www.example.com/next?auth=hop-secret")
            s._save_download(download)
            (on_nav,) = page.handlers["framenavigated"]
            on_nav(page.main_frame)
        text = (self.root / "debug" / "clicks.jsonl").read_text()
        self.assertNotIn("one-time-tok", text)
        self.assertNotIn("hop-secret", text)
        self.assertEqual([e["kind"] for e in self._events()],
                         ["download", "navigation"])

    def test_detector_events_mask_credential_url_parameters(self):
        # The in-page script reports its page's address and a clicked
        # link's target as they are, tokens included.
        click = {"kind": "click",
                 "url": "https://www.example.com/cb#access_token=frag-tok",
                 "attrs": {"role": "link",
                           "href": "/next?code=7&token=link-tok"}}
        with contextlib.ExitStack() as stack:
            s = self._session(stack, redact=debugcap.secret_redactor())
            context = _Context()
            s.attach(context, event_prefix="__EX__ ", prefill=lambda page: True)
            page = context.new_page()
            page.url = "https://www.example.com/login?token=page-tok"
            (on_console,) = page.handlers["console"]
            with self.assertLogs(log, "INFO") as caught:
                for payload in (click, {"kind": "login-form-detected",
                                        "url": page.url}):
                    on_console(types.SimpleNamespace(
                        text="__EX__ " + json.dumps(payload)))
        text = (self.root / "debug" / "clicks.jsonl").read_text()
        for secret in ("frag-tok", "link-tok", "page-tok"):
            self.assertNotIn(secret, text + "".join(caught.output))
        event = self._events()[0]
        self.assertTrue(event["url"].startswith("https://www.example.com/cb#"))
        self.assertEqual(event["attrs"]["role"], "link")

    def test_a_detected_login_form_is_filled_through_the_hook(self):
        filled = []
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            context = _Context()
            s.attach(context, init_js="/* detector */", event_prefix="__EX__ ",
                     prefill=lambda page: filled.append(page) or True)
            page = context.new_page()
            (on_console,) = page.handlers["console"]
            on_console(types.SimpleNamespace(
                text='__EX__ {"kind": "login-form-detected"}'))
            on_console(types.SimpleNamespace(text="page noise"))
        self.assertEqual(context.init_scripts, ["/* detector */"])
        self.assertEqual(filled, [page])
        self.assertEqual([e["kind"] for e in self._events()],
                         ["login-form-detected", "credentials-prefilled"])

    def test_every_page_is_watched_once(self):
        # The context's page event fires for new_page() too; a harness that
        # also watched its first page by hand logged every event twice.
        with contextlib.ExitStack() as stack:
            s = self._session(stack)
            context = _Context()
            s.attach(context, event_prefix="__EX__ ")
            page = s.open("https://www.example.com/")
        self.assertEqual(len(page.handlers["console"]), 1)
        self.assertEqual(len(page.handlers["download"]), 1)

    def test_a_session_records_its_start_and_its_stop(self):
        with mock.patch.dict(sys.modules, _playwright_stub()):
            with contextlib.ExitStack() as stack:
                s = self._session(stack)
                context = _Context()
                s.attach(context)
                s.open("https://www.example.com/")
                reason = s.record("walk it.", max_duration=0)
        self.assertEqual(reason, "timeout")
        self.assertEqual([e["kind"] for e in self._events()],
                         ["started", "stopped"])

    def test_a_session_without_a_limit_ends_with_its_browser(self):
        # Each look at the clock is a day later than the last.
        clock = itertools.count(0.0, 86400.0)
        stub = _playwright_stub()
        timeout_error = stub["playwright.sync_api"].TimeoutError
        waits = [timeout_error, timeout_error, timeout_error, None]

        class _Open(_Context):
            def wait_for_event(self, event, timeout=None):
                if (error := waits.pop(0)) is not None:
                    raise error

        with mock.patch.dict(sys.modules, stub), \
                mock.patch.object(explore.time, "monotonic",
                                  lambda: next(clock)), \
                contextlib.ExitStack() as stack:
            s = self._session(stack)
            s.attach(_Open())
            self.assertEqual(s.record("walk it."), "browser-closed")
        self.assertEqual(waits, [])

    def test_ctrl_c_stops_once_and_ignores_the_next(self):
        # The close after a Ctrl-C writes the HAR; a second Ctrl-C inside
        # it would abort that write, so the first one switches SIGINT off.
        import signal

        class _Interrupted(_Context):
            def wait_for_event(self, event, timeout=None):
                raise KeyboardInterrupt

        previous = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        with mock.patch.dict(sys.modules, _playwright_stub()):
            with contextlib.ExitStack() as stack:
                s = self._session(stack)
                context = _Interrupted()
                s.attach(context)
                s.open("https://www.example.com/")
                reason = s.record("walk it.", max_duration=60)
        self.assertEqual(reason, "sigint")
        self.assertIs(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
        self.assertEqual([e["kind"] for e in self._events()],
                         ["started", "signal", "stopped"])


def _site(**kwargs):
    fields = dict(
        name="example", url="https://www.example.com/",
        profile_dir=Path("/secrets/example-profile"),
        env_file=Path("/secrets/example.env"),
        user_envs=("EXAMPLE_USERNAME",), pass_envs=("EXAMPLE_PASSWORD",),
        host="example.com", host_re=re.compile(r"(^|\.)example\.com$"),
        user_selector="input#user", event_prefix="__EX__ ",
        init_js="/* detector */", walk="walk it.", fresh_note="a note")
    fields.update(kwargs)
    return explore.Site(**fields)


class MainTest(_Tmp):
    """explore.main: one session of a declared site, with no browser."""

    def setUp(self):
        super().setUp()
        self.context = _Context()
        env = {"EXAMPLE_USERNAME": USERNAME, "EXAMPLE_PASSWORD": PASSWORD,
               "XDG_CACHE_HOME": str(self.root / "cache")}
        for patch in (
                mock.patch.dict("os.environ", env, clear=True),
                mock.patch.dict(sys.modules, _playwright_stub()),
                mock.patch.object(explore.launch, "prepare_profile_dir"),
                mock.patch.object(explore.Session, "open_camoufox",
                                  lambda s, stack, profile: self.context)):
            patch.start()
            self.addCleanup(patch.stop)

    def _argv(self, *extra):
        return ["--debug-dir", str(self.root / "debug"),
                "--profile-dir", str(self.root / "profile"),
                "--env-file", str(self.root / "absent.env"),
                "--max-duration", "0", *extra]

    def _events(self):
        return [json.loads(line) for line in
                (self.root / "debug" / "clicks.jsonl").read_text().splitlines()]

    def test_a_session_runs_start_to_stop(self):
        self.assertEqual(explore.main(_site(), self._argv(), "doc"), 0)
        self.assertEqual(self.context.init_scripts, ["/* detector */"])
        events = self._events()
        self.assertEqual([e["kind"] for e in events], ["started", "stopped"])
        self.assertEqual(events[0]["url"], "https://www.example.com/")
        explore.launch.prepare_profile_dir.assert_called_once_with(
            self.root / "profile")

    def test_the_parser_takes_the_site_defaults(self):
        args = explore.parser(_site(), "doc").parse_args([])
        self.assertEqual(args.url, "https://www.example.com/")
        self.assertEqual(args.profile_dir, Path("/secrets/example-profile"))
        self.assertEqual(args.env_file, Path("/secrets/example.env"))
        self.assertEqual(args.dom_interval, 3)
        args = explore.parser(_site(dom_snapshots=False), "doc").parse_args([])
        self.assertFalse(hasattr(args, "dom_interval"))

    def test_the_default_fill_writes_the_site_controls(self):
        site = _site(password_selector="input#pw",
                     user_alt_selector="select#user")
        with mock.patch.object(explore, "prefill_login",
                               return_value=False) as fill:
            explore.main(site, self._argv(), "doc")
        page, username, password, filled = fill.call_args.args
        self.assertEqual((username, password, filled), (USERNAME, PASSWORD,
                                                        set()))
        kwargs = fill.call_args.kwargs
        self.assertIs(kwargs["host_re"], site.host_re)
        self.assertEqual(
            (kwargs["user_selector"], kwargs["password_selector"],
             kwargs["user_alt_selector"], kwargs["log"].name),
            ("input#user", "input#pw", "select#user", "example.explore"))

    def test_a_harness_fill_replaces_the_default(self):
        calls = []
        with mock.patch.object(explore, "prefill_login") as default:
            explore.main(_site(), self._argv(), "doc",
                         prefill=lambda *a: calls.append(a) or False)
        default.assert_not_called()
        self.assertEqual(calls[0][1:], (USERNAME, PASSWORD, set()))

    def test_no_prefill_fills_nothing(self):
        calls = []
        explore.main(_site(), self._argv("--no-prefill"), "doc",
                     prefill=lambda *a: calls.append(a) or False)
        self.assertEqual(calls, [])

    def test_the_logs_mask_the_credentials_read(self):
        explore.main(_site(), self._argv(
            "--url", f"https://www.example.com/{USERNAME}"), "doc")
        clicks = (self.root / "debug" / "clicks.jsonl").read_text()
        self.assertNotIn(USERNAME, clicks)
        self.assertIn(debugcap.REDACTED, clicks)

    def test_a_filling_site_offers_no_prefill(self):
        args = explore.parser(_site(), "doc").parse_args(["--no-prefill"])
        self.assertTrue(args.no_prefill)

    def test_a_hand_typed_site_has_no_no_prefill_flag(self):
        with self.assertRaises(SystemExit), \
                contextlib.redirect_stderr(io.StringIO()):
            explore.parser(_site(prefill=False), "doc").parse_args(
                ["--no-prefill"])

    def test_a_hand_typed_site_fills_nothing(self):
        calls = []
        with mock.patch.object(explore, "load_credentials") as load:
            explore.main(_site(prefill=False), self._argv(), "doc",
                         prefill=lambda *a: calls.append(a) or False)
        load.assert_not_called()
        self.assertEqual(calls, [])

    def test_a_hand_typed_site_masks_the_env_files_user_name(self):
        env_file = self.root / "example.env"
        env_file.write_text(f"EXAMPLE_USERNAME='{USERNAME}'\n")
        with mock.patch.dict("os.environ", {"EXAMPLE_USERNAME": ""}):
            explore.main(_site(prefill=False, pass_envs=()), self._argv(
                "--env-file", str(env_file),
                "--url", f"https://www.example.com/{USERNAME}"), "doc")
        clicks = (self.root / "debug" / "clicks.jsonl").read_text()
        self.assertNotIn(USERNAME, clicks)
        self.assertIn(debugcap.REDACTED, clicks)

    def test_a_hand_typed_site_warns_without_a_user_name(self):
        with mock.patch.dict("os.environ", {"EXAMPLE_USERNAME": ""}), \
                self.assertLogs("example.explore", "WARNING") as logs:
            explore.main(_site(prefill=False), self._argv(), "doc")
        self.assertIn("cannot mask the user name", logs.output[0])

    def test_the_walk_and_the_poll_reach_the_recorder(self):
        with mock.patch.object(explore.Session, "record",
                               return_value="timeout") as record:
            explore.main(_site(poll_prefill=False), self._argv(), "doc")
        self.assertEqual(record.call_args.args, ("walk it.",))
        self.assertEqual(record.call_args.kwargs,
                         {"max_duration": 0, "poll_prefill": False})


# A minimal DOM for running the detector script under node: the document
# holds a username field, a password field and a code field, each with a
# typed value the click log must never carry.
_NODE_HARNESS = r"""
const out = [];
console.log = (s) => out.push(s);
let onClick = null;
global.Node = {ELEMENT_NODE: 1};
global.location = JSON.parse(process.argv[process.argv.length - 1]);
const el = (tag, type, id, value) => ({
  tagName: tag, type: type, id: id, value: value, innerText: '',
  className: 'c', nodeType: 1, parentElement: null,
  previousElementSibling: null,
  getAttribute: (k) => ({name: id, type: type}[k] || null),
});
const user = el('INPUT', 'text', 'user', 'SYNTHETIC-USER-VALUE');
const pwd = el('INPUT', 'password', 'pwd', 'SYNTHETIC-PASSWORD-VALUE');
const code = el('INPUT', 'text', 'otp', 'SYNTHETIC-CODE-VALUE');
const button = el('BUTTON', 'submit', 'go', '');
button.innerText = '  Sign in ';
global.document = {
  addEventListener: (type, handler) => { onClick = handler; },
  querySelector: (sel) => sel.includes('password') ? pwd
      : sel.includes('otp') ? code
      : sel.includes('user') ? user : null,
  documentElement: {},
};
global.MutationObserver = class { observe() {} };
eval(require('fs').readFileSync(0, 'utf8'));
for (const t of [user, pwd, code, button]) onClick({target: t, clientX: 1, clientY: 2});
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ClickRecorderJsTest(unittest.TestCase):
    PREFIX = "__CK_EVENT__ "

    def _run(self, js, url="https://www.example.com/login"):
        from urllib.parse import urlparse
        u = urlparse(url)
        loc = json.dumps({"hostname": u.hostname, "pathname": u.path,
                          "href": url})
        done = subprocess.run(["node", "-e", _NODE_HARNESS, "--", loc],
                              input=js, capture_output=True, text=True,
                              check=True)
        lines = json.loads(done.stdout)
        self.assertTrue(all(x.startswith(self.PREFIX) for x in lines))
        return [json.loads(x[len(self.PREFIX):]) for x in lines]

    def _js(self, **kwargs):
        kwargs.setdefault("host_re", re.compile(r"(^|\.)example\.com$", re.I))
        kwargs.setdefault("user_selector", "input[name*='user' i]")
        return explore.click_recorder_js(self.PREFIX, **kwargs)

    def test_clicks_never_carry_a_field_value(self):
        events = self._run(self._js())
        clicks = [e for e in events if e["kind"] == "click"]
        self.assertEqual([c["text"] for c in clicks],
                         ["", "<redacted>", "", "Sign in"])
        self.assertNotIn("SYNTHETIC", json.dumps(events))
        self.assertEqual(clicks[0]["attrs"], {"name": "user", "type": "text"})

    def test_reports_the_form_and_the_code_field(self):
        events = self._run(self._js())
        kinds = [e["kind"] for e in events if e["kind"] != "click"]
        self.assertEqual(kinds, ["login-form-detected", "otp-field-detected"])
        self.assertEqual(events[0]["fields"], "up")
        self.assertEqual(events[1]["id"], "otp")

    def test_detectors_are_host_and_path_gated(self):
        js = self._js()
        events = self._run(js, "https://www.example.com.evil.test/login")
        self.assertEqual({e["kind"] for e in events}, {"click"})
        js = self._js(path_re=r"/login")
        self.assertEqual({e["kind"] for e in self._run(
            js, "https://www.example.com/app")}, {"click"})
        self.assertIn("login-form-detected",
                      {e["kind"] for e in self._run(js)})

    def test_a_disabled_detector_stays_quiet(self):
        js = self._js(password_selector=None, otp_selector=None,
                      user_selector="input[name='nothing']")
        self.assertEqual({e["kind"] for e in self._run(js)}, {"click"})

    def test_own_code_kind_and_selector(self):
        js = self._js(otp_selector="input[name*='otp' i]",
                      otp_kind="totp-field-detected")
        self.assertIn("totp-field-detected",
                      [e["kind"] for e in self._run(js)])


class _Field:
    """A Playwright locator's `.first`, holding one field's value."""

    def __init__(self, *, present=True, visible=True, value="",
                 sticky_prefix="", takes_fill=True):
        self.present, self.visible, self.value = present, visible, value
        # An autofill that prepends to the first fill, as a stray saved
        # login would.
        self.sticky_prefix = sticky_prefix
        # False: page script rejects a programmatic fill, so the read-back
        # never matches; only a clear takes.
        self.takes_fill = takes_fill
        self.fills = []

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.present else 0

    def is_visible(self):
        return self.visible

    def input_value(self, timeout=None):
        return self.value

    def fill(self, value, timeout=None):
        self.fills.append(value)
        if not value:
            self.value = ""
        elif self.takes_fill:
            self.value = self.sticky_prefix + value
        self.sticky_prefix = ""


class _FailingField(_Field):
    """A field whose fill() raises the way Playwright does: the message ends
    in a Call log block that reproduces the value being typed."""

    def fill(self, value, timeout=None):
        self.fills.append(value)
        raise RuntimeError(f'Timeout 2000ms exceeded.\nCall log:\n'
                           f'  - fill("{value}")')


class _FormFrame:
    def __init__(self, url, fields):
        self.url = url
        self.fields = fields

    def locator(self, selector):
        return self.fields.get(selector, _Field(present=False))


class PrefillLoginTest(unittest.TestCase):
    HOST = re.compile(r"(^|\.)example\.com$", re.I)
    USER, PWD, ALT = "#user", "input[type='password']", "select#user"

    def _page(self, *frames):
        return types.SimpleNamespace(frames=list(frames))

    def _fill(self, page, filled=None, **kwargs):
        return explore.prefill_login(
            page, USERNAME, PASSWORD, set() if filled is None else filled,
            host_re=self.HOST, user_selector=self.USER, log=log, **kwargs)

    def test_fills_both_fields_once(self):
        user, pwd = _Field(), _Field()
        page = self._page(_FormFrame("https://login.example.com/",
                                     {self.USER: user, self.PWD: pwd}))
        filled = set()
        self.assertTrue(self._fill(page, filled))
        self.assertEqual((user.value, pwd.value), (USERNAME, PASSWORD))
        user.value = pwd.value = ""          # the page re-renders the form
        self.assertFalse(self._fill(page, filled))
        self.assertEqual((user.fills, pwd.fills), ([USERNAME], [PASSWORD]))

    def test_never_fills_a_third_party_frame(self):
        user, pwd = _Field(), _Field()
        page = self._page(_FormFrame("https://www.example.com.evil.test/",
                                     {self.USER: user, self.PWD: pwd}))
        self.assertFalse(self._fill(page))
        self.assertEqual(pwd.fills, [])

    def test_a_lone_password_shaped_field_is_left_alone(self):
        # A code-entry step: no username control beside it.
        pwd = _Field()
        page = self._page(_FormFrame("https://www.example.com/",
                                     {self.PWD: pwd}))
        self.assertFalse(self._fill(page))
        self.assertEqual(pwd.fills, [])

    def test_a_lone_username_shaped_field_is_left_alone(self):
        # A search box the username selector happens to match.
        user = _Field()
        page = self._page(_FormFrame("https://www.example.com/",
                                     {self.USER: user}))
        self.assertFalse(self._fill(page))
        self.assertEqual(user.fills, [])

    def test_an_invisible_form_is_ignored(self):
        for hidden in (self.USER, self.PWD):
            fields = {self.USER: _Field(), self.PWD: _Field()}
            fields[hidden].visible = False
            page = self._page(_FormFrame("https://www.example.com/", fields))
            self.assertFalse(self._fill(page))
            self.assertEqual([f.fills for f in fields.values()], [[], []])

    def test_a_remembered_username_control_is_left_alone(self):
        alt, pwd = _Field(value="remembered"), _Field()
        page = self._page(_FormFrame("https://www.example.com/",
                                     {self.ALT: alt, self.PWD: pwd}))
        self.assertTrue(self._fill(page, user_alt_selector=self.ALT))
        self.assertEqual((alt.fills, pwd.value), ([], PASSWORD))

    def test_a_hand_typed_value_is_kept_unless_overwrite(self):
        user, pwd = _Field(value="typed"), _Field()
        frame = _FormFrame("https://www.example.com/",
                           {self.USER: user, self.PWD: pwd})
        self._fill(self._page(frame))
        self.assertEqual(user.value, "typed")
        user2 = _Field(value="masked")
        frame.fields[self.USER] = user2
        self._fill(self._page(frame), overwrite=True)
        self.assertEqual(user2.value, USERNAME)

    def test_a_concatenating_autofill_is_cleared_and_retried(self):
        user, pwd = _Field(sticky_prefix="saved"), _Field()
        page = self._page(_FormFrame("https://www.example.com/",
                                     {self.USER: user, self.PWD: pwd}))
        self.assertTrue(self._fill(page))
        self.assertEqual(user.value, USERNAME)
        self.assertEqual(user.fills, [USERNAME, "", USERNAME])

    def test_only_the_first_form_frame_is_filled(self):
        a = {self.USER: _Field(), self.PWD: _Field()}
        b = {self.USER: _Field(), self.PWD: _Field()}
        page = self._page(_FormFrame("https://www.example.com/", a),
                          _FormFrame("https://login.example.com/", b))
        self._fill(page)
        self.assertEqual(b[self.PWD].fills, [])

    def test_a_rejected_fill_is_retried_once_then_left(self):
        # fill, read-back mismatch, clear and refill, mismatch again: the
        # field is marked done, so a later poll never fights a value typed
        # by hand, and the call reports nothing filled.
        user, pwd = _Field(takes_fill=False), _Field(takes_fill=False)
        page = self._page(_FormFrame("https://www.example.com/",
                                     {self.USER: user, self.PWD: pwd}))
        filled = set()
        with self.assertLogs(log, "WARNING") as logs:
            self.assertFalse(self._fill(page, filled))
        self.assertEqual(user.fills, [USERNAME, "", USERNAME])
        self.assertEqual(pwd.fills, [PASSWORD, "", PASSWORD])
        self.assertEqual(len(logs.output), 2)
        self.assertFalse(self._fill(page, filled))
        self.assertEqual(user.fills, [USERNAME, "", USERNAME])

    def test_fills_are_tracked_per_page(self):
        # A second tab with its own sign-in form is filled too.
        filled = set()
        pages = [self._page(_FormFrame("https://www.example.com/",
                                       {self.USER: _Field(),
                                        self.PWD: _Field()}))
                 for _ in range(2)]
        self.assertTrue(self._fill(pages[0], filled))
        self.assertTrue(self._fill(pages[1], filled))

    def test_a_failed_fill_never_logs_the_typed_value(self):
        page = self._page(_FormFrame("https://www.example.com/",
                                     {self.USER: _FailingField(),
                                      self.PWD: _FailingField()}))
        with self.assertLogs(log, "DEBUG") as logs:
            self.assertFalse(self._fill(page))
        text = "\n".join(logs.output)
        self.assertIn("prefill pwd field failed", text)
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(USERNAME, text)


if __name__ == "__main__":
    unittest.main()

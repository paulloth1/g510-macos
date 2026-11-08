"""A macOS Shortcut can hold the panel for as long as it runs (P9).

The feature is a loop, and the loop is the test: start a run, watch it
get a screen *without* the panel moving, put a frame on that screen the
way a Shortcut's own HTTP call would, end the run, and check the display
and the freeze come back exactly as they were found. Any step skipped is
a user whose screen is stuck on a shortcut that finished an hour ago.

The real `shortcuts` runs the user's own automations - which light lamps
and start VPNs - so every test points `shortcut.BIN` at a stand-in
script in a temporary directory, and the names the script understands
("slow", "fails") are the behaviours under test. Nothing here touches
`~/.config/g510`: the config lives at a temporary path, the API binds a
port nothing else has, and 7420 (the running agent's) is never asked.
"""
import contextlib
import io
import json
import os
import queue
import stat
import tempfile
import time
import unittest
from unittest import mock

import actions
import api
import cli
import config
import daemon
import extern
import menu
import pane_keys
import screens
import shortcut


def free_port():
    import socket
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def call(port, path, payload=None, method=None, timeout=5.0):
    """One request at the API, returning (code, body dict)."""
    import urllib.error
    import urllib.request
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            code, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        try:
            body = error.read()
        finally:
            error.close()
        code = error.code
    return code, json.loads(body or b"{}")


# A stand-in for /usr/bin/shortcuts: `run <name>` is the whole interface
# the agent uses, and each name behaves the way a test needs it to -
# "fails" dies the way a missing automation does, "quick*" returns at
# once, and anything else runs until it is stopped (the default, so a
# test asserting on a running run is not racing a process that exited).
STAND_IN = """#!/bin/bash
case "$2" in
  fails)  echo "Shortcuts couldn't find a shortcut named $2." >&2
          exit 1;;
  quick*) echo "ran $2"; exit 0;;
  *)      exec sleep 60;;
esac
"""


class ShortcutCase(unittest.TestCase):
    """A real agent, a stand-in `shortcuts`, and an API on a free port."""

    def setUp(self):
        directory = tempfile.mkdtemp()
        paths = mock.patch.multiple(
            config, CONFIG_DIR=directory,
            CONFIG_PATH=os.path.join(directory, "config.json"))
        paths.start()
        self.addCleanup(paths.stop)
        extern.reset()
        self.addCleanup(extern.reset)
        log = mock.patch.object(daemon, "log")
        self.log = log.start()
        self.addCleanup(log.stop)
        # The three things a reload opens that must stay shut here: an
        # audio tap, a chat reader, and a server on the port the running
        # agent's own link already holds.
        for target in ("sync_watcher", "sync_link", "sync_beat"):
            patcher = mock.patch.object(daemon.Daemon, target)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The real binary runs the user's automations, which light lamps.
        stand_in = os.path.join(tempfile.mkdtemp(), "shortcuts")
        with open(stand_in, "w") as handle:
            handle.write(STAND_IN)
        os.chmod(stand_in, os.stat(stand_in).st_mode | stat.S_IXUSR)
        binary = mock.patch.object(shortcut, "BIN", stand_in)
        binary.start()
        self.addCleanup(binary.stop)
        self.agent = daemon.Daemon()
        self.agent.keyboard = mock.Mock()
        self.agent.keyboard.get_backlight.return_value = (10, 20, 30)
        # Whatever a test leaves running, the machine does not keep it.
        self.addCleanup(self.agent.shortcut_stop_all)
        self.port = free_port()
        self.api = api.Api(self.agent, {"enabled": True,
                                        "port": self.port}).start()
        self.addCleanup(self.api.stop)
        self.agent.api = self.api
        self.assertIsNone(self.api.error)
        self.subscriber = self.api.hub.subscribe()
        self.addCleanup(self.api.hub.unsubscribe, self.subscriber)
        self.seen = []

    # -- helpers --

    def events(self):
        """Everything published so far, drained into a growing buffer.

        Growing on purpose: a test waiting for a run to fail needs to
        look again without losing the events it already looked at.
        """
        while True:
            try:
                self.seen.append(json.loads(self.subscriber["queue"]
                                            .get_nowait()))
            except queue.Empty:
                return list(self.seen)

    def wait_for(self, predicate, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def start(self, name="slow"):
        reply = self.agent.shortcut_start(name)
        self.assertTrue(reply.get("ok"), reply)
        return reply

    def stop(self):
        """End every run and wait for the cleanup to have happened."""
        self.agent.shortcut_stop("all")
        self.assertTrue(self.wait_for(lambda: not self.agent.shortcut_runs))

    def screen(self):
        return self.agent.config.get("lcd", {}).get("screen")

    def show(self, name):
        self.agent.config.setdefault("lcd", {})["screen"] = name

    def draw(self, name="sc-slow", handle="shortcut", text="x"):
        """Push a frame the way a Shortcut's HTTP call does."""
        code, body = call(self.port, f"/v1/screens/{name}",
                          {"handle": handle,
                           "ops": [{"op": "text", "s": text, "x": 0}]},
                          method="PUT")
        return code, body


# -- the run, and the screen it owns --------------------------------------

class TheRun(ShortcutCase):

    def test_a_run_gets_a_screen_that_the_clock_does_not_take_away(self):
        # The lease on a shortcut's screen is the *process*: a run that
        # thinks for a minute has not gone anywhere, and a TTL counting
        # the seconds would take the panel away from a live automation.
        # A screen nobody holds to a process still expires as before.
        reply = self.start()
        self.assertEqual(reply["screen"], "sc-slow")
        self.assertEqual(reply["handle"], "shortcut")
        self.assertIn("sc-slow", screens.SCREENS)
        self.assertEqual(extern.sweep(time.time() + extern.TTL * 10), [])
        self.assertIn("sc-slow", screens.SCREENS)
        self.stop()
        self.assertNotIn("sc-slow", screens.SCREENS)

    def test_an_ordinary_outside_screen_still_expires(self):
        # The hold is a carve-out, not a new rule.
        extern.register("weather", now=time.time() - extern.TTL - 1)
        self.assertEqual(extern.sweep(time.time()), ["weather"])

    def test_starting_leaves_the_panel_alone(self):
        # Most shortcuts draw nothing and finish in a moment. A key that
        # starts one should not flicker the display, so the screen is
        # registered and the switch waits for a first frame.
        self.show("clock")
        self.start()
        self.assertEqual(self.screen(), "clock")
        self.stop()
        self.assertEqual(self.screen(), "clock")

    def test_one_name_is_only_running_once(self):
        first = self.start()
        again = self.agent.shortcut_start("slow")
        self.assertTrue(again.get("already"))
        self.assertEqual(again["screen"], first["screen"])
        self.assertEqual(len(self.agent.shortcut_state()), 1)
        self.stop()

    def test_the_status_says_what_is_running(self):
        reply = self.agent.shortcut_command({"action": "list"})
        self.assertEqual(reply["running"], [])
        self.assertTrue(reply["available"])
        self.start()
        running = self.agent.shortcut_command({"action": "list"})["running"]
        self.assertEqual(len(running), 1)
        item = running[0]
        self.assertEqual(item["name"], "slow")
        self.assertEqual(item["screen"], "sc-slow")
        self.assertEqual(item["handle"], "shortcut")
        self.assertIsInstance(item["pid"], int)
        self.assertFalse(item["shown"])
        self.stop()

    def test_two_names_that_slug_alike_both_get_a_screen(self):
        # Rare ("My Automation!" and "my automation"), and a baffling
        # "pick another name" is the wrong answer to a key press: the
        # second run is numbered instead, and the status route says which
        # screen it really got.
        first = self.agent.shortcut_start("My Automation!")
        self.assertTrue(first.get("ok"), first)
        second = self.agent.shortcut_start("my automation")
        self.assertTrue(second.get("ok"), second)
        self.assertNotEqual(first["screen"], second["screen"])
        self.assertEqual(len(self.agent.shortcut_state()), 2)
        self.stop()

    def test_a_name_that_is_not_a_name_is_refused(self):
        reply = self.agent.shortcut_start("   ")
        self.assertFalse(reply["ok"])
        self.assertIn("name", reply["error"])
        self.assertEqual(self.agent.shortcut_state(), [])

    def test_stopping_something_that_is_not_running_says_so(self):
        reply = self.agent.shortcut_stop("teleport")
        self.assertFalse(reply["ok"])
        self.assertIn("g510 shortcut list", reply["error"])


# -- the first frame taking the panel -------------------------------------

class Drawing(ShortcutCase):

    def test_its_first_frame_takes_the_panel_and_holds_it(self):
        # The frame is the run saying "I have something" - the same PUT a
        # Shortcut makes with Get Contents of URL, so this goes through
        # the route rather than around it.
        self.show("clock")
        self.start()
        code, body = self.draw(text="WORKING")
        self.assertEqual(code, 200, body)
        self.assertEqual(self.screen(), "sc-slow")
        # Held against the rules: without the freeze, an app coming
        # forward would have the panel back inside a second.
        self.assertTrue(self.agent.autoscreen.frozen)
        self.assertTrue(self.agent.shortcut_state()[0]["shown"])
        self.stop()

    def test_a_later_frame_does_not_drag_the_display_back(self):
        # The user pressing a soft key and walking away is a decision.
        # A redraw may not undo it - only the *first* frame ever moves
        # the display.
        self.start()
        self.assertEqual(self.draw(text="1")[0], 200)
        self.assertEqual(self.screen(), "sc-slow")
        self.show("clock")
        self.assertEqual(self.draw(text="2")[0], 200)
        self.assertEqual(self.screen(), "clock")
        self.assertTrue(self.agent.autoscreen.frozen)
        self.stop()

    def test_a_frame_with_the_wrong_handle_changes_nothing(self):
        self.start()
        code, body = self.draw(handle="not-the-owner")
        self.assertEqual(code, 409)
        self.assertEqual(self.screen(), "status")
        self.assertFalse(self.agent.autoscreen.frozen)
        self.stop()

    def test_taking_the_screen_down_early_puts_the_display_back(self):
        # A shortcut may delete its own screen while it goes on running.
        # The panel is then on a name that no longer exists, and the
        # freeze the run took has to go back with it.
        self.show("clock")
        self.start()
        self.assertEqual(self.draw()[0], 200)
        self.assertEqual(self.screen(), "sc-slow")
        code, _body = call(self.port, "/v1/screens/sc-slow",
                           {"handle": "shortcut"}, method="DELETE")
        self.assertEqual(code, 200)
        self.assertEqual(self.screen(), "clock")
        self.assertFalse(self.agent.autoscreen.frozen)
        self.assertEqual(self.agent.shortcut_state()[0]["name"], "slow")
        self.stop()


# -- the end of a run -----------------------------------------------------

class Ending(ShortcutCase):

    def test_ending_puts_the_display_and_the_freeze_back_where_they_were(self):
        self.show("clock")
        self.start()
        self.assertEqual(self.draw()[0], 200)
        self.assertEqual(self.screen(), "sc-slow")
        self.stop()
        self.assertEqual(self.screen(), "clock")
        self.assertFalse(self.agent.autoscreen.frozen)
        self.assertNotIn("sc-slow", screens.SCREENS)
        self.assertEqual(self.agent.shortcut_state(), [])

    def test_it_reports_started_and_stopped_to_anybody_watching(self):
        self.start()
        self.stop()
        published = self.events()
        kinds = [(event["event"], event["data"].get("phase"))
                 for event in published if event["event"] == "shortcut"]
        self.assertEqual(kinds, [("shortcut", "started"),
                                 ("shortcut", "stopped")])
        up = [(event["data"].get("name"), event["data"].get("up"))
              for event in published
              if event["event"] == "screen" and "up" in event.get("data", {})]
        self.assertIn(("sc-slow", True), up)
        self.assertIn(("sc-slow", False), up)
        # Stopping a run is what the user asked for, so it is a "stopped"
        # event and no alert - a run we killed exits non-zero because of
        # the signal, and that must not read as a failure.
        self.assertIsNone(self.agent.alerts.current())

    def test_a_run_that_fails_says_why_and_never_moves_the_panel(self):
        # A key that starts an automation which does not exist must say
        # so somewhere the user is looking, and must leave neither its
        # half-registered screen nor a frozen display behind.
        reply = self.agent.shortcut_start("fails")
        self.assertTrue(reply.get("ok"), reply)   # it did start, then died
        self.assertTrue(self.wait_for(
            lambda: any(e["event"] == "shortcut"
                        and e["data"].get("phase") == "failed"
                        for e in self.events())),
            "no failure event arrived")
        failed = [e for e in self.events()
                  if e["event"] == "shortcut"
                  and e["data"].get("phase") == "failed"]
        self.assertEqual(self.agent.shortcut_runs, {})
        self.assertNotIn("sc-fails", screens.SCREENS)
        self.assertEqual(self.screen(), "status")
        self.assertFalse(self.agent.autoscreen.frozen)
        self.assertIn("couldn't find", failed[0]["data"]["error"])
        # And the panel says it too, for six seconds, borrowing rather
        # than switching: what was underneath is still the choice.
        alert = self.agent.alerts.current()
        self.assertIsNotNone(alert)
        self.assertEqual(alert["data"]["app"], "Shortcut")
        self.assertIn("fails", alert["data"]["text"])

    def test_a_run_that_ends_by_itself_is_cleaned_up(self):
        # No stop, no failure: the stand-in returns at once, and the
        # watcher thread is what takes the screen down.
        reply = self.agent.shortcut_start("quick")
        self.assertTrue(self.wait_for(lambda: not self.agent.shortcut_runs))
        self.assertNotIn(reply["screen"], screens.SCREENS)
        self.assertEqual(self.screen(), "status")

    def test_the_agent_stopping_takes_the_run_with_it(self):
        # An automation carrying on for a panel nobody is drawing is the
        # thing shutdown exists to prevent - and its screen going with
        # the agent is what keeps dead names out of the next agent's
        # cycle.
        self.start()
        proc = next(iter(self.agent.shortcut_runs.values()))["proc"]
        self.agent.shutdown()
        self.assertEqual(self.agent.shortcut_runs, {})
        # poll() is also how the child gets reaped, so this waits for the
        # process to be genuinely gone rather than merely signalled.
        self.assertTrue(self.wait_for(lambda: proc.poll() is not None))
        self.assertNotIn("sc-slow", screens.SCREENS)


# -- the two faces: HTTP and a key ----------------------------------------

class TheFaces(ShortcutCase):

    def test_the_route_starts_and_stops_one(self):
        code, body = call(self.port, "/v1/shortcut",
                          {"action": "run", "name": "slow"}, method="POST")
        self.assertEqual(code, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["screen"], "sc-slow")
        code, body = call(self.port, "/v1/shortcut")
        self.assertEqual(code, 200)
        self.assertEqual(body["running"][0]["name"], "slow")
        code, body = call(self.port, "/v1/shortcut",
                          {"action": "stop", "name": "slow"}, method="POST")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["stopped"], ["slow"])
        self.assertTrue(self.wait_for(lambda: not self.agent.shortcut_runs))

    def test_the_index_says_it_exists(self):
        _code, body = call(self.port, "/v1")
        self.assertIn("GET /v1/shortcut", body["routes"])
        self.assertIn("POST /v1/shortcut", body["routes"])
        self.assertIn("sc-", body["shortcuts"]["screen"])
        self.assertIn("gkey", body["events"]["key"])

    def test_a_binding_of_that_type_runs_one(self):
        # The whole point of the `shortcut` hook: a G-key bound to an
        # automation runs it, the way `g510 bind G1 shortcut Name`.
        actions.dispatch({"type": "shortcut", "name": "slow"},
                         hooks=self.agent.hooks)
        self.assertEqual(len(self.agent.shortcut_state()), 1)
        self.stop()

    def test_a_binding_with_no_name_says_so_rather_than_raising(self):
        actions.dispatch({"type": "shortcut"}, hooks=self.agent.hooks)
        self.assertEqual(self.agent.shortcut_state(), [])
        self.assertTrue(any("name" in str(call.args)
                            for call in self.log.call_args_list))

    def test_the_agent_refuses_a_run_it_cannot_make(self):
        with mock.patch.object(shortcut, "available", return_value=False):
            reply = self.agent.shortcut_command({"action": "run",
                                                 "name": "slow"})
        self.assertFalse(reply["ok"])
        self.assertIn("macOS-only", reply["error"])

    def test_an_unknown_action_is_an_error_not_a_crash(self):
        reply = self.agent.shortcut_command({"action": "teleport"})
        self.assertFalse(reply["ok"])
        self.assertIn("teleport", reply["error"])


# -- the CLI, which asks the agent rather than working it out -------------

class TheCommand(unittest.TestCase):

    def ask(self, reply, args):
        """Run `g510 shortcut ...` with the agent's answer canned."""
        out = io.StringIO()
        with mock.patch.object(cli, "_ask_agent", return_value=reply) as asked:
            with contextlib.redirect_stdout(out):
                cli.cmd_shortcut(args)
        return out.getvalue(), asked.call_args[0][0]

    def test_no_arguments_lists_what_is_running(self):
        out, payload = self.ask({"ok": True, "available": True,
                                 "running": [{"name": "slow",
                                              "screen": "sc-slow",
                                              "handle": "shortcut",
                                              "seconds": 1.5, "pid": 7}]},
                                [])
        self.assertEqual(payload, {"cmd": "shortcut", "action": "list"})
        self.assertIn("slow", out)
        self.assertIn("sc-slow", out)
        self.assertIn("handle shortcut", out)

    def test_nothing_running_says_so(self):
        out, _payload = self.ask({"ok": True, "available": True,
                                  "running": []}, ["list"])
        self.assertIn("no shortcuts running", out)

    def test_a_machine_with_no_shortcuts_says_so(self):
        out, _payload = self.ask({"ok": True, "available": False,
                                  "bin": "/usr/bin/shortcuts"}, ["list"])
        self.assertIn("macOS-only", out)

    def test_run_asks_the_agent_to_run_it(self):
        out, payload = self.ask({"ok": True, "name": "My Automation",
                                 "screen": "sc-my-automation",
                                 "handle": "shortcut"},
                                ["run", "My", "Automation"])
        self.assertEqual(payload, {"cmd": "shortcut", "action": "run",
                                   "name": "My Automation"})
        self.assertIn("sc-my-automation", out)
        self.assertIn("running", out)

    def test_stop_says_which_ones_were_stopped(self):
        out, payload = self.ask({"ok": True, "stopped": ["slow"]},
                                ["stop", "slow"])
        self.assertEqual(payload, {"cmd": "shortcut", "action": "stop",
                                   "value": "slow"})
        self.assertIn("stopping slow", out)

    def test_stop_all_is_its_own_word(self):
        _out, payload = self.ask({"ok": True, "stopped": []}, ["stop", "all"])
        self.assertEqual(payload["value"], "all")

    def test_a_missing_name_stops_with_usage(self):
        with self.assertRaises(SystemExit) as caught:
            cli.cmd_shortcut(["run"])
        self.assertIn("Usage", str(caught.exception))


# -- every place that offers binding types --------------------------------

class BindingParity(unittest.TestCase):

    def test_the_menu_offers_it_with_a_field_to_fill_in(self):
        self.assertIn("shortcut", menu.BINDING_TYPES)
        self.assertEqual(menu.VALUE_FIELDS["shortcut"], "name")
        self.assertEqual(menu.VALUE_LABELS["shortcut"], "Shortcut")
        # A type the menu offers must be one it can store a value for.
        for kind in menu.BINDING_TYPES:
            if kind != "none":
                self.assertIn(kind, menu.VALUE_FIELDS)

    def test_the_settings_tab_offers_it_too(self):
        self.assertIn("shortcut", pane_keys.BINDING_TYPES)
        self.assertIn("Shortcut", pane_keys.TYPE_HINTS["shortcut"])

    def test_the_settings_tab_writes_the_same_shape(self):
        class Win:
            editing_key = "G7"

            def __init__(self):
                self.settings = {}
                self.refreshed = 0

            def mutate(self, apply):
                apply(self.settings)

            def refresh(self):
                self.refreshed += 1

            def complain(self, message):
                raise AssertionError(message)

        win = Win()
        pane_keys.save_binding(win, "shortcut", "My Automation")
        self.assertEqual(win.settings["bindings"]["G7"],
                         {"type": "shortcut", "name": "My Automation"})
        self.assertEqual(win.refreshed, 1)

    def test_it_describes_like_every_other_type(self):
        self.assertEqual(
            actions.describe({"type": "shortcut", "name": "My Automation"}),
            "shortcut My Automation")
        self.assertEqual(actions.describe({"type": "shortcut"}),
                         "shortcut ?")
        self.assertEqual(
            actions.describe({"type": "shortcut", "name": "x" * 40}),
            "shortcut " + "x" * 18 + "...")

    def test_the_command_line_binds_it(self):
        directory = tempfile.mkdtemp()
        with mock.patch.multiple(config, CONFIG_DIR=directory,
                                 CONFIG_PATH=os.path.join(directory,
                                                          "config.json")):
            with mock.patch.object(cli, "reload_agent"):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    cli.cmd_bind(["G1", "shortcut", "My Automation"])
            self.assertEqual(config.load()["bindings"]["G1"],
                             {"type": "shortcut", "name": "My Automation"})
            self.assertIn("shortcut My Automation", out.getvalue())

    def test_the_help_lists_it_where_the_other_types_are(self):
        self.assertIn("g510 bind G1 app Safari", cli.USAGE)
        self.assertIn("shortcut", cli.USAGE)
        self.assertIn("g510 shortcut run", cli.USAGE)


# -- the names ------------------------------------------------------------

class SlugTests(unittest.TestCase):

    def test_a_name_turns_into_a_screen_name(self):
        self.assertEqual(shortcut.slug("My Automation!"), "sc-my-automation")
        self.assertEqual(shortcut.slug("VPN up"), "sc-vpn-up")

    def test_it_is_never_too_long_and_never_empty(self):
        self.assertLessEqual(len(shortcut.slug("x" * 90)), 24)
        self.assertEqual(shortcut.slug("!!!"), "sc-shortcut")

    def test_a_numbered_variant_still_fits(self):
        # _free_screen appends "-2"; the base has to leave room for it or
        # extern.register would quietly truncate the number away.
        for name in ("x" * 90, "Mixed Case Name Here", "!!!!"):
            base = shortcut.slug(name)
            self.assertLessEqual(len(f"{base[:19]}-9"), 24)


if __name__ == "__main__":
    unittest.main()

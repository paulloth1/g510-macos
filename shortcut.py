"""Running one macOS Shortcut - the process half of P9.

`shortcuts run "<name>"` runs an automation and prints its result, which
is exactly what a key binding or a HTTP client wants from one. What it
never had was anywhere to *show* itself while it runs, and the machine in
front of the user has a 160x43 panel that is idle most of the time.

This module is only the process: launching, waiting, and the two names a
run is addressed by. The screen, the display, the autoscreen freeze and
the config write all belong to the daemon (`shortcut_start`,
`shortcut_frame`, `shortcut_finish`) because only that process holds
them - a screen registered here and a display switched there would be two
owners of one decision.

The names are derivable, which is the point: a Shortcut that wants to
draw itself can build its own URL without asking anybody, so the recipe
is one line instead of a discovery round trip:

    screen  sc-<slug of the shortcut's name>   e.g. "My Automation!" -> 
                                               sc-my-automation
    handle  shortcut                           sent with every frame

`BIN` is a module constant so tests can point it at a stand-in: the real
`shortcuts` runs the user's own automations, which light lamps.
"""
import os
import re
import subprocess
import threading

BIN = "/usr/bin/shortcuts"

PREFIX = "sc-"
HANDLE = "shortcut"

# extern.register truncates names to this, so a slug is built short
# enough that the numbered variants `_free_screen` falls back on still
# fit: base[:19] + "-9" is 21 characters.
MAX_NAME = 24
SLUG_LEN = MAX_NAME - len(PREFIX)


def available():
    """Whether this machine can run one at all (macOS has the CLI, and
    only macOS has Shortcuts)."""
    return os.path.isfile(BIN) and os.access(BIN, os.X_OK)


def slug(name):
    """The screen a shortcut's own name turns into. Never raises: a name
    full of punctuation still gets a screen rather than an error at a key
    press."""
    words = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    return (PREFIX + (words or "shortcut"))[:SLUG_LEN + len(PREFIX)]


def start(name):
    """Launch `shortcuts run <name>`. Raises OSError when it cannot go."""
    return subprocess.Popen(
        [BIN, "run", str(name)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace")


def watch(proc, on_exit):
    """Call `on_exit(code, stdout, stderr)` once the run is over.

    On a thread of its own because the agent's poll loop must not block
    on a process, and because a run can outlive everything else the agent
    does. Whatever the run printed is collected here rather than left to
    interleave into the agent's own log: it is how a failure gets said
    out loud (`reason`).
    """
    def wait():
        try:
            out, err = proc.communicate()
        except Exception as exc:            # the process is gone either way
            out, err = "", f"{type(exc).__name__}: {exc}"
        try:
            on_exit(proc.returncode if proc.returncode is not None else 0,
                    out or "", err or "")
        except Exception as exc:
            # A failed cleanup must not kill the thread, and there is
            # nobody else to tell, so it goes to the log.
            try:
                import daemon
                daemon.log(f"shortcut cleanup failed: "
                           f"{type(exc).__name__}: {exc}")
            except Exception:
                pass

    threading.Thread(target=wait, name="g510-shortcut", daemon=True).start()


def reason(out, err, code=0):
    """The one line that says why a run went wrong, for log and panel.

    `shortcuts` puts its own complaint on stderr; a run that dies some
    other way may have said nothing at all, and "exit 1" is still better
    than silence.
    """
    for line in (err or "").splitlines() or (out or "").splitlines():
        line = line.strip()
        if line:
            return line[:120]
    return f"{os.path.basename(BIN)} exited {code}"

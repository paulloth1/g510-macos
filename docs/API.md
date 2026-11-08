# The g510 API

Everything the agent lets other programs do, in one place: read and write
the config, send the keyboard a command, watch what happens as it
happens, put your own screens on the 160x43 LCD, and run a macOS
Shortcut that owns the panel for as long as it runs.

```console
$ curl http://127.0.0.1:7420/v1
```

`GET /v1` answers with this document as a machine-readable index, so a
program that has never read this file can still find out what exists.

* **Plain HTTP on `127.0.0.1`**, port `7420` unless `api.port` says
  otherwise (`g510 api port 8080`).
* **No token, and no user.** The machine is the boundary: a program that
  can reach this can read the config and drive the keyboard. Nothing
  outside this Mac can reach it.
* **JSON in, JSON out.** Bodies are JSON objects, capped at 256 KB.
  Errors come back as `400` (or `409`) with `{"ok": false, "error": ...}`.

---

## Routes

| Route | What it does |
| --- | --- |
| `GET /v1` | the index: every route, every event, every rule below |
| `GET /v1/state` | everything live: backlight, screen, app, timers, discord, beat, menu, freeze |
| `GET /v1/config` | the whole config file, defaults merged in |
| `PUT /v1/config` | merge a partial config over the current one, then reload |
| `POST /v1/command` | `{"cmd": ...}` - every command the CLI sends, over HTTP |
| `POST /v1/lcd` | `{"ops": [...], "screen": optional}` draw one frame now and leave it up |
| `GET /v1/screens` | the screens that exist, which are outside programs', and how long since each was pushed to |
| `POST /v1/screens` | `{"name": ...}` register your own screen; back comes a `handle` |
| `PUT /v1/screens/<name>` | `{"handle": ..., "ops": [...]}` draw it (or `title` too) |
| `POST /v1/screens/<name>/heartbeat` | keep your screen alive without drawing |
| `POST /v1/screens/<name>/show` | put the display on that screen |
| `GET /v1/screens/<name>` | what one screen is, without moving the display |
| `DELETE /v1/screens/<name>` | `{"handle": ...}` take it down |
| `GET /v1/shortcut` | the macOS Shortcuts running now, and the screen each one owns |
| `POST /v1/shortcut` | `{"action": "run", "name": ...}` / `{"action": "stop", ...}` |
| `GET /v1/events` | Server-Sent Events: everything, as it happens |
| `OPTIONS` any route | CORS preflight, for a page or an extension |

Two faces, one dispatcher: `POST /v1/command` calls exactly what the
`g510` command line calls over its unix socket, so the two can never
disagree about what a command means.

---

## Events

```console
$ curl -N http://127.0.0.1:7420/v1/events
data: {"event": "hello", "n": 0}
data: {"event": "key", "n": 1, "at": 1767900000.123,
       "data": {"event": "press", "key": "G1", "kind": "gkey", "raw": "010000"}}
```

The first event is always `hello`. Each line after it is one JSON
object: `event` is the channel, `n` a counter, `at` a timestamp, `data`
the payload. A comment line (`: ping`) arrives every 15 seconds to keep
the connection honest, and a client that leaves simply disconnects.

### The `key` channel: every button on this keyboard

`data` carries `event` (`press` / `release` / `raw`), `key`, and `kind`
- which family the button is in, so a watcher does not have to know that
`L1` and `M1` are different shapes of thing:

| `kind` | Buttons | Notes |
| --- | --- | --- |
| `gkey` | `G1` … `G18` | `press` carries `raw`: the report hex, for mapping a button this tree has not named |
| `softkey` | `L1` … `L5` | the five keys around the display |
| `modekey` | `M1`, `M2`, `M3`, `MR`, `GAME` | the bank keys, the record key, and the joystick switch |

Every one of them sends **both** press and release. (Before this, a soft
key only ever announced that it went down - a program could see `L1`
pressed and never learn when it came back up.) Reports the agent does
not recognise arrive as `raw` events with the hex, and the report of
what the user is *typing* is deliberately never sent: it is not a button.

Pressing a key is also what runs its binding, so a binding may have side
effects (launching an app, starting a countdown, running a Shortcut).

### Other channels

| `event` | `data` | When |
| --- | --- | --- |
| `screen` | `{"screen": ...}` or `{"name": ..., "up": true\|false}` | the display moved, or an outside screen came up / went down |
| `app` | `{"app": ...}` | the frontmost application changed |
| `timer` | `{"phase": "done", "name", "label", "seconds", "until"}` | a countdown finished (`start` is also announced on the alert) |
| `config` | the patch that was written | `PUT /v1/config` changed something |
| `draw` | `{"screen": "appdraw"}` | a one-shot frame was drawn |
| `beat` | `{"amount", "decay"}` | the backlight dipped to the music (no level: up to five a second) |
| `shortcut` | `{"phase": "started"\|"stopped"\|"failed", "name", "screen", "code"?}` | a macOS Shortcut's run began, ended, or went wrong |

---

## Screens: your own on the panel

A registered screen is a screen *everywhere at once* - in the cycle, in
the menu, in `g510 lcd <name>`, in the Settings pickers, and to the
autoscreen rules - and it disappears when your program stops pushing to
it.

```console
$ curl -s -X POST http://127.0.0.1:7420/v1/screens \
       -d '{"name": "weather", "title": "Weather"}'
{"ok": true, "name": "weather", "handle": "6f1c...", "draw": "PUT /v1/screens/weather"}

$ curl -s -X PUT http://127.0.0.1:7420/v1/screens/weather \
       -d '{"handle": "6f1c...", "ops": [
             {"op": "centered", "s": "WEATHER", "y": 2, "size": 10},
             {"op": "text", "s": "12c  rain", "x": 4, "y": 20, "size": 14},
             {"op": "bar", "x": 4, "y": 34, "w": 152, "h": 7, "fraction": 0.6}]}'
{"ok": true}
```

* **`handle`** is not a secret - nothing here is authenticated. It stops
  two programs that both want a screen called `weather` from overwriting
  each other. Send it with every frame, with `DELETE`, and nowhere else.
* **Frames are drawn, not bitmapped.** The vocabulary is four
  operations, all clamped to the panel rather than rejected for
  straying outside it:

  | op | fields | notes |
  | --- | --- | --- |
  | `text` | `s`, `x`, `y`, `size` | top-left at `x`, baseline-ish at `y`; `size` 6–40 (default 12) |
  | `centered` | `s`, `y`, `size` | centred across the panel |
  | `rect` | `x`, `y`, `w`, `h`, `fill` | `fill` defaults true |
  | `bar` | `x`, `y`, `w`, `h`, `fraction` | `fraction` 0–1 |

  The panel is 160x43 pixels, 1-bit, origin top-left; `s` is cut to 160
  characters; at most 200 operations per frame.
* **Refresh.** The panel repaints about once a second (or immediately
  when something asks it to), so a pushed frame shows within that.
* **Lease.** A screen with nothing pushed for 30 seconds is assumed to
  belong to a program that has crashed and is taken down - send
  `POST .../heartbeat` if you have nothing to draw. (The exception is a
  Shortcut's screen, below: its lease is the run.)
* **`DELETE`** ends it; the display moves on by itself rather than
  sitting on a name that is gone.
* **`POST /v1/lcd`** draws one frame *without* claiming a name, into a
  reserved slot - a toast, a status, a QR code, with no handle to keep
  and no collision to police.

---

## Apple Shortcuts

A Shortcut can hold the panel for exactly as long as it runs. Three ways
to start one:

```console
$ g510 bind G1 shortcut "My Automation!"      # from a key
$ g510 shortcut run "My Automation!"          # from the shell
$ curl -s -X POST http://127.0.0.1:7420/v1/shortcut \
       -d '{"action": "run", "name": "My Automation!"}'
{"ok": true, "name": "My Automation!", "screen": "sc-my-automation",
 "handle": "shortcut", "draw": "PUT /v1/screens/sc-my-automation", "pid": 4242}
```

The binding type works wherever a binding works: G-keys, the soft keys
and the game switch, in the panel menu and in the Settings tab
(`g510 bind G1 shortcut "My Automation!"`, or `type: shortcut` with a
`name` field in the config).

### The screen a run gets

| | |
| --- | --- |
| name | `sc-` + the shortcut's name, lowercased, anything that is not a letter or digit turned into `-`, cut to 24 characters: `My Automation!` → `sc-my-automation` |
| handle | `shortcut` - the same string for every run, sent with each frame |
| lifetime | from the moment the run starts until it ends (or `g510 shortcut stop`) |

That name is derivable on purpose: the Shortcut builds its own URL and
never has to ask for one. If two live runs would slug alike
(`My Automation!` and `my automation`), the second is numbered
(`sc-my-automation-2`) and `GET /v1/shortcut` says which screen each run
really got.

**Nothing happens to the panel until the run draws.** Starting a
shortcut that just does its work and prints a result leaves the display
exactly where it was - most shortcuts finish in a moment, and flickering
the panel for them would be noise. The first frame is the run saying "I
have something", and that frame takes the panel:

* the display moves to the run's screen,
* the autoscreen rules are frozen so an app coming forward does not take
  it back within a second,
* later frames only redraw: if the user walks off to another screen
  themselves, a redraw does not drag them back.

**When the run ends** - the shortcut finishes, fails, or is stopped -
the screen is taken down, the display goes back to exactly where the run
found it, and the freeze is restored to whatever it was before. Nothing
is left in the config pointing at a screen that no longer exists.

```console
$ g510 shortcut                 # what is running, and each one's screen
  My Automation!  screen sc-my-automation  handle shortcut  12.4s  on the panel
  draw at:  PUT /v1/screens/<screen> {"handle": "shortcut", "ops": [...]}

$ g510 shortcut stop "My Automation!"   # or: g510 shortcut stop all
stopping 'My Automation!'
```

`stop` ends the *run*. A Shortcut that was started some other way and
merely happens to keep going is not affected by anything here.

Failures are said out loud rather than swallowed: a run whose automation
cannot be found publishes a `shortcut` event with `phase: "failed"` and
the reason, puts that reason on the panel as a banner for six seconds,
and takes its half-registered screen away. Starting the same name twice
answers `already: true` instead of running it twice.

### Recipe: a Shortcut that shows its own screen

Inside the Shortcuts app, while your shortcut runs:

1. **Get Contents of URL** →
   `http://127.0.0.1:7420/v1/screens/sc-my-automation`
   Method `PUT`, Request Body `JSON`:

   ```json
   {"handle": "shortcut",
    "ops": [{"op": "centered", "s": "BUILDING", "y": 4, "size": 12},
            {"op": "text", "s": "step 3 of 7", "x": 4, "y": 24, "size": 12}]}
   ```

2. Repeat that call whenever something changes - a loop with a **Wait**
   action between passes is the usual shape. The first response is what
   moves the panel; every later one just redraws.
3. Do nothing at the end. The panel comes back on its own when the
   shortcut stops, because the agent is the one holding the screen.

A shortcut that never makes that call still runs perfectly well: it just
never appears on the panel.

### Recipe: a Shortcut driving g510

The same HTTP API, from **Get Contents of URL** with a JSON body:

| Do this | Call |
| --- | --- |
| change the backlight | `PUT /v1/config` → `{"backlight": {"r": 255, "g": 0, "b": 0}}` (or `{"brightness": 60}`) |
| put text on the panel | `POST /v1/lcd` → `{"ops": [{"op": "centered", "s": "HELLO", "y": 16}]}` |
| switch screens | `POST /v1/screens/<name>/show` |
| send any CLI command | `POST /v1/command` → `{"cmd": "next_screen"}` |
| start another Shortcut | `POST /v1/shortcut` → `{"action": "run", "name": "..."}` |
| read everything live | `GET /v1/state` (poll it; Server-Sent Events are not worth streaming from Shortcuts) |
| see what the keys are doing | `GET /v1/events` |

Bindings can also run Shortcuts in the other direction *from* g510's
side - that is the `shortcut` binding type above - so the loop closes:
a G-key runs an automation, the automation draws what it is doing, and
the panel is put back when it is done.

---

## Limits, on purpose

* **Local only, unauthenticated.** Nothing outside this Mac can reach
  it, and anything on it can. That is the whole security model.
* **256 KB** per request body, **200** operations per frame, **24**
  characters in a screen name, **40** in a title.
* **Screens expire** after 30 seconds without a push (Shortcut screens
  excepted: their run is the lease).
* **Events are dropped for slow readers** rather than buffered: a client
  that stops reading loses its oldest event, never the agent's memory.

The source for all of this is `api.py` (the HTTP face), `extern.py` (the
screen registry), `shortcut.py` (running a Shortcut) and `daemon.py`
(the lifecycle: which screen, which freeze, when to put it back).

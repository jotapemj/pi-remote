<p align="center">
  <img src="docs/title.png" alt="pi remote: pi code remote control for every OS, self hosted" width="620">
</p>

Drive the [pi coding agent](https://pi.dev) from your phone, on **native
Windows**, with nothing in between. One Python process wraps `pi --mode rpc`
and serves a web app over your tailnet. No daemon, no Unix socket, no relay,
no third party: your browser talks to your own machine.

> [!NOTE]
> **In active development.** Updates are frequent. Install from a git clone
> so that updating is a single `git pull`; the app tells you when a new
> release is out. See [Updating](#updating).

<p align="center">
  <img src="docs/hero.png" width="860"
       alt="A full turn on desktop and phone: the projects rail, the transcript, tool runs folded into one line each, a code block, and an amber permission card">
</p>

> [!CAUTION]
> **Single-user tool. Do not expose the port to the public internet.** Whoever
> can reach the port and holds the token can run commands on your machine: there
> is no sandbox, the bridge starts a real agent in a real folder. A token is
> always required (one is generated at startup if you do not set `PI_WEB_TOKEN`,
> and the URL to open is printed with it), but keep the port **inside your
> tailnet**. Read [Security](#security) before leaving it running.

## Why this exists

The agent has to run where the code is. If your code lives on Windows, the
existing options do not fit:

| | runs on native Windows | transcript stays home |
|---|---|---|
| [pi-web](https://github.com/jmfederico/pi-web) | no, WSL only | yes |
| [remote-pi](https://github.com/jacobaraujo7/remote_pi) | needs a relay | self-hosted relay |
| [pi-remote-control](https://github.com/CleverCloud/pi-remote-control) | via a hosted relay | no |
| Telegram bridges | yes | no |
| **this** | **yes** | **yes** |

The ones that keep everything at home assume a daemon plus a Unix domain
socket, which is exactly what Windows does not have.

## Recommended setup

This is the arrangement the project is built around, and the one that has been
stable in daily use. It splits the work across three machines:

- **An always-on Linux box for inference only.** A small server running
  `llama.cpp` and serving a local model (Qwen here) over HTTP. It has the GPU
  or the RAM, it never sleeps, and it does one job: answer completions.
- **The Windows PC where the code lives.** This is where `pi` runs, configured
  to use the inference box as its model endpoint. The agent reads and writes
  your real project files here, so the code never has to move. The bridge
  (`pi_web_bridge.py`) runs on this machine too, wrapping `pi`.
- **The phone, as a thin client.** It reaches the bridge over Tailscale and
  nothing else. No app to install (though the PWA is there if you want it), and
  no ports open to the internet.

```
phone  --Tailscale-->  Windows PC              --HTTP-->  Linux box
                       pi + bridge + your code            llama.cpp + model
```

Why this shape:

- **The model stays on your network.** Prompts, code and output never leave it.
  That is the whole reason to run your own inference instead of a hosted API.
- **Each machine does what it is good at.** The Linux box carries the model and
  stays up; the Windows PC keeps the code and the agent together, which is the
  one thing that cannot be split (the agent has to run where the files are).
- **Nothing is exposed.** The only way in is the tailnet: no relay, no daemon on
  a public port, no third party in the path.
- **It survives reboots and crashes** once you wire the bridge to start on its
  own (see [Leave it running](#leave-it-running)). The inference box is always
  on; the Windows PC just has to stay awake.

You do not need this exact split. Everything can run on one machine, and the
inference box can be any OpenAI-compatible endpoint. But if you have a spare
Linux box with a GPU, keeping inference there and the agent on the machine with
the code is the arrangement that has held up.

## Install

Clone the repository; it is what makes updating a single `git pull`:

```bash
git clone https://github.com/jotapemj/pi-remote.git
cd pi-remote
pip install -r requirements.txt
python pi_web_bridge.py
```

It needs [pi](https://pi.dev) installed on the same machine. Tested with pi
0.84, 1.5 and 1.9 (see [Testing](#testing-without-a-model)).

On start, the console lists the links to open: the Tailscale address for the
phone, `localhost` for the same PC, and the home network address if there is
one. Each carries the token. The Tailscale link uses the `100.x` address, not
the `*.ts.net` name, which Chrome forces to https (see Firewall below).

```
  Phone (Tailscale): http://100.x.y.z:8770/?token=...
  This PC:           http://localhost:8770/?token=...
  The token runs commands on this PC: keep the link private.
```

Without a console (`pythonw`), the same block goes to `bridge.log`.

Keep the `static/` folder next to the script: it holds the page, the icons and
the fonts, all served locally so the page never calls out to anyone.

| Variable | Default | Meaning |
|---|---|---|
| `PI_CMD` | auto-detected | path to the pi executable |
| `PI_RESUME` | `new` | `continue` picks up the latest session here |
| `PI_SESSION` | none | sessions start unnamed; set to name fresh ones |
| `PI_AGENT_DIR` | `~/.pi/agent` | agent directory, for auto-naming (reads `models.json`) |
| `PI_AUTONAME_TIMEOUT` | `8` | seconds to wait on the local model when naming a session |
| `PI_SUGGEST_TIMEOUT` | `12` | seconds to wait on the model when asking for response suggestions (per call) |
| `PI_SUGGEST_DEADLINE` | `45` | total seconds spent retrying until three valid suggestions arrive (at most 5 calls) |
| `PI_HEALTH_EVERY` | `15` | seconds between checks that each provider's endpoint answers (`0` turns them off) |
| `PI_HEALTH_TIMEOUT` | `4` | seconds a provider has to answer one check before it counts as down |
| `PI_SCHED_FILE` | `~/.pi/agent/pi-remote-schedules.json` | where scheduled tasks and their last runs are stored |
| `PI_TASK_DIR` | `~/.pi/agent/pi-remote-tasks` | working folder of isolated scheduled tasks |
| `PI_SCHED_TIMEOUT` | `900` | seconds a scheduled task may run before it is stopped |
| `PI_SCHED_TICK` | `15` | seconds between checks for due scheduled tasks |
| `PI_PAIR_WAIT` | `120` | seconds a device scanned from *Connect device* waits for the PC to approve it |
| `PI_TTS_DIR` | `voice/` | where the voice model is downloaded |
| `PI_STT_DIR` | `voice/stt/` | where the dictation models are downloaded |
| `PI_VOICE_MSGS` | `~/.pi/agent/pi-remote-voice-msgs.json` | which messages were sent by voice, kept as text hashes per session file |
| `PI_UPLOAD_DIR` | `~/.pi/agent/pi-remote-uploads` | where files sent from the phone (+ > Files) are saved, one folder per project |
| `PI_CHAT_DIR` | `~/.pi/agent/pi-remote-chats` | the folder chats run in (a light pi with no project; see [Chats](#chats)) |
| `PI_UPLOAD_MAX` | `104857600` | largest file accepted from the phone, in bytes (100 MB) |
| `PI_MODELS_JSON` | none | explicit path to `models.json`, overriding `PI_AGENT_DIR` |
| `PI_WEB_HOST` | `0.0.0.0` | bind address |
| `PI_WEB_PORT` | `8770` | port |
| `PI_WEB_TOKEN` | generated | shared secret, appended as `?token=`. `off` drops the bridge to read only |
| `PI_WEB_ORIGINS` | none | extra allowed `Origin`s, comma separated |
| `PI_WEB_CWD` | none | project to open at startup |
| `PI_WEB_STATE` | `state.json` | where recent projects are kept |
| `PI_WEB_LOG` | `bridge.log` | log file when there is no console |
| `PI_STORE_BASE` | `https://pi.dev` | package details and type filter |
| `PI_NPM_BASE` | `https://registry.npmjs.org` | package list and search |
| `PI_NPM_DL` | `https://api.npmjs.org` | download counts when details come from npm |
| `PI_PKG_CMD` | `pi` | JSON command list used instead of `pi install/remove` (tests) |
| `PI_UPDATE_CHECK` | `on` | `off` stops the hourly check for a newer release |
| `PI_AGGR_GRACE` | `5` | Seconds a stopped turn gets to end before aggressive abort kills its tool's processes |

### Generating a token

Any long, random, hard-to-guess string works. Treat it like a password:
whoever has it can run commands on your machine. Leave `PI_WEB_TOKEN` unset and
the bridge mints a temporary one for that run and prints it with the URL; set it
to keep the same token across restarts.

Python is already a dependency, so the portable one-liner works on every OS:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Native, if you prefer:

| OS | Generate a token | Set it for the session |
|---|---|---|
| Windows · PowerShell | `$b=[byte[]]::new(24);[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b);[Convert]::ToBase64String($b)` | `$env:PI_WEB_TOKEN="<token>"` |
| Windows · cmd | *(use the Python line above)* | `set PI_WEB_TOKEN=<token>` |
| Linux / macOS | `openssl rand -base64 32` | `export PI_WEB_TOKEN=<token>` |

To make it permanent, set it wherever you make the bridge start on its own:
the startup shortcut, the systemd unit, the launchd plist (see below).

### Updating

The bridge checks GitHub for a newer release when it starts and then every
hour. When there is one, the settings button gets an amber dot and the menu
shows **New version available**, which opens the release notes and the steps
below. The dot goes away once the notes are read; the card stays until the
bridge is updated. It only tells you: updating happens on the machine running
the bridge.

```bash
cd pi-remote
git pull
pip install -r requirements.txt
```

Then restart it with `/restart` from the app. Both steps also work from the
phone: `/bash git pull` runs the pull through the bridge itself.

## Connect a device

On the PC that runs the bridge, **Settings → Connect device** shows a QR
code. Scanning it with the phone's camera opens pi remote there, and the PC
has to approve the device before it gets in:

1. The phone opens the link and waits on the splash screen, *Waiting for
   the host to approve*, with a four-digit check code.
2. Every pi remote window open on the PC shows a dialog: the device (from
   its browser), its IP address and the same four digits. **Allow** only if
   they match.
3. On approval the phone receives the token, keeps it, and opens the app.
   Denied, unanswered for two minutes (`PI_PAIR_WAIT`), or scanned from a
   used code, the phone says so and gets nothing.

When `PI_WEB_ORIGINS` names an `https://` origin (`tailscale serve`, see
[Install it as an app](#install-it-as-an-app)), the QR code opens that one
first: only over HTTPS can the phone install the app, and the token is
stored for that origin. The Tailscale address and the home network one
follow as alternatives.

The QR code does **not** carry the token. It carries a random one-time
code (128 bits) that expires after five minutes, is spent by the first
device that uses it, and is renewed while the view stays open. A photo of
the screen is worthless once used, and without the PC's approval it gives
nothing at all. The link is also shown below the code, with a copy button,
for a device without a camera.

The card only appears in a browser on that same PC, and only those windows
receive the approval dialog. The QR is drawn in the page by a vendored copy
of [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator)
(MIT): no QR service ever sees the link.

## Install it as an app

The client is a PWA: over HTTPS it installs to the home screen, opens
full-screen with its own icon, and starts instantly from a cached shell.
It is still the same single page.

On Android it runs true full-screen (`display: fullscreen`), so even the
system status bar is hidden; swipe down to see the clock or notifications.
iOS does not support that and falls back to `standalone`, keeping its status
bar. Changing the display mode needs a reinstall of the app.

- **You need HTTPS.** A PWA will not install over plain HTTP, and on the
  phone the bridge is reached by its Tailscale name, not `localhost`, so it
  is not a secure context on its own. The clean route is `tailscale serve`,
  which puts an HTTPS reverse proxy in front of the bridge using your
  tailnet's own certificate, with no open ports and no public exposure:

  ```
  tailscale serve --bg 8770
  ```

  Then open `https://<machine>.<tailnet>.ts.net/` and install from the
  browser menu. Set `PI_WEB_ORIGINS` to that origin (see [Security](#security)).

- **The installed app remembers the token.** It launches without the
  `?token=` query, so the first visit with a token stores it; later launches
  read it back. Clear it by clearing the site's data.

- The service worker caches only the shell (page, fonts, icons) so it opens
  offline as a shell; it never caches your data. Its cache name carries the
  version, so a bump refreshes everything on next load.

## Leave it running

The bridge is a server, not a terminal app, so it does not need a console at
all. The goal is not to recover it after closing the terminal: it is to never
be a child of one. Nothing extra to install: every option below is a feature
of the operating system.

### Windows

Three ways, least invasive first.

**1. Startup folder (start here).** Press `Win`+`R`, type `shell:startup`, and
drop a shortcut in it:

```
Target:      C:\Path\To\pythonw.exe  C:\Path\To\pi_web_bridge.py
Start in:    C:\Path\To\pi-remote
```

`pythonw.exe` is Python without a console, so there is no window and no
terminal to close; the log goes to `bridge.log`. It starts with your session
and keeps running. Two minutes, nothing registered, nothing to undo but
deleting the shortcut.

**2. Task Scheduler (if you want it to come back after a crash).** The startup
folder starts the bridge; it does not restart it. A task does. The cost is
that Task Scheduler was built for short maintenance jobs, not for long-lived
servers, and its defaults reflect that. Four settings decide whether this
survives:

| Setting | Why |
|---|---|
| `ExecutionTimeLimit` = `PT0S` | **Tasks stop after 72 hours by default.** Without this the bridge dies after three days with no clue why |
| Uncheck both battery options | Otherwise a laptop kills the bridge the moment you unplug it |
| *Only when the user is logged on* | The other choice runs in session 0, cut off from your desktop |
| A 30 s delay, and *restart if the task fails* | So Tailscale is up first, and a crash is not the end |

Trigger *at log on*, action `pythonw.exe` with the script, *start in* the
project folder. The four settings above are only reachable from the task's
properties or from an XML definition; the quick `schtasks` one-liner cannot
set them.

**3. A real Windows service.** Possible with NSSM or `pywin32`, and not
recommended here: both add an external dependency to a project whose whole
point is that it has almost none. The first two options already give you
everything a service would.

**Firewall.** Windows Firewall filters by program, and `python.exe` and
`pythonw.exe` are two different programs to it. Allowing one in the first-run
prompt does not cover the other, and `/restart` always relaunches the bridge
with `pythonw.exe`. A bridge that answers on the PC itself but times out from
the phone usually means an inbound rule blocks `pythonw.exe`, often one created
by dismissing that prompt. A rule by port avoids the problem whichever
executable runs the bridge. From an administrator PowerShell, limited to
Tailscale addresses:

```powershell
netsh advfirewall firewall add rule name="pi-remote 8770 (Tailscale)" dir=in action=allow protocol=TCP localport=8770 profile=private remoteip=100.64.0.0/10
```

Use your `PI_WEB_PORT` if it is not `8770`. Block rules win over allow
rules, so look for existing ones first and remove any block rule for
`pythonw.exe`:

```powershell
netsh advfirewall firewall show rule name=all dir=in verbose | findstr /i "pythonw"
netsh advfirewall firewall delete rule name="pythonw.exe" dir=in
```

The Tailscale adapter is usually a *private* network; check with
`Get-NetConnectionProfile` and adjust `profile=` if it is not.

Open the bridge by the Tailscale IP (`http://100.x.y.z:8770/?token=...`)
rather than by the `*.ts.net` name: `ts.net` is on the browsers' HSTS preload
list, so they force `https://`, which the bridge does not serve without
`tailscale serve` in front.

### Linux: systemd user service

`~/.config/systemd/user/pi-remote.service`:

```ini
[Unit]
Description=pi-remote bridge

[Service]
ExecStart=/usr/bin/python3 %h/pi-remote/pi_web_bridge.py
WorkingDirectory=%h/pi-remote
Restart=always
Environment=PI_WEB_TOKEN=...

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now pi-remote
loginctl enable-linger $USER      # survives logging out
```

No traps here: `Restart=always` does what it says and there is no time limit.

### macOS: launchd

A plist in `~/Library/LaunchAgents/dev.pi-remote.plist` with `RunAtLoad` and
`KeepAlive` set to `true`, `ProgramArguments` pointing at python3 and the
script, then `launchctl load ~/Library/LaunchAgents/dev.pi-remote.plist`.
Same behaviour as systemd: starts on login, comes back if it dies.

### By hand

`pythonw pi_web_bridge.py` on Windows, `nohup python3 pi_web_bridge.py &`
elsewhere. Survives closing the terminal, but not a reboot.

### Whichever you choose

The machine has to stay awake. A laptop that suspends takes the bridge with
it, and no amount of configuration fixes that; check your power plan.

> Running unattended means nobody reads the console. That is why a missing
> token is also announced **on the page itself**, in a red strip under the
> header, once per browser, so it warns without becoming wallpaper. The
> current state is always in *about*.

## Projects and sessions

A **project** is a working directory on the PC, and inside each one live pi's
existing sessions. Pick a folder from the picker and the bridge launches pi
there. The choice persists: after a restart it reopens the last project and its
last session (as long as that `.jsonl` still exists; otherwise a fresh one).
The folder-plus button next to the path creates a new folder inside the one
shown (`POST /api/mkdir`), so a new project can start from the phone. It obeys
the same limits as the picker: nothing inside system or app-data folders.

<p align="center">
  <img src="docs/sidebar.png" width="860"
       alt="The projects rail (recents, then the projects with one unfolded to its sessions) as a permanent column on desktop and a drawer on the phone">
</p>

The rail lists your projects in the order they were added; tapping one unfolds
its sessions, and *new session* starts a fresh one. A **recents** section on
top collects the last few sessions used across all projects. **Search** filters
every known session by name. Lists are ordered by the last message, so
opening an old session does not move it to the top. Right-click a project or a session (or tap its
three dots) for its actions (new session, remove).

Opening a session in another project restarts pi in that folder, and pi takes
a few seconds to start when many extensions are installed. Meanwhile the
bridge reads the session file itself and shows the conversation at once (the
active branch, after the last compaction, as pi builds it); when pi is up, its
own copy replaces it. A message sent during those seconds waits and goes out
once pi has loaded the session.

Removing a session does not delete it: pi has no delete over RPC, so the
`.jsonl` is moved to a `_trash` folder beside it (the open session is refused).

<p align="center">
  <img src="docs/folders.png" width="860"
       alt="The folder picker: a centred window over the blurred app on desktop, a bottom sheet on the phone, with the path, a use this folder button, and a card per subfolder">
</p>

### Chats

Not everything is code. **New chat**, at the top of the rail, opens an
ordinary conversation with no project: pi runs in its own folder
(`~/.pi/agent/pi-remote-chats`, `PI_CHAT_DIR`) as a light assistant, with no
coding prompt, no `AGENTS.md`/`CLAUDE.md`, no skills, extensions or MCP, and
only the web search tools of [pi-web-access](https://www.npmjs.com/package/pi-web-access)
when it is installed (no tools otherwise). The prompt is a few hundred
characters instead of tens of thousands, so a local model answers sooner. It
uses the global model and reasoning level.

The ghost button beside it opens an **incognito** chat: pi runs with
`--no-session`, and nothing is written to disk. The header reads *Incognito
chat* with a ghost before it, and the composer gets a dashed border. Leaving
an incognito chat that already has messages asks first, since the
conversation is discarded. Chats never expire; they are removed by hand, to
the same `_trash` as any session. Deleting the open conversation closes the
rail and lands on a new, empty one.

The rail shows **Recents** (projects and chats mixed, each with a `</>` or a
speech-bubble icon), then **Chats** (the last five, and *see all*), then
**Projects**. A new chat is titled *Chat* until it has a name; once named,
*Chat* sits under the title. The project tools are gone inside a chat: git
changes, files and background tasks, and the slash commands that belong to a
project or to debugging (`/bash`, `/changes`, `/files`, `/tasks`, `/project`,
`/cwd`, `/sessdir`, `/tree`, `/pend`, `/state`, `/ping`). Incognito also drops
`/name`, `/export` and `/fork`.
Switching to another conversation restarts pi, so with a turn running it asks
first.

Opening a project rebuilds the transcript from pi's own `get_messages`, so the
history is the real session on disk, not something kept in memory.

When you come back to a conversation after a break (three hours since the last
message, or a new day after at least thirty minutes), a wavy line with the date
separates your new message from what came before, live and in the history.

## The transcript

Replies stream token by token. What the agent does between them is kept out
of the way: a run of tool calls folds into one line while it happens, labelled
by what it did ("Read 2 files", "Ran 1 command, edited auth.py"), and shows
only the step in progress. Reasoning joins that line as "Thought for N s"
when *Show reasoning* is on. Tap the line to open every step with its
arguments and output.

<p align="center">
  <img src="docs/transcript.png" width="300"
       alt="A finished turn on the phone: the question, one folded line for the reasoning and three tool calls, the answer with its token counts, and three suggested replies under it">
</p>

- **Code blocks** have a copy button, and long lines scroll inside the block,
  never the page.
- **Long-press your own message** (right-click on desktop) to copy it or
  select part of its text.
- **Links ask before opening.** The dialog shows the real domain and the full
  address, since a link's text can say something other than where it goes.
  Tap the address to copy it; tick *don't ask again* to trust that site in
  this browser.
- **Suggested replies** can appear under the answer (see
  [Functions](#settings-and-functions)); a tap sends one.
- **Token counts** for the whole turn sit next to the answer's buttons:
  `↑` prompt tokens the model had to read, `↓` tokens it generated, `R` tokens
  served from the server's cache. A turn with a high `R` and a low `↑` reused
  the context; a large `↑` on a long session means the cache was lost and the
  model read everything again. The stats button keeps the per-reply detail.
- **Live speed.** While the model writes, the status bar shows an estimate,
  `~N tok/s`. pi reports token counts only when a reply ends, so the bridge
  can't know the real rate mid-stream; the page counts characters (about four
  per token) over the last three seconds. It disappears while a tool runs.
- **Subagents.** With pi's example `subagent` extension installed
  (`examples/extensions/subagent`), a second bar appears under the status bar
  while a subagent works: on the left, the agent running (its step in a
  chain, or how many are done in parallel) and the seconds; on the right, its
  own context against the model's window. What it runs stays in the chat,
  not in the bar. It goes
  away when the tool returns. The main conversation only waits: no
  "prefilling" while a tool runs.

## Changes and files

A button next to the settings opens two tabs: **Changes** and **Files**. When
the project folder is inside a git repository, the button shows how many files
differ from the last commit, and **Changes** lists them:
each file with its status letter (`M` modified, `A` added, `U` untracked,
`D` deleted, `R` renamed, `!` conflict), its folder, and the lines added and
removed. Tap a file to read its diff. It answers the question you have on the
phone after a turn: what did the agent actually touch.

<p align="center">
  <img src="docs/changes.png" width="280"
       alt="The Changes tab on the phone: the branch name, then four files with their status letter, folder and lines added and removed; the header button shows a count of 4">
  <img src="docs/diff.png" width="280"
       alt="The diff of app/auth.py: added lines in green, a removed line in red, context lines plain">
</p>

- The count refreshes when a turn ends and when the list opens.
- It is read-only. Nothing is staged, committed or reverted from here; ask
  the agent, or use `/bash`.
- Only files in that list can be opened, so the page cannot be used to read
  arbitrary paths. Binary files and new files over 1 MB are named, not shown,
  and a diff longer than 3,000 lines is cut.
- `/changes` in the command palette opens the same list.

**Files** browses the project folder: folders first, a breadcrumb to jump
back up, and the phone's back button climbs one level at a time. A file opens
with line numbers, images are shown as images and PDFs page by page, and
*Add path to message* drops its path into the composer, for "look at this
file" without typing it.

<p align="center">
  <img src="docs/files.png" width="280"
       alt="The Files tab: the project name as a breadcrumb, three folders first, then three files with their sizes">
</p>

- Read-only, and it never leaves the project folder: `..`, absolute paths and
  links pointing outside are refused by the bridge, not just hidden by the
  page.
- `.git`, `node_modules`, `__pycache__` and virtualenv folders are not listed.
- Text files over 512 KB and binaries are named, not shown; past 5,000 lines
  the view is cut. Images and PDFs are served by the bridge (`/api/file`),
  which only hands out those types from inside the project, and never SVG.
- **PDFs** render with [PDF.js](https://mozilla.github.io/pdf.js/), shipped
  in the repository and served by the bridge, so it works on a tailnet with
  no internet. Chrome on Android does not show PDFs inside a page (it
  downloads them), which is why the browser's own viewer is not used. Each
  page is drawn at the screen's density when it scrolls into view; PDF.js is
  only loaded the first time a PDF is opened, and the PDF's own JavaScript
  never runs. Up to 40 MB.
- **Zoom** up to 4x: pinch on a phone (the point under your fingers stays
  put), or the − / % / + buttons and Ctrl+wheel with a mouse; % goes back to
  the sheet's width. Pages are redrawn sharp once you stop, and pages far
  from view are dropped, so a long PDF at 4x doesn't eat the phone's
  memory.
- `/files` in the command palette opens this tab directly.

## Worktrees

A project's `⋯` menu in the side rail has **Worktrees**: every checkout of
that repository, with its branch. The main one and the one open now are
labelled. From there:

<p align="center">
  <img src="docs/worktrees.png" width="280"
       alt="The Worktrees sheet: a New worktree button, the main checkout marked open, and two more worktrees with their branch and folder">
</p>

- **New worktree** asks for a branch. An existing branch is checked out; a
  new name creates the branch from `HEAD`. The folder goes next to the
  repository, never inside it: `<repo>-worktrees/<branch>`.
- **Tap one** to open it as a project, with its own pi, sessions and
  settings. Two agents can then work on two branches without stepping on each
  other's files.
- **Remove** deletes the folder and keeps the branch. It runs
  `git worktree remove` without `--force`: with uncommitted changes git
  refuses, and its message is shown as is. The main worktree and the open
  project cannot be removed from here.

## Session tree

pi keeps a conversation as a tree: forking or editing an earlier message
starts a branch, and the old path stays in the session file. `/tree` shows all
of it on one screen. Branches you left sit right where they started, one lane
to the right, dimmed and labelled; the active branch runs down the left.

<p align="center">
  <img src="docs/tree.png" width="280"
       alt="The session tree: the active branch down the left with amber dots for the user's messages, and an abandoned branch one lane to the right, dimmed and labelled Branch">
</p>

- Tap any message to read it in full.
- Tap one of **your messages on the active branch** to fork from it (the same
  confirmation as `/fork`, including moving the original to the trash).
- Jumping back into a branch you left is not possible from here. pi's RPC can
  only fork from the active branch; switching branches inside a session is a
  terminal-only command (`/tree` in the TUI). The bridge does not write
  session files itself to work around that.

## Permission dialogs

This is the part worth understanding, because it is where a remote agent
becomes safe to use.

pi ships **no permission prompts of its own**. Without a guardrails extension
installed, the agent runs whatever it decides to run. With one, the extension
asks, and that question arrives here as an `extension_ui_request` that
**blocks the turn until you answer**, indefinitely, since `pi-guardrails`
sets no timeout.

<p align="center">
  <img src="docs/permission.png" width="860"
       alt="Permission cards on desktop and phone: the plain-words explanation over the raw command with the real options, and a second one already answered, folded into one line with a green check">
</p>

Things that are easy to get wrong, and that this bridge handles:

- **A permission is not yes or no.** A `select` dialog carries the extension's
  real options (allow once, allow for the session, deny) and they are shown
  as they come, never invented.
- **It says what the command will do, in plain words.** A `select` dialog only
  carries a title and the options: never the command. So the bridge pairs it
  with the tool call left running, and the page reads that command and says it
  in one line: `rm -rf ./build` becomes *deletes ./build and all its
  contents*. It is a lookup table, not a model: it never calls out, never
  guesses, and what it does not recognise it simply names.
- **While pi waits for you it is not working.** The readout bar disappears and
  leaves the screen to the approval card, so a blocked turn never looks like a
  busy one.
- **An answered card folds into one line** with what was chosen, marked green
  when allowed, coral when denied and grey when dismissed.
- **`notify` and `setStatus` need no answer** and are shown as plain notes.
- **A dialog pi closes on its own is closed here too.** An extension can give
  a dialog a timeout, or tie it to a signal that aborts it; pi then resolves it
  by itself and never tells the client. The card is marked *closed without an
  answer* when its timeout runs out, or when the turn it belongs to ends,
  instead of waiting forever for an answer nobody is expecting.

The four dialog kinds (`select`, `confirm`, `input`, `editor`) are all
answered from the browser.

### Which guardrails work

pi has no prompts of its own, so the safety net is a guardrails extension, and
over RPC only the ones that ask through the standard dialog methods (`select`,
`confirm`, `input`, `editor`) reach you here. An extension that draws its UI
with `ctx.ui.custom()` gets nothing: that call returns `undefined` at once, and
the bridge can neither see nor answer it.

This is a limit of pi's RPC mode, not of this bridge: every dialog pi sends
over RPC is answered here, and no RPC client can show one that pi never sends.
Many extensions draw a terminal dialog with `custom()` and fall back to
`select` when it returns nothing, and those work fine. The ones that break
are those with no fallback, which read the `undefined` as *deny*.

What the code of the most used permission extensions does over RPC (checked
by reading their published packages; versions change, so check yours):

| Extension | Over RPC |
|---|---|
| `@gotgenes/pi-permission-system` | Works: it has an explicit RPC path |
| `@aliou/pi-guardrails` | Command gate works; **path access does not** (see below) |
| `pi-verdict`, `@pify/yolo`, `pi-dcg` | Work: `select` and `confirm` only |
| `@yaosu/pi-path-guard`, `@senad-d/guardme`, `pi-ask-permission` | Work: `custom()` only in the terminal |
| `@zhushanwen/pi-permission`, `@firstpick/pi-extension-safety-guard` | Work: fall back to `select` |
| `pi-sandbox` | **Does not**: every prompt aborts silently |
| `@ladbabynpm/picc-permission-modes` | **Does not**: every prompt blocks silently |

Some of these decide with a model; check where it runs before you let a
remote one read your commands.

**Recommended: `pi-guardrails` or `pi-permission-system`.** Both gate
dangerous commands with a real dialog you can answer from the phone.
`pi-guardrails` needs one setting changed:

> ⚠️ **You have to change one of its settings, or file access breaks.**
> `pi-guardrails`' file-access guard (`pathAccess`, mode `ask`), the prompt for
> touching a file **outside** the working directory, is drawn with
> `ctx.ui.custom()`, which does not exist over RPC. The call returns `undefined`,
> the bridge never sees a dialog, and that `undefined` is read as *deny*: every
> access outside the working directory is refused **silently**, with no prompt
> and no way to allow it (the agent just reports "User denied access outside
> working directory"). The command gate is fine (it uses `select`), so turn off
> only that one feature in `~/.pi/agent/extensions/guardrails.json`:
>
> ```json
> { "features": { "pathAccess": false } }
> ```
>
> (`"pathAccess": { "mode": "allow" }` works too.) The bridge cannot rescue this:
> the prompt never crosses into RPC.

<p align="center">
  <img src="docs/running.png" width="860"
       alt="While generating, on desktop and phone: a rotating status word with the seconds and the live tok/s, the context meter, and the send button turned into a stop square">
</p>

## Commands

Type `/`, or tap the **+** inside the composer and pick **Commands**.
Twenty-three commands, in alphabetical order and filtered as you type, with
keyboard navigation on a desktop browser. A `/` typed in front of text
already written opens the list too, and that text becomes the command's
argument: write a session name, then put `/name` before it. On a phone, a
command that opens a dialog or a sheet hides the keyboard first, so it is
never covered. The same **+** menu attaches an image (paste one, pick it
from the device, or take a photo with the phone's camera) for a model that
can see; it rides along with your next message. **Files** sends any
file to the PC (see [The transcript](#the-transcript)). Images over 2048 px are
scaled down before they are sent. In the chat, tapping a sent image opens it
full screen, with pinch zoom. Images the agent looks at (a `read` of a PNG,
say a screenshot it just took) show as thumbnails under the folded row of
its tool calls, without unfolding it; a tap opens them the same way. A large
image (a full-size PNG screenshot is several megabytes) stays on the bridge
and is fetched by URL, so the chat history stays light; if
[Pillow](https://pypi.org/project/pillow/) is installed, the chat gets a small
JPEG thumbnail and the full image is only downloaded when opened. Pillow is
optional: without it the full image is shown.

The agent can also hand over files. Ask it for one ("send me the MP3", "pass
me the PDF") and it calls `send_file`, a tool from
`extensions/send_file.ts`, loaded only while *Send files* is on in
Functions (off by default). The tool only checks
the paths; the bridge serves each file from where it is, at
`/api/dl/<key>` with the token and range requests, and the chat shows it as
a square card next to the images. A tap opens a tall sheet: audio gets a
simple player (play, skip 10 s, seek, speed), video plays, a PDF opens in the
PDF viewer, an image opens full screen, and anything else can be downloaded.
Only audio, video, PDF and raster images are served inline; every other type
(HTML, SVG...) is sent as a download, so it never runs in the page. A file
that was moved or deleted shows struck through. Like the rest of the bridge,
whoever has the token can fetch these files.

The agent can also draw. With *Visuals* on in Functions (off by default),
a layout, diagram or schematic comes back as a fenced ```` ```svg ```` block and
the chat shows it as a drawing. Its copy button offers the SVG source or a
PNG at twice the drawing's size, in the theme's ink. Lines and
text in `currentColor` follow the light or dark theme. The SVG goes through
an allow list first, so scripts, `<foreignObject>`, links, event attributes
and any `url()` that is not a local `#id` are removed, and ids get a prefix
so two drawings never clash. A `<style>` inside the drawing never reaches the
page: each of its rules is copied into the inline style of the elements it
matches, and goes through the same filter. A block that does not parse stays as
code, and one still arriving shows as skeleton bars. With the switch off,
SVG blocks are plain code, as before.

Files go the other way too. **+ > Files** picks any files on the phone; each
one uploads as soon as it is picked (`POST /api/upload`, raw body, up to 100
MB) and shows as a card above the composer, with a ring that fills as it
uploads. The send button stays off until every upload has finished. They are saved
on the PC **outside the project**, in `~/.pi/agent/pi-remote-uploads/<project>/`,
so the repository stays clean, under a safe name (a repeated name gets
` (2)`). On send, your message shows the files as square cards, and the
prompt pi receives ends with their absolute paths:

```
[Attached files]
C:\Users\<you>\.pi\agent\pi-remote-uploads\my-app-1a2b3c4d\report.pdf
```

An image attached with **Image**, the camera or a paste arrives both ways
too: the model sees it (downscaled), and the original is uploaded the same
way, so its path closes the message and the agent can copy or move it ("put
it on the desktop"). In the chat it shows once, as an image. The agent reads
them with its own tools. Reopening the session shows the
cards again instead of that block. The prompt command takes the uploaded
files as `files: [<key>, ...]` and the originals of attached images as
`imageFiles: [<key>, ...]` (path only, no card); the bridge only accepts keys of files in the
upload folder.

<p align="center">
  <img src="docs/commands.png" width="860"
       alt="The command list on desktop and phone: each command with its description, filtered as you type, over the composer">
</p>

The ones that cannot be undone (`/compact`, `/clearq`, `/new`) ask first.
`/bash` runs a command **skipping the model entirely**, and with it the
guardrails: it is your hand, not the agent's. Its command card shows up the
moment it is sent, running, and fills in with the output when it ends: pi
runs it and, over RPC, only answers at the end. As in pi, the output joins
the agent's context.

`/restart` asks too: it restarts the bridge itself, agent included. The kill
cannot come from inside (a child dies with its parent's tree), so the command
fires a one-shot scheduled task (the bridge registers it at startup), which
runs under the Task Scheduler service, outside the process tree. If a turn is
running, a dialog says the agent is busy: **Wait** restarts once the turn
settles, so the last reply lands intact, and leaves the page usable in the
meantime; **Restart anyway** restarts now, cutting the turn and any command it
started (the way out when a tool never returns, as an extension tool that
ignores stop can); **Cancel** does nothing. Then, after a two-second fade, it kills the bridge, relaunches it and
verifies the port answers. The session comes back from disk and the phone
reconnects on its own. From the moment it is confirmed the page ignores taps,
scrolling and keys, and it stays behind the curtain until the history, the
model and the session title are all back. On Windows, `pi_restart.py --ensure` is the idempotent
twin: point a startup shortcut at it instead of the bridge directly, and a
crash left over from last night costs nothing at log on.

## Settings and Functions

The settings menu has a **Model** card on its root and a **Functions** page
of optional switches, each remembered per browser.

- **Model** (settings root): pick the active model; the choice is remembered
  for every new session. It only selects; the collection lives elsewhere.
  While a browser is connected, the bridge checks every 15 seconds that each
  provider with a `baseUrl` in `models.json` answers `GET {baseUrl}/models`.
  The check costs no tokens and sends no key. Any HTTP status below 500
  counts as up; no connection, a timeout or a 5xx (llama.cpp answers 503
  while it loads a model) counts as down. Model and provider lists show a
  red dot next to the ones that do not answer, and picking one of them asks
  first. When the active model is down, or the bridge itself is unreachable,
  a warning sign appears before its name under the composer and the send
  button is disabled, so the message stays in the box; slash commands still
  go through, so the model can be switched. The sign goes away as soon as
  the model answers again. If pi starts retrying a
  request, the bridge checks at once and, when the endpoint is down, stops
  the retries instead of letting them run out.
- **Models** (pi agent settings, next to Providers): the models themselves.
  Each row has a pencil to edit it and a bin to remove it from `models.json`,
  plus an add button at the top. The editor covers context window, max tokens,
  whether the model accepts images (that last one matters when the server
  behind it changes) and the **per-model reasoning level**, which outranks
  the global default in pi's resolution order (`modelThinkingLevels` in
  `settings.json`; "use global" clears it). The model id stays read-only: it
  is the key pi looks it up by. A **reasoning map** page translates pi's levels
  (`off` … `max`) into whatever the server expects, one value per level; a
  level switched off is one pi will not offer at all, which is how the
  available levels are decided.
- **Default reasoning** (next to Model): the level new sessions start at,
  stored as `defaultThinkingLevel`, applied to a running session at once
  (no restart). It loses to a per-model level if one exists. The list is the
  one pi reports for the
  active model, so it already reflects that model's reasoning map.
- **Agent behaviour**: how messages sent while pi is working are queued
  (`steeringMode`, `followUpMode`) and the provider transport. The two queue
  modes apply immediately; the transport waits for a restart.
- **Instructions** (global and project settings): the files pi adds to its
  system prompt, created, edited and deleted from the phone. Global shows
  `AGENTS.md` and `APPEND_SYSTEM.md` in `~/.pi/agent/`; a project shows its
  root context file. pi reads the **first** of `AGENTS.override.md`,
  `AGENTS.md` and `CLAUDE.md` in each folder, so the page always edits the one
  pi actually uses and only offers to create `AGENTS.md` when there is none
  (creating it next to a `CLAUDE.md` would make pi stop reading that one). A
  project also lists, read-only, the other context files pi loads: the global
  one and any in the folders above. Saving keeps the file's line endings.
  `SYSTEM.md`, which replaces pi's whole prompt, is left out on purpose.
  Changes apply after a restart.
- **Macros** (the `+` button next to the composer): pi's prompt templates,
  launched with one tap. Any markdown file under `~/.pi/agent/prompts/`, or
  `.pi/prompts/` inside a project, becomes one. The file name is the macro,
  and the frontmatter's `description` and `argument-hint` label it:

  ```markdown
  ---
  description: Review staged changes
  argument-hint: <path>
  ---

  Review $1 and report back.
  ```

  A template with no placeholders fires straight away; one with them asks for
  the arguments first. `$1` … `$N` take positional arguments, `$@` and
  `$ARGUMENTS` take them all, and quotes group words (`foo "two words"` is two
  arguments). The bridge expands the template and sends the result as an
  ordinary prompt, because pi does not expand templates over RPC. Bash-style
  defaults and slicing (`${1:-x}`, `${@:2:3}`) are not supported.

<p align="center">
  <img src="docs/macros.png" width="300"
       alt="The macros page: a new macro button and the templates of the active project, with their descriptions and scope">
</p>

- **Providers** (under pi agent settings): view, edit and add the entries of
  `models.json`. The API type is picked from the ones pi implements rather
  than typed, since a typo only surfaces on the next restart. Keys travel as
  a flag, never as a value.
- **Pi.dev packages** (under pi agent settings): the public package catalog.
  Search by name, filter by type (extension, skill, prompt) or show only
  what is installed, and sort by downloads, date or name. A package opens
  its details (version, licence, size, the pi manifest, links) and its
  README. Install and remove go through `pi install` / `pi remove`, which
  own the files; the confirm button waits three seconds, since a package
  runs code on this machine, and changes apply on the next restart. The
  list comes from npm's public search API: the gallery is every npm package
  with the `pi-package` keyword. pi.dev blocks automated clients from its
  own search and paging, and npm search does not sort by date or name, so
  the bridge takes the top 1000 matches, sorts and filters them itself, and
  reads each package's `pi` manifest for its type. A type filter without
  text shows pi.dev's first page for that type. Details come from pi.dev,
  or from npm when pi.dev refuses. Everything is cached for ten minutes,
  types for a day.

<p align="center">
  <img src="docs/store.png" width="300"
       alt="The pi.dev packages page: a search box, type filters, a sort button, and packages with their author, monthly downloads and an installed check">
</p>

- **Context** (next to Model): pi's compaction settings: auto compact, the
  reserve for the response, and how much recent context is kept verbatim.
  Both numbers are sliders bounded by the active model, because pi derives
  them from it: it compacts at `window - reserve`, and the summary gets
  `min(0.8 x reserve, maxTokens)`. Past `maxTokens x 1.25` the reserve stops
  buying summary and only compacts earlier, so that point is marked on the
  slider. Three presets set the recent context; the reserve always goes to
  that knee. A bar underneath shows where the window goes and how many tokens
  are left to work with between compactions. Written to pi's global
  `settings.json` and applied on the next restart.

<p align="center">
  <img src="docs/context.png" width="300"
       alt="The context page: auto compact, presets, the reserve and recent-context sliders, and the window split bar">
</p>

- **Appearance**: four theme families, each light, dark or following the
  system; the reading font (Plus Jakarta Sans, Inter, Source Serif 4 or IBM
  Plex Mono, all served by the bridge, or *System*: each device's own
  interface font, such as Segoe UI on Windows, San Francisco on Apple and
  Roboto on Android) and the text size. **Language**: six
  (English, Spanish, German, French, Portuguese, Chinese). Both remembered per
  browser.
- **Restart now**: every dialog whose change only applies after a restart
  (providers, instructions, packages, the *Ask the user* switch…) offers a
  third button that saves and restarts in one go. If the agent is busy, it
  gets the same choice
  as `/restart`.
- **Functions** page:
  - **Auto-name sessions** (experimental): on the first prompt of an unnamed
    session the local model is asked for a short title in the app's language.
    One attempt per session; on failure the session stays "Untitled".
  - **Show reasoning**: the agent's thinking as a collapsible "Thought for N
    seconds" block, closed by default.
  - **Response suggestions**: when a turn settles, the bridge makes one extra
    request of its own to the model's endpoint (reasoning off, a couple of
    hundred tokens) and shows three likely replies as plain lines under the
    answer; a tap sends one. If the model returns fewer than three usable
    lines, the bridge asks again (up to five calls) until it has three. They are a transient aid: sending a message clears
    them, and they never come back from the session history. Nothing is added
    to your prompts: it asks with the message you sent and the answer you just
    read. Needs a provider with its own `baseUrl` in `models.json`; without one
    the switch goes grey and says why. Sessions recorded earlier carry the old
    hidden `<hint: ...>` block, and their lines still render from it.
  - **Summary on agent stop**: stopping a working turn asks the agent, in the
    background, for one line on what it was doing instead of just killing it.
  - **Aggressive abort**: some extension tools ignore stop (context-mode's
    `ctx_execute`, for one), and pi then waits for them however long they
    take. With this on, a stopped turn that has not ended within five seconds
    gets the processes its running tool started killed: only those created
    since that tool began, never pi or the extensions' own servers. A stop that
    ends by itself in time, or one with no tool running, kills nothing. A
    server an extension started during that same call goes too and comes
    back on next use. Asks for confirmation before turning on.
    It also catches **orphans**: a build tool's daemon (Gradle, Kotlin) is
    launched by a client that then exits, so the daemon no longer hangs from
    pi's process tree, yet it keeps the tool's output pipe open and the tool
    never returns. While a tool runs, the bridge notes every process born
    under it (pid and start time) once a second and, on stop, kills the ones
    still alive even if orphaned; the start time guards against a reused pid.
    Processes are read with the native API on Windows and from `/proc` on
    Linux, in milliseconds; macOS runs `ps`. Measured on Windows; the Linux
    and macOS readers are checked against sample data only.
  - **Ask the user**: gives the agent an `ask_user` tool to ask one to four
    multiple-choice questions when a decision depends on a preference. They
    show as one card, a question per page: numbered options with a short
    description, the recommended one marked, a "something else" field, skip,
    and send once every question has an answer. Picking an option moves to the
    next question. The tool is pi remote's own extension
    (`extensions/ask_user.ts`, based on pi's `questionnaire.ts` example), loaded
    with `pi -e` only while this is on. pi's example draws its UI with
    `ctx.ui.custom()`, which does not exist over RPC, so in pi remote the whole
    questionnaire travels as one `editor` dialog and comes back as JSON. Once
    answered, the card folds into one line with the answers; opened, it lists
    every question with its own answer. The tool call itself gets no row of
    its own: the card is the question. The extension returns the answers in
    the tool result's `details`, so the answered card is rebuilt when the
    session is reopened. The tool's description adds a few hundred tokens to
    every request. The setting is stored by the bridge (`askUser` in
    `state.json`) and applies after a restart.
  - **Send files**: gives the agent instructions and a `send_file` tool to
    send and show files in the conversation (see *The transcript*). pi
    remote's own extension (`extensions/send_file.ts`), loaded with `pi -e`
    only while this is on; off by default. The tool's description adds a
    little over a hundred tokens to every request. Stored by the bridge
    (`sendFile` in `state.json`); applies after a restart.
  - **Visuals** adds one line to the system prompt, asking for a fenced
    `svg` block when a drawing explains better than words, and the chat
    paints those blocks (see *The transcript*). It registers no tool: pi
    remote's extension (`extensions/visuals.ts`) only appends a prompt
    guideline, which pi patches in place, so the cached prompt prefix stays
    valid. It is the only switch that also applies to chats. Stored by the
    bridge (`visuals` in `state.json`); applies after a restart.
  - **Scheduled tasks** adds a *Scheduled* section to the side panel: prompts
    that run on their own once, every few hours, daily, on chosen weekdays or
    monthly. Each task has a name, the prompt, a place (*Isolated*, a light pi
    with no access to files, like chats, or one of the recent projects), a
    model and whether to notify always or only when it fails. The model is
    the one in use in the open session when the task starts, or a fixed one;
    it is passed on the command line, so pi's default model is left as is. The bridge is the clock,
    so tasks run only while it is running: a run missed while it was off is
    skipped and recorded, not caught up. Each run starts a pi of its own in
    RPC mode, separate from the open session, one at a time, stopped after 15
    minutes. Nobody is watching, so every permission dialog is denied and
    noted on the run, with the tool and what it asked for, unless the task
    allows it. A task's allowed list holds exact commands, or a prefix ending
    in `*` that never covers `;`, `|`, `&`, `>` or a new line; a denied
    request can be added to it from the run with one tap. *Read only* adds,
    as one block, commands that only look (`git status`, `git log`,
    `git diff`, `git show`, `ls`, `cat`, `grep` and the like), refusing the
    options that write or run something, such as `--output`. An allowed request
    is answered "allow once", never "for this session". Before it starts, the model's endpoint is checked; if it
    does not answer, the run is recorded as not done. A note in the chat
    reports the result. Tapping a task opens its sheet: next run, actions
    and the last 20 runs; each run shows its result, what was denied or
    allowed, and opens its session. The switch applies at once; tasks are stored in
    `pi-remote-schedules.json` next to pi's own files.
  - **Background tasks** (*Off*, *Basic* or *Advanced*): the agent can start a long command (a build, the
    test suite, flashing a board) without waiting for it, keep working or
    answer you meanwhile, and gets a message when it ends, which starts a turn
    if it was idle. Ask "how is the build going?" and it reads the task's
    output. pi remote's own extension (`extensions/background.ts`), loaded
    with `pi -e` only while this is on, gives it `bg_run`, `bg_list`, `bg_log`
    (cleaned of colours and progress bars, optionally filtered), `bg_wait`
    (up to 30 seconds) and `bg_kill`. To wait for a condition (a server
    answers, a log reports an epoch) its description suggests a loop that
    ends when the condition holds, so the agent is told once. While any task runs, one line of text at
    the bottom of the chat says how many ("1 task running"); tap it (or `/tasks`) for
    the project's tasks: *Running*, each with a stop button, and *Finished*,
    newest first, foldable, with each task's output a tap away. In the chat,
    the row of the `bg_run` call follows its task: *Running* while it runs,
    then how it ended and how long it took; a tap opens its output. It
    stands on its own instead of folding into a run of tool calls, and it is
    rebuilt when the session is reopened (the task id is saved in the tool
    result).
    - **Permissions.** `bg_run` runs shell commands but is not called
      `bash`, so rules written for `bash` would not see it. With
      `pi-permission-system` installed, turning this on offers to add
      `shellTools.bg_run` to its config, after which background commands go
      through exactly the bash rules. Otherwise the extension asks before
      every command (once, for this session, or deny), and denies when nobody
      can answer.
    - **Limits.** Three tasks at a time, always in the project folder; the
      tools only see and stop the tasks of the open project. Stopping a turn
      does not stop its tasks (aggressive abort leaves them alone); the chip's
      Stop does. After a number of wake-ups in a row with no message from
      you (*Successive background tasks* in Functions: 5 by default, 10, 20
      or no limit; it applies at once), the agent is no longer woken: the
      chat says the limit was reached, and the agent gets the result with
      your next message. Finished tasks
      are kept for seven days in `~/.pi/agent/pi-remote-jobs`.
    - Tasks are detached from pi: switching project or restarting pi does not
      stop them, and the next pi picks them up from disk.
    - **No orphans.** Each task runs under a small supervisor
      (`extensions/bg_launch.py`, stdlib only) that contains everything the
      command starts, even processes that detach from their parent
      (`( cmd & )`, `nohup … &`): stopping the task, or the task ending, ends
      them too. On Windows it is a Job Object that kills the whole job when
      the supervisor goes; on Linux the supervisor is a child subreaper;
      on macOS it kills the process group plus every descendant it saw.
      The bridge passes its own Python and the script as `PI_BG_PYTHON` and
      `PI_BG_LAUNCHER`; without them the extension runs bash directly, as
      before.
    - **Advanced** adds `bg_watch`: the agent watches a command, and every
      new line it prints (checked every 2 s; lines that arrive together go
      as one message) reaches the agent and wakes it, until the command
      ends. Meant for repeated events, such as each epoch of a training or
      each error in a log, and for fast or API models: every event is a full
      turn. A watch stops after 5 minutes by default (30 at most) and the
      agent is told so it can start it again; more than six events in a
      minute stop it too. Events count towards the limit of successive
      wake-ups. The bridge starts pi with `PI_BG_WATCH=1` only in this mode;
      the line at the bottom says *Watching 1 command*, and the task sheet
      counts the events. The permissions offer covers `bg_watch` as well.
  - **Notifications**: a local notification, with the last reply as its body,
    when a turn ends while the tab is hidden. A scheduled task that reports
    its result raises one too, with the task's name and status; tapping it
    opens the task. The browser's own; no third parties, so it only arrives
    while the app is still alive in the background.
  - **Generation animation**: how streamed text appears. *Default* shows it
    as it arrives, *smooth* fades it in left to right (an open reasoning
    block too), and *block* keeps each paragraph hidden until it is
    complete, then types it out in a flash (at most about half a second per
    paragraph).
  - **Voice**: a play button under the last reply reads it aloud with a
    natural voice, female or male, at 0.8x to 1.5x. The voice runs on the
    PC with [Kokoro](https://github.com/thewh1teagle/kokoro-onnx), nothing
    leaves your network. The repo ships none of it: switching it on asks
    first, then installs the `kokoro-onnx` package into the bridge's Python
    and downloads the model (~360 MB, checked against a fixed SHA-256) to
    `voice/`. Code blocks and tables are announced, not read ("see the code
    in the chat"); links and long paths are reduced to their text and file
    name. Secrets are never spoken: IP addresses, emails, credentials,
    `key=value` passwords, hashes, long tokens and hex values are dropped,
    and so is inline code that holds code symbols. What the speech engine
    would otherwise spell by name (foreign scripts, emoji, symbols) is
    dropped too, and the rest is put into words: units after a number,
    versions, dates, ranges, comparisons, acronyms, file names (with a
    dictionary of ~480 formats, `tts_formats.py`) and identifiers, which are
    read with English phonemes. A sentence written in capitals is read as a
    sentence; a list of acronyms stays spelled. Spanish uses blended
    voices (an English voice for the
    intonation, a Spanish one for the pronunciation); English uses the
    English voice alone. About twice real time on a 2017 laptop CPU, so
    playback starts after the first sentence and never waits. While it
    reads, the phone's media controls show it (lock screen, notification),
    and pausing or stopping there stops the reading.
  - **Dictation** (in *Voice*): a mic button in the composer. A tap starts
    recording: the composer grows to two rows, the text appears faded as
    you speak and a waveform runs below. The cross cancels, the square stops
    and leaves the text to keep editing, and send stops and sends it.
    Holding the button records until release, which sends; dragging onto
    the cross and releasing there deletes the recording. Speech is
    transcribed either on the PC or by your own server:
    - *This PC* runs [faster-whisper](https://github.com/SYSTRAN/faster-whisper).
      Switching it on asks first, then installs the package into the
      bridge's Python and downloads the model to `voice/stt/`. With an
      NVIDIA card and its driver, the CUDA libraries are installed too and
      it runs on the GPU; otherwise, or if CUDA fails to load, on the CPU
      (AMD, Intel and Mac included). *Automatic* picks Large v3 Turbo on a
      GPU with 2.5 GB or more, Small on a CPU with 6 GB of RAM or more and
      Base below that; any of Tiny, Base, Small, Medium or Large v3 Turbo
      can be chosen instead. On CPU with Small the live text runs a few
      seconds behind; on a GPU it keeps up.
    - *External server* sends the audio to any server with OpenAI's
      `/v1/audio/transcriptions` (whisper.cpp server, speaches, LocalAI…),
      with a URL, a model and an optional key. The key stays on the PC and
      is never sent to the browser.

    A recording shorter than half a second is dropped without notice. When
    nothing was understood, or the server cannot be reached, a short red
    message replaces the waveform. A Bluetooth headset can deliver silence
    for a moment while its link opens; the bar says so until the audio
    arrives. A message sent straight from the recording, without editing
    (send while recording, or hold and release), shows in the chat in
    italics with a small mic. The prompt carries `voice: true`, and the
    bridge keeps only a hash of the text so the mark survives a reload.

    The language is detected, or fixed to the system's. The browser only
    gives the microphone to a secure page (HTTPS or localhost). The audio
    goes to the bridge as 16 kHz PCM in chunks while you speak
    (`POST /api/stt/live`); each pause closes a stretch of text, so every
    pass costs one sentence. Your own server gets each stretch as WAV.

<p align="center">
  <img src="docs/functions.png" width="300"
       alt="The Functions page: switches for show reasoning, response suggestions, summary on agent stop, aggressive abort, ask the user, notifications and auto-naming sessions, plus the generation animation picker">
</p>

<p align="center">
  <img src="docs/askuser.png" width="300"
       alt="An ask_user card: a question per page with a pager, numbered options with descriptions, the recommended one marked, a something-else field, and cancel, skip and send">
  <img src="docs/askuser-done.png" width="300"
       alt="The same questionnaire answered and opened: each question with its answer, a skipped one in grey">
</p>

### What pi remote adds to the model

pi starts clean, and pi remote keeps it that way unless asked. Out of the
box it adds nothing to what the model sees, and only *Visuals* touches the
system prompt. Each of these is a switch in Functions, off until turned on:

- **Ask the user**: one tool, `ask_user`.
- **Background tasks**: five tools (`bg_run`, `bg_list`, `bg_log`,
  `bg_wait`, `bg_kill`), and a message in the conversation each time a task
  ends, which also starts a turn. *Advanced* adds a sixth, `bg_watch`, and a
  message (and a turn) for each event it watches.
- **Send files**: one tool, `send_file`.
- **Visuals** adds no tool, only one line (about 50 tokens) to the system
  prompt.

Tool descriptions travel with every request, so each switch costs some
tokens per turn. Other features ask the model too, but in a separate call
that never enters the conversation: response suggestions, the summary on
stop, and auto-naming (only the resulting title is saved, as the session's
name). Macros expand into your own message, as you wrote them. Files sent from the
phone add their paths to the end of your message, as shown above.

## Security

- **A bridge that runs things always has a token.** If you do not set
  `PI_WEB_TOKEN`, one is generated for that run and the full URL is printed
  at startup. There is no configuration in which reaching the port is enough
  to execute something.
- `PI_WEB_TOKEN=off` is the way to say you mean it: the bridge then answers
  only the read-only commands and refuses everything that acts: prompts,
  shell, opening projects. The page greys those out, but the refusal is in
  the server: a disabled button stops nobody who opens a WebSocket by hand.
- The WebSocket checks `Origin`, because WebSockets ignore the same-origin
  policy: any page you visit could otherwise open one against your tailnet.
  Behind a proxy such as `tailscale serve` the origin no longer matches the
  host, so set `PI_WEB_ORIGINS`.
- The page ships a strict CSP, `nosniff` and `no-referrer`, and the token is
  compared in constant time.
- Two features reach the internet, both from the bridge and never from the
  phone: the update check (GitHub, once an hour; `PI_UPDATE_CHECK=off` stops
  it) and the package catalog. The CSP keeps images to the page's own
  origin. README images are fetched by the bridge into memory
  (never disk), served with `no-store`, and dropped when the README closes or
  after ten minutes. Only images named by the open README are served, only
  image types pass, and addresses on the local network are refused, on
  redirects too.
- pi ships no permission prompts of its own. Install a guardrails extension.
- **Connect device** never puts the token in the QR code: a device gets it
  only after the PC approves it. Generating a code and approving a request
  are reserved to the PC itself: `/api/pair` and `/api/pair/new` answer 403
  to any other address, approvals from any other window are ignored, and
  any request carrying proxy headers (`X-Forwarded-For`, `Forwarded`,
  `X-Real-IP`, `Tailscale-User-Login`) counts as not local, since behind a
  proxy every client looks like the PC.
- Uploads need the token (and are refused when it is `off`), are capped at
  100 MB, are streamed to a temporary file and renamed only once complete,
  and land in the upload folder only: the name is stripped of any path and
  of characters Windows does not allow.
- The manifest, the service worker and the icons are the shell, not data, so
  they are served without a token; everything that acts still needs one.

## How it works

```
browser  <--WebSocket-->  pi_web_bridge.py  <--stdin/stdout JSONL-->  pi --mode rpc
```

The script spawns `pi --mode rpc` and owns its stdin and stdout. Events
(`agent_start`, `message_update`, `tool_execution_*`, `agent_settled`) become
messages to you; what you send becomes `prompt`, `steer` or `abort` commands.
A `prompt` or `steer` can carry attached images for a model with vision.

On connect the page gets a `snapshot` of the conversation, then each change.
A phone freezes the page in the background and the socket dies, which a web
page cannot prevent. On return the page sends `{"type":"ping"}` and the
bridge answers `{"type":"pong"}`. Without an answer within 1.5 s the page
reconnects at once. A snapshot of the same conversation is merged into what
is already drawn, not redrawn, so a quick return shows nothing. Only a cut
longer than 1.5 s shows it: a red crossed-out cloud appears in the header,
next to the settings button, and the chat dims. Until the first
snapshot arrives the page never claims there is no project. The title keeps
breathing while the socket is still trying. Only once it has dropped and 8 s
have passed does a *No link* card offer a retry.

It cannot attach to a pi already running in a terminal: a process has one
stdin. What is shared is the session file on disk, so a session started in the
terminal can be opened here and the other way round. One writer at a time.

## Testing without a model

`tests/fake_pi.py` speaks enough of the RPC protocol to exercise everything:
streaming, tool calls, a permission dialog that blocks until answered, and
`get_messages` for history. No API key and no model needed.

```bash
python tests/run.py            # everything, about six minutes
python tests/run.py rail       # just the ones matching "rail"
```

Eighty-two probes, three at a time: the page is driven in a real headless
Chrome through the DevTools protocol, which is how the animation, contrast,
layout and security checks are measured rather than assumed. Chrome or Edge is
found automatically; point `CHROME` at it otherwise.

### Against the real pi

A fake cannot tell you whether a new pi release still behaves the same, so
there is one more check, outside the suite, that drives the **real** pi with a
real model:

```bash
python tests/realpi_smoke.py --out before.json
# upgrade pi, then
python tests/realpi_smoke.py --out after.json
```

It works in a throwaway folder and covers startup, extensions loading without
errors, `/bash`, opening a recorded session (a copy of it), a normal turn,
a permission prompt on `rm` (denied, then the folder is checked to still be
there), `ask_user`, and stopping mid-reply. Set `SMOKE_MODEL=provider/id` if
your default model is not being served. It takes a few minutes and leaves no
sessions behind.

## License

MIT. See [LICENSE](LICENSE).

Third-party components: FastAPI (MIT), Uvicorn and Starlette (BSD-3-Clause),
Material Icons (Apache-2.0), PDF.js (Apache-2.0, `static/vendor/pdfjs`),
Simple Icons brand logos (CC0-1.0), IBM Plex Mono, Plus Jakarta Sans, Inter
and Source Serif 4 (OFL-1.1).

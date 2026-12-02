# base: how it works

## Why

Many projects at once, each with its own Claude Code agents, across several computers and a phone. Long, precise
plans get written, but it is hard to follow what is done, what is ongoing, what is left, what is blocked and needs
your input, and which finished work needs a review. Chats flood, scrolling back is hard, and important messages are
lost among the noise. base is one site, reachable from any computer and the phone, that gathers all of it.

## How it works

```
   phone / any browser ──https──▶ tunnel ──▶ hub (127.0.0.1:8770) ── SQLite: tasks, reports, comments, events, devices
                                              ▲            ▲
                         ws (local) ──────────┘            └──────── wss (outbound, from the other computers)
                         node (the hub's computer)                    node (another computer)
                         ├ Claude Code sessions + herdr               ├ Claude Code sessions + herdr
                         ├ shared folders, git repositories           ├ shared folders, git repositories
                         agents ──MCP: base mcp──▶ hub /api/agent (node token; queued while offline)
```

- **Hub** (`base hub`, aiohttp): serves the site, keeps tasks, reports, comments, events and devices in SQLite, and
  asks the nodes for the rest. It keeps each node's last snapshot, so a computer that is off still shows, marked so.
- **Node** (`base node`, one per computer): keeps one WebSocket open to the hub and answers it: live sessions
  (Claude Code's registry, `~/.claude/sessions`, merged with herdr's pane states), transcripts (`~/.claude/projects`,
  read incrementally, as turns), files (only the shared roots), git (porcelain status, log, show, diff), terminals.
  Every 5 s it sends where its agents stand, every 2 min its repositories.
- **Agents** report through `base mcp` (a stdio MCP server), which finds its session by walking up to the Claude Code
  process and signs with the computer's node token; `base report ...` does the same from a shell. Reports wait on the
  computer while the hub is unreachable. Replies to agents are typed into their sessions through herdr, as at the
  keyboard.
- **Site**: plain HTML, CSS and JavaScript modules, no build step and no code from elsewhere (its terminal emulator,
  mesh viewer and FITS reader are its own; PDF.js is vendored, for browsers without a PDF viewer). Its files are at
  versioned addresses (`/static/v<hash>/...`), so a cache never serves an old script, and an open page offers to
  reload when the site changes.
- **Android app** (`android/`): plain Java, no Gradle and no library. A WebView of the site, and a foreground
  service running the phone's node: the node protocol for files (`Node.java`) behind the same checks as `files.py`
  (`Files.java`).

## Security

base can read and edit files, type into agents that run commands, and open shells, so:

- **Login**: one personal key (`base key new`, shown once, only its SHA-256 kept), typed once per device; the device
  then holds a random session in an HttpOnly, SameSite=Strict, Secure cookie for a year. The key alone does not let a
  device in: a new one waits, its session opening nothing, until it is allowed from a device already in (the Inbox,
  or Activity → Devices), where it shows with the same 4-character code as on its own screen; refused, or after 30
  minutes, it is out, and five may wait at once. With no device in (after `base key new`), `base devices --allow <id>`
  on the hub's computer lets one in. Devices are listed in Activity and revocable there or with
  `base devices --revoke`. Wrong keys: 5 per address per 15 min, 30 per hour overall. A new key logs every device
  out. Cloudflare Access can be added in front, without a code change.
- **Requests**: changes need the `X-Base` header and the site's own origin (no cross-site forms). Strict CSP, no
  inline scripts; Markdown rendered with raw HTML escaped; a file shown raw (an SVG, an HTML page) is sandboxed and
  never runs as the site. No `/api` answer goes into a shared cache.
- **Nodes**: one token each (only its digest kept), connections only outward; nothing listens on the computers but the
  hub on 127.0.0.1, reached through the tunnel.
- **Files**: only the configured roots; no `..`, no link out of a root, no name its folder does not list (Windows's
  8.3 short names). Private until `[files] allow` opens them: the hidden folders at the top of a shared folder (.ssh,
  .config, .claude, shell histories...), macOS's Library, Windows's AppData, the XDG config folder, base's own
  configuration folder. Credentials (SSH/GPG keys, .env, *.pem, *.key, tokens, keychains, .netrc, the browsers' saved
  passwords, node.toml...) stay closed anywhere unless `secrets = true`: whoever holds the key or a logged-in device
  would get them too. A node can be read-only (`writable = false`). Every save keeps the replaced version (the last
  50 per file) in `~/.local/state/base/history`; a delete goes to base's trash on that computer for 30 days.
- **Terminal**: off unless a computer's node.toml says `[terminal] enabled = true`, never on a read-only computer. A
  shell runs as you, past every rule of Files (private places, credentials): whoever holds the key or a logged-in
  device can do through it all you can do on that computer. Its WebSocket takes only base's own pages (Origin
  checked: no other site can open one with the device's cookie), opens only in a shared folder, and each terminal
  opened or ended is in the events. It ends with its shell, from the page, with the node, or after a day unwatched
  and silent.
- **Sessions**: a reply is typed into the session's own pane only when that pane is the one possible match; the
  permission mode can be switched from base, never to bypassing permissions.
- **Tokens and the key never pass through chats**: the key is made in your own terminal; the hub's computer's node
  token goes straight into its node.toml (`base nodes add home --write`); other computers are added from the site,
  their token shown once in your browser and typed into `base join`.
- **Git**: read-only, `GIT_OPTIONAL_LOCKS=0`, no fetch, no credentials prompt.
- **Claude Code's login**: where Claude Code keeps it in `~/.claude/.credentials.json`, the node reads it to ask
  Anthropic's usage service for what `/usage` shows (per-model limits included), every few minutes. It is only read,
  only sent to api.anthropic.com, never renewed or kept elsewhere; the service is undocumented for other programs.
  Where there is no such file, nothing is asked.
- **Audit**: every login, failed key, device allowed or refused, prompt sent, key pressed, file saved, terminal opened
  and task change is in the events (Activity).

## Decisions

- The hub on a computer that is on most of the time; every node connects out to it, so no computer opens a port.
- One personal key typed once per device, rather than an e-mail code (Cloudflare Access) at each login; Access can
  still go in front.
- Native on Windows, macOS and Linux, no WSL needed: paths are compared in each computer's own style, and
  `base serve`, started at logon by a Task Scheduler task (deploy/install.ps1), does on Windows what systemd and
  launchd do elsewhere.
- Replies go through herdr (typed into the session as at the keyboard), not through Claude Code's messages between
  sessions, which agents rightly treat as coming from another agent, not from you.
- Every project reports through the same MCP tools and instructions, reaching every agent: no project needs a setup
  of its own.

## Ideas

- A notification on the phone when something needs you (an agent waiting, a question, a blocker): ntfy or Web Push.
- Search across every chat, task and note.
- Papers: comments anchored to a page and a passage, sent to the paper's agent; recompiling the PDF from base.
- The board: drag to reorder and move; filters (agent, area).
- A short daily digest per project (what moved, what is waiting).
- Git: fetch on demand to refresh "pushed"; push from base when asked (with confirmation).
- Start a new agent session in a project from base (herdr `agent start`).
- A terminal on the phone.

## Where things are

```
src/base/hub/server.py       the site's API and pages; the guard (who may do what)
src/base/hub/{db,auth,nodes,projects,render}.py
src/base/hub/preview.py      presentations made into PDF pages (LibreOffice, or PowerPoint on Windows)
src/base/node/client.py      the node: connection to the hub, what it answers, its snapshots
src/base/node/sessions.py    live sessions (registry + herdr), replies, screen, keys
src/base/node/transcript.py  transcripts read as turns, incrementally
src/base/node/files.py       shared folders: list, read, write (with copies), newest files
src/base/node/terminal.py    terminals: a shell in a pseudo-terminal (ConPTY, pty), what it printed, pushed to the hub
src/base/node/gitrepo.py     repositories: status, log, show, diff
src/base/node/plan.py        the plan's usage limits
src/base/mcp.py, report.py   what agents use to report
src/base/statusline.py       `base statusline`: Claude Code's status line, kept for base
src/base/serve.py            `base serve`: keeps the services running on Windows (no windows, restarts, logs)
src/base/web/                the site: index.html, login.html, css/app.css, js/*.js (one module per tab)
android/, deploy/android.py  the Android app, and its build
config/*.example.toml        hub, node, projects
deploy/install.sh            services (launchd on macOS, systemd on Linux); deploy/cloudflared-base.example.yml
deploy/install.ps1           the same on Windows: a Task Scheduler task at logon running `base serve`
```

# Setting base up

One computer runs the **hub** (the site's server and its database), behind a Cloudflare tunnel on a domain of yours.
Every computer, that one included, runs a **node** that connects out to the hub: on the hub's computer to
`ws://127.0.0.1:8770/node`, elsewhere to `wss://<your site>/node`. What keeps them running differs: a Task Scheduler
task running `base serve` on Windows, LaunchAgents on macOS, systemd user services on Linux.

Below, `base.example.com` stands for your site's address, and `~/projects/base` for where you cloned base.

Needs: [uv](https://docs.astral.sh/uv/) and git everywhere; on the hub's computer,
[cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) logged in
to the Cloudflare account that holds your domain (`cloudflared tunnel login`). herdr is optional (it runs on Windows
too): without it, base reads the sessions but cannot type replies into them (a session connected to the Claude app
still opens there from base).

`~/.config/base` below is base's configuration folder (`C:\Users\<name>\.config\base` on Windows):
`$XDG_CONFIG_HOME/base` when that is set, or `$BASE_CONFIG_DIR`.

**Keep secrets out of chats and transcripts.** `base key new` prints your key once: run it yourself, in a terminal
of your own (not through an agent, whose transcript would keep it), and keep the key in your password manager.
Nodes' tokens never need to be shown: `base nodes add home --write` puts the hub's own computer's straight into its
node.toml, and other computers are added from the site (Activity → Computers → Add), their token shown once in
your browser and typed into `base join`, which asks for it.

## To try it first, on one computer

```sh
uv sync
uv run base nodes add home --write      # this computer's node, in ~/.config/base/node.toml: it shares ~/projects
uv run base hub --dev                   # then open http://127.0.0.1:8770
uv run base node                        # in another terminal
```

`--dev` lets requests from the computer itself in without a login: for trying it out only, never behind a tunnel.
Without hub.toml, the hub answers this computer only.

## 1. The hub's computer: the hub, its node, the tunnel

On Windows, in PowerShell (on macOS or Linux the same with `cp`, `$EDITOR` and `deploy/install.sh`):

```powershell
git clone https://github.com/GregoireHENRY/base.git C:\projects\base
cd C:\projects\base; uv sync; uv run pytest -q

mkdir $HOME\.config\base
copy config\hub.example.toml $HOME\.config\base\hub.toml            # public_url: your site's address
copy config\projects.example.toml $HOME\.config\base\projects.toml  # then: your projects

uv run base nodes add home --write      # this computer's node: token written into node.toml, not shown
notepad $HOME\.config\base\node.toml    # [roots]: what this computer shares, see below

cloudflared tunnel create base                         # prints the tunnel's UUID
cloudflared tunnel route dns <UUID> base.example.com   # the UUID, not the name: see below
copy deploy\cloudflared-base.example.yml $HOME\.cloudflared\base.yml   # the tunnel's UUID and credentials path in it

powershell -ExecutionPolicy Bypass -File deploy\install.ps1 hub node tunnel   # running now and at every logon
```

Then, yourself: `uv run base key new`. Open your site and type the key: the first device waits for an OK like any
new one, and with no device in yet to give it, you give it on the hub's computer: `uv run base devices` lists it with
the code its screen shows, and `uv run base devices --allow <id>` lets it in. From then on, new devices are allowed
from the site.

`install.ps1` registers one Task Scheduler task, `base`, that runs `base serve hub node tunnel` through the
repository's pythonw.exe at every logon: no window; each service started again when it stops; logs in
`~\.local\state\base\logs`. Stopping the task stops the services (they run in a job object tied to `base serve`). It
runs while you are logged in: after a restart, from your next logon.

On macOS, `deploy/install.sh hub node tunnel` writes LaunchAgents (logs in `~/Library/Logs/base/`); on Linux, systemd
user services (`journalctl --user -u base-hub`), plus `sudo loginctl enable-linger "$USER"` to keep them running
while nobody is logged in.

The tunnel, a trap: `route dns` with the tunnel's **name** resolves it through `~/.cloudflared/config.yml` when one
exists, and if that file belongs to another tunnel, routes your site to that one. Pass the UUID. If it already
happened: `cloudflared tunnel route dns --overwrite-dns <UUID> base.example.com` (it replaces a DNS record). For the
same reason base.yml is always named (`--config`), never left to the default config.yml.

Another way to bring HTTPS to 127.0.0.1:8770 should work the same (for instance `tailscale serve`, which keeps the
site inside your own network): the hub only checks that requests come from `public_url`'s origin. Only the
Cloudflare tunnel has been tried.

What a computer shares (node.toml `[roots]`, `~/projects` when there is none): its home folder, for instance; what
lives elsewhere gets its own root, and so does another drive:

```toml
[roots]
home = "~"                 # C:\Users\<name> on Windows: Documents, Downloads, Desktop...
projects = "C:/projects"
data = "D:/"
```

Hidden folders at the top of a shared folder, Library, AppData and the XDG config folder are private until
`[files] allow` names them (`allow = ["**"]` opens all); credentials (SSH/GPG keys, .env, tokens) also need
`secrets = true`. See config/node.example.toml. On Windows, names that open something other than what they say are
refused: 8.3 short names (`SSH~1` for `.ssh`: base only takes the names folders list), streams (`notes.md:x`),
devices (`CON`, `NUL.txt`), and names ending in a dot or a space (`.env.` would open `.env`).

The terminal in Files (a shell on the computer, opened in the folder shown) is off until its node.toml says
`[terminal] enabled = true`, and its node restarts. It is a shell as you, past every rule above: credentials included.

Claude Code on Windows: the node reads `~\.claude` and sees which sessions are running through `tasklist.exe`; with
herdr on Windows, replies, screens and keys work as on a Mac.

## 2. Another computer: its node

On the site: Activity → Computers → Add a computer → `work`: the token shows once. Then on that computer:

```sh
git clone https://github.com/GregoireHENRY/base.git ~/projects/base
cd ~/projects/base && uv sync
uv run base join wss://base.example.com/node --name work   # asks for the token; writes ~/.config/base/node.toml
deploy/install.sh node                                     # running now and at every login
uv run base check                                          # what it shares and sees
```

On Windows, the same in PowerShell, then `deploy\install.ps1 node`.

## 3. An Android phone: the app

The app (`android/`, Android 11 or later) shows the site full screen and, while its switch says so, shares the
phone's storage with the hub through the same checks as a computer's node. It is built on the hub's computer with
the Android SDK's own tools (build-tools and a platform, found through `ANDROID_HOME`) and a JDK (`JAVA_HOME`), no
Gradle:

```sh
uv run python deploy/android.py      # for hub.toml's public_url; the hub then serves the APK
```

The first build makes the signing key, in `~/.config/base/android` (`release.p12`, its password in `secrets.txt`,
names Files never opens): keep both, since Android only installs an update signed by the same key. On the phone, open
the site in its browser: Activity offers the app. Install it, log in, add a computer named `phone` on the site, and
give the app its token when it asks; then the access to all files, and the exemption from battery saving (or Android
stops it while the phone sleeps). The phone's chip in the top bar switches between sharing its files and a viewer
only.

## 4. Agents report to base

Once per computer, base's MCP server for every Claude Code session (this changes Claude Code's own settings):

```sh
claude mcp add --scope user base -- ~/.local/bin/uv --directory ~/projects/base run base mcp
```

On Windows, from PowerShell, with the Windows paths:

```powershell
claude mcp add --scope user base -- $HOME\.local\bin\uv.exe --directory C:\projects\base run base mcp
```

New sessions get base's tools (report_status, add_task, update_task, list_tasks, get_task, ask_user, post_result,
note) and the instructions to use them; running ones once restarted. To start each project off, send its agent:

> Report this project to base: report_status with where it stands, add_task for what is in progress, planned or
> waiting for me (with the right status), and post_result for the latest results worth seeing. Then keep it updated
> as you work.

Without MCP, the same from a shell: `uv run --directory ~/projects/base base report status "..." --next "..."`.

Optionally, base as Claude Code's status line, so that it shows each session's context use and model, and the
plan's 5-hour and weekly use. In `~/.claude/settings.json`:

```json
"statusLine": { "type": "command", "command": "uv --directory ~/projects/base run --quiet base statusline" }
```

Where Claude Code keeps its login in `~/.claude/.credentials.json`, the node also asks Anthropic's usage service for
the per-model limits with it (read only, sent nowhere else): see docs/DESIGN.md.

## Day to day

- New device: open your site, type the key; it then waits for your OK from a device already in (Inbox, or
  Activity → Devices: allow it if it shows the same code). A request you did not make means someone has your key:
  refuse it and make a new one. With no device left: `uv run base devices --allow <id>` on the hub's computer. Lost
  one: Activity → Devices → Log it out (or `uv run base devices --revoke <id>`). Leaked key: `uv run base key new` on
  the hub's computer logs every device out.
- New computer: Activity → Computers → Add, then §2 there. Removing it there cuts it off.
- New project: add it to `~/.config/base/projects.toml` on the hub's computer (no restart). Sessions and reports for
  folders no project claims show anyway, under their folder's name.
- Checks: `uv run base check` (what a node shares and sees), `uv run base nodes list`; logs:
  `~\.local\state\base\logs\` (Windows), `~/Library/Logs/base/` (macOS), `journalctl --user -u base-hub` (Linux).
- Updating: `git pull` and `uv sync`, then the install again, which restarts them. On Windows, stop the task first
  (Windows will not let uv replace a .pyd the running services hold): `Stop-ScheduledTask base; git pull; uv sync;
  deploy\install.ps1 hub node tunnel`. Elsewhere: `git pull && uv sync && deploy/install.sh node` (and hub, tunnel
  where they run). A page left open offers to reload once the site changed.

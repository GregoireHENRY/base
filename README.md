# base

One place, on your phone or any computer, to follow every project, task, Claude Code agent, repository and file
across your computers.

It is made for one person running many Claude Code sessions at once on several machines (in research, say: a
simulation code, a data pipeline and two papers moving together), who keeps losing track of what is done, what is
running, what is blocked waiting for them, and which finished work needs a review: chats flood, and the message that
mattered is lost among the rest.

- **Inbox**: what needs you now: agents waiting for an answer or an approval, the questions they asked, the steps
  only you can take (marked done, not answered), finished work to review (shown by what its agent says it did), new
  results. A history keeps everything it showed.
- **Board**: every project's tasks: needs you, in progress, blocked, to do, to review, done. Written by you and by
  the agents themselves; related tasks can be linked, and their agents are told of each other's progress. The pages
  and files a task names are links, its results too, a file opening in Files.
- **Agents**: every Claude Code session on every computer, live or past; its chat read without the noise (your
  messages and its answers, tool calls folded away, the files it names a click away in Files), and a box to reply,
  as if typed at its keyboard, with files to go along (a PDF, an image: picked, pasted or dropped on the chat).
- **Git**: every repository: commits not pushed, changes not committed, each commit and its diff.
- **Files**: the folders each computer shares: browse, preview (Markdown, PDF, images, CSV, FITS, 3D meshes, audio,
  video, and presentations as PDF pages, made by LibreOffice or PowerPoint on the hub's computer), edit (a save never
  overwrites a change made meanwhile, and keeps the version it replaced), upload, move, copy a file's path from the
  right-click menu; a terminal on that computer, opened in the folder shown, where it is turned on.

Each tab opens again where you left it.
- **Projects**: each project's state as its agents report it, its links, its latest results and papers.

Agents keep it up to date themselves: base's MCP server gives every Claude Code session tools to report its status,
add and move tasks, ask you a question and post results, with the instructions to use them.

## How it runs

```
   phone / any browser ──https──▶ your tunnel ──▶ hub (127.0.0.1:8770) ── SQLite: tasks, reports, comments, events
                                                   ▲            ▲
                              ws (local) ──────────┘            └────────── wss (outbound, from anywhere)
                              node (the hub's computer)                     node (another computer)
                              ├ Claude Code sessions (+ herdr)              ├ Claude Code sessions (+ herdr)
                              ├ shared folders, git repositories            ├ shared folders, git repositories
                              agents ──MCP: base mcp──▶ hub
```

- One **hub** (`base hub`: the site and its database) runs on a computer of yours. It listens on 127.0.0.1 only; a
  Cloudflare tunnel on a domain of yours brings it the outside.
- Every computer runs a **node** (`base node`) that connects out to the hub and answers for that computer: its
  sessions, its shared folders, its repositories. Nothing listens on the computers.
- An **Android app** (`android/`, built without Gradle) shows the site full screen and shares the phone's files.
- Windows, macOS and Linux. Python 3.11+ through [uv](https://docs.astral.sh/uv/). herdr (a terminal workspace
  manager for coding agents) is optional: without it base reads the sessions but cannot type replies into them.

## Read this before you expose it

base can read and edit your files, type into agents that run commands, and, where you turn it on, open a shell on
your computers. Whoever logs in can do all of that. It has one personal key (only its digest is kept), lets a new
device in only once you allow it from one already in, takes changes only from its own pages, keeps private places
and credentials closed by default, and records every action: see [docs/DESIGN.md](docs/DESIGN.md#security). A second
lock in front of it, such as Cloudflare Access or a private network, is worth considering.

## Start

```
uv sync
uv run pytest
uv run base --help
```

Then [docs/SETUP.md](docs/SETUP.md): the hub, the other computers, the phone, the agents.
[docs/DESIGN.md](docs/DESIGN.md): how it works, its security, where things are in the code.

## Licence

MIT (see [LICENSE](LICENSE)). PDF.js, in `src/base/web/vendor/pdfjs`, is Apache-2.0 (its licence is beside it).

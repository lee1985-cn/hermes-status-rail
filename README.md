# Hermes Status Rail

**English** · **[中文说明](README.zh-CN.md)**

A right-hand status rail for [Hermes Agent](https://hermes-agent.nousresearch.com): an avatar, a live
state (thinking / working / creating / milestone / done), the current task card driven by the agent's
`todo_list`, a short action history, and a Context card showing context-window pressure, session
tokens and the compaction count. One package serves both the desktop app and the browser Webapp (`:9120`).

**[Install in Hermes Desktop](hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1)** —
or see [Install](#install) below.

Copy link (GitHub strips `hermes://` hrefs, so paste this into your browser / address bar):

```
hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1
```

> **中文**：完整说明在 **[README.zh-CN.md](README.zh-CN.md)**（安装、设置、素材、任务卡显示规则、本地验证都在里面）。
> 一句话：给 Hermes 加一条右侧状态栏——形象、实时状态、`todo_list` 驱动的本轮任务卡、最近动作历史；
> 名字 / 语言 / 形象都是设置项，默认零素材、形象用代码画。


![The rail cycling through thinking, working, creating and done](docs/states.webp)

The animation above is the shipped default — the built-in avatar drawn in code, English copy, no media
files. A still frame is in [docs/screenshot.webp](docs/screenshot.webp); the 2:1 catalog banner is
[docs/banner.webp](docs/banner.webp).

**What you get:** an avatar that shows what the agent is doing, a card listing the current plan (driven by
the agent's `todo_list`), the last few actions, and a Context card (context window pressure + cumulative
session tokens + compaction count) — in the right-hand rail of the desktop app and of the
browser Webapp. Everything visible is a setting; with the defaults the package ships no media at all (the
avatar is drawn in code), so it carries nothing personal.

## Install

Listed in the official Hermes plugin catalog — install by name:

```bash
hermes plugins install hermes-status-rail --enable
```

From source (or a fork) instead:

```bash
hermes plugins install lee1985-cn/hermes-status-rail --enable
# or click: hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1
```

Requires **Hermes 0.23.0 or newer** (declared as `requires_hermes` in `plugin.yaml`).

The pane is **off by default**: turn **Status Rail** on in **Capabilities → Plugins** (技能与工具 → 插件),
then reload the desktop plugins (⌘K → *Reload desktop plugins*). That is the whole setup — no config file
to edit unless you want to change the name, language or avatar.

## Settings

Declared in `plugin.yaml` (`config_schema`), stored under
`plugins.entries.hermes-status-rail.settings` in `config.yaml`:

| Key | Default | Meaning |
|---|---|---|
| `display_name` | `Hermes` | Name in the rail header, status chip and pane tab |
| `tagline` | `Hermes` | Small text after the name; empty hides it |
| `language` | `auto` | `auto` / `zh` / `en` — copy in the rail and in generated task labels |
| `avatar` | `builtin` | `builtin` draws the avatar in code; `media` plays your own files |
| `media_dir` | *(empty)* | Folder with per-state videos/posters (absolute, or relative to the plugin) |
| `media_map` | `{}` | Per-state override, e.g. `{"thinking": {"video": "videos/thinking.mp4"}}` |
| `state_file` | *(empty)* | Snapshot path; empty = `<hermes home>/plugin-data/hermes-status-rail/state.json` |
| `show_context` | `true` | Context card (meter + cumulative tokens + compaction count). Off hides the whole card |
| `show_session_stats` | `true` | Session row in the Context card (turns / tool steps / elapsed). Also needs the profile session store; hidden when unavailable. The compaction count does not depend on this switch: while the Context card is shown, the rail still polls `/session-stats` every 5 s (reads `state.db`, scans the logs, may update its counter cache) — turn off `show_context` to stop that polling |
| `show_todos` | `true` | Pending-tasks page + sidebar entry where `scripts/todo_ledger.py` exists. Off hides them even then |
| `show_preview` | `true` | State-preview row (idle / thinking / working …) — previews the avatar without writing the state file |
| `show_plan` | `true` | Task card: the current turn's task list and its progress bar |
| `show_history` | `true` | Recent-actions list (last tool steps with timestamps) |

```bash
hermes config set plugins.entries.hermes-status-rail.settings.display_name "Ada"
hermes config set plugins.entries.hermes-status-rail.settings.language zh
hermes plugins config hermes-status-rail          # interactive editor for the same keys
```

### Using your own avatar media

Set `avatar: media` and point `media_dir` at a folder laid out as:

```
videos/idle.mp4      posters/idle.jpg
videos/thinking.mp4  posters/thinking.jpg
videos/working.mp4   posters/working.jpg
videos/creating.mp4  posters/creating.jpg
videos/milestone.mp4 posters/milestone.jpg
```

`media_map` overrides any of those paths (relative to `media_dir`). Missing files fall back to the
poster, then to the built-in avatar — the rail never breaks on a missing video. `done` and `error`
are optional slots: add `videos/done.mp4` / `videos/error.mp4` (or override them in `media_map`)
to give them their own clip; when absent they borrow `idle`.

### Looks — several avatars, managed from the rail

A **look** is one character or one outfit: five clips for the five states. Looks are managed inside
the plugin — click **Looks** in the rail header, then upload, name, switch and delete. No config
file editing, no absolute paths, nothing to place by hand.

- Storage: `<hermes home>/plugin-data/hermes-status-rail/media/sets/<id>/` + `index.json`
- Per state: one clip (`mp4`/`webm`, ≤ 80 MB) and an optional poster (`jpg`/`png`/`webp`, ≤ 8 MB)
- Optional slots: `done` / `error` clips can be uploaded in the panel's "Optional states" group;
  leave them empty and they borrow `idle`. They never affect the 5/5 complete badge
- Uploading a look switches `avatar` to `media` automatically — there is no second switch to flip
- **Auto rotate** cycles whole looks, not single clips: every N minutes (default 360) the rail moves
  to the next look. The slot is derived from the clock, so every device shows the same look at the
  same moment, and a refresh never jumps
- **Skipping a look** — every row has a rotation pill: tap **In rotation** to take it out of the
  cycle (**Skipped**), tap again to put it back. The panel shows the pool size (`pool 2/3`); a look
  left out is never picked by the clock but can still be switched to by hand. All looks skipped =
  rotation has nothing to show, and the rail falls back to the last pick
- `media_dir` / `media_map` keep working as the fallback when no look exists, so existing setups
  are untouched
- **No media yet?** The built-in avatar is drawn in code and animates per state: a breathing halo
  when idle, pulsing dots while thinking, a spinning arc while working, a flowing arc while
  creating, twinkling stars on a milestone, a settling check on done, a shake on error. Under
  `prefers-reduced-motion` it holds still
- **Sample look pack** — to try looks without drawing anything, open **Looks** and press
  **Install sample pack**: the backend downloads the pinned Release zip
  ([hermes-status-rail-sample-look.zip](https://github.com/lee1985-cn/hermes-status-rail/releases/download/v0.9.4/hermes-status-rail-sample-look.zip),
  five 512×512 clips, one per state, 3 s loops, plus posters, CC0), checks its size and sha256,
  and installs it as a look called *Sample Look* (*示例形象套* when the backend language resolves to zh). The drawer still links to the same zip for a
  manual install (unzip → upload the five clips). Installing again replaces the same look

### Pending tasks (a profile-local integration point)

This is **not a feature the plugin ships**. It is an integration point for a profile that already
keeps its own task ledger — the rail renders whatever that profile's tooling maintains, and writes
only through that tooling. A fresh install sees **nothing**: no block, no sidebar row, no page.

Requirements (under the active `<hermes home>`). The **page and sidebar row** register only when
`scripts/todo_ledger.py` exists; the rail's summary block additionally needs `memory/pending-tasks.md`:

| Path | What it is |
|---|---|
| `memory/pending-tasks.md` | a markdown table, one row per open item, 7 columns: `ID \| item \| raised \| blocked on \| state \| last checked \| next step`. Open rows start with `T<number>`; closed ones are `- ✅ MM-DD T12 …` lines further down |
| `scripts/todo_ledger.py` | the write path. The plugin loads this file in-process by path into a per-profile module — without adding the profile's `scripts/` directory to `sys.path` — points its `BASE` / `LEDGER` / `UNDO` / `STATE` / `QUEUE` / `LOCK` module attributes at the active profile's `memory/` directory, and calls two functions: `apply_action(tid, action)` with `action` in `done` / `postpone` / `undo` / `detail`, and `add(title, who=..., state=..., next_=...)` returning `{id, title}`. Sibling helpers the script imports (e.g. `todo_card.py`) are loaded from the same profile's `scripts/` directory into that same isolated module graph. Anything else — card refreshes, notifications, rotation — belongs to that script, not to the plugin |

Where the script exists the plugin shows a sidebar row and a full **Pending tasks** page: rows grouped
by who is blocking them, Done / Postpone / Detail per row, Undo on closed rows, a New-task form. Where
the markdown exists too it also shows a summary block in the rail (total, one count per owner bucket,
the oldest item). Rows are bucketed by the "blocked on" cell, which carries the ledger's own words —
**主人 / 我 / 上游 / 自动 / 条件** (`cron` counts as 自动; anything else → other) — and the section
labels are localized in the UI (English: Owner / Assistant / Upstream / Automatic / Conditional /
Decided). The `我` bucket is labelled with the plugin's display name (`display_name`, default
`Hermes`), so renaming the assistant renames that section too. The New-task owner dropdown offers
those Chinese ledger values.

**Settled rows never count as waiting on you.** A state cell carrying `✅` / `已拍板` / `已结案`
(e.g. `✅已拍板：不换`) means you already ruled and the row is kept only as a record. Those rows go to
their own trailing **Decided** section with just Close out / Detail — no Done / Postpone. Bucketing
purely by "blocked on" used to leave them under "waiting on you" with live buttons, so the section
counted 4 while every row read 「已拍板」. The rule lives in both halves, so a gateway that has not been
restarted since the update still renders correctly.

Without the script nothing registers: no page, no sidebar row, no summary block. A profile that has
the script but not the markdown still gets the page, which reports the missing ledger. The plugin
never creates the ledger or the script; its own snapshot lives under its plugin-data folder (the
`state_file` setting can move it), and plugin settings live in the profile's config.

## How it works

The package has three parts, each loaded by a different process — you never touch them unless you are
hacking on the plugin:

| Part | File | Runs in | Does |
|---|---|---|---|
| Agent side | `__init__.py` | the Hermes gateway (Python) | listens to lifecycle hooks and writes one JSON snapshot |
| UI side | `desktop/plugin.js` | the app / browser (JavaScript) | draws the rail: avatar, state, task card, ledger block, Context card, Recent actions card — plus the Pending tasks page |
| API side | `dashboard/plugin_api.py` | the gateway's web server | serves `/state`, `/config`, `/session-stats`, the avatar media and the optional `/todos` ledger routes to the UI |

They meet at a JSON file plus a small HTTP API — the UI cannot read the disk or see hooks, and the agent
cannot draw, so the snapshot is the bridge. After changing `plugin_api.py` restart the gateway (its routes
are mounted at startup); `desktop/plugin.js` hot-reloads, and `__init__.py` needs `plugins disable` →
`enable`.

| Hook | State written |
|---|---|
| `pre_llm_call` | `thinking` (a new turn resets the step counter) |
| `pre_tool_call` | `working` / `creating`; `todo_list` calls update the task card |
| `post_llm_call` | `milestone` when the turn ran ≥ 8 tools, else `done` |
| `on_session_end` | `idle` (only when nothing wrote for 2 minutes) |

Writes go to the state file and are broadcast to a connected desktop/webapp; the frontend also polls
`GET /api/plugins/hermes-status-rail/state` every 2 seconds as a fallback. `GET /config` exposes the resolved
settings, `GET /health` reports the state file and media directory, `GET /assets/<path>` serves media
with a traversal guard.

The plugin makes no network calls of its own, has no telemetry, holds no credentials and spawns no
subprocess. The one exception is the user-triggered **Install sample pack** button: `POST /sample-pack`
fetches that one pinned Release zip from github.com (https only — any redirect to a non-https URL is refused — one 20 s deadline for the whole request including every redirect hop, bounded read), verifies its
size and sha256, and installs it under `<hermes home>/plugin-data/hermes-status-rail/media/sets/` —
nothing is sent anywhere, and no request happens unless you press the button. It does write local
diagnostic lines to the Hermes log (info level, deduped to one line
per shape/session per 5 minutes, session ids truncated to 12 chars): `client diag` from the desktop
half's `POST /diag` capability report (plugin version, available host atoms, the six show switches,
focused stored-id prefix),
`session-stats ok` / `session-stats miss` when the Context card's `/session-stats` route answers, and
`compression log skipped: <name> (<ExcType>)` when a log file could not be parsed (corrupt gzip etc.)
— nothing leaves the machine. `GET /session-stats` opens the profile's `state.db` read-only (the session row,
its user-message count, the compression lineage ids and summary rows) and scans `logs/agent.log*` read-only
(plain or gzipped) for context-compression lines. It also writes its own small counter cache at
`<hermes home>/plugin-data/hermes-status-rail/compressions.json` (session id → highest compaction count
seen in the logs; only on increases, newest 500 sessions). When the ledger integration is active it loads and runs the profile's own
`scripts/todo_ledger.py` in-process (see Pending tasks), so whatever that script does — refreshing a
chat card over the network, writing its `.todo-*.json` state files next to the ledger — runs with the
plugin host's permissions.

### Where the rail lives

- **Redesign shell (default):** the rail is a tab of the consolidated right-hand side panel, beside
  Overview / Files / Review / Terminal. It is re-homed into the Overview zone on **every page load /
  app start** (dragging it elsewhere does not survive a reload; `⌘K → Reload desktop plugins` does not
  re-run the boot-time re-home — refresh the page instead). If an older layout has not yet merged
  Overview with Files / Review / Terminal, the first time you open the side panel after upgrading the
  rail may still sit in its own column — **refresh once more** and they merge, permanently.
- **Phones and narrow windows:** below the wide breakpoint that side panel becomes a sheet, and the
  sheet's tab strip mirrors the zone — Overview and the rail are both tabs there, so the rail is
  reachable on a phone by opening the right side panel and tapping its tab.
- **Classic shell:** the classic right sidebar beside the workspace, never collapsed into a narrow
  sheet. Switching from the redesign shell to `?shell=classic` keeps the shared layout store, so the
  rail may stay in the tool-tab zone — run Reset layout once to get the standalone right column back.
  In both shells the tab is hide-only: it gets Show/Hide in the zone menu and is excluded from the
  close verbs (Close others / Close to the right), so it can be hidden but not closed.

### When the task card shows

- The card prefers **this session's own plan** (`tasks_by_session[current session]`), so it follows you when you switch sessions.
- A plan whose items are **all done stays on the card**: the header gets an "all done" chip and the count reads `6/6`, so a finished round is still readable. Only a plan older than 24 hours is dropped.
- "No plan yet" appears only when the current session never had one.
- A plan borrowed from another session (global fallback) is not kept around: it disappears 60 seconds after its last item is done.

### The Context card

A permanent card near the bottom of the rail (above the Recent actions card). The meter and cumulative tokens are
read straight from the desktop host's `host.state.focusedUsage` — the same live usage payload the built-in
status-bar gauge uses, with no extra RPC. The compaction count and the session row come from the plugin's own
local `/session-stats` route, polled every 5 s while the card is shown (read-only `state.db` + `logs/agent.log*`;
nothing leaves the machine):

- **Current context** — `context_used / context_max` (prompt pressure vs. the model window), with a
  `~` prefix when the backend marks the figure as estimated.
- **Share bar** — the rounded percentage; blue below 75%, amber from 75%, red from 90%.
- **Session total** — cumulative tokens for this session (input + cache read/write + output).
- **Compactions** — how many times this conversation has been compacted so far (e.g. `3 compactions in this chat`),
  counted by the plugin itself: `/session-stats` scans `logs/agent.log` plus its rotations (`.1`, `.2`, … and
  `.gz`) for `agent.conversation_compression: context compression done: session=<id>` lines, skips a
  `done` line right after a rollback / split-failure WARNING for that session, and dedupes identical lines seen
  twice across rotations. It sums them
  over the conversation's session lineage using Hermes' own rules (the `parent_session_id` chain where the
  parent ended with `end_reason='compression'`; a `/new` reset, branch, delegate or `source='tool'` child is a
  separate conversation). Counts are kept as a high-water mark in
  `<hermes home>/plugin-data/hermes-status-rail/compressions.json` (newest 500 sessions), so a long
  conversation's count does not shrink when old log lines rotate out. If the oldest retained log starts after
  the conversation did, or the logs show fewer compactions than `messages._compressed_summary='1'` rows in
  `state.db` (which can undercount because an in-place compaction overwrites the same row), the larger value
  is shown as `~N compactions (may undercount)`. The host's `usage.compressions` is only a fallback — the
  larger of the two wins. It sits on the session-total row (or the "No data yet" row when there is no usage
  payload), right-aligned, and is hidden when neither source carries a number (no fake 0).
- **Session row** — `turns · steps · elapsed` (e.g. `3 turns · 137 steps · 25m`), read from the
  profile's session store (`state.db`) through the plugin's `/session-stats` route: turns are user
  messages, steps are tool calls, elapsed counts up live while the session runs and stops at
  `ended_at` once it is closed. Hidden for a session with no stored row yet or on an older backend
  without that route.
- Hover shows the breakdown: input, output, cache hit rate, API calls.

A fresh draft or a resumed session with no turn in this gateway process carries no numbers yet; the
card then shows `—` / "No data yet" instead of a fake 0. It is display-only and injects nothing into
the agent.

## Development

```bash
hermes plugins validate ~/.hermes/plugins/hermes-status-rail   # manifest / hooks / security / desktop surface
hermes plugins doctor hermes-status-rail                       # runtime load and registrations
```

### Tests

```bash
python3 -m unittest test_hooks                              # agent half: hooks, snapshot, settings
cd dashboard && python3 -m unittest test_plugin_api test_sets test_sample_pack test_todos test_session_stats    # HTTP API: diagnostics/state, avatar sets, sample pack, pending-task ledger, session stats
node --test tests/desktop_shell.test.mjs                   # UI half: shell detection, dock/collapsible, re-register on data-shell change (stubbed imports, no browser)
```

`test_hooks.py` runs against a throwaway `HERMES_HOME` (the module's `get_hermes_home` is patched), so it
never touches the real state file. It pins what an innocent refactor breaks silently: the four hooks the
manifest declares must be the four that get registered, every callback must return `None` even when its
internals explode (`pre_tool_call` is a policy hook — a raising callback blocks the tool), the snapshot
keeps every key the pane reads, and a plan is captured, merged and dropped the way the card expects.
The `dashboard/` suites need `fastapi` (the gateway venv has it).

The UI part is verifiable offline too: rewrite its three imports (`@hermes/plugin-sdk`, `react`,
`react/jsx-runtime`) to local stubs and walk the component tree with a text renderer — that is enough to
assert copy, counts, avatar fallbacks and the task-card visibility rules without a login or a gateway.

Built by [lee1985-cn](https://github.com/lee1985-cn); developed in collaboration with 艾玛, a Hermes agent.

## Migrating from `emma-rail` (0.2.x)

The plugin was renamed: id, repo, API paths, event name, config keys and state path are now
`hermes-status-rail`. The old id cannot be updated in place, and the desktop toggle is stored per id:

```bash
hermes plugins install lee1985-cn/hermes-status-rail --enable
# copy the keys under plugins.entries.emma-rail.settings to plugins.entries.hermes-status-rail.settings
# optional: cp plugin-data/emma-rail/state.json plugin-data/hermes-status-rail/state.json
hermes plugins disable emma-rail && hermes plugins remove emma-rail
```

Then turn **Status Rail** on in Capabilities → Plugins and reload desktop plugins. Write the settings
**before** the plugin loads (or `disable` → `enable` afterwards): the agent part reads its settings once,
at load time.

## License

MIT — see [LICENSE](LICENSE).

# 🤖 Copilot on Telegram

> GitHub Copilot as a dev agent you drive from a Telegram chat. Code, plan, and ship from your phone — taps, not typing.

<p>
<img src="https://img.shields.io/badge/Python-3.11%2B-blue">
<img src="https://img.shields.io/badge/Copilot_SDK-v0.3.0-black">
<img src="https://img.shields.io/badge/uv-managed-purple">
<img src="https://img.shields.io/badge/License-MIT-green.svg">
</p>

```
You (Telegram)  ─►  Bot  ─►  Copilot SDK  ─►  Your project
      ▲                                            │
      └────── tap [Allow]/[Deny] on risk ◄─────────┘
```

---

## Quickstart

**Need:** Python 3.11+, [`uv`](https://github.com/astral-sh/uv), authenticated Copilot CLI.

```bash
npm install -g @github/copilot-cli && copilot auth   # one-time

git clone git@github.com:babyjazz/copilot-telegram-bot.git
cd copilot-telegram-bot
```

**Global install (recommended)** — run `copilot-telegram-bot` from *any* directory:
```bash
cp .env.example .env && $EDITOR .env   # fill in your config (see Config below)
./install.sh                           # uv tool install + copies .env → global config
copilot-telegram-bot                   # run from anywhere
```
Just edit `.env` here in the project — `install.sh` copies it to **`~/.config/copilot-telegram-bot/.env`** for you. Loading order: a `.env` in the current dir wins, otherwise it falls back to the global one — so per-project overrides still work.

**Run from source (`uv`)** — for local dev:
```bash
uv sync
cp .env.example .env && $EDITOR .env                 # see Config
uv run main.py
```

## Config (`.env`)

| Var | Req | Purpose |
| :--- | :---: | :--- |
| `TELEGRAM_BOT_TOKEN` | ✅ | Token from [@BotFather](https://t.me/BotFather). |
| `ALLOWED_USER_ID` | ✅ | Only this user can use the bot. |
| `WORKSPACE_ROOT` | ✅ | Sandbox path — bot can't escape it. |
| `GRANTED_PROJECTS` | ➖ | Extra allowed paths (comma-sep). |
| `GITHUB_TOKEN` | ➖ | Overrides `copilot auth` (containers/CI). |
| `MCP_CONFIG_PATH` | ➖ | MCP config (default `~/.copilot/mcp-config.json`). |

---

## Features

| | |
| :--- | :--- |
| 🧠 **3 modes** | `/edit` · `/plan` · `/autopilot` — switch without losing history. |
| ⚡ **Native `/git`** ★ | Git via tap menu, **0 AI tokens**. Still ask Copilot for git reasoning when you want. |
| 📱 **Tap, don't type** | Inline keyboards: project switch, resume picker, Allow/Deny, multiple-choice. |
| 👁️ **Vision** | Send a photo of a sketch/bug → it's in context. |
| 📊 **Live HUD** | Context footer + syntax-highlighted bash, diffs, sub-agent activity. |
| 🛡️ **Human-in-loop** | Read-only auto-runs; risky tools wait for a tap. Sandboxed, zero-DB. |
| 🔌 **Pluggable** | MCP servers, skills, custom agents — loaded at startup. |

**HUD footer** rides under every reply:
```
📂 webproject   🔀 feature/auth*   🤖 gpt-5.2 (1.00x)   ⚙️ Mode: Planning
```

**`/git` output** — clean, no tokens:
```
📦 Status · 🌿 feature/auth        📜 Recent commits (3)
🟢 Staged                          2a99bc6 · feat: beautiful git output
 • src/core/git.py                 f5c141e · feat: git as menu
🟡 Modified                        efa6ac0 · feat: add /git log
 • README.md
🔴 Untracked                       🌿 Current branch: feature/auth
 • notes.txt
```

---

## Commands

> 💡 **Slash commands are native CLI → 0 AI tokens.** Tokens are spent only on real prompts (or 🔵-tagged commands).

**Core** 🟢 — `/start` `/edit` `/plan` `/autopilot` `/cancel`

**Session** 🟢 — `/model` `/clear` `/share` `/session` `/resume` `/attach <id|last>` `/usage` `/context`

**Config** 🟢 (`/init` 🔵) — `/agent` `/allowall` `/instructions` `/init` `/skills`

**Git** 🟢 — `/git` opens a menu, or:

| | |
| :--- | :--- |
| `/git status` · `/git diff` · `/git branch` | inspect |
| `/git log [n]` | recent commits |
| `/git stage <f>` · `/git stage-all` | stage |
| `/git stash[-staged|-all] <msg>` | stash |
| `/git commit <msg>` | commit |
| `/git newbranch <n>` · `/git checkout <b>` | branch |
| `/git pull` · `/git push` | sync |

**System** 🟢 — `/ls` `/cwd` `/ping` `/help`

---

## Permissions

Two-tier allowlist. Read-only runs silent; risky tools pause for a tap.

```
🟢 auto  list_files · read_file · view · glob · task · update_todo · ask_user …
🔴 ask   bash · edit · create · (anything else)

  npm install →  [ ✅ Allow ]  [ ❌ Deny ]  →  runs
```

**Hands-free:** `/allowall` + `/autopilot build me a react login page` → plans, writes files, installs, tests — no taps.

---

## Extending

**MCP** — config at `~/.copilot/mcp-config.json` (or `MCP_CONFIG_PATH`):
```json
{ "mcpServers": {
  "local":  { "type": "local", "command": "node", "args": ["./srv.js"], "tools": ["*"] },
  "remote": { "type": "http",  "url": "https://x.example.com", "headers": { "Authorization": "Bearer t" }, "tools": ["*"] }
}}
```

**Skills** — `.github/skills`, `.claude/skills`, `.agents/skills` + `~/.copilot/skills`, `~/.agents/skills`. `/skills reload` rescans.
**Agents** — `.agent.md` files, mode-independent. `/agent reload` rescans.
**Instructions** — `.github/copilot-instructions.md` via `/instructions`.

---

## Limits

- Single user (`ALLOWED_USER_ID`).
- Switching projects restarts the session (fresh process per dir).
- `/resume` continues a past session — not a live mirror of another Copilot UI.

## License

MIT

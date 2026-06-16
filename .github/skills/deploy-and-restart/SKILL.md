---
name: deploy-and-restart
description: 'How code edits reach the running bot. Use when source changes "don''t work", the bot ignores edits, or after editing any src/ file. Covers uv tool install, restarting the process, adding new commands.'
---

# Deploy & Restart the Bot

The bot runs from an installed uv-tool copy, NOT the source tree. Editing files in the repo has no effect until you reinstall and restart.

## When to Use This Skill

- A code change "doesn't work" / the bot behaves like the old code
- After editing anything under `src/`
- After adding a new command

## Steps

### Step 1: Reinstall

```bash
uv tool install --force .   # or: ./install.sh
```

Installed path: `~/.local/share/uv/tools/copilot-telegram-bot/`

### Step 2: Restart the process

```bash
ps aux | grep copilot-telegram-bot | grep -v grep   # find PID(s)
kill <bot_pid> <copilot_stdio_pid>
setsid copilot-telegram-bot >/tmp/cpbot.log 2>&1 </dev/null &
tail -5 /tmp/cpbot.log   # expect "Bot commands set successfully"
```

## Adding a new command (3 places)

1. `src/handlers/commands.py` — define `async def x_command(...)`
2. `src/main.py` — import it + `app.add_handler(CommandHandler("x", x_command))`
3. `src/main.py` — `BotCommand("x", "desc")` in the set_my_commands list (Telegram suggestions)

## Key Concepts

- **Relative paths**: `set_working_directory` resolves non-absolute paths against `ctx.root_path`, not the bot's process CWD.

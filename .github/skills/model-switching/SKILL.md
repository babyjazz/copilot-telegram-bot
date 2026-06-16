---
name: model-switching
description: 'How model selection works and why /model changes can be silently ignored. Use when /model picks the wrong model, footer shows the default model, selection seems ignored, or editing change_model / set_model / get_usage_metadata.'
---

# Model Switching

Selecting a model via the Telegram `/model` menu must actually re-pin the running SDK session, not just update labels.

## When to Use This Skill

- `/model` selection appears ignored (answers behave like the default model)
- Footer/header shows the default model after picking another
- Editing `change_model`, `set_model`, or `get_usage_metadata`

## Key Concepts

- **`current_model`**: the model the running SDK session is actually using (also overwritten by every `assistant.usage` event in `events.py`).
- **`user_selected_model`**: the user's explicit `/model` choice; takes priority for headers and new/resumed sessions in `session.py`.
- **Footer (`get_usage_metadata`)**: reports the *real* running model via `last_assistant_usage.model`. If it shows the default, the switch genuinely did not happen — fix the switch, not the footer.

## Root Cause: silent switch no-op

`session.set_model()` calls the `session.model.switchTo` RPC. In some runtime/SDK combos it returns success WITHOUT changing the active model. The old `change_model` only fell back to a session reset on an *exception*, so a silent no-op left the model unchanged with no error.

## Fix Pattern

In `src/core/session.py` `change_model`:

1. `set_model(model, reasoning_effort=...)`.
2. Verify with `await self.session.rpc.model.get_current()` → compare `model_id` to the requested model.
3. If it differs (or `set_model` raised), `await self.reset_session(model)` — a fresh session reliably pins the model via `_build_session_options` (`user_selected_model or current_model`).
4. Only set `current_model` after a verified switch.

Do NOT add a "skip when model unchanged" early-return — `current_model` is mutated by usage events and can wrongly match, suppressing a real switch.

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Footer shows default after `/model` | The switch no-op'd; ensure `change_model` verifies via `get_current` and falls back to `reset_session`. |
| Fix the footer label instead of the switch | Wrong — footer truthfully shows the running model. Fix `change_model`. |
| Selection lost on next message | Confirm `chat()`/handlers don't recreate the session per message (they shouldn't). |

## Verify

```bash
uv run pytest tests/unit/core/test_session.py -q
```

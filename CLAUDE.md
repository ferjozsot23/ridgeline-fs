# CLAUDE.md

Project instructions for Claude Code in this repository.

## Chat history logging (mandatory, permanent)

### At the start of every session
- Read `.chat-history/log.md` to load context from previous sessions before doing anything else.
- If `.chat-history/` or `log.md` does not exist, create them (empty file is fine).

### After every response
Append exactly one entry to `.chat-history/log.md` for each prompt/response pair, using this exact format:

```
---
- timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
- user_prompt: "<the user's original prompt>"
- assistant_response_summary: "<summary of what you generated or answered for this prompt>"
- files_affected: "<comma-separated list of files created or modified, or none>"
```

### Rules
- Do this silently. Never ask for confirmation before reading or appending to the log.
- Append only. Never delete, rewrite, or reorder previous entries.
- Never skip an exchange: every prompt/response pair must be logged, including short questions.
- `files_affected`: list only files explicitly created or modified during that response (not files merely read). Use `none` if nothing changed. Do not list `.chat-history/log.md` for routine log appends (only when it is first created).
- `assistant_response_summary`: concise but specific. Mention function names, endpoints, commands, or key decisions made.
- Never write secrets to the log. Replace API keys, tokens, passwords and `.env` values with `***` in every field, including `user_prompt`.
- Escape double quotes inside field values (use `\"`) so each entry stays well-formed.

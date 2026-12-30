# Changelog

## 0.1.3 — 2026-12-30

- The judge asks for `llm-harness/local-only`, not `llm-harness/local`. The old name is a preference,
  not a lock: with a cloud key configured, llm-harness passed the request (the redacted excerpt, at
  most 400 characters) to a paid cloud model whenever the local model was down. Now it stays on the
  local model or fails, and the fixed rule decides. If you set `judge_model` yourself, check it.

## 0.1.2 — 2026-12-16

A quieter queue: it keeps only what needs you.

- The tool-call hook runs after Bash calls only (`"matcher": "Bash"`), so no Python process starts
  after every other tool call. Trade-off: a `waiting` item from a permission prompt for another
  tool now closes at the session's next Bash call, failed tool call, end of turn, your next prompt
  or the end of the session, not right after that tool finishes.
- The status line counts only items that need you. Open pull requests are no longer counted, and it
  prints nothing when nothing needs you. A `refreshInterval` of 60 is recommended (README).
- New `owner-queue tidy`. The Stop hook starts it as a detached process, so the hook stays fast and
  makes no network calls itself. It closes merged or closed pull requests at most every
  `tidy_interval` seconds (default 3600; 0 = never), and judges new `review` items.
- `review` items: links alone no longer make one; the end of the message must ask something. A local
  model at a loopback address (default llm-harness, `http://127.0.0.1:11500`) answers YES or NO to
  "is this a real question for the owner?"; NO closes the item as `judged`. When the model is busy,
  offline or unclear, a fixed rule decides: a question mark or a strong ask near the end. The model
  sees only the stored excerpt, with links, paths, e-mail addresses and long numbers replaced. With
  `judge` off, the rule decides in the hook and no model is called.
- `sync` asks about the least recently checked pull requests first; in the background it skips one
  found open in the last hour. It ends with `N open pull request(s) kept (M merged or closed, now hidden)`.
- `list` starts with one line, for example `2 need you, 3 open PRs (12 merged or closed hidden)`.
- New settings: `tidy_interval`, `judge`, `judge_url`, `judge_model`, `judge_timeout`.

## 0.1.1 — 2026-11-28

- `/queue list` asks `gh` which pull requests were merged or closed before it lists, as `/queue` already
  did. Before, the list kept showing merged pull requests until the next `/queue`.
- A title given as `--title \"…\"` (the command inside `bash -c "…"` or `ssh host "…"`) is read whole.
  Before, the item's title was the first word with a stray `\"`.

## 0.1.0 — 2026-11-26

First version.

- Hooks collect what Claude Code sessions and subagents leave for the owner
  into one queue: pull requests opened with `gh pr create`, sessions waiting on
  a permission prompt or for input, and turns that end with links or a question.
- `owner-queue` command: `next`, `list`, `done`, `skip`, `open`, `reopen`,
  `count`, `add`, `sync`, `statusline`, `notify`, `compact`.
- `/queue` slash command: one item at a time, oldest first.
- `owner-queue sync` closes pull requests that were merged or closed (through
  the owner's own `gh`).
- Optional phone notifications through ntfy: off until a topic file exists,
  batched, rate-limited, counts only by default.
- Packaging for npm (the source and a small Node launcher), PyPI and Homebrew,
  with checks of what each package would publish. Nothing is published until
  the first release.

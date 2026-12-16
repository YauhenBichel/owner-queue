"""`owner-queue sync`: close pull request items that were merged or closed.

The only place the queue itself touches the network, and only through the
owner's own `gh`: one `gh pr view <url> --json state,mergedAt` per open pull
request. When `gh` is missing or fails, the items stay and the reason is said.

It runs when the owner asks (`owner-queue sync`, `/queue`) and in the background
pass the Stop hook starts at most once per `tidy_interval` (see tidy.py).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.parse

from . import config
from .store import Queue, QueueError

MEMO = "sync.json"


def run(queue: Queue, settings: dict, recheck: float = 0.0) -> "tuple[list, int]":
    """Returns (lines to print, number of items closed).

    The pull requests asked about least recently go first, so a few that stay open
    for weeks do not use up every run. With `recheck`, one found open less than
    that many seconds ago is not asked again (the background pass uses this).
    """
    hosts = [h.strip().lower() for h in settings["gh_hosts"].split(",") if h.strip()]
    items = [i for i in queue.load().open_items() if i.kind == "pr" and i.url]
    if not items:
        return [], 0
    gh = shutil.which("gh")
    if gh is None:
        return [f"sync: gh not found; kept {len(items)} pull request item(s) as they are"], 0
    now = queue.clock()
    checked = _memo(queue, {i.id for i in items})
    due = [i for i in items if not recheck or now - checked.get(i.id, 0.0) >= recheck]
    due.sort(key=lambda i: checked.get(i.id, 0.0))
    lines, closed, failed, skipped, still_open = [], 0, 0, 0, 0
    for item in due[: config.MAX_SYNC]:
        if (urllib.parse.urlsplit(item.url).hostname or "") not in hosts:
            skipped += 1
            continue
        state = _state(gh, item.url)
        if state is None:
            failed += 1
            continue
        checked[item.id] = now
        if state in ("MERGED", "CLOSED"):
            if queue.mark("done", item.id, by="sync"):
                closed += 1
                lines.append(f"sync: {item.repo}#{item.number} is {state.lower()}; closed {item.id}")
        else:
            still_open += 1
    _save(queue, checked)
    if failed:
        lines.append(f"sync: gh failed for {failed} pull request(s); kept them")
    if skipped:
        lines.append(f"sync: {skipped} pull request(s) on other hosts not checked (gh_hosts)")
    if len(due) > config.MAX_SYNC:
        lines.append(f"sync: checked {config.MAX_SYNC} of {len(due)} pull requests; the rest next time")
    lines.append(f"sync: {len(items) - closed} open pull request(s) kept ({closed} merged or closed, now hidden)")
    return lines, closed


def _memo(queue: Queue, open_ids: set) -> dict:
    """item id -> when `gh` last answered for it; only items still open are kept."""
    try:
        loaded = json.loads(queue.read_file(MEMO, 1 << 20).decode("utf-8"))
    except (QueueError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {
        k: float(v) for k, v in loaded.items()
        if k in open_ids and isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def _save(queue: Queue, checked: dict) -> None:
    try:
        queue.replace_file(MEMO, json.dumps(checked, separators=(",", ":")).encode("utf-8") + b"\n")
    except (QueueError, OSError):
        pass   # only an ordering hint


def _state(gh: str, url: str) -> "str | None":
    """MERGED, CLOSED or OPEN; None when gh could not say."""
    env = dict(os.environ, GH_PROMPT_DISABLED="1", NO_COLOR="1")
    try:
        done = subprocess.run(
            [gh, "pr", "view", url, "--json", "state,mergedAt"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=config.GH_TIMEOUT, env=env,
        )
        if done.returncode != 0:
            return None
        data = json.loads(done.stdout.decode("utf-8", "replace"))
        state = data.get("state")
        if data.get("mergedAt"):
            return "MERGED"
        return state.upper() if isinstance(state, str) else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None

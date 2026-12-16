"""The background pass: keep only what really needs the owner.

    owner-queue tidy              judge review items, then sync every pull request
    owner-queue tidy --background what the Stop hook starts (judge, then sync if due)
    owner-queue tidy --judge-only

1. Every open "review" item not yet judged is judged (judge.py): the local model
   says whether it is a real question for the owner, or the rule does when the
   model cannot answer. A NO closes the item ("judged"); a YES stays, marked
   with who decided.
2. Pull requests that were merged or closed are closed (sync.py). In the
   background this runs at most every `tidy_interval` seconds and skips a pull
   request found open in the last hour.

The Stop hook starts this as a detached process (`maybe_start`), so the hook
itself stays fast and makes no network calls: only when a new review item was
queued, or when a sync is due. One tidy pass runs at a time.
"""

from __future__ import annotations

import os

from . import config, judge, sync
from .store import OPEN, Queue, QueueError, _stamp

STAMP = "tidy-at"          # mtime = when the background pass last synced
TIDY_LOCK = "tidy.lock"


def sync_due(queue: Queue, settings: dict) -> bool:
    interval = settings["tidy_interval"]
    if not interval:
        return False
    try:
        last = os.stat(os.path.join(queue.directory, STAMP)).st_mtime
    except OSError:
        return True
    return queue.clock() - last >= interval


def _touch(queue: Queue) -> None:
    path = os.path.join(queue.directory, STAMP)
    os.makedirs(queue.directory, mode=0o700, exist_ok=True)
    with open(path, "a"):
        pass
    now = queue.clock()
    os.utime(path, (now, now))


def maybe_start(queue: Queue, settings: dict, new_review: bool, spawn=None) -> str:
    """From the Stop hook: start `tidy` in the background if there is work. Returns why, or ""."""
    why = ""
    if new_review and settings["judge"]:
        why = "judge"
    if sync_due(queue, settings):
        _touch(queue)            # before starting, so the next Stop does not start a second one
        why = "sync" if not why else why + "+sync"
    if why:
        if spawn is None:
            from .notify import spawn_detached as spawn
        spawn(("tidy", "--background") if "sync" in why else ("tidy", "--judge-only"))
    return why


JUDGE, BACKGROUND, FULL = "judge", "background", "full"


def run(queue: Queue, settings: dict, mode: str = FULL, opener=None) -> "list[str]":
    """Judge, then sync (not in JUDGE mode). Returns the lines to print."""
    try:
        held = queue.lock(0.5, TIDY_LOCK)
    except QueueError:
        return ["tidy: another tidy pass is running"]
    try:
        lines = judge_reviews(queue, settings, opener)
        if mode != JUDGE:
            sync_lines, _ = sync.run(queue, settings, recheck=config.SYNC_RECHECK if mode == BACKGROUND else 0.0)
            lines += sync_lines
        return lines
    finally:
        os.close(held)


def judge_reviews(queue: Queue, settings: dict, opener=None) -> "list[str]":
    pending = [i for i in queue.load().open_items() if i.kind == "review" and not i.verdict]
    if not pending:
        return []
    kept = dropped = 0
    used = set()
    for item in pending[: config.MAX_JUDGE]:
        answer, how = judge.verdict(item.text, settings, opener)
        used.add(how)
        if _settle(queue, item, answer, how):
            if answer == judge.YES:
                kept += 1
            else:
                dropped += 1
    by = " and ".join(sorted(used))
    return [f"tidy: judged {kept + dropped} review item(s) by {by}: {kept} kept as questions, {dropped} dropped"]


def _settle(queue: Queue, item, answer: str, how: str) -> bool:
    """Close or mark the item, unless it changed or closed while it was being judged."""
    seen = dict(item.data)

    def decide(state, now):
        current = state.items.get(item.id)
        if current is None or current.state != OPEN or current.data != seen:
            return [], False
        if answer == judge.NO:
            return [{"op": "done", "id": item.id, "ts": _stamp(now), "by": "judged"}], True
        data = dict(seen, verdict=how)
        return [{"op": "add", "id": item.id, "ts": _stamp(now), "item": data}], True

    try:
        return queue.change(decide, config.HOOK_LOCK_WAIT)
    except QueueError:
        return False

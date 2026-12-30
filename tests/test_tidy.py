"""The background tidy pass: the judge (fake local model and the rule), sync recheck, the stamp."""

import http.server
import json
import os
import socket
import threading

from helpers import PR, ROOT, Case, stop

from owner_queue import __main__ as cli
from owner_queue import config, judge, sync, tidy


class FakeModel:
    """An OpenAI-style chat endpoint on 127.0.0.1 that answers with a fixed reply."""

    def __init__(self, reply: str):
        self.reply, self.prompts = reply, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.prompts.append(body["messages"][0]["content"])
                answer = json.dumps({"choices": [{"message": {"content": outer.reply}}]}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port_url() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/v1/chat/completions"


WEAK = "I pushed the branch; it is ready for your review."         # the rule says NO
STRONG = "Two layouts are possible. Should I go with the two-column one?"   # the rule says YES


class Judge(Case):
    def model(self, reply: str) -> FakeModel:
        fake = FakeModel(reply)
        self.addCleanup(fake.close)
        return fake

    def test_the_model_decides_when_it_answers(self):
        fake = self.model("NO.")
        self.assertEqual(judge.verdict(STRONG, self.settings(judge_url=fake.url)), ("no", "model"))
        fake.reply = "yes"
        self.assertEqual(judge.verdict(WEAK, self.settings(judge_url=fake.url)), ("yes", "model"))

    def test_the_rule_decides_when_the_model_is_busy_offline_or_unclear(self):
        fake = self.model("[busy] no answer started within 30 s")
        for url in (fake.url, closed_port_url()):
            settings = self.settings(judge_url=url, judge_timeout=2.0)
            self.assertEqual(judge.verdict(STRONG, settings), ("yes", "rule"))
            self.assertEqual(judge.verdict(WEAK, settings), ("no", "rule"))

    def test_only_a_loopback_address_is_asked(self):
        for url in ("http://example.com/v1/chat/completions", "file:///etc/passwd", "http://10.0.0.1:11500/x"):
            self.assertIsNone(judge.ask_model(STRONG, self.settings(judge_url=url)))
        self.assertTrue(judge.loopback("http://localhost:11500/v1"))

    def test_the_default_model_name_is_locked_to_the_local_model(self):
        # Plain "llm-harness/local" is passed on to a paid cloud model when the local one is down.
        self.assertEqual(config.DEFAULTS["judge_model"], "llm-harness/local-only")

    def test_judge_off_never_asks_the_model(self):
        fake = self.model("NO")
        self.assertEqual(judge.verdict(STRONG, self.settings(judge=False, judge_url=fake.url)), ("yes", "rule"))
        self.assertEqual(fake.prompts, [])

    def test_the_model_sees_no_links_paths_addresses_or_long_numbers(self):
        fake = self.model("YES")
        excerpt = ("See https://example.com/x/1 and /Users/someone/work/notes.md, mail dev@example.com, "
                   "order 123456789. Should I merge?")
        judge.ask_model(excerpt, self.settings(judge_url=fake.url))
        (prompt,) = fake.prompts
        for private in ("example.com", "/Users/someone", "dev@", "123456789"):
            self.assertNotIn(private, prompt)
        self.assertIn("Should I merge?", prompt)


class Tidy(Case):
    def review(self, message: str, session: str):
        cli.dispatch(self.queue(), stop(message, session_id=session), self.settings(judge=True, tidy_interval=0))

    def test_no_drops_yes_keeps_with_its_verdict(self):
        self.queue_with_two()
        fake = FakeModel("NO")
        self.addCleanup(fake.close)
        lines = tidy.run(self.queue(), self.settings(judge_url=fake.url), tidy.JUDGE)
        self.assertEqual(self.items(), [])
        self.assertEqual(lines, ["tidy: judged 2 review item(s) by model: 0 kept as questions, 2 dropped"])
        self.assertEqual(len(fake.prompts), 2)

    def queue_with_two(self):
        from unittest import mock

        from owner_queue import notify
        patch = mock.patch.object(notify, "spawn_detached")
        patch.start()
        self.addCleanup(patch.stop)
        self.review(WEAK, "s-one")
        self.review(STRONG, "s-two")
        self.assertEqual(len(self.items()), 2)

    def test_offline_falls_back_to_the_rule(self):
        self.queue_with_two()
        lines = tidy.run(self.queue(), self.settings(judge_url=closed_port_url()), tidy.JUDGE)
        (kept,) = self.items()
        self.assertEqual((kept.session, kept.verdict), ("s-two", "rule"))
        self.assertIn("by rule: 1 kept as questions, 1 dropped", lines[0])
        # A judged item is not asked about again.
        self.assertEqual(tidy.run(self.queue(), self.settings(judge_url=closed_port_url()), tidy.JUDGE), [])

    def test_a_dropped_item_is_closed_as_judged_and_counted_in_list(self):
        self.queue_with_two()
        tidy.run(self.queue(), self.settings(judge_url=closed_port_url()), tidy.JUDGE)
        header = self.out("list").splitlines()[0]
        self.assertTrue(header.startswith("1 need you, 0 open PRs, 1 dropped as not a question"), header)

    def test_an_item_that_changed_meanwhile_is_left_alone(self):
        self.queue_with_two()
        (first, _) = self.items()
        self.assertFalse(tidy._settle(self.queue(), _changed(first), judge.NO, "model"))
        self.assertEqual(len(self.items()), 2)

    def test_one_pass_at_a_time(self):
        held = self.queue().lock(0, tidy.TIDY_LOCK)
        self.addCleanup(os.close, held)
        self.assertEqual(tidy.run(self.queue(), self.settings(), tidy.FULL), ["tidy: another tidy pass is running"])


def _changed(item):
    item.data = dict(item.data, text="something else")
    return item


class Start(Case):
    def test_sync_is_started_at_most_once_per_interval(self):
        calls = []
        settings = self.settings(judge=False, tidy_interval=3600)
        q = self.queue()
        self.assertEqual(tidy.maybe_start(q, settings, False, spawn=calls.append), "sync")
        self.assertEqual(tidy.maybe_start(q, settings, False, spawn=calls.append), "")
        self.clock.sleep(3601)
        self.assertEqual(tidy.maybe_start(q, settings, False, spawn=calls.append), "sync")
        self.assertEqual(calls, [("tidy", "--background")] * 2)

    def test_interval_zero_never_syncs_and_judge_off_never_judges(self):
        calls = []
        q = self.queue()
        self.assertEqual(tidy.maybe_start(q, self.settings(judge=False, tidy_interval=0), True, spawn=calls.append), "")
        self.assertEqual(tidy.maybe_start(q, self.settings(judge=True, tidy_interval=0), True, spawn=calls.append), "judge")
        self.assertEqual(calls, [("tidy", "--judge-only")])


class SyncRecheck(Case):
    def test_a_pull_request_found_open_is_not_asked_again_within_the_recheck(self):
        self.fake_gh()
        q = self.queue()
        for n in (3, 1):
            q.add({"kind": "pr", "key": f"pr:{n}", "url": PR + str(n), "urls": [PR + str(n)],
                   "repo": "example/repo", "number": n})
        env = {"PATH": self.fakebin, "FAKE_GH_LOG": self.gh_log}
        with _environ(env):
            lines, closed = sync.run(q, self.settings(), recheck=3600)
            self.assertEqual(closed, 1)
            self.assertEqual(lines[-1], "sync: 1 open pull request(s) kept (1 merged or closed, now hidden)")
            sync.run(q, self.settings(), recheck=3600)          # #3 was just found open: not asked
            self.clock.sleep(3601)
            sync.run(q, self.settings(), recheck=3600)          # an hour later it is
        with open(self.gh_log) as f:
            asked = [line.split()[2] for line in f]
        self.assertEqual(asked.count(PR + "3"), 2)
        self.assertEqual(asked.count(PR + "1"), 1)


class _environ:
    def __init__(self, changes):
        self.changes, self.saved = changes, {}

    def __enter__(self):
        for key, value in self.changes.items():
            self.saved[key] = os.environ.get(key)
            os.environ[key] = value

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class Hooks(Case):
    def test_post_tool_use_runs_for_bash_only(self):
        with open(ROOT / "hooks" / "hooks.json") as f:
            hooks = json.load(f)["hooks"]
        self.assertEqual([entry.get("matcher") for entry in hooks["PostToolUse"]], ["Bash"])

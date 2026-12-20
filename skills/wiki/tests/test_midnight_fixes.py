"""Fixes for the 2026-12-18..20 failures: composio data passed inline,
user rules isolation measured per claude binary, a same-day retry after an
LLM call error, and the LLM error detail kept for diagnosis."""

import json
import os
import subprocess
import time
import unittest
from unittest import mock

import _helpers  # noqa: F401
import absorb
import classify
import collect
import common
import consolidate
import schedule
import test_absorb as ta
import test_consolidate as tc
import test_schedule as ts
import verify


# ---------------------------------------------------------------------------
# collect: composio -d takes the JSON inline
# ---------------------------------------------------------------------------

class ComposioInlineTest(unittest.TestCase):
    def tools(self, out):
        tools = collect.Tools({}, {"PATH": "/usr/bin:/bin", "HOME": "/tmp"})
        tools.composio_bin = "/fake/composio"
        calls = []

        def run(argv, env=None):
            calls.append(argv)
            return 0, out
        tools._run = run
        return tools, calls

    def test_data_goes_inline_not_as_a_file(self):
        tools, calls = self.tools(json.dumps({"successful": True, "data": {"ok": 1}}))
        data = {"query_or_mutation": "query { viewer { id } } # 한글"}
        self.assertEqual(tools.composio("LINEAR_RUN_QUERY_OR_MUTATION", data, "acct"), {"ok": 1})
        argv = calls[0]
        self.assertEqual(argv[:3], ["/fake/composio", "execute", "LINEAR_RUN_QUERY_OR_MUTATION"])
        payload = argv[argv.index("-d") + 1]
        self.assertFalse(payload.startswith("@"), payload)
        self.assertEqual(json.loads(payload), data)
        self.assertEqual(argv[-2:], ["--account", "acct"])

    def test_notice_instead_of_json_is_still_invalid(self):
        tools, _calls = self.tools("Error: -d @file must be inside the current folder\n")
        with self.assertRaises(collect.CollectError) as caught:
            tools.composio("DISCORDBOT_LIST_GUILD_CHANNELS", {"guild_id": "1"})
        self.assertEqual(caught.exception.reason, "composio_invalid")


# ---------------------------------------------------------------------------
# user rules isolation, measured per claude binary
# ---------------------------------------------------------------------------

def fake_claude(folder, name="claude"):
    path = os.path.join(folder, name)
    ta.write(path, "#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return path


class RulesIsolationTest(ta.AbsorbCase):
    def setUp(self):
        ta.AbsorbCase.setUp(self)
        self.claude = fake_claude(os.path.join(self.home, "bin"))
        self.settings = {"claude_path": self.claude}
        self.measured = []

    def measure(self, result):
        def fn(claude):
            self.measured.append(claude)
            return {"result": result}
        return fn

    def test_isolated_is_kept_and_reused_for_the_same_binary(self):
        self.assertEqual(absorb.rules_isolation(self.root, self.settings, self.env,
                                                measure=self.measure("isolated")), "isolated")
        self.assertEqual(absorb.rules_isolation(self.root, self.settings, self.env,
                                                measure=self.measure("leak")), "isolated")
        self.assertEqual(len(self.measured), 1)
        path = os.path.join(self.root, ".state", absorb.ISOLATION_FILE)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_a_new_claude_binary_is_measured_again(self):
        absorb.rules_isolation(self.root, self.settings, self.env,
                               measure=self.measure("isolated"))
        newer = fake_claude(os.path.join(self.home, "bin2"))
        settings = {"claude_path": newer}
        self.assertEqual(absorb.rules_isolation(self.root, settings, self.env,
                                                measure=self.measure("leak")), "leak")
        self.assertEqual(len(self.measured), 2)

    def test_inconclusive_is_not_kept(self):
        for _ in range(2):
            self.assertEqual(absorb.rules_isolation(self.root, self.settings, self.env,
                                                    measure=self.measure("inconclusive")),
                             "inconclusive")
        self.assertEqual(len(self.measured), 2)
        self.assertIsNone(absorb.read_isolation(self.root))

    def test_probe_crash_and_missing_claude(self):
        def boom(_claude):
            raise RuntimeError("x")
        self.assertEqual(absorb.rules_isolation(self.root, self.settings, self.env, measure=boom),
                         "probe_failed")
        self.assertEqual(absorb.rules_isolation(self.root, {"claude_path": "/nope/claude"},
                                                {"PATH": "/nonexistent"},
                                                measure=self.measure("isolated")),
                         "unverified")

    def test_cached_only_never_measures(self):
        self.assertEqual(absorb.rules_isolation(self.root, self.settings, self.env,
                                                measure=self.measure("isolated"),
                                                cached_only=True), "unverified")
        self.assertEqual(self.measured, [])

    def test_gate(self):
        report = {"warnings": []}
        self.assertEqual(absorb.gate_foreign_rules(self.root, {}, self.env, report, 0,
                                                   lambda *a: "leak"), 0)
        self.assertEqual(report["warnings"], [])
        self.assertEqual(absorb.gate_foreign_rules(self.root, {}, self.env, report, 2,
                                                   lambda *a: "isolated"), 0)
        self.assertEqual(report["warnings"],
                         ["user_rules_present:2", "user_rules_isolation:isolated"])
        report = {"warnings": []}
        self.assertEqual(absorb.gate_foreign_rules(self.root, {}, self.env, report, 2,
                                                   lambda *a: "inconclusive"), 2)
        report = {"warnings": []}
        self.assertEqual(absorb.gate_foreign_rules(self.root, {}, self.env, report, 1, None), 1)
        self.assertEqual(report["warnings"], ["user_rules_present:1"])

    def personal_and_work(self):
        ta.write(os.path.join(self.home, ".claude", "rules", "corrections.md"), "- 교정\n")
        self.add_memory(self.repo, "feedback_lang.md", "답변은 한국어로.")
        self.add_memory(self.work_repo, "feedback_w.md", "리뷰는 짧게.")

        def fn(request):
            source = request["sources"][0]
            path = os.path.join(request["cwd"], "prefs", "p.md")
            ta.write(path, ta.pref_page("선호", (source["id"], source["date"]), scope="domain",
                                        domain=request["domain"]))
            return ta.result([path])
        return ta.Runner(fn)

    def test_absorb_runs_personal_when_measured_isolated(self):
        runner = self.personal_and_work()
        report = self.run_absorb(runner, isolation=lambda *a: "isolated")
        by_domain = dict((b["domain"], b) for b in report["batches"])
        self.assertTrue(by_domain["personal"]["merged"], report)
        self.assertTrue(by_domain["work"]["merged"], report)
        self.assertIn("user_rules_isolation:isolated", report["warnings"])
        self.assertEqual(sorted(r["domain"] for r in runner.requests), ["personal", "work"])

    def test_absorb_still_refuses_on_a_leak(self):
        runner = self.personal_and_work()
        report = self.run_absorb(runner, isolation=lambda *a: "leak")
        by_domain = dict((b["domain"], b) for b in report["batches"])
        self.assertEqual(by_domain["personal"]["reason"], "user_rules_unisolated")
        self.assertIn("user_rules_isolation:leak", report["warnings"])
        self.assertEqual([r["domain"] for r in runner.requests], ["work"])


class ConsolidateIsolationTest(tc.ConsolidateCase):
    def test_personal_groups_run_when_measured_isolated(self):
        self.add_duplicates(other=False)
        ta.write(os.path.join(self.home, ".claude", "rules", "corrections.md"), "- 교정\n")
        runner = ta.Runner(tc.merge_fn())
        report = self.go(runner, isolation=lambda *a: "isolated")
        self.assertNotEqual(report.get("reason"), "user_rules_unisolated", report)
        self.assertTrue(runner.requests, report)
        self.assertIn("user_rules_isolation:isolated", report["warnings"])

    def test_plan_reads_a_kept_result_only(self):
        self.add_duplicates(other=False)
        ta.write(os.path.join(self.home, ".claude", "rules", "corrections.md"), "- 교정\n")
        with mock.patch("isolation_probe.measure") as measure:
            plan = self.go(None, mode=consolidate.MODE_PLAN)
        measure.assert_not_called()
        self.assertIn("user_rules_isolation:unverified", plan["warnings"])


# ---------------------------------------------------------------------------
# same-day retry after an LLM call error
# ---------------------------------------------------------------------------

class RetryTest(ts.ScheduleCase):
    def entry(self, epoch, status="ok", reason=None):
        return schedule.make_entry({"status": status, "reason": reason, "run_id": "r"},
                                   epoch, epoch + 180, True)

    def settings(self):
        return common.validate_settings({})

    def due(self, *parts):
        return schedule.due_check(self.root, self.settings(), ts.local_epoch(*parts))

    def test_llm_error_retries_two_hours_later_up_to_three_runs(self):
        schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 0, 2),
                                                  "failed", "llm_error"))
        self.assertEqual(self.due(2026, 12, 20, 1, 30), (False, "ran_today"))
        self.assertEqual(schedule.next_due_epoch(self.root, self.settings()),
                         ts.local_epoch(2026, 12, 20, 2, 2))
        self.assertEqual(self.due(2026, 12, 20, 2, 5), (True, "retry"))
        schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 2, 5),
                                                  "failed", "llm_timeout"))
        self.assertEqual(self.due(2026, 12, 20, 4, 10), (True, "retry"))
        schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 4, 10),
                                                  "failed", "llm_error"))
        self.assertEqual(self.due(2026, 12, 20, 9, 0), (False, "ran_today"))
        self.assertEqual(self.due(2026, 12, 21, 0, 30), (True, "due"))

    def test_a_retry_that_passes_ends_the_day(self):
        schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 0, 2),
                                                  "failed", "llm_error"))
        schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 2, 5), "ok"))
        self.assertEqual(self.due(2026, 12, 20, 6, 0), (False, "ran_today"))
        due, _why = schedule.consolidate_due(self.root, self.settings(),
                                             ts.local_epoch(2026, 12, 20, 6, 0))
        self.assertTrue(due)

    def test_other_failures_wait_for_the_next_day(self):
        for reason in ("main_moved", "secret_found", "work_terms_unset", None):
            path = schedule.ledger_path(self.root)
            if os.path.exists(path):
                os.unlink(path)
            schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 0, 2),
                                                      "failed", reason))
            self.assertEqual(self.due(2026, 12, 20, 5, 0), (False, "ran_today"), reason)

    def test_failed_retry_day_does_not_hand_off_to_consolidate(self):
        schedule.record_run(self.root, self.entry(ts.local_epoch(2026, 12, 20, 0, 2),
                                                  "failed", "llm_error"))
        due, why = schedule.consolidate_due(self.root, self.settings(),
                                            ts.local_epoch(2026, 12, 20, 1, 0))
        self.assertEqual((due, why), (False, "absorb_not_ok"))


# ---------------------------------------------------------------------------
# the LLM error detail
# ---------------------------------------------------------------------------

class LlmErrorDetailTest(ta.AbsorbCase):
    def test_runner_returns_the_detail(self):
        out = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                          "api_error_status": 529, "num_turns": 1, "duration_ms": 181000,
                          "result": "API Error: 529 {\"type\":\"overloaded_error\"}"})
        runner = absorb.ClaudeRunner("/bin/claude", "sonnet", 1.0, self.env)
        proc = subprocess.CompletedProcess([], 1, out.encode(), b"")
        with mock.patch.object(absorb.subprocess, "run", return_value=proc):
            result = runner({"schema": {}, "prompt": "x", "cwd": self.tmp, "staging_dir": None})
        self.assertEqual(result["reason"], "llm_error")
        self.assertEqual(result["detail"]["api_error_status"], 529)
        self.assertEqual(result["detail"]["exit"], 1)
        self.assertIn("overloaded_error", result["detail"]["result_head"])

    def test_failure_json_and_private_report_keep_it_session_output_does_not(self):
        self.add_memory(self.work_repo, "feedback_w.md", "리뷰는 짧게.")

        def fn(request):
            return {"ok": False, "reason": "llm_error",
                    "detail": {"subtype": "success", "exit": 1, "api_error_status": 429,
                               "result_head": "API Error: 429 rate_limit_error"}}
        report = self.run_absorb(fn)
        batch = report["batches"][0]
        self.assertEqual(batch["reason"], "llm_error")
        self.assertEqual(batch["llm_error"]["api_error_status"], 429)
        failure = os.path.join(self.root, ".state", "failed", report["run_id"],
                               str(batch["batch_id"]), "failure.json")
        with open(failure, encoding="utf-8") as handle:
            kept = json.load(handle)
        self.assertEqual(kept["llm_error"]["api_error_status"], 429)
        self.assertNotIn("rate_limit_error", json.dumps(absorb.public_report(report)))

    def test_classify_warning_carries_the_status(self):
        record = {"text": "이번 주말에 어디 가볼까 정리해줘", "date": time.strftime("%Y-%m-%d"),
                  "ts": time.time(), "session": "s", "cwd": self.home}
        for status, code in ((529, "prompt_classify_failed:llm_error:529"),
                             (None, "prompt_classify_failed:llm_error")):
            warnings = []

            def factory(status=status):
                detail = {"api_error_status": status} if status else {}
                return lambda request: {"ok": False, "reason": "llm_error", "detail": detail}
            with mock.patch.object(classify, "project_names", return_value={}):
                classify.classify(self.root, [record], {}, {}, factory, "{prompts}", warnings)
            self.assertIn(code, warnings)


if __name__ == "__main__":
    unittest.main()

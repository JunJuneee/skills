import copy
import datetime
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import preflight  # noqa: E402
import receipt  # noqa: E402
import resolve  # noqa: E402

POLICY = resolve.load_policy(override=None)
# 배포 정책은 중국 모델을 끈다(2026-12-24). 야간 배정과 과거 영수증 재생 경로는 켠 정책으로 시험한다.
for _project in [*POLICY["projects"].values(), POLICY["default_project"]]:
    _project["cn_allowed"] = True
DAY = datetime.datetime(2026, 11, 22, 14, 0, tzinfo=resolve.KST)
NIGHT = datetime.datetime(2026, 11, 22, 23, 30, tzinfo=resolve.KST)


def roster(lane="M", switch="auto", now=DAY, exhausted=(), project="skills"):
    return resolve.resolve(POLICY, project, lane, switch, now, exhausted, 0)


def legacy(r):
    """D88b 전 배정 모양. 새 배정 표지(roles.cross_reviewer·inputs.review_family)를 뺀다.

    이 파일의 기존 시험은 옛 배정이 compare에서 한 글자도 바뀌지 않는지를 지키므로 이 모양으로 대조한다.
    """
    out = copy.deepcopy(r)
    if isinstance(out, dict):
        if isinstance(out.get("roles"), dict):
            out["roles"].pop("cross_reviewer", None)
        if isinstance(out.get("inputs"), dict):
            out["inputs"].pop("review_family", None)
    return out


def done(r, **over):
    """배정대로 수행한 완료 영수증."""
    impl, rev = r["roles"]["implement"], r["roles"]["reviewer"]
    value = {
        "status": "completed",
        "lane": r["lane"],
        "implement": {"family": impl["family"], "model": impl["model"], "session_id": "impl-1"},
        "review": {"url": "https://github.com/o/r/pull/1#issuecomment-1", "family": rev["family"],
                   "model": rev["model"], "session_id": "rev-1", "verified_from_transcript": True,
                   "rounds": 1, "unresolved_valid_findings": 0},
    }
    if rev.get("same_family"):
        value["review"]["same_family"] = True
    for key, change in over.items():
        if isinstance(change, dict):
            value[key] = dict(value.get(key, {}), **change)
        else:
            value[key] = change
    return value


class ReceiptTest(unittest.TestCase):
    def check(self, r, rc):
        return receipt.validate({"roster": legacy(r)}, rc, POLICY)

    def test_matching_receipt_passes(self):
        for r in (roster(), roster(now=NIGHT), roster(lane="L"), roster(lane="S", switch="off")):
            self.assertEqual(self.check(r, done(r))[:2], (True, []))

    def test_legacy_manifest_and_non_completed_receipts_are_not_judged(self):
        self.assertEqual(receipt.validate({}, {"status": "completed"}, POLICY), (True, [], "legacy_manifest_without_roster"))
        self.assertTrue(self.check(roster(), {"status": "blocked", "reason": "x"})[0])

    def test_wrong_reviewer_model_or_family_fails(self):
        r = roster(switch="off")  # 리뷰어는 Claude Opus
        ok, why, _ = self.check(r, done(r, review={"family": "qwen", "model": "qwen4-max-preview(openai)"}))
        self.assertFalse(ok)
        self.assertTrue(any("리뷰 모델" in x for x in why))
        ok, why, _ = self.check(r, done(r, review={"family": "codex", "model": "gpt-6.1-sol"}))
        self.assertTrue(any("같은 계열" in x for x in why))

    def test_escalation_must_be_recorded(self):
        r = roster()
        up = r["escalation"]
        raised = {"family": up["family"], "model": up["model"]}
        record = {"role": "implement", "from": "codex", "to": "codex", "reason": "escalation"}
        self.assertTrue(self.check(r, done(r, implement=raised, review={"rounds": 2}, fallback=[record]))[0])
        # 기록 없이 올린 모델을 쓰거나, 기록하고도 원래 모델을 쓰면 거부한다.
        self.assertFalse(self.check(r, done(r, implement=raised, review={"rounds": 2}))[0])
        self.assertFalse(self.check(r, done(r, review={"rounds": 2}, fallback=[record]))[0])
        # 상향은 리뷰 2회째부터이고 한 번뿐이다.
        self.assertFalse(self.check(r, done(r, implement=raised, review={"rounds": 1}, fallback=[record]))[0])
        self.assertFalse(self.check(r, done(r, implement=raised, review={"rounds": 2}, fallback=[record, record]))[0])
        self.assertFalse(self.check(r, done(r, implement={"model": "gpt-6-luna"}))[0])
        # 올릴 곳이 없는 L 줄은 상향을 기록할 수 없다.
        high = roster(lane="L")
        self.assertFalse(self.check(high, done(high, review={"rounds": 2}, fallback=[record]))[0])

    def test_fallback_is_recomputed(self):
        r = roster()  # Codex 구현 배정
        after = roster(exhausted=["codex"])  # 실행 도중 Codex 소진 → Claude 구현
        switched = done(after, fallback=[{"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}])
        self.assertEqual(self.check(r, switched)[:2], (True, []))
        # 전환 기록 없이 다른 계열로 구현했으면 거부한다.
        self.assertFalse(self.check(r, done(after))[0])
        # 기록한 소진 계열과 맞지 않는 전환도 거부한다.
        wrong = done(after, fallback=[{"role": "implement", "from": "qwen", "to": "claude", "reason": "usage"}])
        self.assertFalse(self.check(r, wrong)[0])

    def test_fallback_records_must_follow_the_real_assignment(self):
        r, after = roster(), roster(exhausted=["codex"])
        entry = {"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}
        for change in ({"role": "not-a-role"}, {"to": "not-a-family"}, {"reason": "not-usage"}, {"to": "qwen"},
                       {"role": "reviewer"}):
            self.assertFalse(self.check(r, done(after, fallback=[dict(entry, **change)]))[0], change)
        self.assertFalse(self.check(r, done(after, fallback=["x"]))[0])
        self.assertFalse(self.check(r, done(after, fallback={"from": "codex"}))[0])
        self.assertFalse(self.check(r, done(after, fallback=[{"from": []}]))[0])

    def test_fallback_cannot_pass_the_switch_cap(self):
        used = resolve.resolve(POLICY, "skills", "M", "auto", DAY, [], 2)  # 이미 두 번 전환함
        after = roster(exhausted=["codex"])
        for role in ("implement", "reviewer"):
            entry = {"role": role, "from": "codex", "to": "claude", "reason": "usage"}
            self.assertFalse(self.check(used, done(after, fallback=[entry]))[0], role)

    def test_fallback_after_escalation(self):
        r = roster(now=NIGHT)  # Qwen 구현, 올리면 Codex Sol
        self.assertEqual((r["roles"]["implement"]["family"], r["escalation"]["family"]), ("qwen", "codex"))
        after = roster(now=NIGHT, exhausted=["codex"])
        self.assertEqual(after["escalation"]["model"], "claude-opus-5-5")
        up = {"role": "implement", "from": "qwen", "to": "codex", "reason": "escalation"}
        out = {"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}
        opus = {"family": "claude", "model": "claude-opus-5-5"}
        ok = done(after, implement=opus, review={"rounds": 3}, fallback=[up, out])
        self.assertEqual(receipt.validate({"roster": legacy(r), "policy": POLICY}, ok, POLICY)[:2], (True, []))
        # 올린 기록 없이 올린 모델의 소진을 주장할 수 없다.
        self.assertFalse(self.check(r, done(after, implement=opus, review={"rounds": 3}, fallback=[out]))[0])
        # 올린 경로로 Claude에 도착했는데 원래 Qwen으로 구현했다고 적으면 거부한다.
        self.assertFalse(self.check(r, done(after, review={"rounds": 3}, fallback=[up, out]))[0])
        # 목적지와 출발지는 다시 계산한 상향 대상과 맞아야 한다.
        for change in ({"to": "deepseek"}, {"from": "claude"}, {"from": "qwen"}):
            bad = done(after, implement=opus, review={"rounds": 3}, fallback=[up, dict(out, **change)])
            self.assertFalse(self.check(r, bad)[0], change)
        # 올릴 곳이 사라지면 기본 구현으로 돌아가지 않고 대기해야 한다.
        back = {"role": "implement", "from": "claude", "to": "qwen", "reason": "usage"}
        gone = done(after, review={"rounds": 3}, fallback=[up, out, back])
        ok, why, _ = self.check(r, gone)
        self.assertTrue(not ok and "대기" in why[0])
        # 올린 뒤에는 기본 구현 계열에서의 전환을 다시 주장할 수 없다.
        again = {"role": "implement", "from": "qwen", "to": "codex", "reason": "usage"}
        self.assertFalse(self.check(r, done(after, implement=opus, review={"rounds": 3}, fallback=[up, out, again]))[0])

    def test_escalation_then_usage_in_the_same_family(self):
        # 낮에는 중국 리뷰어가 없어 상향할 곳이 없으므로, 리뷰어가 DeepSeek인 야간 구성으로 본다.
        day, moved = roster(now=NIGHT, exhausted=["qwen"]), roster(now=NIGHT, exhausted=["qwen", "codex"])
        up = {"role": "implement", "from": "codex", "to": "codex", "reason": "escalation"}
        out = {"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}
        target = moved["escalation"]
        rc = done(moved, implement={"family": target["family"], "model": target["model"]},
                  review={"rounds": 2}, fallback=[up, out])
        self.assertEqual(self.check(day, rc)[:2], (True, []))
        # 올리지 않고 전환했으면 표준 등급이어야 한다.
        self.assertEqual(self.check(day, done(moved, fallback=[out]))[:2], (True, []))
        self.assertFalse(self.check(day, done(moved, implement={"family": target["family"], "model": target["model"]},
                                              fallback=[out]))[0])

    def test_night_window_end_switches_to_day_roster(self):
        morning = NIGHT + datetime.timedelta(hours=11)  # 다음 날 10:30, 야간 구간 밖
        r = roster(now=NIGHT)  # 구현 Qwen, 리뷰 DeepSeek
        day = roster(now=morning)  # 구현 Codex, 리뷰 Claude
        entry = {"role": "implement", "from": "qwen", "to": "codex", "reason": "night_window_end",
                 "at": morning.isoformat()}
        self.assertEqual(self.check(r, done(day, fallback=[entry]))[:2], (True, []))
        # 전환 횟수에 세지 않는다: 상한까지 소진 전환을 쓴 뒤에도 할 수 있다.
        self.assertEqual(r["inputs"]["switches"], 0)
        # 아직 야간인 시각, 시각 없음, 중국 모델이 아닌 계열은 받지 않는다.
        for bad in ({"at": (NIGHT + datetime.timedelta(minutes=30)).isoformat()}, {"at": None},
                    {"at": DAY.isoformat()}, {"from": "codex"}):
            self.assertFalse(self.check(r, done(day, fallback=[dict(entry, **bad)]))[0], bad)
        # 주간 배정으로 바꾸지 않고 중국 리뷰어를 그대로 쓰면 안 된다.
        self.assertFalse(self.check(r, done(r, fallback=[entry]))[0])

    def test_night_window_end_edge_cases(self):
        morning = NIGHT + datetime.timedelta(hours=11)
        nwe = lambda role, a, b, at=morning: {"role": role, "from": a, "to": b, "reason": "night_window_end",
                                              "at": at.isoformat()}
        # 기존 소진(Codex)은 유지한다: 주간 구현은 Codex가 아니라 Claude다.
        r = roster(now=NIGHT, exhausted=["codex"])
        day = roster(now=morning, exhausted=["codex"])
        self.assertTrue(self.check(r, done(day, fallback=[nwe("implement", "qwen", "claude")]))[0])
        self.assertFalse(self.check(r, done(day, fallback=[nwe("implement", "qwen", "codex")]))[0])
        # 같은 시각에 구현·리뷰를 함께 바꾸면 기록 순서와 상관없이 통과한다.
        r, day = roster(now=NIGHT), roster(now=morning)
        both = [nwe("implement", "qwen", "codex"), nwe("reviewer", "deepseek", "claude")]
        for order in (both, both[::-1]):
            self.assertEqual(self.check(r, done(day, fallback=order))[:2], (True, []), order)
        # 앞선 야간 종료가 없거나 바꾸기 전 배정과 from이 다르면 받지 않는다.
        plain = roster(now=DAY)
        self.assertFalse(self.check(plain, done(plain, fallback=[nwe("implement", "qwen", "codex", DAY)]))[0])
        wrong = [nwe("implement", "qwen", "codex"), nwe("reviewer", "qwen", "claude")]  # 원래 리뷰어는 DeepSeek
        self.assertFalse(self.check(r, done(day, fallback=wrong))[0])
        # 야간 중이거나 스위치 on이거나 중국→중국이면 받지 않는다.
        high = roster(lane="L", now=NIGHT)
        self.assertFalse(self.check(high, done(high, fallback=[
            nwe("reviewer", "qwen", "qwen", NIGHT + datetime.timedelta(minutes=10))]))[0])
        on = roster(switch="on", now=NIGHT)
        self.assertFalse(self.check(on, done(roster(switch="on", now=morning),
                                             fallback=[nwe("implement", "qwen", "codex")]))[0])
        # 전환 상한까지 쓴 실행도 야간 종료 전환은 할 수 있다.
        capped = resolve.resolve(POLICY, "skills", "M", "auto", NIGHT, [], 2)
        after = resolve.resolve(POLICY, "skills", "M", "auto", morning, [], 2)
        self.assertTrue(self.check(capped, done(after, fallback=[nwe("implement", "qwen", "codex")]))[0])
        # 이미 올린 구현이 주간 배정에서 같은 계열 리뷰어를 만나면 유지할 수 없다.
        night = roster(now=NIGHT, exhausted=["qwen", "codex"])  # 구현 Claude Sonnet, 리뷰 DeepSeek
        up = night["escalation"]
        rc = done(roster(now=morning, exhausted=["qwen", "codex"]),
                  implement={"family": up["family"], "model": up["model"]}, review={"rounds": 2},
                  fallback=[{"role": "implement", "from": "claude", "to": "claude", "reason": "escalation"},
                            nwe("reviewer", "deepseek", "claude")])
        self.assertFalse(self.check(night, rc)[0])

    def test_legacy_escalation_at_does_not_change_dispatch_reviewer(self):
        start = datetime.datetime.fromisoformat("2026-11-29T16:30:00+09:00")
        at = datetime.datetime.fromisoformat("2026-11-29T14:44:00+00:00")
        r = roster(now=start)
        later = roster(now=at)
        entry = {"role": "implement", "from": "codex", "to": "codex",
                 "reason": "escalation", "at": at.isoformat()}
        old = copy.deepcopy(r)
        old["inputs"].pop("burn")
        up = r["escalation"]
        old_receipt = done(r, implement={"family": up["family"], "model": up["model"]},
                           review={"rounds": 2}, fallback=[entry])
        self.assertNotEqual(r["roles"]["reviewer"], later["roles"]["reviewer"])
        self.assertEqual(self.check(old, old_receipt)[:2], (True, []))
        self.assertFalse(self.check(r, old_receipt)[0])
        new_up = later["escalation"]
        new_receipt = done(later, implement={"family": new_up["family"], "model": new_up["model"]},
                           review={"rounds": 2}, fallback=[entry])
        self.assertEqual(self.check(r, new_receipt)[:2], (True, []))

    def test_legacy_usage_at_keeps_dispatch_time(self):
        start = datetime.datetime.fromisoformat("2026-11-29T16:30:00+09:00")
        at = datetime.datetime.fromisoformat("2026-11-29T14:44:00+00:00")
        r = roster(now=start)
        old = copy.deepcopy(r)
        old["inputs"].pop("burn")
        after = roster(now=start, exhausted=["codex"])
        entry = {"role": "implement", "from": "codex", "to": after["roles"]["implement"]["family"],
                 "reason": "usage", "at": at.isoformat()}
        expected, _, _ = receipt.replay(old, [entry], POLICY)
        self.assertEqual(expected["roles"], after["roles"])
        with self.assertRaises(receipt.Mismatch):
            receipt.replay(r, [entry], POLICY)

    def test_burn_is_replayed_from_roster_inputs(self):
        burn = resolve.parse_burn("claude")
        r = resolve.resolve(POLICY, "skills", "M", "auto", DAY, [], 0, burn)
        self.assertEqual(self.check(r, done(r))[:2], (True, []))
        after = resolve.resolve(POLICY, "skills", "M", "auto", DAY, ["claude"], 1, burn)
        entry = {"role": "implement", "from": "claude", "to": "codex", "reason": "usage"}
        self.assertEqual(self.check(r, done(after, fallback=[entry]))[:2], (True, []))

    def test_burn_expiry_is_replayed_at_record_time(self):
        start = NIGHT  # 11/22 23:30
        burn = resolve.parse_burn("claude", None, (start + datetime.timedelta(minutes=30)).isoformat())
        r = resolve.resolve(POLICY, "skills", "M", "auto", start, [], 0, burn)
        self.assertEqual(r["roles"]["implement"]["family"], "claude")
        later = start + datetime.timedelta(hours=1)  # 기한이 지난 야간
        # 소진 기록에 at을 넣으면 그 시각으로 다시 계산한다.
        after = resolve.resolve(POLICY, "skills", "M", "auto", later, ["claude"], 1, burn)
        usage = {"role": "implement", "from": "claude", "to": "qwen", "reason": "usage", "at": later.isoformat()}
        self.assertEqual(after["roles"]["implement"]["family"], "qwen")
        self.assertEqual(self.check(r, done(after, fallback=[usage]))[:2], (True, []))
        # 기한 뒤 리뷰어만 소진되면, 그때 돌던 리뷰어(from)는 시작 배정 그대로 본다.
        codex = resolve.parse_burn("codex", None, (start + datetime.timedelta(minutes=30)).isoformat())
        r2 = resolve.resolve(POLICY, "skills", "M", "auto", start, [], 0, codex)  # Codex 구현, Qwen 리뷰
        after2 = resolve.resolve(POLICY, "skills", "M", "auto", later, ["qwen"], 0, codex)
        self.assertEqual((after2["roles"]["implement"]["family"], after2["roles"]["reviewer"]["family"]), ("codex", "deepseek"))
        rev = {"role": "reviewer", "from": "qwen", "to": "deepseek", "reason": "usage", "at": later.isoformat()}
        self.assertEqual(self.check(r2, done(after2, fallback=[rev]))[:2], (True, []))
        # 기록 시각의 상향 뒤 최종 리뷰는 그 시각의 리뷰어(주간 Claude)여야 하고, 옛 야간 리뷰어(Qwen)는 안 된다.
        long_burn = resolve.parse_burn("codex", None, (start + datetime.timedelta(hours=10)).isoformat())
        night_r = resolve.resolve(POLICY, "skills", "M", "auto", start, [], 0, long_burn)
        morning = start + datetime.timedelta(hours=11)
        day_r = resolve.resolve(POLICY, "skills", "M", "auto", morning, [], 0, long_burn)
        up = day_r["escalation"]
        esc = [{"role": "implement", "from": "codex", "to": "codex", "reason": "escalation", "at": morning.isoformat()}]
        good = done(day_r, implement={"family": up["family"], "model": up["model"]}, review={"rounds": 2}, fallback=esc)
        self.assertEqual(self.check(night_r, good)[:2], (True, []))
        old_rev = night_r["roles"]["reviewer"]
        stale = done(day_r, implement={"family": up["family"], "model": up["model"]}, fallback=esc,
                     review={"rounds": 2, "family": old_rev["family"], "model": old_rev["model"]})
        self.assertFalse(self.check(night_r, stale)[0])
        # 기한이 지나 배정이 바뀐 것은 burn_end로 남긴다. 기한 전 시각이면 받지 않는다.
        plain = resolve.resolve(POLICY, "skills", "M", "auto", later, [], 0, burn)
        end = {"role": "implement", "from": "claude", "to": "qwen", "reason": "burn_end", "at": later.isoformat()}
        self.assertEqual(self.check(r, done(plain, fallback=[end]))[:2], (True, []))
        early = dict(end, at=(start + datetime.timedelta(minutes=10)).isoformat())
        self.assertFalse(self.check(r, done(plain, fallback=[early]))[0])

    def test_reviewer_fallback(self):
        r = roster(lane="L", now=NIGHT)  # 구현 Codex, 리뷰어 Qwen
        after = roster(lane="L", now=NIGHT, exhausted=["qwen"])
        self.assertEqual(after["roles"]["reviewer"]["family"], "deepseek")
        entry = {"role": "reviewer", "from": "qwen", "to": "deepseek", "reason": "usage"}
        self.assertEqual(self.check(r, done(after, fallback=[entry]))[:2], (True, []))

    def test_malformed_input_is_a_mismatch_not_a_crash(self):
        r = roster()
        r = legacy(r)
        for manifest in ({"roster": {}}, {"roster": None}, {"roster": dict(r, lane=None)},
                         {"roster": {k: v for k, v in r.items() if k != "lane"}}, [], "x"):
            self.assertFalse(receipt.validate(manifest, done(r), POLICY)[0], manifest if not isinstance(manifest, dict) else "roster")
        for change in ({"implement": "x"}, {"lane": []}, {"review": None}, {"lane": 1}):
            bad = done(r)
            bad.update(change)
            self.assertFalse(self.check(r, bad)[0], change)
        for change in ({"session_id": True}, {"url": 123}, {"unresolved_valid_findings": False}, {"rounds": True},
                       {"model": ""}):
            self.assertFalse(self.check(r, done(r, review=change))[0], change)
        self.assertFalse(self.check(r, done(r, implement={"session_id": ["x"]}))[0])
        self.assertFalse(receipt.validate({"roster": r}, [], POLICY)[0])

    def test_review_session_must_differ_from_implementer(self):
        for r in (roster(), roster(switch="off", exhausted=["claude"])):
            self.assertTrue(any("세션" in x for x in self.check(r, done(r, review={"session_id": "impl-1"}))[1]))

    def test_policy_snapshot_is_used_for_recompute(self):
        import json
        r = roster()
        after = roster(exhausted=["codex"])
        switched = done(after, fallback=[{"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}])
        changed = copy.deepcopy(POLICY)
        changed["version"] = 2
        changed["families"]["claude"]["models"]["std"] = "new-std-model"
        # 정책이 바뀌어도 명세에 담긴 발송 때 정책으로 대조한다.
        r = legacy(r)
        snapshot = json.loads(json.dumps({"roster": r, "policy": POLICY}))
        self.assertEqual(receipt.validate(snapshot, switched, changed)[:2], (True, []))
        # 정책이 없는 명세는 현재 정책이 달라졌으면 대조하지 않고 거부한다.
        ok, why, _ = receipt.validate({"roster": r}, done(r), changed)
        self.assertTrue(not ok and "정책" in why[0])
        # 명세의 정책이 roster를 계산한 정책이 아니어도 거부한다.
        self.assertFalse(receipt.validate({"roster": r, "policy": changed}, done(r), POLICY)[0])

    def test_cli_exit_codes(self):
        import io
        import json
        import tempfile
        from unittest import mock

        def cli(manifest, rc):
            with tempfile.TemporaryDirectory() as folder:
                paths = []
                for name, value in (("manifest.json", manifest), ("receipt.json", rc)):
                    paths.append(os.path.join(folder, name))
                    with open(paths[-1], "w", encoding="utf-8") as f:
                        f.write(value if isinstance(value, str) else json.dumps(value))
                out = io.StringIO()
                with mock.patch("sys.stdout", out), mock.patch.object(resolve, "LOCAL_OVERRIDE", None):
                    code = receipt.main(["validate", "--manifest", paths[0], "--receipt", paths[1]])
                return code, json.loads(out.getvalue())

        r = legacy(roster())
        self.assertEqual(cli({"roster": r, "policy": POLICY}, done(r))[0], 0)
        self.assertEqual(cli({"roster": r, "policy": POLICY}, done(r, review={"rounds": 9}))[0], 2)
        self.assertEqual(cli({"roster": {}}, {"status": "completed"})[0], 2)
        self.assertEqual(cli({"roster": r}, "not json")[0], 2)
        self.assertEqual(cli({}, {"status": "completed"}), (0, {"ok": True, "reasons": [], "note": "legacy_manifest_without_roster"}))

    def test_same_family_review_must_be_allowed_and_marked(self):
        r = roster(switch="off", exhausted=["claude"])
        self.assertTrue(r["roles"]["reviewer"]["same_family"])
        self.assertTrue(self.check(r, done(r))[0])
        unmarked = done(r)
        del unmarked["review"]["same_family"]
        self.assertTrue(any("same_family 표시" in x for x in self.check(r, unmarked)[1]))

    def raised(self, r, rounds):
        """2회째 뒤 상향을 기록한 영수증(리뷰 3회째까지 간 경우의 올바른 모양)."""
        up = r["escalation"]
        src = r["roles"]["implement"]["family"]
        record = {"role": "implement", "from": src, "to": up["family"], "reason": "escalation"}
        return done(r, implement={"family": up["family"], "model": up["model"]}, review={"rounds": rounds}, fallback=[record])

    def test_round_cap_and_unresolved_findings(self):
        r = roster()
        self.assertTrue(self.check(r, self.raised(r, 3))[0])
        self.assertTrue(any("상한" in x for x in self.check(r, self.raised(r, 4))[1]))
        self.assertFalse(self.check(r, done(r, review={"unresolved_valid_findings": 1}))[0])
        small = roster(lane="S")
        self.assertTrue(self.check(small, self.raised(small, 3))[0])
        self.assertFalse(self.check(small, self.raised(small, 4))[0])

    def test_round_three_without_escalation_is_rejected(self):
        # JAY-598(2026-11-30): 리뷰 3회를 돌며 2회째 상향을 건너뛰었다.
        r = roster()
        ok, why, _ = self.check(r, done(r, review={"rounds": 3}))
        self.assertFalse(ok)
        self.assertTrue(any("구현 상향" in x for x in why))
        self.assertTrue(self.check(r, done(r, review={"rounds": 2}))[0])  # 2회째 통과는 상향 불필요
        # 올릴 대상이 없는 L 줄은 3회째여도 상향이 없어도 된다.
        high = roster(lane="L")
        self.assertIsNone(high["escalation"])
        self.assertTrue(self.check(high, done(high, review={"rounds": 3}))[0])

    def test_round_three_on_the_same_head_needs_no_escalation(self):
        # JAY-719(2026-12-01, D26): 1·2·3회째가 같은 head였다. 2회째 차단은 운영자 판정 대기였고,
        # 3회째는 코드 변경 없이 다시 확인한 리뷰라 올릴 구현이 없었다.
        r = roster()
        a, b = "a" * 40, "b" * 40
        same = done(r, head_sha=a, review={"rounds": 3, "round_heads": [a, a, a]})
        self.assertEqual(self.check(r, same), (True, [], None))
        # 1회째 뒤에만 바뀐 것도 상향 불필요(2회째 지적 뒤의 구현이 없다).
        self.assertTrue(self.check(r, done(r, head_sha=a, review={"rounds": 3, "round_heads": [b, a, a]}))[0])
        # 기록이 없으면 지금처럼 바뀐 것으로 본다(fail closed).
        ok, why, _ = self.check(r, done(r, head_sha=a, review={"rounds": 3}))
        self.assertFalse(ok)
        self.assertTrue(any("구현 상향" in x for x in why))
        # 2회째 뒤 head가 바뀌었으면 상향 기록이 있어야 한다. main 병합으로 바뀐 것도 같다.
        moved = done(r, head_sha=b, review={"rounds": 3, "round_heads": [a, a, b]})
        self.assertTrue(any("구현 상향" in x for x in self.check(r, moved)[1]))
        raised = self.raised(r, 3)
        raised.update(head_sha=b)
        raised["review"]["round_heads"] = [a, a, b]
        self.assertEqual(self.check(r, raised), (True, [], None))
        # 대소문자만 다른 SHA는 같은 head다.
        self.assertTrue(self.check(r, done(r, head_sha=a, review={"rounds": 3, "round_heads": [a, a.upper(), a]}))[0])

    def test_round_heads_format_is_checked(self):
        r = roster()
        a, b = "a" * 40, "b" * 40
        for heads, head, word in (([a, a], a, "길이"),            # rounds 3인데 2개
                                  ([a, a, "abc"], a, "40자리"),
                                  ("aaa", a, "40자리"),
                                  ([a, a, None], a, "40자리"),
                                  ([a, a, a], b, "head_sha")):
            ok, why, _ = self.check(r, done(r, head_sha=head, review={"rounds": 3, "round_heads": heads}))
            self.assertFalse(ok, heads)
            self.assertTrue(any(word in x for x in why), (heads, why))
        # 형식이 틀리면 같은 head처럼 보여도 상향 면제를 주지 않는다.
        ok, why, _ = self.check(r, done(r, head_sha=b, review={"rounds": 3, "round_heads": [a, a, a]}))
        self.assertTrue(any("구현 상향" in x for x in why))
        # 1·2회째 영수증에도 같은 검사가 적용된다.
        self.assertTrue(self.check(r, done(r, head_sha=a, review={"rounds": 1, "round_heads": [a]}))[0])
        self.assertFalse(self.check(r, done(r, head_sha=a, review={"rounds": 2, "round_heads": [a]}))[0])

    def test_resumed_run_rerecords_the_escalation_still_in_effect(self):
        # 앞 실행이 2회째 뒤 구현을 올렸고 이번 재개 실행도 그 상향 구현으로 고쳤다. roster와 fallback은
        # 실행마다 새로 계산되므로 이번 영수증의 fallback에 상향을 다시 적는다.
        r = roster()
        a, b, c = "a" * 40, "b" * 40, "c" * 40
        resumed = self.raised(r, 3)
        resumed.update(head_sha=c)
        resumed["review"]["round_heads"] = [a, b, c]
        self.assertEqual(self.check(r, resumed), (True, [], None))
        # 상향 구현으로 적었는데 기록이 없으면 배정과 다르다.
        up = r["escalation"]
        bare = done(r, head_sha=c, implement={"family": up["family"], "model": up["model"]},
                    review={"rounds": 3, "round_heads": [a, b, c]})
        self.assertTrue(any("구현 모델이 배정" in x for x in self.check(r, bare)[1]))

    def test_owner_approved_resume_starts_from_the_new_roster(self):
        # 오너가 리뷰 상한 뒤 재개를 지시한 실행은 회차와 상향 상태를 새 배정에서 다시 시작한다.
        r = roster()
        a = "a" * 40
        fresh = done(r, head_sha=a, review={"rounds": 1, "round_heads": [a]})
        self.assertEqual(self.check(r, fresh), (True, [], None))
        # 앞 실행의 상향 구현자를 그대로 쓰고 상향을 다시 적으면 1회째라 거부된다(새 배정으로 시작해야 함).
        kept = self.raised(r, 1)
        kept.update(head_sha=a)
        kept["review"]["round_heads"] = [a]
        self.assertTrue(any("2회 미만" in x for x in self.check(r, kept)[1]))

    def test_blocked_receipt_escalation_check(self):
        r = roster()
        blocked = done(r, status="blocked", review={"rounds": 3, "unresolved_valid_findings": 2})
        self.assertTrue(receipt.validate({"roster": r}, blocked, POLICY)[0])  # 차단 영수증은 대조하지 않는다
        self.assertIn("구현 상향", receipt.blocked_escalation_skip({"roster": r}, blocked, POLICY))
        fixed = dict(self.raised(r, 3), status="blocked")
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, fixed, POLICY))
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, done(r, status="blocked", review={"rounds": 2}), POLICY))
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, {"status": "blocked", "reason": "x"}, POLICY))
        self.assertIsNone(receipt.blocked_escalation_skip({}, blocked, POLICY))

    def test_review_limit_blocked_without_record_is_reported(self):
        r = roster()
        bare = {"status": "blocked", "blocked_kind": "review_limit", "reason": "limit"}
        self.assertIn("기록이 없어", receipt.blocked_escalation_skip({"roster": r}, bare, POLICY))
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, {"status": "blocked", "reason": "other"}, POLICY))
        recorded = dict(self.raised(r, 3), status="blocked", blocked_kind="review_limit")
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, recorded, POLICY))
        skipped = done(r, status="blocked", blocked_kind="review_limit", review={"rounds": 3})
        self.assertIn("구현 상향", receipt.blocked_escalation_skip({"roster": r}, skipped, POLICY))

    def test_blocked_check_follows_round_heads(self):
        r = roster()
        a, b = "a" * 40, "b" * 40
        same = done(r, status="blocked", blocked_kind="review_limit",
                    review={"rounds": 3, "unresolved_valid_findings": 1, "round_heads": [a, a, a]})
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, same, POLICY))
        moved = done(r, status="blocked", blocked_kind="review_limit",
                     review={"rounds": 3, "unresolved_valid_findings": 1, "round_heads": [a, a, b]})
        self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip({"roster": r}, moved, POLICY)),
                         "escalation_skipped")
        broken = done(r, status="blocked", blocked_kind="review_limit",
                      review={"rounds": 3, "unresolved_valid_findings": 1, "round_heads": [a, a]})
        self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip({"roster": r}, broken, POLICY)),
                         "unverifiable")
        # 차단 영수증의 head_sha는 마지막 리뷰 뒤 head일 수 있다. 형식 오류가 아니다.
        pushed = done(r, status="blocked", head_sha=b,
                      review={"rounds": 2, "unresolved_valid_findings": 1, "round_heads": [a, a]})
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, pushed, POLICY))
        raised = dict(self.raised(r, 2), status="blocked", head_sha=b)
        raised["review"]["round_heads"] = [a, a]
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": r}, raised, POLICY))
        # SHA가 아닌 head_sha는 변경 증거가 아니라 대조 불가다(확인된 절차 위반으로 알리지 않는다).
        for junk in ("unknown", "", 7):
            self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip(
                {"roster": r}, dict(same, head_sha=junk), POLICY)), "unverifiable", junk)
        # 3회째 뒤 상향 없이 새 head를 올렸으면 2회째 뒤 변경이다.
        after = dict(same, head_sha=b)
        self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip({"roster": r}, after, POLICY)),
                         "escalation_skipped")

    def test_unreadable_input_is_marked_as_an_error_not_a_verdict(self):
        import io, json, tempfile, contextlib
        with tempfile.TemporaryDirectory() as d:
            m, rc = os.path.join(d, "m.json"), os.path.join(d, "r.json")
            with open(m, "w") as fh:
                fh.write("{broken")
            with open(rc, "w") as fh:
                json.dump({"status": "completed"}, fh)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(receipt.main(["validate", "--manifest", m, "--receipt", rc]), 2)
            data = json.loads(out.getvalue())
            self.assertEqual((data["ok"], data["error"]), (False, "unreadable"))
            r = roster()
            with open(m, "w") as fh:
                json.dump({"roster": r, "policy": POLICY}, fh)
            with open(rc, "w") as fh:
                json.dump(done(r, review={"rounds": 3}), fh)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(receipt.main(["validate", "--manifest", m, "--receipt", rc]), 2)
            self.assertNotIn("error", json.loads(out.getvalue()))  # 판정 거부에는 error가 없다

    def test_blocked_check_uses_the_dispatch_policy(self):
        r = roster()
        blocked = done(r, status="blocked", review={"rounds": 3})
        changed = copy.deepcopy(POLICY)
        changed["lanes"]["M"]["implement_tier"] = "heavy"
        # 명세에 정책이 없고 지금 정책이 바뀌었으면 '대조 불가'다(정상으로 보지 않는다).
        self.assertIn("대조 불가", receipt.blocked_escalation_skip({"roster": r}, blocked, changed))
        # 명세의 정책 스냅샷이 맞으면 지금 정책이 바뀌어도 그때 정책으로 판정한다.
        self.assertIn("구현 상향", receipt.blocked_escalation_skip({"roster": r, "policy": POLICY}, blocked, changed))
        # 스냅샷 지문이 roster와 다르면 대조 불가.
        self.assertIn("대조 불가", receipt.blocked_escalation_skip({"roster": r, "policy": changed}, blocked, POLICY))

    def test_blocked_escalation_cli(self):
        import io, json, tempfile, contextlib
        r = roster()
        with tempfile.TemporaryDirectory() as d:
            m, rc = os.path.join(d, "m.json"), os.path.join(d, "r.json")
            with open(m, "w") as fh:
                json.dump({"roster": r, "policy": POLICY}, fh)
            for body, code, skipped in ((done(r, status="blocked", review={"rounds": 3}), 2, True),
                                        (dict(self.raised(r, 3), status="blocked"), 0, False)):
                with open(rc, "w") as fh:
                    json.dump(body, fh)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(receipt.main(["blocked-escalation", "--manifest", m, "--receipt", rc]), code)
                self.assertEqual(json.loads(out.getvalue())["skipped"], skipped)
        self.assertEqual(receipt.skip_kind(None), None)
        self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip(
            {"roster": r}, {"status": "blocked", "blocked_kind": "review_limit"}, POLICY)), "missing_record")
        self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip(
            {"roster": r}, done(r, status="blocked", review={"rounds": 3}), POLICY)), "escalation_skipped")
        changed = copy.deepcopy(POLICY)
        changed["lanes"]["M"]["implement_tier"] = "heavy"
        self.assertEqual(receipt.skip_kind(receipt.blocked_escalation_skip(
            {"roster": r}, done(r, status="blocked", review={"rounds": 3}), changed)), "unverifiable")

    def test_round_three_night_qwen_without_escalation_is_rejected(self):
        r = roster(now=NIGHT)
        if r["escalation"]:
            self.assertFalse(self.check(r, done(r, review={"rounds": 3}))[0])
            self.assertTrue(self.check(r, self.raised(r, 3))[0])

    def test_transcript_verification_and_alias_exception(self):
        r = roster(switch="off")  # Claude 리뷰어
        alias = {"verified_from_transcript": False, "alias_only": True}
        self.assertFalse(self.check(r, done(r, review={"verified_from_transcript": False}))[0])
        self.assertTrue(self.check(r, done(r, review=alias))[0])
        high = roster(lane="L", switch="off")
        self.assertFalse(self.check(high, done(high, review=alias))[0])
        # 별칭만 확인됐다는 표시는 검증 플래그와 함께 있어도 L 줄에서는 인정하지 않는다.
        self.assertFalse(self.check(high, done(high, review={"alias_only": True}))[0])
        # 진행 중에 L로 올라간 실행도 마찬가지다.
        self.assertFalse(self.check(r, done(r, lane="L", review=alias))[0])
        qwen = roster(now=NIGHT)
        self.assertFalse(self.check(qwen, done(qwen, review=alias))[0])

    def test_lane_cannot_go_down_and_fields_are_required(self):
        r = roster()
        self.assertFalse(self.check(r, done(r, lane="S"))[0])
        self.assertTrue(self.check(r, done(r, lane="L"))[0])
        broken = done(r)
        del broken["review"]["session_id"]
        self.assertTrue(any("session_id" in x for x in self.check(r, broken)[1]))
        self.assertFalse(self.check(r, {"status": "completed"})[0])

    def test_roster_survives_json_round_trip(self):
        import json
        r = json.loads(json.dumps(roster(now=NIGHT)))
        switched = done(roster(now=NIGHT, exhausted=["qwen"]),
                        fallback=[{"role": "implement", "from": "qwen", "to": "codex", "reason": "usage"}])
        self.assertEqual(self.check(r, switched)[:2], (True, []))


def node(**over):
    base = {
        "identifier": "CORE-1", "title": "태그 추가",
        "description": "## 구현 범위\n- a\n## 2. 검증 방식\n- 응답에 태그가 보인다\n",
        "state": {"name": "시작 대기", "type": "unstarted"},
        "labels": {"nodes": [{"name": "server-task"}]},
        "children": {"nodes": [], "pageInfo": {"hasNextPage": False}},
        "inverseRelations": {"nodes": [], "pageInfo": {"hasNextPage": False}},
    }
    base.update(over)
    return base


class InheritedReceiptTest(unittest.TestCase):
    H = "c" * 40

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = Path(self.tmp.name) / "runs"
        self.runs.mkdir()
        self.old = resolve.resolve(POLICY, "skills", "M", "off", DAY, [], 0, resolve.parse_burn("off"))
        self.new = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=1), [], 0, resolve.parse_burn("off"))
        self.up = self.old["escalation"]
        self.before = done(self.old, run_id="A", issue_id="JAY-1", head_sha=self.H,
                           implement={k: self.up[k] for k in ("family", "model")},
                           review={"rounds": 2}, fallback=[{"role": "implement", "from": "codex", "to": "codex", "reason": "escalation", "at": DAY.isoformat()}])
        self.rc = done(self.new, run_id="B", issue_id="JAY-1", head_sha=self.H,
                       implement={k: self.up[k] for k in ("family", "model")},
                       review={"rounds": 3, "round_heads": ["a" * 40, "b" * 40, self.H]},
                       fallback=[{"role": "implement", "from": "codex", "to": "codex", "reason": "inherited", "from_run": "A"}])
        self.save("A", self.old, self.before)

    def save(self, name, r, rc, final=True, resume_pr=None):
        import json
        directory = self.runs / name
        directory.mkdir(exist_ok=True)
        assignment = directory / "assignment.json"
        assignment.write_text(json.dumps({"roster": legacy(r), "policy": POLICY}))
        job = {"issue_id": "JAY-1", "run_id": name}
        if resume_pr:
            job["resume_pr"] = resume_pr
        (directory / "manifest.json").write_text(json.dumps({"job": job, "issue_snapshot": {"policy_assignment": str(assignment)}}))
        (directory / ("receipt.final.json" if final else "receipt.json")).write_text(json.dumps(rc))

    def check(self, rc=None, current=None):
        return receipt.validate({"roster": legacy(current or self.new), "policy": POLICY}, rc or self.rc, POLICY, runs_dir=self.runs)

    def rejected(self, reason, rc=None, current=None):
        result = self.check(rc, current)
        self.assertFalse(result[0], result)
        self.assertTrue(any(reason in item for item in result[1]), result[1])

    def test_inherited_escalation_and_owner_reset(self):
        self.assertEqual(self.check()[:2], (True, []))
        rc = copy.deepcopy(self.rc)
        rc["review"].update(rounds=1, round_heads=[self.H])
        self.assertTrue(self.check(rc)[0])
        rc["fallback"][0].update(at="invalid", policy_digest=42)
        self.assertTrue(self.check(rc)[0])

    def test_old_escalation_time_still_rejected(self):
        rc = copy.deepcopy(self.rc)
        rc["fallback"] = self.before["fallback"]
        self.assertIn("앞선 계산보다 이름", self.check(rc)[1][0])

    def test_invalid_inheritance(self):
        for key, value, why in (("head_sha", "d" * 40, "head_sha"), ("issue_id", "other", "이슈가 다름"), ("implement", dict(self.new["roles"]["implement"], session_id="impl-1"), "구현 모델 또는 to가 다름")):
            with self.subTest(key=key):
                rc = copy.deepcopy(self.rc)
                rc[key] = value
                self.rejected(why, rc)
        for name in (None, "B", "../A", ".", "..", "missing", ""):
            with self.subTest(from_run=name):
                rc = copy.deepcopy(self.rc)
                rc["fallback"][0]["from_run"] = name
                self.rejected("인계 폴더 없음" if name == "missing" else "from_run", rc)
        for key, value in (("role", "reviewer"), ("from", "claude"), ("to", "claude")):
            rc = copy.deepcopy(self.rc)
            rc["fallback"][0][key] = value
            self.rejected("구현 모델 또는 to가 다름" if key == "to" else "첫 줄", rc)
        rc = copy.deepcopy(self.rc)
        del rc["fallback"][0]["from_run"]
        self.rejected("from_run", rc)
        for role in ("implement", "reviewer"):
            rc = copy.deepcopy(self.rc)
            rc["fallback"].append(dict(rc["fallback"][0], role=role))
            self.rejected("뒤에 implement" if role == "implement" else "첫 줄", rc)
        rc = copy.deepcopy(self.rc)
        rc["fallback"].insert(0, {"role": "reviewer", "from": "claude", "to": "codex", "reason": "usage"})
        self.rejected("첫 줄", rc)
        later = copy.deepcopy(self.old)
        later["inputs"]["now"] = (DAY + datetime.timedelta(hours=2)).isoformat()
        self.save("A", later, self.before)
        self.rejected("먼저 발송되지 않음")

    def test_prior_receipt_errors_and_final_precedence(self):
        for change, why in (({"implement": {"family": "wrong", "model": "wrong"}}, "구현 모델 또는 to가 다름"),
                            ({"fallback": [{"reason": "invalid"}]}, "role 또는 reason"),
                            ({"head_sha": None}, "앞 영수증에 head_sha 없음"),
                            ({"issue_id": "other"}, "이슈가 다름")):
            with self.subTest(change=change):
                self.save("A", self.old, dict(self.before, **change))
                self.rejected(why)
        no_head = dict(self.before, head_sha=None, review={"rounds": 1, "round_heads": [self.H]})
        self.save("A", self.old, no_head)
        self.assertIn("앞 영수증에 head_sha 없음", self.check()[1][0])
        self.save("A", self.old, self.before, final=True)
        self.assertTrue(self.check()[0])

    def test_prior_blocked_receipt_without_implement(self):
        # D61(JAY-727): D61 전 차단 영수증은 implement 없이 head_sha·fallback만 남겼다.
        base = {k: self.old["roles"]["implement"][k] for k in ("family", "model")}
        blocked = done(self.old, run_id="A", issue_id="JAY-1", status="blocked", head_sha=self.H, fallback=[])
        del blocked["implement"], blocked["review"]
        rc = copy.deepcopy(self.rc)
        rc["implement"] = dict(base, session_id="impl-1")
        rc["review"].update(rounds=1, round_heads=[self.H])
        self.save("A", self.old, blocked)
        self.assertEqual(self.check(rc)[:2], (True, []))
        # fallback 키가 없어도(전환 없음) 배정 구현 모델로 본다.
        self.save("A", self.old, {k: v for k, v in blocked.items() if k != "fallback"})
        self.assertTrue(self.check(rc)[0])
        # 배정과 다른 모델을 이어받았다고 적으면 거부한다.
        self.save("A", self.old, blocked)
        self.rejected("구현 모델 또는 to가 다름", dict(rc, implement=dict(self.up, session_id="impl-1")))
        # 앞 차단 영수증의 상향 기록은 재생해 상향 구현으로 본다.
        raised = dict(blocked, review={"rounds": 2}, fallback=self.before["fallback"])
        self.save("A", self.old, raised)
        self.assertTrue(self.check(dict(rc, implement=dict(self.up, session_id="impl-1"),
                                        review=self.rc["review"]))[0])
        self.rejected("구현 모델 또는 to가 다름", rc)
        # 취소 영수증도 같다. 완료 영수증에 implement가 없으면 거부한다.
        self.save("A", self.old, dict(blocked, status="cancelled"))
        self.assertTrue(self.check(rc)[0])
        self.save("A", self.old, dict(blocked, status="completed"))
        self.rejected("차단·취소 영수증이 아님", rc)
        # 재개 실행의 차단 영수증은 남의 head를 이어받았을 수 있어 배정으로 대신하지 않는다.
        self.save("A", self.old, blocked, resume_pr="https://github.com/o/r/pull/1")
        self.rejected("앞 실행이 재개 실행", rc)

    def test_resumed_blocked_receipt_without_implement_chains(self):
        # 재개 실행이 코드 변경 없이 차단으로 끝나며 inherited를 남겼으면 implement가 없어도 체인으로 대조한다.
        base = {k: self.old["roles"]["implement"][k] for k in ("family", "model")}
        first = done(self.old, run_id="A", issue_id="JAY-1", status="blocked", head_sha=self.H, fallback=[])
        del first["implement"], first["review"]
        self.save("A", self.old, first)
        middle = {"run_id": "B", "issue_id": "JAY-1", "status": "blocked", "head_sha": self.H,
                  "fallback": [{"role": "implement", "from": "codex", "to": "codex", "reason": "inherited", "from_run": "A"}]}
        self.save("B", self.new, middle, resume_pr="https://github.com/o/r/pull/1")
        later = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=2), [], 0, resolve.parse_burn("off"))
        third = done(later, run_id="C", issue_id="JAY-1", head_sha=self.H, implement=dict(base, session_id="impl-1"),
                     review={"rounds": 1, "round_heads": [self.H]},
                     fallback=[{"role": "implement", "from": "codex", "to": "codex", "reason": "inherited", "from_run": "B"}])
        self.assertEqual(self.check(third, later)[:2], (True, []))
        # 앞 실행(A)에서 바로 이어받아도 된다.
        third["fallback"][0]["from_run"] = "A"
        self.assertTrue(self.check(third, later)[0])
        # inherited 없이 끝난 재개 차단 영수증(JAY-727의 두 번째 실행 모양)에서는 이어받을 수 없다.
        self.save("B", self.new, dict(middle, fallback=[]), resume_pr="https://github.com/o/r/pull/1")
        third["fallback"][0]["from_run"] = "B"
        self.rejected("앞 실행이 재개 실행", third, later)
        # 차단 영수증 점검(blocked-escalation)도 implement 없는 inherited 차단 영수증에서 형식 오류를 내지 않는다.
        self.assertIsNone(receipt.blocked_escalation_skip(
            {"roster": self.new, "policy": POLICY}, dict(middle, review={"rounds": 3, "round_heads": [self.H] * 3}),
            POLICY, runs_dir=self.runs))

    def test_two_hops_cycle_and_depth(self):
        self.save("B", self.new, dict(self.rc, status="blocked"))
        third = copy.deepcopy(self.rc)
        third.update(run_id="C")
        third["fallback"][0]["from_run"] = "B"
        r = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=2), [], 0, resolve.parse_burn("off"))
        self.assertTrue(self.check(third, r)[0])
        cycle = dict(self.before, fallback=[dict(self.rc["fallback"][0], from_run="B")])
        self.save("A", self.old, cycle)
        self.rejected("순환", third, r)
        # 8 inherited 간선은 허용하고 9번째는 거부한다.
        self.save("A", self.old, self.before)
        previous = "A"
        for index in range(1, 10):
            name = "hop%d" % index
            r = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=index), [], 0, resolve.parse_burn("off"))
            rc = copy.deepcopy(self.rc)
            rc.update(run_id=name)
            rc["fallback"][0]["from_run"] = previous
            self.assertTrue(self.check(rc, r)[0]) if index <= 8 else self.rejected("깊이 상한", rc, r)
            self.save(name, r, rc)
            previous = name

    def test_non_escalated_r3_and_reviewer_recalculation(self):
        # 같은 L 줄 구현의 리뷰 배정만 재계산한다.
        earlier = resolve.resolve(POLICY, "skills", "L", "off", DAY, [], 0)
        before = done(earlier, run_id="A", issue_id="JAY-1", head_sha=self.H)
        self.save("A", earlier, before)
        night = resolve.resolve(POLICY, "skills", "L", "auto", NIGHT, [], 0)
        morning = NIGHT + datetime.timedelta(hours=11)
        after = resolve.resolve(POLICY, "skills", "L", "auto", morning, [], 0)
        rc = done(after, run_id="B", issue_id="JAY-1", head_sha=self.H,
                  fallback=[self.rc["fallback"][0], {"role": "reviewer", "from": "qwen", "to": "claude", "reason": "night_window_end", "at": morning.isoformat()}])
        rc["fallback"][0] = dict(rc["fallback"][0])
        rc["implement"] = before["implement"]
        self.save("A", self.old, done(self.old, run_id="A", issue_id="JAY-1", head_sha=self.H))
        self.rejected("이번 lane이 높아", rc, night)
        self.save("A", earlier, before)
        self.assertTrue(self.check(rc, night)[0])
        new_policy = copy.deepcopy(POLICY)
        new_policy["projects"]["skills"]["cn_allowed"] = False
        rc["fallback"][1].update(reason="policy_change", at=NIGHT.isoformat(),
                                  policy_digest=resolve.policy_digest(new_policy))
        self.assertTrue(receipt.validate({"roster": legacy(night), "policy": POLICY}, rc, new_policy, runs_dir=self.runs)[0])
        # 상향 아닌 M 구현은 2회째 뒤 변경을 여전히 거부한다.
        before = done(self.old, run_id="A", issue_id="JAY-1", head_sha=self.H)
        self.save("A", self.old, before)
        rc = copy.deepcopy(self.rc)
        rc["implement"] = before["implement"]
        self.assertIn("2회째 뒤 구현 상향", self.check(rc)[1][0])

    def test_escalated_inheritance_survives_reviewer_timed_change(self):
        burn = resolve.parse_burn("codex", "heavy")
        night = resolve.resolve(POLICY, "skills", "M", "auto", NIGHT, [], 0, burn)
        morning = NIGHT + datetime.timedelta(hours=11)
        after = resolve.resolve(POLICY, "skills", "M", "auto", morning, [], 0, burn)
        rc = done(after, run_id="B", issue_id="JAY-1", head_sha=self.H,
                  implement=self.rc["implement"],
                  fallback=[self.rc["fallback"][0], {"role": "reviewer", "from": "qwen", "to": "claude", "reason": "night_window_end", "at": morning.isoformat()}])
        self.assertIsNone(after.get("escalation"))
        self.assertTrue(self.check(rc, night)[0])

    def test_early_escalation_and_chain_rounds_maximum(self):
        rc = copy.deepcopy(self.rc)
        rc["review"].update(rounds=1, round_heads=[self.H])
        for review in ({"rounds": 1}, {}, {"rounds": None}):
            self.save("A", self.old, dict(self.before, status="blocked", review=review))
            self.rejected("리뷰 횟수가 모두 2회 미만", rc)
        self.assertTrue(self.check()[0])  # 앞 review 없음 + 이번 rounds 3
        middle = copy.deepcopy(dict(rc, review=dict(rc["review"], rounds=2, round_heads=[self.H, self.H])))
        self.save("B", self.new, middle)
        rc.update(run_id="C")
        rc["fallback"][0]["from_run"] = "B"
        later = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=2), [], 0)
        self.assertTrue(self.check(rc, later)[0])  # 중간 실행의 2회도 근거다
        self.save("B", self.new, dict(middle, review={"rounds": 1}))
        self.rejected("리뷰 횟수가 모두 2회 미만", rc, later)
        self.save("A", self.old, self.before)
        self.assertTrue(self.check(rc, later)[0])  # 가장 앞 실행의 2회도 근거다

    def test_project_and_lane_must_hold_at_each_hop(self):
        different = resolve.resolve(POLICY, "homeshopick", "M", "off", DAY, [], 0)
        self.save("A", different, self.before)
        self.rejected("project가 다름")
        low = resolve.resolve(POLICY, "skills", "S", "off", DAY, [], 0)
        self.save("A", low, self.before)
        self.rejected("이번 lane이 높아")
        self.save("B", self.new, self.rc)
        third = copy.deepcopy(self.rc)
        third.update(run_id="C")
        third["fallback"][0]["from_run"] = "B"
        later = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=2), [], 0)
        self.rejected("이번 lane이 높아", third, later)

    def test_symlinks_are_permanently_unverifiable(self):
        directory = self.runs / "A"
        for path in (directory / "manifest.json", directory / "assignment.json", directory / "receipt.final.json", directory):
            with self.subTest(path=path.name):
                backup = path.with_name(path.name + ".real")
                path.rename(backup)
                path.symlink_to(backup, target_is_directory=backup.is_dir())
                try:
                    self.rejected("대조 불가: 인계 경로가 symlink임")
                    self.assertNotIsInstance(self.check()[1][0], receipt.EnvironmentReason)
                finally:
                    path.unlink()
                    backup.rename(path)

    def test_final_required_ids_json_and_path_errors(self):
        import json
        directory = self.runs / "A"
        final = directory / "receipt.final.json"
        # 살아 있는 receipt.json은 final을 대신할 수 없다.
        (directory / "receipt.json").write_text(final.read_text())
        final.unlink()
        self.rejected("앞 실행에 receipt.final.json 없음")
        final.write_text("broken")
        self.rejected("대조 불가: 인계 JSON 오류")
        for name in ("manifest.json", "receipt.final.json"):
            self.save("A", self.old, self.before)
            path = directory / name
            original = json.loads(path.read_text())
            for value in (None, "another"):
                body = copy.deepcopy(original)
                target = body["job"] if name == "manifest.json" else body
                if value is None:
                    del target["run_id"]
                else:
                    target["run_id"] = value
                path.write_text(json.dumps(body))
                self.rejected("run_id가 from_run과 다름 또는 없음")
        self.save("A", self.old, self.before)
        for name in ("manifest.json", "assignment.json", "receipt.final.json"):
            path = directory / name
            content = path.read_text()
            path.unlink()
            path.mkdir()
            self.rejected("대조 불가: 인계")
            self.assertNotIsInstance(self.check()[1][0], receipt.EnvironmentReason)
            path.rmdir()
            path.write_text(content)
        # run 폴더 대신 일반 파일이면 NotADirectoryError도 영구 거부다.
        backup = directory.with_name("A.real")
        directory.rename(backup)
        directory.write_text("file")
        try:
            self.rejected("대조 불가: 인계")
            self.assertNotIsInstance(self.check()[1][0], receipt.EnvironmentReason)
        finally:
            directory.unlink()
            backup.rename(directory)
        rc = copy.deepcopy(self.rc)
        rc["fallback"][0]["from_run"] = "x" * 129
        self.rejected("from_run이 없거나 올바르지 않음", rc)
        before = dict(self.before, run_id="x" * 128)
        self.save("x" * 128, self.old, before)
        rc["fallback"][0]["from_run"] = "x" * 128
        self.assertTrue(self.check(rc)[0])

    def test_same_family_rejection_and_inherited_reviewer_usage(self):
        switched = resolve.resolve(POLICY, "skills", "M", "off", DAY, ["codex"], 1)
        usage = {"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}
        after = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=1), ["claude"], 0)
        actual = switched["roles"]["implement"]
        before = done(switched, run_id="A", issue_id="JAY-1", head_sha=self.H,
                      implement={k: actual[k] for k in ("family", "model")},
                      fallback=[usage], review={"rounds": 2})
        self.save("A", self.old, before)
        rc = done(self.new, run_id="B", issue_id="JAY-1", head_sha=self.H,
                  implement=before["implement"], fallback=[dict(self.rc["fallback"][0], to="claude")])
        self.rejected("리뷰어가 구현과 같은 계열인데 배정이 허용하지 않음", rc)
        rc["fallback"] += [{"role": "reviewer", "from": "claude", "to": "codex", "reason": "usage"}]
        rc["review"] = done(after)["review"]
        self.assertTrue(self.check(rc)[0], self.check(rc))

    def test_escalated_inherited_reviewer_usage(self):
        burn = resolve.parse_burn("claude")
        current = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=1), [], 0, burn)
        after = resolve.resolve(POLICY, "skills", "M", "off", DAY + datetime.timedelta(hours=1), ["codex"], 0, burn)
        self.assertEqual(current["roles"]["reviewer"]["family"], "codex")
        rc = done(after, run_id="B", issue_id="JAY-1", head_sha=self.H,
                  implement=self.rc["implement"],
                  fallback=[dict(self.rc["fallback"][0], **{"from": "claude"}),
                            {"role": "reviewer", "from": "codex", "to": "claude", "reason": "usage"}])
        self.assertTrue(self.check(rc, current)[0], self.check(rc, current))

    def test_unknown_runs_and_missing_files_and_io_errors(self):
        import errno
        from unittest.mock import patch
        with self.assertRaisesRegex(receipt.Mismatch, "대조 불가"):
            receipt.replay(self.new, self.rc["fallback"], POLICY)
        with patch("builtins.open", side_effect=PermissionError(errno.EACCES, "denied")):
            result = self.check()
            self.assertIsInstance(result[1][0], receipt.EnvironmentReason)
        for filename in ("manifest.json", "assignment.json", "receipt.final.json"):
            path = self.runs / "A" / filename
            original = path.read_text()
            for content in ("broken", "{}"):
                path.write_text(content)
                self.assertFalse(self.check()[0])
                self.assertIn("대조 불가", self.check()[1][0])
            path.unlink()
            self.assertIn("대조 불가", self.check()[1][0])
            path.write_text(original)

    def test_cli_validate_and_blocked_infer_runs(self):
        import contextlib, io, json
        directory = self.runs / "B"
        directory.mkdir()
        assignment = directory / "assignment.json"
        assignment.write_text(json.dumps({"roster": legacy(self.new), "policy": POLICY}))
        path = directory / "receipt.json"
        for command, status in (("validate", "completed"), ("blocked-escalation", "blocked")):
            path.write_text(json.dumps(dict(self.rc, status=status)))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main([command, "--manifest", str(assignment), "--receipt", str(path)])
            self.assertEqual(code, 0, out.getvalue())
        self.assertIsNone(receipt.blocked_escalation_skip({"roster": self.new, "policy": POLICY}, dict(self.rc, status="blocked"), POLICY, runs_dir=self.runs))
        missing = receipt.blocked_escalation_skip({"roster": self.new, "policy": POLICY}, dict(self.rc, status="blocked"), POLICY)
        self.assertEqual(receipt.skip_kind(missing), "unverifiable")


class FromLinearTest(unittest.TestCase):
    def reasons(self, project="core-ser", repo="SaladLabInc/x", pr=False, **over):
        return preflight.check(preflight.from_linear(node(**over), repo, pr), POLICY, project)

    def test_project_settings_apply(self):
        self.assertEqual(self.reasons(), ("M", []))
        # 같은 이슈도 그 설정이 없는 프로젝트에서는 상태와 완료 기준에 걸린다.
        self.assertEqual(len(self.reasons(project="skills")[1]), 2)

    def test_relations_children_and_pr(self):
        blocked = {"nodes": [{"type": "blocks", "issue": {"identifier": "CORE-0", "state": {"type": "started"}}},
                             {"type": "related", "issue": {"identifier": "CORE-9", "state": {"type": "started"}}}],
                   "pageInfo": {"hasNextPage": False}}
        why = self.reasons(inverseRelations=blocked)[1]
        self.assertTrue(any("CORE-0" in r and "CORE-9" not in r for r in why))
        partial = {"nodes": [], "pageInfo": {"hasNextPage": True}}
        self.assertTrue(self.reasons(inverseRelations=partial)[1])
        self.assertTrue(self.reasons(children={"nodes": [{"id": "c"}], "pageInfo": {"hasNextPage": False}})[1])
        self.assertTrue(self.reasons(pr=True)[1])
        self.assertTrue(self.reasons(repo=None)[1])

    def test_partial_label_page_is_rejected(self):
        partial = {"nodes": [{"name": "server-task"}], "pageInfo": {"hasNextPage": True}}
        self.assertTrue(any("라벨" in r for r in self.reasons(labels=partial)[1]))

    def test_issue_ids_inside_criteria_are_not_predecessors(self):
        body = "**선행 이슈**\n- JAY-100\n완료 기준:\n- JAY-101 항목을 표시한다\n"
        linked = [{"identifier": "JAY-100", "state_type": "completed"}]
        base = {"identifier": "JAY-1", "title": "t", "description": body, "state": "Todo", "labels": [],
                "children": 0, "has_open_pr": False, "blocked_by": linked, "repo": "o/r"}
        self.assertEqual(preflight.check(base, POLICY, "skills"), ("M", []))
        self.assertTrue(preflight.check(dict(base, blocked_by=[]), POLICY, "skills")[1])

    def test_numbered_plain_heading_ends_at_the_next_number(self):
        self.assertTrue(self.reasons(description="1. 완료 기준\n\n2. 참고 자료\n- https://example.com/spec\n")[1])
        self.assertEqual(self.reasons(description="1. 완료 기준\n- 저장된다\n2. 참고 자료\n")[1], [])
        for indent in (" ", "  ", "   "):
            empty = indent + "1. 완료 기준\n\n2. 참고 자료\n- https://example.com/spec\n"
            self.assertTrue(self.reasons(description=empty)[1], repr(indent))
            self.assertEqual(self.reasons(description=indent + "1. 완료 기준\n- 저장된다\n")[1], [])
        self.assertEqual(self.reasons(description="## 완료 기준\n1. 저장된다\n2. 복원된다\n")[1], [])

    def test_numbered_criteria_heading(self):
        self.assertEqual(self.reasons(description="### 3) 수용 기준\n1. 저장된다\n")[1], [])
        self.assertTrue(self.reasons(description="## 검증 방식을 정한다\n- 미정\n")[1])


def test_policy_change_replay(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("TRAYCER_POLICY_SNAPSHOTS", str(tmp_path))
    old, new = copy.deepcopy(POLICY), copy.deepcopy(POLICY)
    new["projects"]["skills"]["cn_allowed"] = False
    burn = resolve.parse_burn("codex")
    r = resolve.resolve(old, "skills", "M", "auto", NIGHT, [], 0, burn)
    after = resolve.resolve(new, "skills", "M", "auto", NIGHT, [], 0, burn)
    assert (r["roles"]["reviewer"]["family"], after["roles"]["reviewer"]["family"]) == ("qwen", "claude")
    digest = resolve.save_snapshot(new)
    assert resolve.policy_digest(json.loads((tmp_path / (digest + ".json")).read_text())) == digest
    entry = {"role": "reviewer", "from": "qwen", "to": "claude", "reason": "policy_change", "at": NIGHT.isoformat(), "policy_digest": digest}
    manifest = {"roster": legacy(r), "policy": old}
    assert receipt.validate(manifest, done(after, fallback=[entry]), new)[0]
    same = dict(entry, policy_digest=resolve.policy_digest(old))
    assert "바뀌지 않음" in receipt.validate(manifest, done(after, fallback=[same]), new)[1][0]
    missing = "a" * 64
    bad = dict(entry, policy_digest=missing)
    assert "대조 불가" in receipt.validate(manifest, done(after, fallback=[bad]), new)[1][0]
    (tmp_path / (missing + ".json")).write_text(json.dumps(new))
    assert "대조 불가" in receipt.validate(manifest, done(after, fallback=[bad]), new)[1][0]
    usage = dict(entry, reason="usage")
    assert receipt.validate(manifest, done(after, fallback=[usage]), old)[0]
    del usage["policy_digest"]
    assert not receipt.validate(manifest, done(after, fallback=[usage]), old)[0]


def test_snapshot_cli_and_direct(tmp_path, monkeypatch, capsys):
    import json
    monkeypatch.setenv("TRAYCER_POLICY_SNAPSHOTS", str(tmp_path))
    monkeypatch.setattr(resolve, "load_policy", lambda *args: POLICY)
    resolve.resolve(POLICY, "skills", "M", "off", DAY)
    assert not list(tmp_path.iterdir())
    args = ["--project", "skills", "--lane", "M", "--night-roster", "off", "--burn", "off", "--now", DAY.isoformat()]
    assert resolve.main(args) == 0
    capsys.readouterr()
    path = tmp_path / (resolve.policy_digest(POLICY) + ".json")
    assert resolve.policy_digest(json.loads(path.read_text())) == path.stem
    first = path.stat().st_mtime_ns
    assert resolve.main(args) == 0
    capsys.readouterr()
    assert path.stat().st_mtime_ns == first
    invalid = tmp_path / "file"
    invalid.write_text("x")
    monkeypatch.setenv("TRAYCER_POLICY_SNAPSHOTS", str(invalid))
    assert resolve.main(args) == 0
    assert "정책 스냅숏을 남기지 못함" in capsys.readouterr().out


def test_fixed_resolver_digest_matches():
    import subprocess
    import types
    import pytest
    for _, blob in receipt.LEGACY_RESOLVERS:
        result = subprocess.run(["git", "cat-file", "blob", blob], cwd=ROOT, capture_output=True)
        if result.returncode:
            pytest.skip("legacy resolver blob unavailable: " + blob)
        fixed = types.ModuleType("fixed_resolver_test")
        fixed.__file__ = resolve.__file__
        exec(compile(result.stdout, fixed.__file__, "exec"), fixed.__dict__)
        assert fixed.policy_digest(POLICY) == resolve.policy_digest(POLICY)


def test_policy_change_switch_count_and_blocked():
    old, new = copy.deepcopy(POLICY), copy.deepcopy(POLICY)
    new["projects"]["skills"]["cn_allowed"] = False
    burn = resolve.parse_burn("codex")
    r = resolve.resolve(old, "skills", "M", "auto", NIGHT, [], 1, burn)
    change = {"role": "reviewer", "from": "qwen", "to": "claude", "reason": "policy_change", "at": NIGHT.isoformat(), "policy_digest": resolve.policy_digest(new)}
    usage = {"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}
    result, _, _ = receipt.replay(r, [change, usage], old, new)
    assert result["inputs"]["switches"] == 2
    blocked = {"status": "blocked", "blocked_kind": "review_limit", "review": {"rounds": 3}, "fallback": [change]}
    answer = receipt.blocked_escalation_skip({"roster": r, "policy": old}, blocked, new)
    assert answer == "리뷰가 3회째까지 갔는데 2회째 뒤 구현 상향(fallback reason escalation) 기록이 없음"


def test_policy_change_same_time_multiple_roles():
    old, new = copy.deepcopy(POLICY), copy.deepcopy(POLICY)
    new["projects"]["skills"]["cn_allowed"] = False
    r = resolve.resolve(old, "skills", "M", "auto", NIGHT, [], 0)
    after = resolve.resolve(new, "skills", "M", "auto", NIGHT, [], 0)
    common = {"reason": "policy_change", "at": NIGHT.isoformat(), "policy_digest": resolve.policy_digest(new)}
    entries = [dict(common, role="implement", **{"from": "qwen", "to": "codex"}),
               dict(common, role="reviewer", **{"from": "deepseek", "to": "claude"})]
    assert receipt.validate({"roster": legacy(r), "policy": old}, done(after, fallback=entries), new)[0]


def test_same_recalculation_different_reasons():
    old, new = copy.deepcopy(POLICY), copy.deepcopy(POLICY)
    new["projects"]["skills"]["primary"] = "claude"
    morning = NIGHT + datetime.timedelta(hours=11)
    r = resolve.resolve(old, "skills", "L", "auto", NIGHT, [], 0)
    result = resolve.resolve(new, "skills", "L", "auto", morning, [], 0)
    assert (receipt.family_of(r, "implement"), receipt.family_of(r, "critic"), receipt.family_of(r, "reviewer")) == ("codex", "claude", "qwen")
    common = {"at": morning.isoformat(), "policy_digest": resolve.policy_digest(new)}
    changes = [dict(common, role="implement", reason="policy_change", **{"from": "codex", "to": "claude"}),
               dict(common, role="critic", reason="policy_change", **{"from": "claude", "to": "codex"}),
               dict(common, role="reviewer", reason="night_window_end", **{"from": "qwen", "to": "codex"})]
    for entries in (changes, list(reversed(changes))):
        expected, actual, _ = receipt.replay(r, entries, old, new)
        assert actual == result["roles"]["implement"]
        assert expected["roles"] == result["roles"]


def test_new_policy_family_and_snapshot_read_error(tmp_path, monkeypatch):
    import errno
    from unittest.mock import patch
    import pytest
    old, new = copy.deepcopy(POLICY), copy.deepcopy(POLICY)
    new["families"]["newfamily"] = copy.deepcopy(new["families"]["codex"])
    new["test_roles"]["newfamily"] = copy.deepcopy(new["test_roles"]["codex"])
    new["projects"]["skills"]["primary"] = "newfamily"
    r = resolve.resolve(old, "skills", "L", "off", DAY, [], 0)
    change = {"role": "implement", "from": "codex", "to": "newfamily", "reason": "policy_change", "at": DAY.isoformat(), "policy_digest": resolve.policy_digest(new)}
    assert receipt.replay(r, [change], old, new)[1]["family"] == "newfamily"
    with patch("builtins.open", side_effect=PermissionError(errno.EACCES, "denied")):
        with pytest.raises(receipt.EnvironmentUnverifiable):
            receipt.policy_for_digest("a" * 64, [old], 1)



def test_night_end_checks_new_policy_window():
    old, new = copy.deepcopy(POLICY), copy.deepcopy(POLICY)
    new["night"]["window_kst"] = [23, 8]
    at = NIGHT.replace(day=23, hour=8, minute=30)
    r = resolve.resolve(old, "skills", "L", "auto", NIGHT, [], 0)
    entry = {"role": "reviewer", "from": "qwen", "to": "claude", "reason": "night_window_end", "at": at.isoformat(), "policy_digest": resolve.policy_digest(new)}
    result, _, _ = receipt.replay(r, [entry], old, new)
    assert receipt.family_of(result, "reviewer") == "claude"


def test_what_if_snapshot_and_repair(tmp_path, monkeypatch, capsys):
    import json
    from unittest.mock import patch
    directory = tmp_path / "snapshots"
    monkeypatch.setenv("TRAYCER_POLICY_SNAPSHOTS", str(directory))
    monkeypatch.setattr(resolve, "load_policy", lambda *args: POLICY)
    args = ["--project", "skills", "--lane", "M", "--night-roster", "off", "--burn", "off", "--now", DAY.isoformat()]
    assert resolve.main(args + ["--policy", "what-if.json"]) == 0
    assert not directory.exists()
    capsys.readouterr()
    digest = resolve.save_snapshot(POLICY)
    path = directory / (digest + ".json")
    path.write_text("corrupted")
    with patch.object(resolve.os, "fsync", wraps=resolve.os.fsync) as fsync:
        assert resolve.save_snapshot(POLICY) == digest
        fsync.assert_called_once()
    assert resolve.policy_digest(json.loads(path.read_text())) == digest
    monkeypatch.setenv("TRAYCER_POLICY_SNAPSHOTS", "")
    assert resolve.snapshot_dir() == os.path.expanduser("~/.traycer/policy-snapshots")



class LineageTest(unittest.TestCase):
    """D88b: 새 배정(roles.cross_reviewer 키)만 작성 계열마다 다른 계열의 통과 리뷰를 최종 head에서 요구한다."""
    H = "d" * 40  # 이번 최종 head
    G = "e" * 40  # 앞 실행 head

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = Path(self.tmp.name) / "runs"
        self.runs.mkdir()
        self.r = resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, None)  # 구현 Claude, 리뷰 Codex, 교차 Claude Opus
        self.save("B", "2026-12-25T11:00:00+00:00")

    def save(self, name, created, final=None, issue="JAY-1", manifest=None):
        import json
        directory = self.runs / name
        directory.mkdir(exist_ok=True)
        assignment = directory / "assignment.json"
        assignment.write_text(json.dumps({"roster": self.r, "policy": POLICY}))
        body = manifest if manifest is not None else json.dumps(
            {"job": {"issue_id": issue, "run_id": name, "created_at": created},
             "issue_snapshot": {"policy_assignment": str(assignment)}})
        (directory / "manifest.json").write_text(body)
        if final is not None:
            (directory / "receipt.final.json").write_text(json.dumps(dict(final, run_id=name)))

    def prior(self, family="codex", head=G, pr=7, **over):
        model = POLICY["families"][family]["models"]["std"]
        value = {"status": "blocked", "lane": "M", "implement": {"family": family, "model": model, "session_id": "old"},
                 "head_sha": head, "pr_number": pr}
        value.update(over)
        return value

    def rc(self, r=None, **over):
        return done(r or self.r, run_id="B", issue_id="JAY-1", head_sha=self.H, pr_number=7, **over)

    def cross(self, author="codex", role=None, **over):
        role = role or self.r["roles"]["cross_reviewer"]
        value = {"author": author, "url": "https://github.com/o/r/pull/7#issuecomment-9", "family": role["family"],
                 "model": role["model"], "session_id": "cross-1", "head_sha": self.H,
                 "unresolved_valid_findings": 0, "verified_from_transcript": True}
        value.update(over)
        return value

    def check(self, rc, r=None, runs=True):
        return receipt.validate({"roster": r or self.r, "policy": POLICY}, rc, POLICY,
                                runs_dir=self.runs if runs else None)

    def rejected(self, reason, rc, r=None):
        ok, why, _ = self.check(rc, r)
        self.assertFalse(ok, why)
        self.assertTrue(any(reason in item for item in why), why)

    def test_single_family_and_old_roster(self):
        self.assertEqual(self.check(self.rc())[:2], (True, []))
        # 새 배정은 runs 폴더가 있어야 대조한다.
        ok, why, _ = self.check(self.rc(), runs=False)
        self.assertTrue(not ok and "runs 폴더 없음" in why[0], why)
        # 옛 배정은 섞인 PR이어도 지금 compare 그대로다(소급 금지).
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior())
        self.assertEqual(receipt.validate({"roster": legacy(self.r), "policy": POLICY}, self.rc(), POLICY,
                                          runs_dir=self.runs)[:2], (True, []))
        self.assertEqual(receipt.validate({"roster": legacy(self.r), "policy": POLICY}, self.rc(), POLICY)[:2], (True, []))

    def test_codex_segment_then_claude_needs_a_cross_review(self):
        # JAY-735형: 앞 Codex 구간(통과 리뷰 없음) + 이번 Claude. Codex 코드는 Claude(cross_reviewer)가 봐야 한다.
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior())
        self.rejected("cross_reviews가 목록이 아님", self.rc())
        self.assertEqual(self.check(self.rc(cross_reviews=[self.cross()]))[:2], (True, []))
        codex = self.r["roles"]["reviewer"]
        for bad, reason in (({"family": codex["family"], "model": codex["model"]}, "모델이 배정"),
                            ({"head_sha": self.G}, "최종 head"), ({"session_id": "rev-1"}, "세션"),
                            ({"session_id": "impl-1"}, "세션"), ({"unresolved_valid_findings": 1}, "미해결"),
                            ({"verified_from_transcript": False}, "transcript"), ({"url": ""}, "문자열 필드")):
            self.rejected(reason, self.rc(cross_reviews=[self.cross(**bad)]))
        self.rejected("정확히 하나", self.rc(cross_reviews=[self.cross(), self.cross(session_id="cross-2")]))
        self.rejected("정확히 하나", self.rc(cross_reviews=[self.cross(author="claude")]))
        # 별칭 확인은 L 줄이 아닌 Claude 리뷰에서만 인정한다.
        alias = self.cross(verified_from_transcript=None, alias_only=True)
        self.assertEqual(self.check(self.rc(cross_reviews=[alias]))[:2], (True, []))
        # 필요 없는 항목은 무시한다.
        self.assertEqual(self.check(self.rc(cross_reviews=[self.cross(), {"author": "qwen"}]))[:2], (True, []))

    def test_prior_pass_at_its_head_exempts_the_segment(self):
        # JAY-735 실데이터형: 앞 blocked 영수증이 그 head(round_heads 마지막)에서 Claude 리뷰 0건이면 Codex 구간 면제.
        review = {"url": "u", "family": "claude", "model": "claude-opus-5-5", "session_id": "r", "verified_from_transcript": True,
                  "rounds": 3, "unresolved_valid_findings": 0, "round_heads": ["a" * 40, "b" * 40, self.G]}
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(review=review))
        self.assertEqual(self.check(self.rc())[:2], (True, []))
        chain = receipt.lineage(str(self.runs), "B", 7)
        self.assertEqual((chain["passed_by"], chain["authors"]), ("A", []))
        self.assertEqual(chain["segments"][0]["why"], "passed_in A")
        # 그 head에서 판정하지 않았거나 지적이 남았거나 회차가 없으면 면제하지 않는다.
        for change in ({"round_heads": ["a" * 40, "b" * 40, "c" * 40]}, {"unresolved_valid_findings": 1}, {"rounds": 0},
                       {"verified_from_transcript": False}, {"session_id": None}):
            self.save("A", "2026-12-25T10:00:00+00:00", self.prior(review=dict(review, **change)))
            self.rejected("cross_reviews", self.rc())
        # 같은 계열(Codex) 리뷰의 통과는 Codex 구간을 면제하지 않는다.
        same = dict(review, family="codex", model="gpt-6.1-sol")
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(review=same))
        self.rejected("cross_reviews", self.rc())
        # 통과 뒤에 쓴 구간은 면제하지 않는다.
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(review=review))
        self.save("A2", "2026-12-25T10:30:00+00:00", self.prior(head="f" * 40))
        self.rejected("cross_reviews", self.rc())
        self.assertEqual(self.check(self.rc(cross_reviews=[self.cross()]))[:2], (True, []))

    def test_completed_prior_cross_reviews_count_as_passes(self):
        # 앞 완료 영수증의 교차 리뷰(그 head)도 통과 계열에 든다: Codex 리뷰 + Claude 교차 리뷰면 Claude·Codex 구간 모두 면제.
        review = {"url": "u", "family": "codex", "model": "gpt-6.1-sol", "session_id": "r", "verified_from_transcript": True,
                  "rounds": 1, "unresolved_valid_findings": 0}
        cross = dict(self.cross(), head_sha=self.G)
        self.save("A0", "2026-12-25T09:00:00+00:00", self.prior())
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(family="claude", status="completed", review=review,
                                                                  cross_reviews=[cross]))
        chain = receipt.lineage(str(self.runs), "B", 7)
        self.assertEqual((chain["passed_by"], chain["authors"]), ("A", []))
        self.assertEqual(self.check(self.rc())[:2], (True, []))
        # 교차 리뷰 head가 다르면 Codex 구간은 남는다(Claude 구간은 Codex 리뷰로 면제).
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(family="claude", status="completed", review=review,
                                                                  cross_reviews=[dict(cross, head_sha=self.H)]))
        self.assertEqual(receipt.lineage(str(self.runs), "B", 7)["authors"], ["codex"])

    def test_mixed_pr_needs_two_reviews(self):
        # JAY-758형: 앞 Claude 구간(head 없음, PR 있음 → 셈) + 이번 Codex 수정. 주 리뷰 Claude, 교차 리뷰 Codex.
        r = resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, None, "claude")  # 구현 Codex
        self.r = r
        self.save("B", "2026-12-25T11:00:00+00:00")
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(family="claude", head=None))
        self.rejected("cross_reviews", self.rc(r))
        both = self.rc(r, cross_reviews=[self.cross("claude", r["roles"]["cross_reviewer"])])
        self.assertEqual(r["roles"]["cross_reviewer"]["model"], "gpt-6.1-sol")
        self.assertEqual(self.check(both, r)[:2], (True, []))

    def test_other_pr_and_unrelated_runs_are_excluded(self):
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(pr=6))
        self.save("C", "2026-12-25T10:00:00+00:00", self.prior(), issue="JAY-2")
        self.save("D", "2026-12-25T12:00:00+00:00", self.prior())  # 이번 실행보다 늦음
        self.save("E", "2026-12-25T10:00:00+00:00")  # 영수증 없음
        self.save("F", "2026-12-25T10:00:00+00:00", self.prior(head=None, pr=None))
        self.save("G", "2026-12-25T10:00:00+00:00", self.prior(fallback=[{"role": "implement", "reason": "inherited"}]))
        self.save("H", "2026-12-25T10:00:00+00:00", self.prior(implement=None))
        (self.runs / "I").mkdir()  # manifest 없음
        self.assertEqual(self.check(self.rc())[:2], (True, []))
        why = {s["run"]: s["why"] for s in receipt.lineage(str(self.runs), "B", 7)["segments"]}
        self.assertEqual(why, {"A": "other_pr", "E": "no_final", "F": "no_head_or_pr", "G": "inherited", "H": "no_implement"})
        # PR 번호를 모르면 다른 PR로 거르지 않는다.
        self.assertEqual(receipt.lineage(str(self.runs), "B")["authors"], ["codex"])

    def test_usage_switch_inside_a_prior_run_keeps_the_pre_switch_family(self):
        # Codex Sol 리뷰 P1-1 재현: 앞 실행 A가 Codex로 쓰다 사용량 소진으로 Claude로 바뀌어 막혔다(f7962f55형).
        # implement.family는 claude지만 전환 전 Codex 코드도 PR에 있으므로 이번 Claude 실행은 교차 리뷰가 필요하다.
        switch = [{"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}]
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior("claude", fallback=switch))
        chain = receipt.lineage(str(self.runs), "B", 7)
        self.assertEqual(chain["authors"], ["claude", "codex"])
        self.assertEqual([(s["family"], s["source"], s["counted"]) for s in chain["segments"]],
                         [("claude", ["implement"], True), ("codex", ["fallback"], True)])
        self.rejected("cross_reviews가 목록이 아님", self.rc())
        self.assertEqual(self.check(self.rc(cross_reviews=[self.cross()]))[:2], (True, []))
        # 다른 PR 구간이면 계열마다 똑같이 빠진다.
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior("claude", pr=6, fallback=switch))
        self.assertEqual({s["why"] for s in receipt.lineage(str(self.runs), "B", 7)["segments"]}, {"other_pr"})
        # 앞 final의 lineage.authors도 그 실행의 작성 계열이다. 형식이 틀린 값은 세지 않는다.
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior("claude", lineage={"authors": ["codex"]}))
        self.assertEqual(receipt.lineage(str(self.runs), "B", 7)["authors"], ["claude", "codex"])
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior("claude", lineage={"authors": "codex"}))
        self.assertEqual(receipt.lineage(str(self.runs), "B", 7)["authors"], ["claude"])
        # 이어받은 실행이어도 그 실행 안의 전환 전 계열은 센다. implement.family만 inherited로 빠진다.
        inherited = [{"role": "implement", "reason": "inherited"}] + switch
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior("claude", fallback=inherited))
        self.assertEqual([(s["family"], s["why"]) for s in receipt.lineage(str(self.runs), "B", 7)["segments"]],
                         [("claude", "inherited"), ("codex", None)])

    def test_prior_pass_exempts_each_family_of_a_switched_run(self):
        # A(Codex→Claude 전환) 뒤 C가 같은 PR·head에서 Codex 리뷰를 통과했다면 C까지의 Claude 구간만 면제되고,
        # Codex 구간은 통과 리뷰 계열(Codex)과 같으므로 남는다.
        switch = [{"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}]
        self.save("A", "2026-12-25T09:00:00+00:00", self.prior("claude", fallback=switch))
        reviewer = POLICY["families"]["codex"]["models"]["heavy"]
        review = {"family": "codex", "model": reviewer, "session_id": "rev-old", "head_sha": self.G,
                  "unresolved_valid_findings": 0, "verified_from_transcript": True, "rounds": 1,
                  "round_heads": [self.G]}
        self.save("C", "2026-12-25T10:00:00+00:00", self.prior("claude", status="completed", review=review))
        chain = receipt.lineage(str(self.runs), "B", 7)
        self.assertEqual(chain["passed_by"], "C")
        self.assertEqual({(s["run"], s["family"]): s["why"] for s in chain["segments"]},
                         {("A", "claude"): "passed_in C", ("A", "codex"): None, ("C", "claude"): "passed_in C"})
        self.assertEqual(chain["authors"], ["codex"])

    def test_inherited_other_family_head_is_reviewed_by_cross_reviewer(self):
        # 새 배정에서 다른 계열(Codex) head를 이어받으면 주 리뷰어는 cross_reviewer(Claude Opus)다(D85 주의가 풀림).
        before_roster = resolve.resolve(POLICY, "coo", "M", "auto", DAY - datetime.timedelta(hours=1), [], 0, None, "claude")
        self.r, current = before_roster, self.r
        prior = done(before_roster, run_id="A", issue_id="JAY-1", head_sha=self.H, pr_number=7, status="blocked")
        del prior["review"]
        self.save("A", "2026-12-25T10:00:00+00:00", prior)
        self.r = current
        impl = before_roster["roles"]["implement"]
        cross = current["roles"]["cross_reviewer"]
        rc = self.rc(implement={"family": impl["family"], "model": impl["model"]},
                     review={"family": cross["family"], "model": cross["model"]},
                     fallback=[{"role": "implement", "from": "claude", "to": "codex", "reason": "inherited", "from_run": "A"}])
        self.assertEqual(self.check(rc)[:2], (True, []))
        rejected = dict(rc, review=dict(rc["review"], family="codex", model="gpt-6.1-sol"))
        self.rejected("리뷰 모델이 배정과 다름", rejected)
        self.assertFalse(receipt.validate({"roster": legacy(current), "policy": POLICY}, rc, POLICY, runs_dir=self.runs)[0])

    def test_receipt_and_fallback_add_authors(self):
        self.rejected("cross_reviews", self.rc(lineage={"authors": ["codex"]}))
        self.assertEqual(self.check(self.rc(lineage={"authors": ["codex"]}, cross_reviews=[self.cross()]))[:2], (True, []))
        for bad in ({"authors": ["qwen"]}, {"authors": "codex"}, ["codex"]):
            self.rejected("lineage.authors", self.rc(lineage=bad))
        # 소진 전환으로 Codex가 먼저 구현하다 넘긴 실행도 Codex 작성분을 교차 리뷰한다.
        r = resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, None, "claude")  # 구현 Codex
        after = resolve.resolve(POLICY, "coo", "M", "auto", DAY, ["codex"], 1, None, "claude")  # 구현 Claude
        self.r = r
        self.save("B", "2026-12-25T11:00:00+00:00")
        switched = self.rc(after, fallback=[{"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}])
        self.rejected("cross_reviews", switched, r)
        role = after["roles"]["cross_reviewer"]
        self.assertEqual(role["family"], "claude")
        self.assertEqual(self.check(dict(switched, cross_reviews=[self.cross("codex", role)]), r)[:2], (True, []))

    def test_author_without_a_reviewer_must_stop(self):
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior(family="qwen"))
        self.rejected("review_family_conflict", self.rc(cross_reviews=[self.cross("qwen")]))

    def test_broken_or_symlinked_lineage_is_unverifiable(self):
        self.save("A", "2026-12-25T10:00:00+00:00", manifest="{not json")
        self.rejected("계보 manifest 오류 A", self.rc())
        self.save("A", "2026-12-25T10:00:00+00:00", manifest='{"job": {"issue_id": "JAY-1"}}')
        self.rejected("계보 manifest 오류 A", self.rc())
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior())
        (self.runs / "A" / "receipt.final.json").write_text("[]")
        self.rejected("계보 영수증 오류 A", self.rc())
        (self.runs / "A" / "receipt.final.json").unlink()
        os.symlink(str(self.runs / "A"), str(self.runs / "Z"))
        self.rejected("symlink", self.rc())
        os.unlink(str(self.runs / "Z"))
        for run_id in (None, "../B", ".."):
            self.rejected("run_id", dict(self.rc(), run_id=run_id))
        self.rejected("manifest 없음", dict(self.rc(), run_id="nothing"))

    def test_replay_reproduces_new_rosters(self):
        import json
        chosen = resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, None, "claude")
        self.assertEqual(receipt.replay(json.loads(json.dumps(chosen)), [], POLICY)[0], chosen)
        after = resolve.resolve(POLICY, "coo", "M", "auto", DAY, ["codex"], 1, None, "claude")
        usage = {"role": "implement", "from": "codex", "to": "claude", "reason": "usage"}
        self.assertEqual(receipt.replay(chosen, [usage], POLICY)[0], after)
        # 옛 배정(키 없음)에는 review_family를 넘기지 않는다.
        self.assertEqual(receipt.replay(legacy(chosen), [], POLICY)[0]["inputs"]["review_family"], None)

    def test_lineage_cli(self):
        import contextlib, io, json
        self.save("A", "2026-12-25T10:00:00+00:00", self.prior())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(["lineage", "--run-dir", str(self.runs / "B"), "--pr", "7"])
        result = json.loads(out.getvalue())
        self.assertEqual(code, 0, result)
        self.assertEqual((result["authors"], result["passed_by"], result["assignment"]), (["claude", "codex"], None, "new"))
        self.assertEqual(result["required"]["claude"]["model"], "gpt-6.1-sol")
        self.assertEqual(result["required"]["codex"]["model"], "claude-opus-5-5")
        self.assertEqual(result["segments"][0]["counted"], True)
        # 옛 배정에는 교차 리뷰어가 없어 null이다.
        (self.runs / "B" / "assignment.json").write_text(json.dumps({"roster": legacy(self.r), "policy": POLICY}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            receipt.main(["lineage", "--run-dir", str(self.runs / "B"), "--pr", "7"])
        result = json.loads(out.getvalue())
        self.assertEqual((result["assignment"], result["required"]["codex"]), ("legacy", None))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(["lineage", "--run-dir", str(self.runs / "nothing")])
        self.assertEqual(code, 2)
        self.assertIn("error", json.loads(out.getvalue()))


if __name__ == "__main__":
    unittest.main()


class RebaseOnlyTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, 'r')
        os.mkdir(self.repo)
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        self.git('remote', 'add', 'origin', 'git@github.com:o/r.git')
        self.git('commit', '--allow-empty', '-m', 'bootstrap')
        self.before = self.head()
        self.write('feature', 'old\n')
        self.write('other', 'base\n')
        self.git('add', '.')
        self.git('commit', '-m', 'base')
        self.b2 = self.head()
        self.git('checkout', '-b', 'pr')
        self.write('feature', 'new\n')
        self.git('commit', '-am', 'feature')
        self.h2 = self.head()
        self.git('checkout', 'main')
        self.write('other', 'main moved\n')
        self.git('commit', '-am', 'main')
        self.b3 = self.head()
        self.git('update-ref', 'refs/remotes/origin/main', self.b3)
        self.git('checkout', '-b', 'rebased')
        self.git('cherry-pick', self.h2)
        self.h3 = self.head()
        self.r = legacy(roster(switch='off'))
        self.runs = os.path.join(self.tmp.name, 'runs')
        os.makedirs(os.path.join(self.runs, 'run'))
        self.path = os.path.join(self.runs, 'run', 'manifest.json')
        self.config = {'repo_path': self.repo, 'base_branch': 'main'}
        self.manifest(self.config)
        patch = self.git('patch-id', '--stable', data=self.git('diff', '--binary', '--full-index', '--no-renames', self.b2, self.h2)).split()[0].decode()
        self.rc = done(self.r, run_id='run', head_sha=self.h3, review={'rounds': 3,
            'round_heads': [self.h2, self.h2, self.h3],
            'rebase_only': {'round2_base': self.b2, 'patch_id': patch, 'heads': {self.h3: self.b3}}})

    def git(self, *args, data=None):
        import subprocess
        return subprocess.run(['git', '-C', self.repo, *args], input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, check=True, timeout=10).stdout

    def write(self, name, content):
        with open(os.path.join(self.repo, name), 'w') as f:
            f.write(content)

    def head(self):
        return self.git('rev-parse', 'HEAD').decode().strip()

    def manifest(self, config):
        import json
        with open(self.path, 'w') as f:
            json.dump({'config': config}, f)

    def check(self):
        return receipt.compare({'roster': self.r, 'policy': POLICY}, self.rc, POLICY, runs_dir=self.runs)

    def blocked(self):
        return receipt.blocked_escalation_skip({'roster': self.r, 'policy': POLICY}, self.rc, POLICY, runs_dir=self.runs)

    def later(self, head):
        self.rc['head_sha'] = head
        self.rc['review']['round_heads'][-1] = head
        self.rc['review']['rebase_only']['heads'] = {head: self.b3}

    def test_rebase_legacy_escalated(self):
        self.assertEqual(self.check(), [])
        self.assertIsNone(self.blocked())
        del self.rc['review']['rebase_only']
        self.assertTrue(any('구현 상향' in x for x in self.check()))
        self.rc['fallback'] = [{'role': 'implement', 'from': self.r['roles']['implement']['family'],
                               'to': self.r['escalation']['family'], 'reason': 'escalation'}]
        self.rc['implement'].update({k: self.r['escalation'][k] for k in ('family', 'model')})
        self.assertEqual(self.check(), [])

    def test_merge(self):
        self.git('checkout', 'pr')
        self.git('merge', '--no-edit', 'main')
        self.later(self.head())
        self.assertEqual(self.check(), [])

    def test_content_change(self):
        self.write('feature', 'changed\n')
        self.git('commit', '-am', 'change')
        self.later(self.head())
        self.assertTrue(any('patch-id' in x for x in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_wrong_patch(self):
        self.rc['review']['rebase_only']['patch_id'] = '0' * 40
        self.assertTrue(any('patch-id' in x for x in self.check()))

    def test_forged_base(self):
        self.rc['review']['rebase_only']['heads'][self.h3] = self.h3
        self.assertTrue(any('조상' in x for x in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_unavailable(self):
        original = copy.deepcopy(self.rc)
        for kind in ('object', 'repo', 'manifest', 'symlink', 'runs'):
            with self.subTest(kind=kind):
                self.rc = copy.deepcopy(original)
                self.manifest(self.config)
                if kind == 'object':
                    self.rc['review']['rebase_only']['round2_base'] = '0' * 40
                elif kind == 'repo':
                    self.manifest(dict(self.config, repo_path='/nonexistent/d127'))
                elif kind in ('manifest', 'symlink'):
                    os.unlink(self.path)
                    if kind == 'symlink':
                        os.symlink('/nonexistent/d127', self.path)
                runs = self.runs
                if kind == 'runs':
                    self.runs = None
                self.assertTrue(self.check())
                self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')
                self.runs = runs
                if os.path.islink(self.path):
                    os.unlink(self.path)

    def test_format(self):
        proof = copy.deepcopy(self.rc['review']['rebase_only'])
        for change in ({'heads': {}}, {'heads': {self.h3: self.b3, self.h2: self.b2}},
                       {'round2_base': 'bad'}, {'patch_id': None}, {'heads': []}):
            with self.subTest(change=change):
                self.rc['review']['rebase_only'] = dict(proof, **change)
                self.assertTrue(self.check())
                self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')

    def test_post_review_head(self):
        self.rc['review']['round_heads'] = [self.h2] * 3
        self.assertIsNone(self.blocked())

    def test_mode(self):
        os.chmod(os.path.join(self.repo, 'feature'), 0o755)
        self.git('commit', '-am', 'mode')
        self.later(self.head())
        self.assertTrue(self.check())
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_core_ser(self):
        self.manifest({'repositories_root': self.tmp.name, 'base_branches': {'o/r': {'base': 'main'}}})
        self.assertEqual(self.check(), [])

    def test_origin_and_env(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {'GIT_DIR': '/nonexistent', 'GIT_WORK_TREE': '/nonexistent'}):
            self.assertEqual(self.check(), [])
        self.git('remote', 'set-url', 'origin', 'https://github.com/o/else.git')
        self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')

    def test_conflict_resolved_rebase(self):
        import subprocess
        self.git('checkout', 'main')
        self.write('feature', 'upstream conflict\n')
        self.git('commit', '-am', 'conflicting main')
        newbase = self.head()
        self.git('update-ref', 'refs/remotes/origin/main', newbase)
        self.git('checkout', 'pr')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('rebase', 'main')
        self.write('feature', 'hand resolved\n')
        self.git('add', 'feature')
        self.git('-c', 'core.editor=true', 'rebase', '--continue')
        self.later(self.head())
        self.rc['review']['rebase_only']['heads'][self.head()] = newbase
        self.assertTrue(any('patch-id' in x for x in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_git_failure_and_timeout_are_unverifiable(self):
        import subprocess
        from unittest.mock import patch
        for error in (subprocess.TimeoutExpired('git', 10), FileNotFoundError('git'),
                      subprocess.CalledProcessError(128, 'git')):
            with patch.object(receipt.subprocess, 'run', side_effect=error):
                self.assertTrue(self.check())
                self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')

    def test_all_base_ancestry_boundaries(self):
        # A real main commit that is not an ancestor of round 2 is not its base.
        self.rc['review']['rebase_only']['round2_base'] = self.b3
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')
        # A branch base preceding round2_base fails the forward-base requirement.
        self.git('checkout', '--orphan', 'unrelated')
        self.git('rm', '-rf', '.')
        self.write('unrelated', 'unrelated\n')
        self.git('add', '.')
        self.git('commit', '-m', 'unrelated')
        self.rc['review']['rebase_only']['round2_base'] = self.head()
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')


    def test_base_is_ancestor_of_its_head(self):
        self.git('checkout', 'main')
        self.write('other', 'future main\n')
        self.git('commit', '-am', 'future')
        future = self.head()
        self.git('update-ref', 'refs/remotes/origin/main', future)
        self.rc['review']['rebase_only']['heads'][self.h3] = future
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_base_cannot_precede_round2_base(self):
        self.rc['review']['rebase_only']['heads'][self.h3] = self.before
        self.assertTrue(any('조상' in x for x in self.check()))

    def test_round2_base_must_remain_on_origin(self):
        self.git('update-ref', 'refs/remotes/origin/main', self.before)
        self.assertTrue(any('조상' in x for x in self.check()))

    def test_raw_mode_guard_even_when_patch_ids_match(self):
        from unittest.mock import patch
        os.chmod(os.path.join(self.repo, 'feature'), 0o755)
        self.git('commit', '-am', 'mode')
        self.later(self.head())
        # Isolate the second guard: a patch-id collision must not waive a mode change.
        original = receipt.subprocess.run
        def run(argv, **kw):
            if 'patch-id' in argv:
                import subprocess
                return subprocess.CompletedProcess(argv, 0,
                    (self.rc['review']['rebase_only']['patch_id'] + ' 0000\n').encode())
            return original(argv, **kw)
        with patch.object(receipt.subprocess, 'run', side_effect=run):
            self.assertTrue(any('tree' in x for x in self.check()))

    def test_empty_diff_is_not_proof(self):
        self.rc['review']['round_heads'] = [self.b2, self.b2, self.b3]
        self.rc['head_sha'] = self.b3
        self.rc['review']['rebase_only']['heads'] = {self.b3: self.b3}
        self.assertTrue(any('빈 diff' in x for x in self.check()))


    def test_core_ser_preserves_repository_key_case(self):
        self.rc['review']['url'] = 'https://github.com/O/r/pull/1'
        self.manifest({'repositories_root': self.tmp.name, 'base_branches': {'O/r': {'base': 'main'}}})
        self.assertEqual(self.check(), [])

    def fixed_patch(self, base, head):
        return self.git('patch-id', '--stable', data=self.git(*receipt.REBASE_DIFF_CONFIG,
            'diff', *receipt.REBASE_DIFF_OPTIONS, '--patch', base, head, '--')).split()[0].decode()

    def whitespace_pair(self, changed, settings=None):
        self.git('checkout', '--detach', self.b2)
        self.write('feature', "print('new')\n")
        self.git('commit', '-am', 'round2 string')
        h2 = self.head()
        self.git('checkout', '--detach', self.b3)
        self.write('feature', changed)
        self.git('commit', '-am', 'round3 whitespace')
        h3 = self.head()
        patch = self.fixed_patch(self.b2, h2)
        self.assertEqual(patch, self.fixed_patch(self.b3, h3))
        self.rc['head_sha'] = h3
        self.rc['review'].update(round_heads=[h2, h2, h3], rebase_only={
            'round2_base': self.b2, 'patch_id': patch, 'heads': {h3: self.b3}})
        for key, value in (settings or {}).items():
            self.git('config', key, value)
        self.assertTrue(any('tree' in reason for reason in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_string_internal_whitespace(self):
        self.whitespace_pair("print('n ew')\n")

    def test_indentation_whitespace(self):
        self.whitespace_pair("    print('new')\n")

    def test_trailing_whitespace(self):
        self.whitespace_pair("print('new')   \n")

    def test_gitlink_with_ignore_submodules_all(self):
        self.git('checkout', 'main')
        os.mkdir(os.path.join(self.repo, 'sub'))
        self.git('update-index', '--add', '--cacheinfo', '160000', self.before, 'sub')
        self.git('commit', '-m', 'base gitlink')
        b2 = self.head()
        self.git('checkout', '-b', 'gitlink-pr')
        self.write('feature', 'new\n')
        self.git('commit', '-am', 'round2')
        h2 = self.head()
        self.git('checkout', 'main')
        self.write('other', 'base advanced\n')
        self.git('commit', '-am', 'main advanced')
        b3 = self.head()
        self.git('update-ref', 'refs/remotes/origin/main', b3)
        self.git('checkout', '-b', 'gitlink-rebase')
        self.git('cherry-pick', h2)
        self.rc['review'].update(round_heads=[h2, h2, self.head()], rebase_only={
            'round2_base': b2, 'patch_id': self.fixed_patch(b2, h2), 'heads': {self.head(): b3}})
        self.rc['head_sha'] = self.head()
        self.git('config', 'diff.ignoreSubmodules', 'all')
        self.assertEqual(self.check(), [])
        self.git('update-index', '--cacheinfo', '160000', h2, 'sub')
        self.git('-c', 'diff.ignoreSubmodules=none', 'commit', '-m', 'changed gitlink oid')
        h3 = self.head()
        self.rc['head_sha'] = h3
        self.rc['review']['round_heads'][-1] = h3
        self.rc['review']['rebase_only']['heads'] = {h3: b3}
        self.assertTrue(self.check())
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_polluted_diff_settings(self):
        attrs = os.path.join(self.tmp.name, 'attributes')
        with open(attrs, 'w') as f:
            f.write('* -diff\n')
        settings = {'diff.ignoreSubmodules': 'all', 'diff.submodule': 'log', 'diff.algorithm': 'histogram',
                    'diff.context': '0', 'diff.interHunkContext': '100', 'diff.indentHeuristic': 'true',
                    'diff.suppressBlankEmpty': 'true', 'diff.mnemonicPrefix': 'true', 'diff.noprefix': 'true',
                    'diff.relative': 'true', 'diff.wordRegex': '.', 'color.diff': 'always',
                    'diff.external': '/nonexistent/d127', 'core.quotePath': 'false',
                    'core.attributesFile': attrs, 'diff.orderFile': '/nonexistent/d127'}
        for key, value in settings.items():
            self.git('config', key, value)
        self.assertEqual(self.check(), [])
        # Fixture commits must not invoke the deliberately broken diff executable/order file.
        for key in settings:
            self.git('config', '--unset', key)
        self.whitespace_pair("print('n ew')\n", settings=settings)


    def tree_pair(self, base_content, round2_content, main_content, later_content):
        self.git('checkout', '--detach', self.b2)
        self.write('feature', base_content)
        self.git('commit', '-am', 'tree fixture base')
        b2 = self.head()
        self.write('feature', round2_content)
        self.git('commit', '-am', 'tree fixture round2')
        h2 = self.head()
        self.git('checkout', '--detach', b2)
        self.write('feature', main_content)
        self.write('other', 'main advanced again\n')
        self.git('commit', '-am', 'tree fixture main')
        b3 = self.head()
        self.git('update-ref', 'refs/remotes/origin/main', b3)
        self.write('feature', later_content)
        self.git('commit', '-am', 'tree fixture round3')
        h3 = self.head()
        patch = self.fixed_patch(b2, h2)
        self.assertEqual(patch, self.fixed_patch(b3, h3))
        self.rc['head_sha'] = h3
        self.rc['review'].update(round_heads=[h2, h2, h3], rebase_only={
            'round2_base': b2, 'patch_id': patch, 'heads': {h3: b3}})
        return b2, h2, b3, h3

    def repeated_context_pair(self):
        block = "    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return 'old'\n    e = 5\n    f = 6\n    g = 7\n    h = 8\n"
        base = 'def first():\n' + block + '\ndef second():\n' + block
        r2 = base.replace("return 'old'", "return 'new'", 1)
        r3 = base[:base.index('def second()')] + base[base.index('def second()'):].replace("return 'old'", "return 'new'")
        self.tree_pair(base, r2, base, r3)

    def test_repeated_context_hunk_moved_to_other_function(self):
        self.repeated_context_pair()
        self.assertTrue(any('tree' in x for x in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_clean_rebase_with_main_change_elsewhere_in_same_file(self):
        base = ''.join('line %d\n' % i for i in range(30))
        r2 = base.replace('line 25\n', 'feature 25\n')
        main = base.replace('line 3\n', 'main 3\n')
        self.tree_pair(base, r2, main, r2.replace('line 3\n', 'main 3\n'))
        self.assertEqual(self.check(), [])
        self.assertIsNone(self.blocked())

    def test_merge_tree_objects_are_temporary(self):
        from unittest.mock import patch
        import time
        common = os.fsdecode(self.git('rev-parse', '--git-common-dir').strip())
        objects = os.path.realpath(os.path.join(self.repo, common, 'objects'))
        def listing():
            return sorted(os.path.relpath(os.path.join(folder, f), objects)
                          for folder, _, files in os.walk(objects) for f in files)
        before = listing()
        original = receipt.subprocess.run
        calls, temporary = [], []
        def run(argv, **kwargs):
            calls.append(argv)
            if 'merge-tree' in argv:
                dest = kwargs['env']['GIT_OBJECT_DIRECTORY']
                self.assertNotEqual(os.path.realpath(dest), objects)
                self.assertIn(objects, kwargs['env']['GIT_ALTERNATE_OBJECT_DIRECTORIES'])
                temporary.append(dest)
            return original(argv, **kwargs)
        start = time.monotonic()
        with patch.object(receipt.subprocess, 'run', side_effect=run):
            self.assertEqual(self.check(), [])
        elapsed = time.monotonic() - start
        self.assertEqual(before, listing())
        self.assertTrue(temporary)
        self.assertTrue(all(not os.path.exists(p) for p in temporary))
        self.assertLessEqual(len(calls), 16)
        self.assertLess(elapsed, receipt.REBASE_VERIFY_SECONDS)

    def test_shared_budget_limits_cumulative_subprocess_delay(self):
        from unittest.mock import patch
        import time
        original = receipt.subprocess.run
        timeouts = []
        def delayed(argv, **kwargs):
            # Each delay is below the old per-process 10s limit; their sum exhausts the budget.
            timeouts.append(kwargs['timeout'])
            time.sleep(0.06)
            return original(argv, **kwargs)
        with patch.object(receipt, 'REBASE_VERIFY_SECONDS', 0.20):
            with patch.object(receipt.subprocess, 'run', side_effect=delayed):
                start = time.monotonic()
                self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')
                self.assertLess(time.monotonic() - start, 0.6)
        self.assertGreater(len(timeouts), 1)
        self.assertTrue(all(t <= .20 for t in timeouts))
        self.assertLess(timeouts[-1], timeouts[0])

    def test_merge_tree_settings_are_fixed(self):
        for key, value in {'merge.renames': 'false', 'merge.directoryRenames': 'true',
                           'merge.renormalize': 'true', 'merge.default': 'unavailable',
                           'merge.custom.driver': '/nonexistent/d127'}.items():
            self.git('config', key, value)
        self.assertEqual(self.check(), [])


    def test_merge_tree_does_not_write_novel_tree_to_product(self):
        from unittest.mock import patch
        import subprocess
        self.repeated_context_pair()
        objects = os.path.join(self.repo, '.git', 'objects')
        def listing():
            return sorted(os.path.relpath(os.path.join(d, f), objects)
                          for d, _, files in os.walk(objects) for f in files)
        before = listing()
        original = receipt.subprocess.run
        written = []
        def run(argv, **kwargs):
            result = original(argv, **kwargs)
            if 'merge-tree' in argv:
                written.append(result.stdout.strip().decode())
            return result
        with patch.object(receipt.subprocess, 'run', side_effect=run):
            self.assertTrue(self.check())
        self.assertEqual(listing(), before)
        self.assertTrue(written)
        for tree in written:
            with self.assertRaises(subprocess.CalledProcessError):
                self.git('cat-file', '-e', tree)

    def test_linked_worktree_uses_common_objects(self):
        linked = os.path.join(self.tmp.name, 'linked')
        self.git('worktree', 'add', '--detach', linked, self.h3)
        self.manifest(dict(self.config, repo_path=linked))
        self.assertEqual(self.check(), [])

    def test_conflicting_merge_tree_is_not_rebase_only(self):
        # Whitespace-normalized patch ids match, but applying round 2 onto main conflicts.
        self.tree_pair('old content\n', 'new content\n', 'old  content\n', 'new content\n')
        self.assertTrue(any('병합 충돌' in x for x in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def relocate_repo(self, name):
        moved = os.path.join(self.tmp.name, name)
        os.rename(self.repo, moved)
        self.repo = moved
        self.config['repo_path'] = moved
        self.manifest(self.config)

    def test_korean_and_space_repository_paths(self):
        for name in ('한글저장소', 'repository with spaces'):
            with self.subTest(name=name):
                self.relocate_repo(name)
                self.assertEqual(self.check(), [])
                self.assertIsNone(self.blocked())

    def test_ambiguous_alternates_paths_are_unverifiable(self):
        from unittest.mock import patch
        original = receipt.subprocess.run
        for name in ('repo:colon', 'repo\tcontrol'):
            with self.subTest(name=name):
                self.relocate_repo(name)
                def run(argv, **kwargs):
                    self.assertNotIn('merge-tree', argv)
                    return original(argv, **kwargs)
                with patch.object(receipt.subprocess, 'run', side_effect=run):
                    self.assertTrue(any('리베이스 근거 확인 실패' in x for x in self.check()))
                    self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')

    def test_merge_tree_environment_failures_are_unverifiable(self):
        from unittest.mock import patch
        import subprocess
        original = receipt.subprocess.run
        oid = b'a' * 40
        for code, output, stderr in ((1, b'', b'error: bad alternate objects'),
                                     (1, b'', b''), (128, oid, b''),
                                     (1, oid + b'\nconflict', b'fatal: unable to read object'),
                                     (0, b'', b''), (0, oid, b'warning: advisory\nerror: object read error')):
            with self.subTest(code=code, output=output, stderr=stderr):
                def run(argv, **kwargs):
                    if 'merge-tree' in argv:
                        if code:
                            raise subprocess.CalledProcessError(code, argv, output=output, stderr=stderr)
                        return subprocess.CompletedProcess(argv, code, output, stderr)
                    return original(argv, **kwargs)
                with patch.object(receipt.subprocess, 'run', side_effect=run):
                    self.assertTrue(self.check())
                    self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')

    def test_other_git_object_read_errors_are_unverifiable(self):
        from unittest.mock import patch
        import subprocess
        original = receipt.subprocess.run
        for stage in ('cat-file', 'merge-base', 'config'):
            with self.subTest(stage=stage):
                def run(argv, **kwargs):
                    if stage in argv:
                        raise subprocess.CalledProcessError(1, argv, output=b'', stderr=b'fatal: unable to read object')
                    return original(argv, **kwargs)
                with patch.object(receipt.subprocess, 'run', side_effect=run):
                    self.assertTrue(self.check())
                    self.assertEqual(receipt.skip_kind(self.blocked()), 'unverifiable')


    def test_real_git_warning_does_not_reject_valid_rebase(self):
        import subprocess
        self.git('config', 'core.fsyncObjectFiles', 'true')
        result = subprocess.run(['git', '-C', self.repo, 'rev-parse', 'HEAD'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=10)
        self.assertIn(b'warning:', result.stderr)
        self.assertIn(b'core.fsyncObjectFiles', result.stderr)
        self.assertEqual(self.check(), [])
        self.assertIsNone(self.blocked())

    def test_real_git_warning_does_not_hide_forged_base(self):
        self.git('config', 'core.fsyncObjectFiles', 'true')
        self.rc['review']['rebase_only']['heads'][self.h3] = self.h3
        self.assertTrue(any('조상' in reason for reason in self.check()))
        self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_conflict_with_advisory_stderr_is_still_mismatch(self):
        from unittest.mock import patch
        import subprocess
        original = receipt.subprocess.run
        def run(argv, **kwargs):
            if 'merge-tree' in argv:
                raise subprocess.CalledProcessError(1, argv, output=b'a' * 40 + b'\nconflict',
                                                    stderr=b'warning: advisory\nhint: details')
            return original(argv, **kwargs)
        with patch.object(receipt.subprocess, 'run', side_effect=run):
            self.assertEqual(receipt.skip_kind(self.blocked()), 'escalation_skipped')

    def test_git_stderr_classification_uses_error_line_prefix(self):
        self.assertFalse(receipt.git_stderr_error(b'warning: error: quoted text\nhint: note'))
        self.assertFalse(receipt.git_stderr_error(b'other advisory line'))
        self.assertTrue(receipt.git_stderr_error(b'warning: note\nerror: object missing'))
        self.assertTrue(receipt.git_stderr_error(b'fatal: object missing\n'))

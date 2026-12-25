import json
import datetime
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import preflight  # noqa: E402
import resolve  # noqa: E402

POLICY = resolve.load_policy(override=None)
# 배포 정책은 중국 모델을 끈다(2026-12-24). 야간 배정과 과거 영수증 재생 경로는 켠 정책으로 시험한다.
for _project in [*POLICY["projects"].values(), POLICY["default_project"]]:
    _project["cn_allowed"] = True
DAY = datetime.datetime(2026, 11, 22, 14, 0, tzinfo=resolve.KST)
NIGHT = datetime.datetime(2026, 11, 22, 23, 30, tzinfo=resolve.KST)


def run(project="skills", lane="M", switch="auto", now=DAY, exhausted=(), switches=0, burn=None):
    return resolve.resolve(POLICY, project, lane, switch, now, exhausted, switches, burn)


def families(result):
    roles = result["roles"]
    return roles["implement"]["family"], [c["family"] for c in roles["critics"]], roles["reviewer"]["family"]


class ShippedPolicyTest(unittest.TestCase):
    """저장소의 policy.json은 어느 프로젝트·줄·시각·스위치에서도 중국 모델을 배정하지 않는다(2026-12-24)."""

    def test_no_chinese_model_is_ever_assigned(self):
        shipped = resolve.load_policy(override=None)
        night = datetime.datetime(2026, 12, 24, 23, 30, tzinfo=resolve.KST)
        for project in [*shipped["projects"], "unlisted-project"]:
            for lane in shipped["lanes"]:
                for switch in ("auto", "on", "off"):
                    for exhausted in ([], ["claude"], ["codex"]):
                        out = resolve.resolve(shipped, project, lane, switch, night, exhausted, 0)
                        text = json.dumps([out["roles"], out.get("escalation"), out["mode"]])
                        for name in ("qwen", "deepseek", "night_cn"):
                            self.assertNotIn(name, text, (project, lane, switch, exhausted))


class ResolveTest(unittest.TestCase):
    def test_day_uses_project_primary_and_no_chinese_review(self):
        self.assertEqual(families(run()), ("codex", ["claude"], "claude"))
        self.assertEqual(families(run(project="core-ser")), ("claude", ["codex"], "codex"))

    def test_personal_products_build_with_claude_and_review_with_codex(self):
        # D85 (2026-12-25 owner): seoulseeing, homeshopick and coo run like core-ser.
        for project in ("seoulseeing", "homeshopick", "coo"):
            for lane in ("S", "M", "L"):
                roles = run(project=project, lane=lane, switch="off")["roles"]
                self.assertEqual(roles["coordinator"]["family"], "claude", (project, lane))
                self.assertEqual(roles["implement"]["family"], "claude", (project, lane))
                self.assertEqual(roles["reviewer"]["family"], "codex", (project, lane))
                self.assertTrue(all(c["family"] == "codex" for c in roles["critics"]), (project, lane))

    def test_chinese_models_only_inside_night_window(self):
        at = lambda h: datetime.datetime(2026, 11, 22, h, 0, tzinfo=resolve.KST)
        for project in ("skills", "core-ser", "coo"):
            for lane in ("S", "M", "L"):
                for hour in (9, 12, 18, 22):
                    roles = run(project=project, lane=lane, now=at(hour))["roles"]
                    used = [roles["implement"], roles.get("reviewer", {})] + roles["critics"]
                    used += [roles[k] for k in ("test_writer", "verifier") if k in roles]
                    self.assertFalse(any(r.get("harness") == "qwen" for r in used), (project, lane, hour))

    def test_night_auto_uses_chinese_models(self):
        result = run(now=NIGHT)
        self.assertEqual(result["mode"], "night_cn")
        self.assertEqual(families(result), ("qwen", ["deepseek"], "deepseek"))
        self.assertEqual(result["roles"]["coordinator"]["family"], "codex")

    def test_window_edges(self):
        at = lambda h: datetime.datetime(2026, 11, 22, h, 0, tzinfo=resolve.KST)
        self.assertEqual(run(now=at(22))["mode"], "day")
        self.assertEqual(run(now=at(23))["mode"], "night_cn")
        self.assertEqual(run(now=at(8))["mode"], "night_cn")
        self.assertEqual(run(now=at(9))["mode"], "day")

    def test_switch_off_removes_chinese_models_from_every_role(self):
        result = run(now=NIGHT, switch="off")
        self.assertEqual(families(result), ("codex", ["claude"], "claude"))
        used = [result["roles"]["implement"], result["roles"]["reviewer"]] + result["roles"]["critics"]
        self.assertFalse(any(r["harness"] == "qwen" for r in used))

    def test_switch_on_forces_night_roster_in_daytime(self):
        self.assertEqual(run(switch="on")["roles"]["implement"]["family"], "qwen")

    def test_high_risk_never_implements_on_chinese_models(self):
        result = run(lane="L", now=NIGHT)
        self.assertEqual(result["roles"]["implement"]["model"], "gpt-6.1-sol")
        self.assertEqual(len(result["roles"]["critics"]), 3)
        self.assertEqual({c["family"] for c in result["roles"]["critics"]}, {"claude"})
        self.assertIn("test_writer", result["roles"])
        self.assertTrue(result["limits"]["plan_approval"])

    def test_small_lane_has_no_critics_or_test_session(self):
        result = run(lane="S")
        self.assertEqual(result["roles"]["critics"], [])
        self.assertNotIn("test_writer", result["roles"])
        self.assertEqual(result["limits"]["review_rounds"], 3)

    def test_exhausted_primary_falls_back_at_same_tier(self):
        result = run(exhausted=["codex"])
        self.assertEqual(result["roles"]["implement"]["model"], "claude-sonnet-5-5")
        # 낮에는 중국 모델이 없어서 리뷰가 같은 계열(무거운 등급)로 내려간다.
        self.assertEqual(families(result), ("claude", ["claude"], "claude"))
        self.assertTrue(result["roles"]["reviewer"]["same_family"])
        night = run(now=NIGHT, exhausted=["qwen", "codex"])
        self.assertEqual(families(night), ("claude", ["deepseek"], "deepseek"))
        self.assertTrue(any("구현 전환" in note for note in result["notes"]))

    def test_fallback_keeps_author_and_checker_in_different_families(self):
        for exhausted in (["codex"], ["claude"], ["qwen"], ["qwen", "deepseek"], ["codex", "qwen"]):
            for now in (DAY, NIGHT):
                for lane in ("M", "L"):
                    result = run(lane=lane, now=now, exhausted=exhausted)
                    if result["wait"]:
                        continue
                    impl, critics, reviewer = families(result)
                    checkers = result["roles"]["critics"] + [result["roles"]["reviewer"]]
                    for checker in checkers:
                        self.assertNotIn(checker["family"], exhausted)
                        if checker["family"] == impl:
                            self.assertTrue(checker.get("same_family"), (exhausted, lane))
                            self.assertNotEqual(lane, "L")

    def test_same_family_is_last_resort_and_marked(self):
        result = run(switch="off", exhausted=["codex"])
        self.assertEqual(result["wait"], [])
        self.assertEqual(result["roles"]["implement"]["model"], "claude-sonnet-5-5")
        for checker in result["roles"]["critics"] + [result["roles"]["reviewer"]]:
            self.assertEqual(checker["model"], "claude-opus-5-5")
            self.assertTrue(checker["same_family"])
        self.assertEqual(len([note for note in result["notes"] if note != resolve.CROSS_NOTE]), 3)

    def test_high_risk_waits_instead_of_same_family(self):
        result = run(lane="L", switch="off", exhausted=["codex"])
        self.assertEqual(sorted(result["wait"]), ["critique", "review"])

    def test_other_family_is_used_before_same_family(self):
        # 리뷰: Qwen이 소진돼도 DeepSeek이 남아 있으면 같은 계열로 내려가지 않는다.
        result = run(now=NIGHT, exhausted=["claude", "qwen"])
        self.assertEqual(families(result), ("codex", ["deepseek"], "deepseek"))
        self.assertFalse(result["roles"]["reviewer"].get("same_family"))
        # critique: DeepSeek이 소진돼도 Qwen이 남아 있다(L 줄은 구현이 중국 모델이 아니다).
        result = run(lane="M", now=NIGHT, exhausted=["claude", "deepseek"])
        self.assertEqual(families(result), ("qwen", ["codex"], "codex"))
        self.assertFalse(result["roles"]["critics"][0].get("same_family"))

    def test_same_family_only_when_no_other_family_is_left(self):
        every = [[], ["claude"], ["codex"], ["qwen"], ["deepseek"], ["claude", "qwen"], ["claude", "deepseek"],
                 ["codex", "qwen"], ["codex", "deepseek"], ["qwen", "deepseek"], ["claude", "qwen", "deepseek"],
                 ["codex", "qwen", "deepseek"]]
        for exhausted in every:
            for switch in ("auto", "on", "off"):
                for now in (DAY, NIGHT):
                    result = run(switch=switch, now=now, exhausted=exhausted)
                    if "implement" in result["wait"]:
                        continue
                    impl = result["roles"]["implement"]["family"]
                    # 중국 모델은 야간 구간(auto)이나 스위치 on일 때만 후보다.
                    cn = switch == "on" or (switch == "auto" and now == NIGHT)
                    allowed = {"claude", "codex"} | ({"qwen", "deepseek"} if cn else set())
                    others = allowed - {impl} - set(exhausted)
                    checkers = result["roles"]["critics"] + [result["roles"].get("reviewer", {})]
                    for checker in checkers:
                        if checker.get("same_family"):
                            self.assertEqual(others, set(), (exhausted, switch))

    def test_high_risk_critique_never_uses_chinese_models(self):
        result = run(lane="L", now=NIGHT, exhausted=["claude", "qwen"])
        self.assertIn("critique", result["wait"])
        self.assertEqual(result["roles"]["reviewer"]["family"], "deepseek")
        for switch in ("auto", "on"):
            for now in (DAY, NIGHT):
                roles = run(lane="L", switch=switch, now=now)["roles"]
                for r in [roles["implement"], roles["test_writer"], roles["verifier"]] + roles["critics"]:
                    self.assertNotEqual(r["harness"], "qwen")

    def test_escalation_target(self):
        self.assertEqual(run()["escalation"]["model"], "gpt-6.1-sol")
        night = run(now=NIGHT)
        self.assertEqual(night["roles"]["implement"]["family"], "qwen")
        self.assertEqual(night["escalation"]["model"], "gpt-6.1-sol")
        self.assertNotEqual(night["escalation"]["family"], night["roles"]["reviewer"]["family"])
        self.assertIsNone(run(lane="L")["escalation"])

    def test_no_escalation_into_the_same_family_reviewer(self):
        result = run(switch="off", exhausted=["claude"])
        self.assertTrue(result["roles"]["reviewer"]["same_family"])
        self.assertIsNone(result["escalation"])
        for exhausted in ([], ["claude"], ["codex"], ["qwen"], ["claude", "qwen"], ["codex", "deepseek"]):
            for switch in ("auto", "on", "off"):
                for now in (DAY, NIGHT):
                    for lane in ("S", "M"):
                        result = run(lane=lane, switch=switch, now=now, exhausted=exhausted)
                        up, reviewer = result.get("escalation"), result["roles"].get("reviewer")
                        if up and reviewer:
                            self.assertNotEqual(up["family"], reviewer["family"], (exhausted, switch, lane))

    def test_switch_file_parsing(self):
        parse = resolve.parse_switch
        self.assertEqual(parse("export NIGHT_ROSTER=off\n"), "off")
        self.assertEqual(parse("# NIGHT_ROSTER=on\nNIGHT_ROSTER=off\n"), "off")
        self.assertEqual(parse('NIGHT_ROSTER="off"\n'), "off")
        self.assertEqual(parse("NIGHT_ROSTER='on'  # 강제\n"), "on")
        self.assertEqual(parse("NIGHT_ROSTER=on\nNIGHT_ROSTER=auto\n"), "auto")
        self.assertIsNone(parse("MY_NIGHT_ROSTER=on\nNIGHT_ROSTER=maybe\n"))

    def test_window_that_does_not_cross_midnight(self):
        policy = resolve.merge(POLICY, {"night": {"window_kst": [0, 9]}})
        self.assertFalse(resolve.is_night(policy, DAY))
        self.assertTrue(resolve.is_night(policy, datetime.datetime(2026, 11, 22, 3, 0, tzinfo=resolve.KST)))
        utc = datetime.timezone.utc
        self.assertTrue(resolve.is_night(POLICY, datetime.datetime(2026, 11, 22, 14, 0, tzinfo=utc)))
        self.assertFalse(resolve.is_night(POLICY, datetime.datetime(2026, 11, 22, 0, 0, tzinfo=utc)))

    def test_unknown_exhausted_family_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve.parse_exhausted("codex,bogus", POLICY)
        self.assertEqual(resolve.parse_exhausted(" codex , claude ", POLICY), ["codex", "claude"])

    def test_everything_exhausted_waits(self):
        result = run(exhausted=["codex", "claude"])
        self.assertIn("implement", result["wait"])

    def test_switch_cap(self):
        self.assertIn("implement", run(switches=3)["wait"])
        self.assertEqual(run(switches=2)["wait"], [])

    def test_unknown_project_uses_default(self):
        self.assertEqual(run(project="nope")["roles"]["implement"]["family"], "codex")


def issue(**over):
    base = {
        "identifier": "JAY-1",
        "title": "입력 대기열",
        "description": "## 완료 기준\n- 답변 중 입력이 보존된다\n",
        "state": "Todo",
        "labels": [],
        "children": 0,
        "has_open_pr": False,
        "blocked_by": [],
        "repo": "JunJuneee/seoul-seeing",
    }
    base.update(over)
    return base


class PreflightTest(unittest.TestCase):
    def reasons(self, **over):
        return preflight.check(issue(**over), POLICY)

    def test_ready_issue_passes_with_default_lane(self):
        self.assertEqual(self.reasons(), ("M", []))

    def test_lane_label(self):
        self.assertEqual(self.reasons(labels=["lane-s"])[0], "S")

    def test_blocks_on_state_label_epic_and_pr(self):
        self.assertTrue(self.reasons(state="In Progress")[1])
        self.assertTrue(self.reasons(labels=["agent-running"])[1])
        self.assertTrue(self.reasons(title="Epic: food")[1])
        self.assertTrue(self.reasons(children=2)[1])
        self.assertTrue(self.reasons(has_open_pr=True)[1])

    def test_unfinished_blocker(self):
        lane, why = self.reasons(blocked_by=[{"identifier": "JAY-558", "state_type": "unstarted"}])
        self.assertIn("JAY-558", why[0])
        self.assertEqual(self.reasons(blocked_by=[{"identifier": "JAY-558", "state_type": "completed"}])[1], [])

    def test_predecessor_written_only_in_body(self):
        body = "선행: JAY-558 완료 후 진행\n## 완료 기준\n- 재계산된다\n"
        lane, why = self.reasons(description=body)
        self.assertTrue(any("blocks 관계" in r and "JAY-558" in r for r in why))
        linked = [{"identifier": "JAY-558", "state_type": "completed"}]
        self.assertEqual(self.reasons(description=body, blocked_by=linked)[1], [])

    def test_missing_criteria_or_repo(self):
        self.assertTrue(self.reasons(description="그냥 해 주세요")[1])
        self.assertTrue(self.reasons(description="## 완료 기준\n없음")[1])
        self.assertTrue(self.reasons(repo=None)[1])

    def test_high_risk_word_needs_an_explicit_lane(self):
        body = "DB 마이그레이션 포함\n## 완료 기준\n- 적용된다\n"
        self.assertTrue(self.reasons(description=body)[1])
        self.assertEqual(self.reasons(description=body, labels=["lane-l"]), ("L", []))
        # 사람이 줄을 직접 정했으면 단어로 다시 막지 않는다.
        self.assertEqual(self.reasons(description=body, labels=["lane-m"]), ("M", []))
        self.assertEqual(self.reasons(description=body, labels=["Lane-S"]), ("S", []))

    def test_issue_ids_before_the_predecessor_word_are_references(self):
        listing = ("* JAY-370 복합 챗, JAY-371/373 derma 연결의 현재 계약·선행·소유를 확인한다.\n"
                   "## 완료 기준\n- 조사 결과가 있다\n")
        self.assertEqual(self.reasons(description=listing)[1], [])
        real = "JAY-1 explicitly requires predecessor JAY-558.\n## 완료 기준\n- 재계산된다\n"
        self.assertTrue(any("JAY-558" in r for r in self.reasons(description=real)[1]))
        titled = "## 선행: JAY-7\n내용\n## 완료 기준\n- 된다\n"
        self.assertTrue(any("JAY-7" in r for r in self.reasons(description=titled)[1]))

    def test_fully_checked_criteria_mean_nothing_is_left(self):
        done = "## 완료 기준 및 검증 (변경)\n\n- [X] 설정했다.\n- [x] 수신을 확인했다.\n"
        self.assertTrue(any("모두 체크" in r for r in self.reasons(description=done)[1]))
        partial = "## 완료 기준\n- [x] 설정했다.\n- [ ] 수신을 확인한다.\n"
        self.assertEqual(self.reasons(description=partial)[1], [])
        plain = "## 완료 기준\n- [x] 설정했다.\n- 수신을 확인한다.\n"
        self.assertEqual(self.reasons(description=plain)[1], [])
        # 목록 기호가 섞여 있어도 체크되지 않은 항목을 놓치지 않는다.
        mixed = "## 완료 기준\n- [x] 저장했다\n+ [ ] 재시작 후 복원된다\n"
        self.assertEqual(self.reasons(description=mixed)[1], [])
        plus = "## 완료 기준\n+ [x] 저장했다\n+ [X] 복원된다\n"
        self.assertTrue(any("모두 체크" in r for r in self.reasons(description=plus)[1]))
        self.assertEqual(self.reasons(description="## 완료 기준\n+ 저장된다\n")[1], [])


    def test_every_predecessor_on_the_line_is_checked(self):
        body = "선행: JAY-100, JAY-101 완료 후 진행\n## 완료 기준\n- 입력 보존\n"
        linked = [{"identifier": "JAY-100", "state_type": "completed"}]
        lane, why = self.reasons(description=body, blocked_by=linked)
        self.assertTrue(any("JAY-101" in r and "JAY-100" not in r for r in why))

    def test_predecessor_section_list(self):
        body = "## 선행 이슈\n- JAY-100\n- JAY-101\n## 완료 기준\n- 입력 보존\n"
        lane, why = self.reasons(description=body)
        self.assertTrue(any("JAY-100" in r and "JAY-101" in r for r in why))
        self.assertEqual(self.reasons(description="## 참고\n- JAY-100 과 비슷함\n## 완료 기준\n- 입력 보존\n")[1], [])

    def test_predecessor_match_ignores_case(self):
        body = "depends on jay-100\n## 완료 기준\n- 입력 보존\n"
        linked = [{"identifier": "JAY-100", "state_type": "completed"}]
        self.assertEqual(self.reasons(description=body, blocked_by=linked)[1], [])

    def test_empty_criteria_section_is_not_filled_by_a_later_list(self):
        body = "## 완료 기준\n\n## 참고 자료\n- https://example.com/spec\n"
        self.assertTrue(any("완료 기준" in r for r in self.reasons(description=body)[1]))
        self.assertEqual(self.reasons(description="**완료 기준**\n1. 저장된다\n")[1], [])
        self.assertEqual(self.reasons(description="완료 기준:\n- 저장된다\n")[1], [])

    def test_subheadings_belong_to_their_parent_section(self):
        body = "## 완료 기준\n### 정상 동작\n- 입력이 보존된다\n### 오류 처리\n- 안내가 표시된다\n"
        self.assertEqual(self.reasons(description=body)[1], [])
        self.assertEqual(self.reasons(description="## 완료 기준\n**정상 동작**\n- 입력이 보존된다\n")[1], [])
        nested = "## 선행 이슈\n### 공통 작업\n- JAY-100\n## 완료 기준\n- 입력 보존\n"
        self.assertTrue(any("JAY-100" in r for r in self.reasons(description=nested)[1]))
        # 상위 제목이 다시 나오면 섹션이 끝난다.
        ended = "### 완료 기준\n## 참고\n- 링크\n"
        self.assertTrue(any("완료 기준" in r for r in self.reasons(description=ended)[1]))
        after = "## 선행 이슈\n없음\n## 참고\n- JAY-100 과 비슷함\n## 완료 기준\n- 입력 보존\n"
        self.assertEqual(self.reasons(description=after)[1], [])

    def test_high_risk_words_match_whole_ascii_words(self):
        self.assertTrue(self.reasons(title="OAuth2 access token 검증 로직 교체")[1])
        self.assertTrue(self.reasons(title="OAuth2.0 전환")[1])
        self.assertEqual(self.reasons(title="authors 목록 정렬")[1], [])
        self.assertEqual(self.reasons(title="게시물 author 필드에 작성자 이름 표시")[1], [])
        self.assertTrue(self.reasons(title="OAuth 토큰 갱신")[1])
        self.assertTrue(self.reasons(title="auth 미들웨어 교체")[1])
        self.assertTrue(self.reasons(title="권한 검사 변경")[1])

    def test_cli_exit_codes(self):
        import io
        import json
        from unittest import mock

        def cli(payload, *args):
            out = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", out), \
                    mock.patch.object(resolve, "LOCAL_OVERRIDE", None):
                code = preflight.main(["--project", "skills", "--now", "2026-11-22T14:00",
                                       "--night-roster", "off"] + list(args))
            return code, json.loads(out.getvalue())

        self.assertEqual(cli(issue())[0], 0)
        self.assertEqual(cli(issue(state="Backlog"))[0], 2)
        code, result = cli(issue(), "--exhausted", "codex,claude")
        self.assertEqual((code, result["ok"]), (3, False))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            preflight.main(["--project", "skills", "--exhausted", "bogus"])


if __name__ == "__main__":
    unittest.main()


class BurnTest(unittest.TestCase):
    def test_burn_family_becomes_first_implementer(self):
        burn = resolve.parse_burn("claude")
        result = run(burn=burn)  # skills 기본은 Codex
        self.assertEqual(families(result), ("claude", ["codex"], "codex"))
        self.assertTrue(any("토큰 태우기" in n for n in result["notes"]))
        self.assertEqual(families(run(project="core-ser", burn=resolve.parse_burn("codex")))[0], "codex")

    def test_burn_beats_night_chinese_implementation(self):
        result = run(now=NIGHT, burn=resolve.parse_burn("claude"))
        self.assertEqual(result["roles"]["implement"]["family"], "claude")
        self.assertEqual(result["mode"], "day")

    def test_heavy_tier_and_expiry(self):
        burn = resolve.parse_burn("codex", "heavy", (DAY + datetime.timedelta(hours=1)).isoformat())
        self.assertEqual(run(burn=burn)["roles"]["implement"]["model"], "gpt-6.1-sol")
        expired = run(now=DAY + datetime.timedelta(hours=2), burn=burn)
        self.assertEqual(expired["roles"]["implement"]["model"], "gpt-6.1-terra")
        self.assertFalse(any("토큰 태우기" in n for n in expired["notes"]))

    def test_exhausted_burn_family_falls_back(self):
        result = run(burn=resolve.parse_burn("claude"), exhausted=["claude"])
        self.assertEqual(result["roles"]["implement"]["family"], "codex")

    def test_heavy_burn_keeps_tier_after_exhaustion(self):
        burn = resolve.parse_burn("claude", "heavy")
        self.assertEqual(run(burn=burn, exhausted=["claude"], switches=1)["roles"]["implement"]["model"], "gpt-6.1-sol")

    def test_preflight_reads_burn(self):
        import io
        import json
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            policy_path = os.path.join(d, "policy.json")
            with open(policy_path, "w") as f:
                json.dump(resolve.merge(POLICY, {"burn": {"switch_file": os.path.join(d, "none.env")}}), f)
            out = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO(json.dumps(issue()))), mock.patch("sys.stdout", out), \
                    mock.patch.object(resolve, "LOCAL_OVERRIDE", None), mock.patch.dict(os.environ, {"BURN_FAMILY": "claude"}):
                preflight.main(["--project", "skills", "--now", "2026-11-22T14:00", "--night-roster", "off",
                                "--policy", policy_path])
            roster = json.loads(out.getvalue())["roster"]
            self.assertEqual(roster["roles"]["implement"]["family"], "claude")
            self.assertEqual(roster["inputs"]["burn"]["family"], "claude")

    def test_burn_script_off_and_validation(self):
        import subprocess
        import tempfile
        script = os.path.join(ROOT, "scripts", "burn.sh")
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home, BURN_FAMILY="claude")
            path = os.path.join(home, ".traycer", "burn.env")
            policy = resolve.merge(POLICY, {"burn": {"switch_file": path}})
            subprocess.run(["bash", script, "codex", "--hours", "2"], env=env, check=True, capture_output=True)
            with open(path) as f:
                before = f.read()
            for bad in (["--until", "tomorrow"], ["--until", "2026-12-05T23:59"]):
                done = subprocess.run(["bash", script, "claude"] + bad, env=env, capture_output=True)
                self.assertNotEqual(done.returncode, 0, bad)
                with open(path) as f:
                    self.assertEqual(f.read(), before, bad)
            subprocess.run(["bash", script, "off"], env=env, check=True, capture_output=True)
            self.assertIsNone(resolve.read_burn(policy, env={"BURN_FAMILY": "claude"}))

    def test_parse_and_switch_file(self):
        self.assertIsNone(resolve.parse_burn("off"))
        for bad in (("qwen",), ("claude", "light"), ("claude", None, "2026-12-01T10:00")):
            with self.assertRaises(ValueError):
                resolve.parse_burn(*bad)
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "burn.env")
            with open(path, "w") as f:
                f.write("# 주석\nexport BURN_FAMILY=codex\nBURN_TIER='heavy'\n")
            policy = resolve.merge(POLICY, {"burn": {"switch_file": path}})
            self.assertEqual(resolve.read_burn(policy, env={}), {"family": "codex", "tier": "heavy", "until": None})
            os.remove(path)
            self.assertIsNone(resolve.read_burn(policy, env={}))
            self.assertEqual(resolve.read_burn(policy, env={"BURN_FAMILY": "claude"})["family"], "claude")



class ReviewFamilyTest(unittest.TestCase):
    """D88b: 이슈 라벨 review-claude·review-codex가 리뷰 계열을 정하고, 새 배정은 cross_reviewer를 늘 갖는다."""

    def test_label_sets_the_review_family(self):
        plain = run(project="coo")
        self.assertEqual(families(plain), ("claude", ["codex"], "codex"))
        self.assertIsNone(plain["inputs"]["review_family"])
        chosen = resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, None, "claude")
        self.assertEqual(families(chosen), ("codex", ["claude"], "claude"))
        self.assertEqual(chosen["inputs"]["review_family"], "claude")
        self.assertIn("이슈 지정 리뷰 계열: claude → 구현 첫 후보 codex", chosen["notes"])
        # 태우기보다 앞선다. 지정 계열이 아닌 쪽이 소진되면 지정 계열이 구현하고 교차 리뷰가 독립성을 맡는다.
        burned = resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, resolve.parse_burn("claude"), "claude")
        self.assertEqual(burned["roles"]["implement"]["family"], "codex")
        moved = resolve.resolve(POLICY, "coo", "M", "auto", DAY, ["codex"], 1, None, "claude")
        self.assertEqual(moved["roles"]["implement"]["family"], "claude")
        with self.assertRaises(ValueError):
            resolve.resolve(POLICY, "coo", "M", "auto", DAY, [], 0, None, "qwen")

    def test_cross_reviewer_is_the_implement_family(self):
        for lane in ("S", "M", "L"):
            result = run(project="coo", lane=lane)
            cross = result["roles"]["cross_reviewer"]
            self.assertEqual((cross["family"], cross["model"]), ("claude", "claude-opus-5-5"), lane)
            self.assertIn(resolve.CROSS_NOTE, result["notes"])
        codex = run(project="skills")["roles"]["cross_reviewer"]
        self.assertEqual((codex["family"], codex["model"]), ("codex", "gpt-6.1-sol"))
        # 야간 중국 모델 구현이면 주간 짝이 없어 None이다. 키는 그래도 있다.
        night = run(now=NIGHT)
        self.assertEqual(night["roles"]["implement"]["family"], "qwen")
        self.assertIn("cross_reviewer", night["roles"])
        self.assertIsNone(night["roles"]["cross_reviewer"])
        # 대기 배정에도 키가 있다.
        self.assertIn("cross_reviewer", run(switches=9)["roles"])

    def test_preflight_reads_review_labels(self):
        self.assertEqual(preflight.review_families(issue(labels=["Review-Codex", "lane-s"]), POLICY), ["codex"])
        self.assertEqual(preflight.check(issue(labels=["review-claude"]), POLICY), ("M", []))
        lane, why = preflight.check(issue(labels=["review-claude", "review-codex"]), POLICY)
        self.assertIn("리뷰 계열 라벨이 둘 이상", why)
        # 옛 정책 스냅숏(표가 없음)도 읽는다.
        old = json.loads(json.dumps(POLICY))
        del old["intake"]["review_family_labels"]
        self.assertEqual(preflight.review_families(issue(labels=["review-claude"]), old), [])

    def test_preflight_cli_passes_the_label_to_resolve(self):
        import io
        from unittest import mock
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(issue(labels=["review-codex"])))), \
                mock.patch("sys.stdout", out), mock.patch.object(resolve, "LOCAL_OVERRIDE", None), \
                mock.patch.object(resolve, "read_burn", return_value=None):
            code = preflight.main(["--project", "coo", "--now", "2026-11-22T14:00", "--night-roster", "off"])
        roster = json.loads(out.getvalue())["roster"]
        self.assertEqual(code, 0)
        self.assertEqual(roster["inputs"]["review_family"], "codex")
        self.assertEqual(families(roster), ("claude", ["codex"], "codex"))

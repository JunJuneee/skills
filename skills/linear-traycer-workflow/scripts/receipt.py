#!/usr/bin/env python3
"""완료 영수증이 실행 명세의 배정대로 수행됐는지 대조한다. 모델을 부르지 않는다.

    receipt.py validate --manifest runs/<id>/manifest.json --receipt runs/<id>/receipt.json
    receipt.py lineage --run-dir runs/<id> [--pr N]   # 최종 리뷰 전 작성 계열과 계열별 리뷰어(D88b)

명세의 `roster`와 `policy`는 발송 때 `preflight.py`가 돌려준 값이다. PR 상태나 Linear 상태 확인은
실행기가 한다. inherited는 코드 변경 없이 앞 실행 head를 이어받은 기록이다. 영수증 경로의 부모의 부모(runs)에서
앞 manifest·배정·영수증을 읽어 대조하며 at·policy_digest는 검사하지 않는다.
새 배정(roles.cross_reviewer 키)은 같은 runs에서 같은 이슈의 앞 영수증을 읽어 작성 계열마다 다른 계열의 통과 리뷰를 요구한다.
배정 `resolver` 도장은 원장 checkout HEAD에서 닿는 resolve.py 이력이나 LEGACY_RESOLVERS에 있는 blob만 실행한다.
종료 코드는 0 통과, 2 불일치(읽을 수 없는 입력 포함)다.
"""
import argparse
import datetime
import json
import os
import re
import sys
import subprocess
import stat
import types
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve as resolver  # noqa: E402

LANE_RANK = {"S": 0, "M": 1, "L": 2}
FALLBACK_ROLES = ("implement", "reviewer", "critic")


class Mismatch(Exception):
    pass


class EnvironmentUnverifiable(Mismatch):
    pass


class EnvironmentReason(str):
    """Keep the environment classification through validate's public return shape."""


# 운영 checkout ~/Desktop/github/skills reflog 기준. D30 이후 발송에는 도장이 있어 표는 늘지 않는다.
# 첫 시각 이전 무도장 roster는 대조 불가(실데이터 없음).
LEGACY_RESOLVERS = [
    ("2026-11-22T16:25:34+09:00", "07aa08027fe147f100f072ea9f350450ea8ac4e4"),
    ("2026-12-02T08:13:13+09:00", "d622f66f061a9dd681e5ef6d06303f4206c91312"),
]
_RESOLVERS = {}
_HISTORY = {}


def resolver_history(git, scripts):
    """Blob ids resolve.py had in commits reachable from the current HEAD (merges included). Raises on git failure."""
    head = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii", "replace").strip()
    key = (scripts, head)
    if key not in _HISTORY:
        out = git("log", "--full-history", "-m", "--raw", "--no-abbrev", "--format=", head, "--", "resolve.py")
        blobs = set()
        for line in out.decode("utf-8", "replace").splitlines():
            if line.startswith(":"):
                fields = line.split("\t", 1)[0].split()
                blobs.update(value.lower() for value in fields[2:4] if re.fullmatch(r"[0-9a-fA-F]{40}", value))
        blobs.discard("0" * 40)
        _HISTORY[key] = frozenset(blobs)
    return _HISTORY[key]


def resolver_for(roster):
    """Select exactly the dispatch-time resolver, or fail closed."""
    stamp = roster.get("resolver")
    stamped = isinstance(stamp, str) and re.fullmatch(r"[0-9a-fA-F]{40}", stamp)
    blob = stamp.lower() if stamped else None
    scripts = os.path.dirname(os.path.abspath(__file__))
    def git(*args):
        return subprocess.check_output(["git", "-C", scripts, *args], stderr=subprocess.PIPE, timeout=10)
    try:
        if not stamped:
            now = datetime.datetime.fromisoformat(roster["inputs"]["now"])
            if now.tzinfo is None:
                raise ValueError("발송 시각에 시간대가 없음")
            blob = next((value for at, value in reversed(LEGACY_RESOLVERS)
                         if datetime.datetime.fromisoformat(at) <= now), None)
            if blob is None:
                raise ValueError("발송 시각에 해당하는 원장 코드 없음")
        if blob == resolver.CODE_ID:
            return resolver
        # 원장 이력(지금 HEAD에서 닿는 resolve.py)이나 고정 표의 blob만 실행한다(D38). 이미 읽은 모듈도 매번 다시 본다.
        if blob not in {value for _, value in LEGACY_RESOLVERS}:
            try:
                history = resolver_history(git, scripts)
            except (OSError, subprocess.SubprocessError) as exc:
                raise EnvironmentUnverifiable(type(exc).__name__) from exc
            if blob not in history:
                raise ValueError("도장 blob이 resolve.py 이력에 없음")
        if blob not in _RESOLVERS:
            try:
                source = git("cat-file", "blob", blob)
            except subprocess.CalledProcessError:
                # 객체가 없는 것과 저장소 자체를 읽을 수 없는 경우를 분리한다.
                try:
                    git("rev-parse", "--git-dir")
                except (OSError, subprocess.SubprocessError) as exc:
                    raise EnvironmentUnverifiable(type(exc).__name__) from exc
                raise
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise EnvironmentUnverifiable(type(exc).__name__) from exc
            if resolver.git_blob_id(source) != blob:
                raise ValueError("blob 해시가 일치하지 않음")
            mod = types.ModuleType("_ledger_resolve_" + blob)
            mod.__file__ = os.path.join(scripts, "resolve.py")
            exec(compile(source, mod.__file__, "exec"), mod.__dict__)
            if not callable(getattr(mod, "resolve", None)):
                raise ValueError("resolve 함수가 없음")
            mod.CODE_ID = blob
            _RESOLVERS[blob] = mod
        return _RESOLVERS[blob]
    except EnvironmentUnverifiable as exc:
        raise EnvironmentUnverifiable("대조 불가(원장 버전 %s): %s" % ((blob or "unknown")[:12], exc)) from exc
    except (Exception, SystemExit) as exc:
        raise Mismatch("대조 불가(원장 버전 %s): %s" % ((blob or "unknown")[:12], exc)) from exc


def call_resolver(mod, function, *args):
    try:
        return function(*args)
    except (Exception, SystemExit) as exc:
        if mod is resolver:
            raise
        raise Mismatch("대조 불가(원장 버전 %s): %s" % (mod.CODE_ID[:12], type(exc).__name__)) from exc


def text(value):
    return isinstance(value, str) and bool(value.strip())


def same_role(actual, expected):
    return bool(expected) and actual["family"] == expected["family"] and actual["model"] == expected["model"]


def family_of(result, role):
    roles = result["roles"]
    if role == "critic":
        return roles["critics"][0]["family"] if roles.get("critics") else None
    return (roles.get(role) or {}).get("family")


def parse_at(value, now, index):
    """fallback 기록의 at 시각. 시간대가 있어야 하고 앞선 계산 시각보다 이르면 안 된다."""
    try:
        at = datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise Mismatch("fallback %d번: at 시각이 없거나 올바르지 않음" % index)
    if at.tzinfo is None or at < now:
        raise Mismatch("fallback %d번: at 시각이 시간대가 없거나 앞선 계산보다 이름" % index)
    return at


def policy_for_digest(digest, known, index):
    for policy in known:
        if policy is not None and resolver.policy_digest(policy) == digest:
            return policy
    try:
        with open(os.path.join(resolver.snapshot_dir(), digest + ".json"), encoding="utf-8") as f:
            policy = json.load(f)
        if resolver.policy_digest(policy) == digest:
            return policy
    except (FileNotFoundError, ValueError, TypeError):
        pass
    except OSError as exc:
        raise EnvironmentUnverifiable("대조 불가: fallback %d번 정책 스냅숏을 읽을 수 없음: %s" % (index, type(exc).__name__)) from exc
    raise Mismatch("대조 불가: fallback %d번의 정책 지문 %s를 찾을 수 없음" % (index, digest[:12]))


def inherited_implementation(roster, entry, receipt, runs_dir, current_policy, visited, review_rounds):
    """앞 실행의 배정과 영수증을 대조한다. 인계 간선은 최대 8개만 따라간다."""
    previous = entry.get("from_run")
    if (not isinstance(previous, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", previous)
            or previous in (".", "..") or previous == (receipt or {}).get("run_id")):
        raise Mismatch("inherited: from_run이 없거나 올바르지 않음")
    if runs_dir is None or receipt is None:
        raise Mismatch("대조 불가: 인계 runs 폴더 또는 이번 영수증 없음")
    seen = set(visited) | {receipt.get("run_id")}
    if previous in seen or len(visited) >= 8:
        raise Mismatch("inherited: 순환 또는 깊이 상한 8 초과")

    def reject_symlink(path):
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise Mismatch("대조 불가: 인계 경로가 symlink임: %s" % path)

    def read(path, missing_message=None):
        try:
            reject_symlink(path)
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
            raise Mismatch(missing_message or "대조 불가: 인계 파일 없음 또는 경로 오류: %s" % path) from exc
        except ValueError as exc:
            raise Mismatch("대조 불가: 인계 JSON 오류: %s" % path) from exc
        except OSError as exc:
            raise EnvironmentUnverifiable("대조 불가: 인계 파일을 읽을 수 없음: %s" % type(exc).__name__) from exc

    try:
        directory = os.path.join(runs_dir, previous)
        reject_symlink(directory)
        manifest = read(os.path.join(directory, "manifest.json"))
        assignment = manifest["issue_snapshot"]["policy_assignment"]
        if not text(assignment):
            raise Mismatch("대조 불가: 인계 배정 경로 없음")
        before_manifest = read(assignment)
        before = read(os.path.join(directory, "receipt.final.json"),
                      "대조 불가: 인계 앞 실행에 receipt.final.json 없음")
        if manifest.get("job", {}).get("run_id") != previous or before.get("run_id") != previous:
            raise Mismatch("대조 불가: 인계 manifest·영수증 run_id가 from_run과 다름 또는 없음")
        issue = receipt.get("issue_id")
        if not text(issue) or issue != manifest["job"]["issue_id"] or ("issue_id" in before and issue != before["issue_id"]):
            raise Mismatch("inherited: 앞 실행과 이슈가 다름")
        previous_roster = before_manifest["roster"]
        if previous_roster["project"] != roster["project"]:
            raise Mismatch("inherited: 앞 실행과 project가 다름")
        if LANE_RANK[previous_roster["lane"]] < LANE_RANK[roster["lane"]]:
            raise Mismatch("inherited: 앞 실행보다 이번 lane이 높아 새 구현이 필요함")
        earlier = datetime.datetime.fromisoformat(previous_roster["inputs"]["now"])
        later = datetime.datetime.fromisoformat(roster["inputs"]["now"])
        if earlier.tzinfo is None or later.tzinfo is None or earlier >= later:
            raise Mismatch("inherited: 앞 실행이 먼저 발송되지 않음")
        if before.get("head_sha") is None:
            raise Mismatch("대조 불가: 인계 앞 영수증에 head_sha 없음")
        head, old_head = receipt.get("head_sha"), before["head_sha"]
        if not (isinstance(head, str) and SHA.fullmatch(head) and isinstance(old_head, str)
                and SHA.fullmatch(old_head) and head.lower() == old_head.lower()):
            raise Mismatch("inherited: head_sha가 40자리가 아니거나 앞 실행과 다름")
        previous_policy = dispatch_policy(before_manifest, previous_roster, current_policy)
        records = before.get("fallback", [])
        if not isinstance(records, list):
            raise Mismatch("inherited: 앞 fallback이 목록이 아님")
        if "implement" not in before:
            # D61(JAY-727): D61 전 계약은 차단·취소 영수증에 implement를 요구하지 않았다. 그 head를 그 실행이
            # 직접 썼다고 볼 수 있을 때만 앞 fallback 재생 결과(기록이 없으면 배정 구현 모델)를 앞 구현으로 본다.
            # 재개 실행(job.resume_pr)은 남의 head를 코드 변경 없이 이어받았을 수 있으므로, 그 영수증이 inherited로
            # 시작해 체인으로 대조될 때만 인정한다.
            first = records[0] if records else None
            chained = isinstance(first, dict) and first.get("reason") == "inherited"
            if before.get("status") not in ("blocked", "cancelled"):
                raise Mismatch("대조 불가: 인계 앞 영수증에 implement 없음(차단·취소 영수증이 아님)")
            if manifest["job"].get("resume_pr") and not chained:
                raise Mismatch("대조 불가: 인계 앞 영수증에 implement 없음. 앞 실행이 재개 실행이라 그 head를 "
                               "구현한 모델을 배정으로 대신할 수 없음. from_run은 그 head를 구현한 실행이어야 함")
        rounds = (before.get("review") or {}).get("rounds")
        if type(rounds) is int:
            review_rounds[0] = max(review_rounds[0], rounds)
        _, actual, escalated = replay(previous_roster, records, previous_policy, current_policy,
                                      runs_dir=runs_dir, receipt=before, _visited=tuple(visited) + (previous,), _review_rounds=review_rounds)
        # implement가 없는 앞 영수증은 위에서 허용 범위를 확인했다. 이번 영수증(receipt)이 차단 영수증이거나
        # 체인 중간이면 implement가 없을 수 있고, 완료 영수증의 implement는 compare가 따로 대조한다.
        if (("implement" in before and not same_role(before["implement"], actual))
                or ("implement" in receipt and not same_role(receipt["implement"], actual))
                or entry.get("to") != actual["family"]):
            raise Mismatch("inherited: 앞 replay·앞 영수증·이번 구현 모델 또는 to가 다름")
        if escalated and review_rounds[0] < 2:
            raise Mismatch("inherited: 상향 구현인데 인계 체인과 이번 리뷰 횟수가 모두 2회 미만")
        return actual, escalated
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
        raise Mismatch("대조 불가: 인계 폴더 없음 또는 경로 오류") from exc
    except OSError as exc:
        raise EnvironmentUnverifiable("대조 불가: 인계 경로를 읽을 수 없음: %s" % type(exc).__name__) from exc
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        raise Mismatch("대조 불가: 인계 명세·배정·영수증 형식 오류: %s" % type(exc).__name__) from exc


def replay(roster, fallback, policy, current_policy=None, *, runs_dir=None, receipt=None, _visited=(), _review_rounds=None):
    """전환 기록을 순서대로 다시 계산해 (마지막 배정, 실제 구현 역할, 상향 여부)를 돌려준다.

    구현의 상태는 하나만 추적한다. 기록의 reason이 "escalation"이면 리뷰 2회째의 상향이고
    "usage"이면 사용량 소진 전환이고, "night_window_end"이면 야간 구간이 끝나 중국 모델에서 주간 배정으로
    바꾼 것이다(기록의 at 시각으로 다시 계산하며 전환 횟수에 세지 않는다).
    기록이 그 시점의 실제 배정과 맞지 않으면 Mismatch다.
    "inherited"는 앞 실행의 구현·상향 상태를 이어받고 actual을 고정한다. runs_dir와 receipt가 필요하며
    재귀 인계는 8단계까지 final 영수증으로 대조하며 같은 project·같거나 높은 앞 lane만 인정한다.
    상향 인계는 체인과 이번 실행 리뷰 횟수의 최댓값이 2 이상이어야 한다. 반환은 (마지막 배정, 실제 구현 역할, 상향 여부) 3-튜플이다.
    발송 때 계약에 없던 at 재계산은 소급하지 않으며 inputs.burn 키 유무로 판별한다.
    """
    mod = resolver_for(roster)
    known = (policy, current_policy)
    inputs = roster["inputs"]
    now = datetime.datetime.fromisoformat(inputs["now"])
    exhausted, switches = list(inputs["exhausted"]), inputs["switches"]

    def compute():
        args = [policy, roster["project"], roster["lane"], roster["night_roster"], now,
                resolver.parse_exhausted(",".join(exhausted), policy), switches]
        if "burn" in inputs or "review_family" in inputs:
            args.append(inputs.get("burn"))
        if "review_family" in inputs:  # D88b 새 배정만. 옛 blob에는 넘기지 않는다.
            args.append(inputs["review_family"])
        return call_resolver(mod, mod.resolve, *args)

    current = compute()
    if mod is not resolver:
        if json.dumps(current, sort_keys=True) != json.dumps(roster, sort_keys=True):
            raise Mismatch("대조 불가(원장 버전 %s): 발송 배정 재현 실패" % mod.CODE_ID[:12])
    actual = current["roles"].get("implement")  # 구현이 지금 돌고 있는 역할
    escalated = False
    inherited = False
    window_end = None  # (시각, 이전 구현 계열, 이전 배정, 새 지문, 이전 정책)
    for index, entry in enumerate(fallback, 1):
        if not isinstance(entry, dict):
            raise Mismatch("fallback %d번이 객체가 아님" % index)
        role, source, target, reason = entry.get("role"), entry.get("from"), entry.get("to"), entry.get("reason")
        if reason == "inherited":
            if index != 1 or role != "implement" or not text(source) or source != family_of(roster, "implement"):
                raise Mismatch("inherited: 첫 줄의 implement와 이번 배정 from이어야 함")
            if any(isinstance(item, dict) and item.get("role") == "implement" for item in fallback[1:]):
                raise Mismatch("inherited: 뒤에 implement 전환이 있음")
            if _review_rounds is None:
                # 3-튜플 반환을 유지하며 체인 전체의 회차 근거를 재귀 호출 사이에 공유한다.
                rounds = ((receipt or {}).get("review") or {}).get("rounds")
                _review_rounds = [rounds if type(rounds) is int else 0]
            actual, escalated = inherited_implementation(roster, entry, receipt, runs_dir, current_policy,
                                                         _visited, _review_rounds)
            inherited = True
            continue  # at·policy_digest는 정책 전환이 아니므로 검사하지 않는다
        if role not in FALLBACK_ROLES or reason not in ("usage", "escalation", "night_window_end", "burn_end", "policy_change"):
            raise Mismatch("fallback %d번의 role 또는 reason이 올바르지 않음" % index)
        if not actual:
            raise Mismatch("fallback %d번: 구현을 배정할 수 없는 상태(대기)에서 이어진 기록" % index)

        digest = entry.get("policy_digest")
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise Mismatch("fallback %d번: 정책 지문이 올바르지 않음" % index)
        if reason == "policy_change" and digest is None:
            raise Mismatch("fallback %d번: 정책 지문이 없음" % index)
        changed = digest is not None and digest != resolver.policy_digest(policy)
        next_policy = policy_for_digest(digest, known, index) if changed else policy
        timed_reason = reason in ("night_window_end", "burn_end", "policy_change")
        at = parse_at(entry.get("at"), now, index) if timed_reason else None
        next_digest = resolver.policy_digest(next_policy)
        grouped = bool(timed_reason and window_end and window_end[0] == at and window_end[3] == next_digest)
        source_policy = window_end[4] if grouped else policy
        if source not in source_policy["families"] or target not in next_policy["families"]:
            raise Mismatch("fallback %d번의 계열을 알 수 없음" % index)
        if reason == "policy_change" and not changed and not grouped:
            raise Mismatch("fallback %d번: 정책 지문이 바뀌지 않음" % index)

        timed_change = "burn" in inputs and entry.get("at") is not None
        if reason in ("usage", "escalation") and timed_change:
            # 기록 시각이 있으면 바뀐 뒤 배정(to)만 그 시각으로 계산한다(그사이 태우기 기한이나 야간 구간이 바뀌었을 수 있다).
            # 바뀌기 전 배정(from)은 그때 실제로 돌던 세션이므로 시각만으로 바꾸지 않는다.
            now = parse_at(entry.get("at"), now, index)
        if reason == "escalation":
            if changed:
                policy = next_policy
            fresh = compute() if timed_change or changed else current
            up = fresh.get("escalation")
            if role != "implement" or escalated or not up:
                raise Mismatch("fallback %d번: 이 시점에는 구현을 올릴 수 없음" % index)
            if source != actual["family"] or target != up["family"]:
                raise Mismatch("fallback %d번: 상향은 %s → %s 여야 함" % (index, actual["family"], up["family"]))
            # 검사를 통과한 뒤에야 그 시각의 배정으로 바꾼다. 상향 뒤 리뷰는 새 위임이므로 그때의 리뷰어를 쓴다.
            current = fresh
            actual, escalated = up, True
            continue

        if reason in ("night_window_end", "burn_end", "policy_change"):
            # 일정이 바뀌어(야간 구간 종료, 태우기 기한 종료) 배정을 다시 계산한 기록. 소진 목록·전환 횟수는 그대로 두고
            # at 시각으로 전체 배정을 다시 계산한다. 같은 시점에 여러 역할을 바꿨으면 역할마다 한 줄씩 남길 수 있다.
            if reason == "night_window_end":
                if roster["night_roster"] != "auto" or call_resolver(mod, getattr(mod, "is_night", resolver.is_night), next_policy, at):
                    raise Mismatch("fallback %d번: at 시각에 중국 모델 구간이 끝나지 않음(스위치 %s)" % (index, roster["night_roster"]))
                if not source_policy["families"][source].get("cn") or next_policy["families"][target].get("cn"):
                    raise Mismatch("fallback %d번: 야간 종료 전환은 중국 모델에서 비중국 모델로만 함" % index)
            elif reason == "burn_end":
                burn = inputs.get("burn")
                if not burn or call_resolver(mod, getattr(mod, "burn_active", resolver.burn_active), burn, at):
                    raise Mismatch("fallback %d번: at 시각에 태우기 기한이 끝나지 않음" % index)
            if reason == "policy_change" and source == target:
                raise Mismatch("fallback %d번: 계열이 바뀌지 않음" % index)
            held = actual["family"] if role == "implement" else family_of(current, role)
            if grouped:
                # 같은 재계산의 앞선 줄이 이미 배정을 바꿨다. 이전 from과 현재 to를 확인한다.
                was = window_end[1] if role == "implement" else family_of(window_end[2], role)
                if was != source or held != target:
                    raise Mismatch("fallback %d번: 같은 재계산 전 %s 배정은 %s→%s가 아님" % (index, role, source, target))
                continue
            if held != source:
                raise Mismatch("fallback %d번: 그 시점의 %s 배정은 %s가 아님" % (index, role, source))
            window_end = (at, actual["family"], current, next_digest, policy)
            now = at
            if changed:
                policy = next_policy
            current = compute()
            if inherited:
                pass  # 완료된 앞 구현은 이번 리뷰 배정 재계산과 무관하다.
            elif escalated:
                # 이미 올린 구현은 주간 배정에서도 상향이 가능해야 유지된다(같은 계열 리뷰어면 구현을 올릴 수 없음).
                up = current.get("escalation")
                if not up or (role != "implement" and up["family"] != actual["family"]):
                    raise Mismatch("fallback %d번: 올린 구현을 주간 배정에서 유지할 수 없음" % index)
                actual = up
            else:
                actual = current["roles"].get("implement")
            if not actual:
                raise Mismatch("fallback %d번: 주간 배정에 구현이 없어 대기해야 함" % index)
            if (actual["family"] if role == "implement" else family_of(current, role)) != target:
                raise Mismatch("fallback %d번: 다시 계산한 %s 배정은 %s가 아님" % (index, role, target))
            continue

        before = actual["family"]
        if (before if role == "implement" else family_of(current, role)) != source:
            raise Mismatch("fallback %d번: 그 시점의 %s 배정은 %s가 아님" % (index, role, source))
        if source not in exhausted:
            exhausted.append(source)
        if role == "implement":
            switches += 1
        if changed:
            policy = next_policy
        current = compute()
        if role == "implement":
            # 올린 경로에서는 다시 계산한 상향 대상으로만 갈 수 있다. 없으면 대기해야 한다.
            actual = current.get("escalation") if escalated else current["roles"].get("implement")
            if not actual:
                raise Mismatch("fallback %d번: 전환할 구현 배정이 없어 대기해야 함" % index)
            if actual["family"] != target:
                raise Mismatch("fallback %d번: 다시 계산한 implement 배정은 %s가 아님" % (index, target))
        else:
            if source == before and not (inherited and role == "reviewer"):
                raise Mismatch("fallback %d번: 구현 계열도 소진되는데 구현 전환으로 기록하지 않음" % index)
            if family_of(current, role) != target:
                raise Mismatch("fallback %d번: 다시 계산한 %s 배정은 %s가 아님" % (index, role, target))
    return current, actual, escalated


def dispatch_policy(manifest, roster, current_policy):
    """발송 때의 정책. 명세에 정책이 없으면 지금 정책이 그때와 같은지 지문으로 확인한다. 다르면 Mismatch."""
    mod = resolver_for(roster)
    digest = getattr(mod, "policy_digest", resolver.policy_digest)
    policy = manifest.get("policy")
    if policy is None:
        policy = current_policy
        if call_resolver(mod, digest, policy) != roster.get("policy_digest"):
            raise Mismatch("명세에 정책이 없고 현재 정책이 발송 때와 달라 대조할 수 없음")
    elif call_resolver(mod, digest, policy) != roster.get("policy_digest"):
        raise Mismatch("명세의 정책이 roster를 계산한 정책과 다름")
    return policy


SHA = re.compile(r"[0-9a-fA-F]{40}")


def round_heads_error(review, head_sha=None):
    """review.round_heads(회차별로 리뷰가 판정한 PR head)의 형식 오류 사유. 필드가 없거나 올바르면 None.

    head_sha가 문자열이면(완료 영수증) 마지막 회차의 head가 그것과 같아야 한다.
    """
    if not isinstance(review, dict) or "round_heads" not in review:
        return None
    heads, rounds = review["round_heads"], review.get("rounds")
    if not isinstance(heads, list) or not all(isinstance(h, str) and SHA.fullmatch(h) for h in heads):
        return "review.round_heads는 회차별 40자리 head SHA 목록이어야 함"
    if type(rounds) is not int or len(heads) != rounds:
        return "review.round_heads 길이(%d)가 리뷰 횟수(%s)와 다름" % (len(heads), rounds)
    if isinstance(head_sha, str) and heads and heads[-1].lower() != head_sha.lower():
        return "review.round_heads의 마지막 head가 영수증 head_sha와 다름"
    return None


# Keep coordinator commands in intake.md/review-loop.md aligned with these options.
REBASE_DIFF_CONFIG = ("-c", "core.attributesFile=/dev/null", "-c", "core.quotePath=true",
                      "-c", "diff.suppressBlankEmpty=false")
REBASE_DIFF_OPTIONS = ("--ignore-submodules=none", "--submodule=short", "--no-renames",
                       "--full-index", "--binary", "--no-color", "--no-ext-diff", "--no-textconv",
                       "--src-prefix=a/", "--dst-prefix=b/", "-U3", "--diff-algorithm=myers",
                       "--no-indent-heuristic", "--inter-hunk-context=0", "--no-relative",
                       "--word-diff=none", "--output-indicator-new=+", "--output-indicator-old=-",
                       "--output-indicator-context= ", "-O/dev/null")


REBASE_VERIFY_SECONDS = 8.0
REBASE_MERGE_CONFIG = ("-c", "core.attributesFile=/dev/null", "-c", "merge.renames=true",
                       "-c", "merge.directoryRenames=conflict", "-c", "diff.renames=true",
                       "-c", "merge.renormalize=false", "-c", "merge.default=text",
                       "-c", "merge.conflictStyle=merge", "-c", "diff.algorithm=myers")



def git_stderr_error(stderr):
    """Git warnings/hints do not invalidate rc/stdout evidence; explicit errors do."""
    return any(line.startswith((b"error:", b"fatal:")) for line in (stderr or b"").splitlines())


def rebase_only_check(review, head_sha, runs_dir, run_id):
    """D127: (verified|format|unverifiable|mismatch, reason), or None for legacy receipts.

    Product objects are read-only; merge objects are temporary. Never trust a coordinator's patch-id or ambient git environment.
    """
    if "rebase_only" not in review:
        return None
    deadline = time.monotonic() + REBASE_VERIFY_SECONDS
    evidence = review["rebase_only"]
    def sha(value):
        return isinstance(value, str) and SHA.fullmatch(value)
    heads = review.get("round_heads")
    if (round_heads_error(review) or not isinstance(heads, list) or len(heads) < 2
            or (head_sha is not None and not sha(head_sha))
            or not isinstance(evidence, dict) or not sha(evidence.get("round2_base"))
            or not sha(evidence.get("patch_id")) or not isinstance(evidence.get("heads"), dict)
            or not all(sha(k) and sha(v) for k, v in evidence["heads"].items())):
        return "format", "review.rebase_only 형식 오류(40자리 SHA·round_heads 필요)"
    later = heads[2:] + ([head_sha] if head_sha else [])
    wanted = {h.lower() for h in later if h.lower() != heads[1].lower()}
    bases = {h.lower(): b.lower() for h, b in evidence["heads"].items()}
    if set(bases) != wanted or len(bases) != len(evidence["heads"]):
        return "format", "review.rebase_only.heads 키 집합이 2회째 뒤 변경 head와 다름"
    try:
        if not runs_dir or not isinstance(run_id, str) or not RUN_NAME.fullmatch(run_id) or run_id in (".", ".."):
            raise ValueError("run 폴더 없음")
        folder = os.path.join(runs_dir, run_id)
        path = os.path.join(folder, "manifest.json")
        if os.path.islink(folder) or os.path.islink(path):
            raise ValueError("manifest 경로가 symlink")
        with open(path, encoding="utf-8") as f:
            config = json.load(f)["config"]
        match = re.match(r"^https://github\.com/([^/]+)/([^/#?]+)(?:/|$)", review.get("url", ""))
        if not match:
            raise ValueError("review.url 저장소 없음")
        owner_repo = "/".join(match.groups()).removesuffix(".git")
        repo, branch = config.get("repo_path"), config.get("base_branch")
        if not repo or not branch:
            root = config["repositories_root"]
            branch = config["base_branches"][owner_repo]["base"]
            repo = os.path.join(root, match.group(2))
        if (not isinstance(repo, str) or not os.path.isabs(repo) or not os.path.isdir(repo)
                or not isinstance(branch, str) or not branch):
            raise ValueError("저장소·base_branch 없음")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
                   GIT_ATTR_NOSYSTEM="1")
        def git(*args, data=None, extra_env=None):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("rebase verification budget", REBASE_VERIFY_SECONDS)
            result = subprocess.run(["git", "-C", repo, *args], input=data, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=min(10, remaining), check=True,
                                    env=dict(env, **(extra_env or {})))
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("rebase verification budget", REBASE_VERIFY_SECONDS)
            if git_stderr_error(result.stderr):
                raise ValueError("git stderr 오류")
            return result.stdout
        origin = git("remote", "get-url", "origin").decode().strip()
        remote = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?/?", origin)
        if not remote or remote.group(1).lower() != owner_repo.lower():
            raise ValueError("origin 저장소 불일치")
        ref = "refs/remotes/origin/" + branch
        git("check-ref-format", ref)
        base2 = evidence["round2_base"].lower()
        pairs = [(base2, heads[1].lower()), *[(b, h) for h, b in bases.items()]]
        # Batch object existence/type checks and actual head trees in one process.
        objects = sorted({ref + "^{commit}", *[x + "^{commit}" for pair in pairs for x in pair]})
        trees = [h + "^{tree}" for h in bases]
        lines = git("cat-file", "--batch-check=%(objectname) %(objecttype)",
                    data=("\n".join(objects + trees) + "\n").encode()).splitlines()
        if (len(lines) != len(objects) + len(trees)
                or any(not re.fullmatch(rb"[0-9a-f]{40} commit", line) for line in lines[:len(objects)])
                or any(not re.fullmatch(rb"[0-9a-f]{40} tree", line) for line in lines[len(objects):])):
            raise ValueError("커밋·tree 객체 없음")
        head_trees = dict(zip(bases, [line.split()[0] for line in lines[len(objects):]]))
        ancestry = [(base2, heads[1].lower()), (base2, ref)]
        for h, b in bases.items():
            ancestry.extend([(b, h), (base2, b), (b, ref)])
        for ancestor, descendant in ancestry:
            try:
                git("merge-base", "--is-ancestor", ancestor, descendant)
            except subprocess.CalledProcessError as exc:
                if exc.returncode == 1 and not git_stderr_error(exc.stderr):
                    return "mismatch", "base 출처 조상 검사 실패"
                raise
        for base, head in pairs:
            diff = git(*REBASE_DIFF_CONFIG, "diff", *REBASE_DIFF_OPTIONS, "--patch", base, head, "--")
            patch = git("patch-id", "--stable", data=diff).split()
            if not patch or patch[0].decode("ascii") != evidence["patch_id"].lower():
                return "mismatch", "patch-id 다름 또는 빈 diff"
        if bases:
            common = os.fsdecode(git("rev-parse", "--git-common-dir").removesuffix(b"\n"))
            common = os.path.realpath(os.path.join(repo, common))
            alternate_objects = os.path.join(common, "objects")
            if (":" in alternate_objects or alternate_objects.startswith('"')
                    or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in alternate_objects)):
                raise ValueError("지원하지 않는 alternates 경로")
            # Never execute repository-defined external merge drivers.
            try:
                drivers = git("config", "--null", "--name-only", "--get-regexp", r"^merge\..*\.driver$")
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1 or git_stderr_error(exc.stderr):
                    raise
                drivers = b""
            driver_config = [arg for key in drivers.split(b"\0") if key
                             for arg in ("-c", os.fsdecode(key) + "=false")]
            with tempfile.TemporaryDirectory(prefix="receipt-rebase-") as objects_dir:
                object_env = {"GIT_OBJECT_DIRECTORY": objects_dir,
                              "GIT_ALTERNATE_OBJECT_DIRECTORIES": alternate_objects}
                for head, base in bases.items():
                    merge_base = git("merge-base", "--all", base, heads[1].lower()).strip()
                    if not re.fullmatch(rb"[0-9a-f]{40}(?:\n[0-9a-f]{40})*", merge_base):
                        raise ValueError("merge-base OID 없음")
                    if merge_base != base2.encode():
                        return "mismatch", "base 출처 merge-base가 round2_base와 다름"
                    try:
                        tree = git(*REBASE_MERGE_CONFIG, *driver_config, "merge-tree", "--write-tree",
                                   base, heads[1].lower(), extra_env=object_env).strip()
                    except subprocess.CalledProcessError as exc:
                        first_line = (exc.stdout or b"").splitlines()[:1]
                        if (exc.returncode == 1 and not git_stderr_error(exc.stderr) and first_line
                                and re.fullmatch(rb"[0-9a-fA-F]{40}", first_line[0])):
                            return "mismatch", "2회째 head의 새 base 병합 충돌"
                        raise
                    if not re.fullmatch(rb"[0-9a-fA-F]{40}", tree):
                        raise ValueError("merge-tree OID 없음")
                    if tree != head_trees[head]:
                        return "mismatch", "2회째 head의 새 base 병합 tree와 실제 head tree 다름"
        return "verified", None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            subprocess.SubprocessError) as exc:
        return "unverifiable", "저장소·manifest·git 대조 불가: " + type(exc).__name__


def changed_after_round2(review, head_sha=None):
    """2회째 리뷰 뒤 구현(head)이 바뀌었는가. round_heads가 없거나 올바르지 않으면 바뀐 것으로 본다(fail closed).

    head_sha가 문자열이면 그것도 마지막 head로 본다. 차단 영수증은 마지막 리뷰 뒤에 올린 head를 적을 수 있다.
    근거 없는 main 병합도 구현 변경으로 센다. D127 git 대조는 호출부에서 별도로 적용한다.
    """
    if round_heads_error(review) is not None:
        return True
    heads = review.get("round_heads") if isinstance(review, dict) else None
    if not isinstance(heads, list) or len(heads) < 3:
        return True
    later = heads[2:] + ([head_sha] if isinstance(head_sha, str) and SHA.fullmatch(head_sha) else [])
    return any(h.lower() != heads[1].lower() for h in later)


def escalation_skip(expected, escalated, review, head_sha=None, *, rebase_verified=False):
    """리뷰가 3회째까지 갔고 2회째 지적 뒤 구현이 바뀌었다면 그 구현은 올린 모델이 했어야 한다.

    올릴 대상이 있었는데 기록이 없으면 사유를 돌려준다. 2회째 뒤 head가 그대로면(코드 변경 없이 판정·결정만
    기다렸다가 다시 확인한 리뷰) 올릴 구현이 없으므로 요구하지 않는다 (JAY-719, D26).
    """
    rounds = review.get("rounds") if isinstance(review, dict) else None
    if (type(rounds) is int and rounds >= 3 and not escalated and expected.get("escalation")
            and not rebase_verified and changed_after_round2(review, head_sha)):
        return "리뷰가 %d회째까지 갔는데 2회째 뒤 구현 상향(fallback reason escalation) 기록이 없음" % rounds
    return None


MISSING_RECORD = "리뷰 상한 차단"
UNVERIFIABLE = "대조 불가"


def skip_kind(reason):
    """점검 결과의 종류. 알림이 실제 상향 생략과 기록 누락·대조 불가를 구분해 말하게 한다."""
    if not reason:
        return None
    if reason.startswith(MISSING_RECORD):
        return "missing_record"
    if reason.startswith(UNVERIFIABLE):
        return "unverifiable"
    return "escalation_skipped"


def blocked_escalation_skip(manifest, receipt, current_policy, *, runs_dir=None):
    """blocked·cancelled 영수증용 점검. 상향을 건너뛰고 리뷰 상한까지 간 실행이면 사유, 아니면 None.

    실행기는 blocked 영수증을 원장으로 대조하지 않으므로, 운영 감시(factory-ops)가 이 함수로 찾아 알린다.
    """
    if not isinstance(manifest, dict) or "roster" not in manifest or not isinstance(receipt, dict):
        return None
    review = receipt.get("review")
    limit_kind = receipt.get("blocked_kind") == "review_limit"
    if not isinstance(review, dict) or type(review.get("rounds")) is not int:
        if limit_kind:
            return "리뷰 상한 차단(blocked_kind review_limit)인데 review·rounds 기록이 없어 상향 여부를 확인할 수 없음"
        return None
    if limit_kind and not isinstance(receipt.get("fallback", []), list):
        return "리뷰 상한 차단인데 fallback이 목록이 아님"
    if review["rounds"] < 3:
        return None
    roster = manifest["roster"]
    try:
        policy = dispatch_policy(manifest, roster, current_policy)
        expected, _actual, escalated = replay(roster, receipt.get("fallback") or [], policy, current_policy, runs_dir=runs_dir, receipt=receipt)
    except (Mismatch, KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        return "대조 불가(상향 여부를 확인할 수 없음): %s" % exc
    bad = round_heads_error(review)  # 차단은 마지막 리뷰 뒤에 head가 바뀌었을 수 있어 head_sha와 맞추지 않는다
    head_sha = receipt.get("head_sha")
    # round_heads가 있을 때만 head_sha가 판정에 쓰인다(없으면 어차피 바뀐 것으로 본다).
    if (not bad and "round_heads" in review and head_sha is not None
            and not (isinstance(head_sha, str) and SHA.fullmatch(head_sha))):
        bad = "head_sha가 40자리 SHA가 아님"
    if bad:
        return "대조 불가(상향 여부를 확인할 수 없음): %s" % bad
    proof = rebase_only_check(review, head_sha, runs_dir, receipt.get("run_id"))
    if proof and proof[0] in ("format", "unverifiable"):
        return "대조 불가(리베이스 근거 확인 실패): %s" % proof[1]
    return escalation_skip(expected, escalated, review, head_sha,
                           rebase_verified=bool(proof and proof[0] == "verified"))


RUN_NAME = re.compile(r"[A-Za-z0-9._-]{1,128}")


def _when(value):
    """시간대 있는 ISO 시각(Z 허용). 아니면 ValueError·TypeError."""
    if not isinstance(value, str):
        raise TypeError("시각이 문자열이 아님")
    at = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("시각에 시간대가 없음")
    return at


def _lineage_json(path, what, run):
    """계보 파일 하나. 없으면 None, symlink·JSON 오류는 Mismatch, 읽기 실패는 EnvironmentUnverifiable."""
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise Mismatch("대조 불가: 계보 경로가 symlink임: %s" % run)
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except ValueError as exc:
        raise Mismatch("대조 불가: 계보 %s 오류 %s" % (what, run)) from exc
    except OSError as exc:
        raise EnvironmentUnverifiable("대조 불가: 계보 파일을 읽을 수 없음: %s" % type(exc).__name__) from exc


def review_evidence_ok(item, lanes):
    """리뷰 기록의 실행 모델 확인: transcript 확인, 또는 L 줄이 아닌 Claude 리뷰의 별칭 확인(compare와 같은 규칙)."""
    if item.get("alias_only") is True:
        return item.get("family") == "claude" and "L" not in lanes
    return item.get("verified_from_transcript") is True


def _passing(item, head, lanes):
    """앞 영수증의 리뷰 항목이 그 head에서 통과한 기록인가(회차는 따로 본다)."""
    return (isinstance(item, dict) and all(text(item.get(key)) for key in ("family", "model", "session_id"))
            and type(item.get("unresolved_valid_findings")) is int and item["unresolved_valid_findings"] == 0
            and review_evidence_ok(item, lanes) and isinstance(head, str))


def passed_families(final):
    """앞 영수증이 그 head에서 리뷰를 통과했으면 통과로 인정하는 리뷰 계열들, 아니면 빈 집합(D88b '앞 통과')."""
    head = final.get("head_sha")
    head = head.lower() if isinstance(head, str) and SHA.fullmatch(head) else None
    lanes = {final.get("lane")}
    review = final.get("review")
    if not _passing(review, head, lanes) or type(review.get("rounds")) is not int or review["rounds"] < 1:
        return set()
    if final.get("status") != "completed":
        # 차단도 마지막 회차 head가 영수증 head와 같고 미해결 0건이면 그 head에서 통과로 본다(리뷰 상한 분류 ①과 같은 뜻).
        heads = review.get("round_heads")
        if not (isinstance(heads, list) and heads and isinstance(heads[-1], str) and heads[-1].lower() == head):
            return set()
        return {review["family"]}
    families = {review["family"]}
    for item in final.get("cross_reviews") or [] if isinstance(final.get("cross_reviews"), list) else []:
        other = item.get("head_sha") if isinstance(item, dict) else None
        if _passing(item, head, lanes) and isinstance(other, str) and other.lower() == head:
            families.add(item["family"])
    return families


def lineage(runs_dir, run_id, pr_number=None):
    """이번 실행보다 먼저 만든 같은 이슈 실행들의 작성 구간(D88b). compare와 `receipt.py lineage`가 같이 쓴다.

    반환은 {"segments": [...], "passed_by": run|None, "authors": [...]}다. segments는 만든 시각 순이고 앞 실행마다
    작성 계열(implement.family, 비-inherited implement 전환의 from, 형식이 맞는 lineage.authors) 하나에 한 줄이며
    source가 그 근거다. counted가 참인 구간의 계열이 authors다. 같은 PR의 그 head에서 리뷰를 통과한 가장 늦은 앞 영수증(passed_by)까지의
    구간 가운데 그 통과 리뷰 계열 중 하나와 다른 계열이 쓴 구간은 면제한다(why: passed_in <run>).
    """
    if runs_dir is None:
        raise Mismatch("대조 불가: 작성 계보를 읽을 runs 폴더 없음")
    if not isinstance(run_id, str) or not RUN_NAME.fullmatch(run_id) or run_id in (".", ".."):
        raise Mismatch("대조 불가: 계보를 읽을 이번 실행 run_id가 없거나 올바르지 않음")
    pr = pr_number if type(pr_number) is int else None
    try:
        here = _lineage_json(os.path.join(runs_dir, run_id, "manifest.json"), "manifest", run_id)
        if here is None:
            raise Mismatch("대조 불가: 계보를 읽을 이번 실행 manifest 없음: %s" % run_id)
        try:
            issue, created = here["job"]["issue_id"], _when(here["job"]["created_at"])
            if not text(issue):
                raise ValueError("issue_id 없음")
        except (KeyError, TypeError, ValueError) as exc:
            raise Mismatch("대조 불가: 계보 manifest 오류 %s" % run_id) from exc
        found = []
        for name in sorted(os.listdir(runs_dir)):
            path = os.path.join(runs_dir, name)
            if name == run_id:
                continue
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise Mismatch("대조 불가: 계보 경로가 symlink임: %s" % name)
            if not os.path.isdir(path):
                continue
            manifest = _lineage_json(os.path.join(path, "manifest.json"), "manifest", name)
            if manifest is None:
                continue
            try:
                job = manifest["job"]
                if job.get("issue_id") != issue:
                    continue
                at = _when(job["created_at"])
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise Mismatch("대조 불가: 계보 manifest 오류 %s" % name) from exc
            if at >= created:
                continue
            final = _lineage_json(os.path.join(path, "receipt.final.json"), "영수증", name)
            if final is not None and not isinstance(final, dict):
                raise Mismatch("대조 불가: 계보 영수증 오류 %s" % name)
            found.append((at, name, job["created_at"], final))
    except OSError as exc:
        raise EnvironmentUnverifiable("대조 불가: 계보 폴더를 읽을 수 없음: %s" % type(exc).__name__) from exc
    found.sort(key=lambda item: (item[0], item[1]))

    segments, stamps, passed_by, passed_at, passed = [], [], None, None, set()
    for at, name, stamp, final in found:
        base = {"run": name, "created_at": stamp, "status": None, "family": None, "head_sha": None,
                "pr_number": None, "source": [], "counted": False, "why": None}
        if final is None:
            segments.append(dict(base, why="no_final"))
            stamps.append(at)
            continue
        implement, records = final.get("implement"), final.get("fallback")
        head, number = final.get("head_sha"), final.get("pr_number")
        base.update(status=final.get("status"),
                    head_sha=head if isinstance(head, str) and SHA.fullmatch(head) else None,
                    pr_number=number if type(number) is int else None)
        first = records[0] if isinstance(records, list) and records else None
        inherited = isinstance(first, dict) and first.get("reason") == "inherited"
        # 작성 계열 = implement.family ∪ 비-inherited implement 전환의 from ∪ 형식이 맞는 lineage.authors.
        # 한 실행 안에서 사용량 전환으로 계열이 바뀌면 바뀌기 전 계열도 그 실행의 작성 구간이다.
        sources = {}
        if isinstance(implement, dict) and text(implement.get("family")):
            sources.setdefault(implement["family"], []).append("implement")
        for entry in records if isinstance(records, list) else []:
            if (isinstance(entry, dict) and entry.get("role") == "implement" and entry.get("reason") != "inherited"
                    and text(entry.get("from"))):
                sources.setdefault(entry["from"], []).append("fallback")
        extra = final.get("lineage")
        authors = extra.get("authors") if isinstance(extra, dict) else None
        if isinstance(authors, list) and all(a in resolver.DAY_PAIR for a in authors):
            for family in authors:
                sources.setdefault(family, []).append("lineage")
        if not sources:
            segments.append(dict(base, why="no_implement"))
            stamps.append(at)
        for family in sorted(sources):
            segment = dict(base, family=family, source=sorted(set(sources[family])))
            if segment["source"] == ["implement"] and inherited:
                segment["why"] = "inherited"
            elif segment["head_sha"] is None and segment["pr_number"] is None:
                segment["why"] = "no_head_or_pr"
            elif pr is not None and segment["pr_number"] is not None and segment["pr_number"] != pr:
                segment["why"] = "other_pr"
            else:
                segment["counted"] = True
            segments.append(segment)
            stamps.append(at)
        if pr is not None and base["pr_number"] == pr:
            families = passed_families(final)
            if families:
                passed_by, passed_at, passed = name, at, families
    if passed_by is not None:
        for at, segment in zip(stamps, segments):
            if segment["counted"] and at <= passed_at and any(f != segment["family"] for f in passed):
                segment.update(counted=False, why="passed_in " + passed_by)
    authors = sorted({segment["family"] for segment in segments if segment["counted"]})
    return {"segments": segments, "passed_by": passed_by, "authors": authors}


def reviewer_for(expected, family):
    """작성 계열 family의 코드를 볼 배정 리뷰어. 구현 계열이면 reviewer, 그 짝 주간 계열이면 cross_reviewer, 아니면 None."""
    roles = expected["roles"]
    implemented = (roles.get("implement") or {}).get("family")
    if family == implemented:
        return roles.get("reviewer")
    if implemented in resolver.DAY_PAIR and resolver.DAY_PAIR[implemented] == family:
        return roles.get("cross_reviewer")
    return None


def receipt_authors(receipt):
    """(영수증이 더한 작성 계열들, 형식 사유 또는 None). lineage.authors와 implement 전환 기록의 from(inherited 제외)."""
    families, problem = set(), None
    extra = receipt.get("lineage")
    if extra is not None:
        authors = extra.get("authors", []) if isinstance(extra, dict) else None
        if not isinstance(authors, list) or not all(a in resolver.DAY_PAIR for a in authors):
            problem = "영수증 lineage.authors는 claude·codex 문자열 목록이어야 함"
        else:
            families.update(authors)
    for entry in receipt.get("fallback") or []:
        if (isinstance(entry, dict) and entry.get("role") == "implement" and entry.get("reason") != "inherited"
                and text(entry.get("from"))):
            families.add(entry["from"])
    return families, problem


def validate(manifest, receipt, current_policy, *, runs_dir=None):
    """(통과 여부, 사유 목록, 참고). roster 키가 아예 없는 옛 명세는 대조하지 않고 통과시킨다."""
    if not isinstance(manifest, dict) or not isinstance(receipt, dict):
        return False, ["명세 또는 영수증이 객체가 아님"], None
    if "roster" not in manifest:
        return True, [], "legacy_manifest_without_roster"
    if receipt.get("status") != "completed":
        return True, [], "not_a_completed_receipt"
    try:
        reasons = compare(manifest, receipt, current_policy, runs_dir=runs_dir)
    except EnvironmentUnverifiable as exc:
        reasons = [EnvironmentReason(str(exc))]
    except Mismatch as exc:
        reasons = [str(exc)]
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        reasons = ["명세나 영수증의 형식이 올바르지 않음: %s" % type(exc).__name__]
    return not reasons, reasons, None


def compare(manifest, receipt, current_policy, *, runs_dir=None):
    roster = manifest["roster"]
    if not isinstance(roster, dict) or roster.get("lane") not in LANE_RANK or not isinstance(roster.get("roles"), dict):
        raise Mismatch("명세의 roster가 올바르지 않음")
    policy = dispatch_policy(manifest, roster, current_policy)

    reasons = []
    lane = receipt.get("lane")
    if not isinstance(lane, str) or lane not in LANE_RANK:
        raise Mismatch("lane이 없거나 올바르지 않음")
    if LANE_RANK[lane] < LANE_RANK[roster["lane"]]:
        reasons.append("줄이 명세(%s)보다 낮음: %s" % (roster["lane"], lane))

    implement, review = receipt.get("implement"), receipt.get("review")
    if not isinstance(implement, dict) or not isinstance(review, dict):
        raise Mismatch("implement 또는 review가 객체가 아님")
    for name, value, keys in (("implement", implement, ("family", "model", "session_id")),
                              ("review", review, ("url", "family", "model", "session_id"))):
        bad = [key for key in keys if not text(value.get(key))]
        if bad:
            reasons.append("%s의 문자열 필드가 없거나 올바르지 않음: %s" % (name, ", ".join(bad)))
    if reasons:
        return reasons

    fallback = receipt.get("fallback", [])
    if not isinstance(fallback, list):
        raise Mismatch("fallback이 목록이 아님")
    expected, actual, escalated = replay(roster, fallback, policy, current_policy, runs_dir=runs_dir, receipt=receipt)
    roles = expected["roles"]

    # 구현은 전환 기록을 따라간 끝의 역할과 정확히 같아야 한다. 상향도 기록이 있어야 인정한다.
    if not same_role(implement, actual):
        reasons.append("구현 모델이 배정(전환 기록 반영)과 다름: %s/%s" % (implement["family"], implement["model"]))
    if escalated and any(e.get("reason") == "escalation" for e in fallback) and (type(review.get("rounds")) is not int or review["rounds"] < 2):
        reasons.append("구현 상향은 리뷰 2회째부터인데 리뷰 횟수가 2회 미만")
    bad = round_heads_error(review, receipt.get("head_sha"))
    if bad:
        reasons.append(bad)
    proof = rebase_only_check(review, receipt.get("head_sha"), runs_dir, receipt.get("run_id"))
    if proof and proof[0] == "format":
        reasons.append(proof[1])
    skipped = escalation_skip(expected, escalated, review, receipt.get("head_sha"),
                              rebase_verified=bool(proof and proof[0] == "verified"))
    if skipped:
        if proof and proof[0] != "verified":
            skipped += "; 리베이스 근거 확인 실패: " + proof[1]
        reasons.append(skipped)
    elif proof and proof[0] in ("unverifiable", "mismatch"):
        reasons.append("리베이스 근거 확인 실패: " + proof[1])
    crossed = "cross_reviewer" in roster["roles"]  # D88b 새 배정만 작성 계보를 대조한다(옛 배정은 그대로)
    # 새 배정의 주 리뷰어는 실제 구현 계열의 코드를 볼 리뷰어다(다른 계열 head를 이어받았으면 cross_reviewer).
    reviewer = reviewer_for(expected, actual["family"]) if crossed and actual else roles.get("reviewer")
    if not same_role(review, reviewer):
        reasons.append("리뷰 모델이 배정과 다름: %s/%s" % (review["family"], review["model"]))
    if crossed:
        reasons += cross_review_reasons(expected, actual, receipt, runs_dir, lane, roster["lane"])

    if review["session_id"] == implement["session_id"]:
        reasons.append("리뷰 세션이 구현 세션과 같음")
    if review["family"] == implement["family"]:
        if not (reviewer and reviewer.get("same_family")):
            reasons.append("리뷰어가 구현과 같은 계열인데 배정이 허용하지 않음")
        elif review.get("same_family") is not True:
            reasons.append("같은 계열 리뷰인데 영수증에 same_family 표시가 없음")

    # alias_only는 "별칭만 확인됐고 버전은 모른다"는 뜻이다. Claude이고 최종 줄이 L이 아닐 때만 인정한다.
    if review.get("alias_only") is True:
        if review["family"] != "claude" or lane == "L" or roster["lane"] == "L":
            reasons.append("별칭만 확인된 리뷰는 L 줄이 아닌 Claude 리뷰에서만 인정함")
    elif review.get("verified_from_transcript") is not True:
        reasons.append("리뷰 실행 모델을 transcript로 확인하지 않음")

    rounds, limit = review.get("rounds"), expected["limits"]["review_rounds"]
    if type(rounds) is not int or rounds < 1:
        reasons.append("리뷰 횟수가 없거나 올바르지 않음")
    elif rounds > limit:
        reasons.append("리뷰 횟수 %d회가 상한 %d회를 넘음. 완료가 아니라 차단으로 넘겨야 함" % (rounds, limit))
    unresolved = review.get("unresolved_valid_findings")
    if type(unresolved) is not int or unresolved != 0:
        reasons.append("미해결 유효 지적이 정수 0이 아님")
    return reasons


def cross_review_reasons(expected, actual, receipt, runs_dir, lane, roster_lane):
    """작성 계열마다 다른 계열의 통과 리뷰가 최종 head에 있는가(D88b). 주 리뷰는 compare가 따로 본다."""
    reasons = []
    chain = lineage(runs_dir, receipt.get("run_id"), receipt.get("pr_number"))
    added, problem = receipt_authors(receipt)
    if problem:
        reasons.append(problem)
    authors = set(chain["authors"]) | added | ({actual["family"]} if actual else set())
    needed = sorted(authors - ({actual["family"]} if actual else set()))
    if not needed:
        return reasons
    items = receipt.get("cross_reviews")
    if not isinstance(items, list):
        items = []
        reasons.append("다른 계열이 쓴 코드(%s)가 있는데 cross_reviews가 목록이 아님" % ", ".join(needed))
    implement, review = receipt.get("implement") or {}, receipt.get("review") or {}
    head = receipt.get("head_sha")
    for author in needed:
        want = reviewer_for(expected, author)
        if want is None:
            reasons.append("작성 계열 %s의 코드를 리뷰할 계열이 없음(review_family_conflict로 멈춰야 함)" % author)
            continue
        matches = [item for item in items if isinstance(item, dict) and item.get("author") == author]
        if len(matches) != 1:
            reasons.append("작성 계열 %s의 교차 리뷰(cross_reviews author=%s)가 정확히 하나가 아님: %d개"
                           % (author, author, len(matches)))
            continue
        item = matches[0]
        label = "교차 리뷰(author=%s)" % author
        bad = [key for key in ("url", "family", "model", "session_id") if not text(item.get(key))]
        if bad:
            reasons.append("%s의 문자열 필드가 없거나 올바르지 않음: %s" % (label, ", ".join(bad)))
            continue
        if not same_role(item, want):
            reasons.append("%s 모델이 배정(%s/%s)과 다름: %s/%s"
                           % (label, want["family"], want["model"], item["family"], item["model"]))
        if item["session_id"] in (implement.get("session_id"), review.get("session_id")):
            reasons.append("%s 세션이 구현 또는 주 리뷰 세션과 같음" % label)
        other = item.get("head_sha")
        if not (isinstance(head, str) and SHA.fullmatch(head) and isinstance(other, str)
                and other.lower() == head.lower()):
            reasons.append("%s의 head_sha가 영수증 head_sha(최종 head)와 다름" % label)
        unresolved = item.get("unresolved_valid_findings")
        if type(unresolved) is not int or unresolved != 0:
            reasons.append("%s의 미해결 유효 지적이 정수 0이 아님" % label)
        if not review_evidence_ok(item, {lane, roster_lane}):
            reasons.append("%s 실행 모델을 transcript로 확인하지 않음(별칭 확인은 L 줄이 아닌 Claude만)" % label)
    return reasons


def lineage_report(run_dir, pr_number=None, current_policy=None):
    """`receipt.py lineage` 출력. 이번 실행 계열(receipt.json의 implement, 없으면 배정 구현)과 영수증이 더한 계열을 합친다."""
    run_dir = os.path.abspath(run_dir)
    runs_dir, run_id = os.path.dirname(run_dir), os.path.basename(run_dir)
    manifest = _lineage_json(os.path.join(run_dir, "manifest.json"), "manifest", run_id)
    if not isinstance(manifest, dict):
        raise Mismatch("대조 불가: 계보를 읽을 이번 실행 manifest 없음: %s" % run_id)
    try:
        assignment = (manifest.get("issue_snapshot") or {}).get("policy_assignment")
        dispatched = _lineage_json(assignment, "배정", run_id) if text(assignment) else None
        roster = dispatched["roster"] if isinstance(dispatched, dict) else None
    except (KeyError, TypeError) as exc:
        raise Mismatch("대조 불가: 계보 배정 오류 %s" % run_id) from exc
    current = _lineage_json(os.path.join(run_dir, "receipt.json"), "영수증", run_id)
    current = current if isinstance(current, dict) else {}
    if pr_number is None and type(current.get("pr_number")) is int:
        pr_number = current["pr_number"]
    chain = lineage(runs_dir, run_id, pr_number)
    expected, family, notes = roster, None, []
    if roster is not None:
        family = (roster["roles"].get("implement") or {}).get("family")
        records = current.get("fallback", [])
        if records and isinstance(records, list):
            try:
                policy = dispatch_policy(dispatched, roster, current_policy)
                expected, actual, _ = replay(roster, records, policy, current_policy, runs_dir=runs_dir,
                                             receipt=dict(current, run_id=run_id))
                family = actual["family"] if actual else family
            except Mismatch as exc:
                notes.append("전환 기록을 재생하지 못해 발송 배정으로 계산함: %s" % exc)
    implement = current.get("implement")
    if isinstance(implement, dict) and text(implement.get("family")):
        family = implement["family"]
    added, problem = receipt_authors(current)
    if problem:
        notes.append(problem)
    authors = sorted(set(chain["authors"]) | added | ({family} if family else set()))
    required = {a: (reviewer_for(expected, a) if expected is not None else None) for a in authors}
    out = dict(chain, authors=authors, required=required, implement_family=family, pr_number=pr_number,
               assignment="new" if roster is not None and "cross_reviewer" in roster["roles"] else "legacy")
    if notes:
        out["notes"] = notes
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    v = sub.add_parser("validate")
    v.add_argument("--manifest", required=True)
    v.add_argument("--receipt", required=True)
    v.add_argument("--policy")
    b = sub.add_parser("blocked-escalation", help="blocked 영수증이 리뷰 2회째 상향을 건너뛰었는지 점검")
    b.add_argument("--manifest", required=True)
    b.add_argument("--receipt", required=True)
    b.add_argument("--policy")
    g = sub.add_parser("lineage", help="최종 리뷰 전에 이 PR의 작성 계열과 계열별 리뷰어를 본다(D88b)")
    g.add_argument("--run-dir", required=True)
    g.add_argument("--pr", type=int)
    g.add_argument("--policy")
    args = p.parse_args(argv)

    if args.command == "lineage":
        try:
            result = lineage_report(args.run_dir, args.pr, resolver.load_policy(args.policy))
            code = 0
        except Mismatch as exc:
            result, code = {"error": str(exc)}, 2
        except (OSError, ValueError) as exc:
            result, code = {"error": "읽을 수 없음: %s" % type(exc).__name__}, 2
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return code
    try:
        with open(args.manifest, encoding="utf-8") as f:
            manifest = json.load(f)
        with open(args.receipt, encoding="utf-8") as f:
            receipt = json.load(f)
        if args.command == "blocked-escalation":
            reason = blocked_escalation_skip(manifest, receipt, resolver.load_policy(args.policy),
                                             runs_dir=os.path.dirname(os.path.dirname(os.path.abspath(args.receipt))))
            json.dump({"skipped": bool(reason), "kind": skip_kind(reason), "reason": reason},
                      sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
            return 2 if reason else 0
        ok, reasons, note = validate(manifest, receipt, resolver.load_policy(args.policy),
                                     runs_dir=os.path.dirname(os.path.dirname(os.path.abspath(args.receipt))))
    except (OSError, ValueError) as exc:
        # 판정이 아니라 입력을 못 읽은 것이다. 운영 감시가 영수증 거부와 구분하도록 error를 붙인다.
        ok, reasons, note = False, ["명세·영수증·정책을 읽을 수 없음: %s" % type(exc).__name__], None
        json.dump({"ok": False, "reasons": reasons, "error": "unreadable"}, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 2
    result = {"ok": ok, "reasons": reasons}
    if reasons and all(isinstance(reason, EnvironmentReason) for reason in reasons):
        result["error"] = "unverifiable"
    if note:
        result["note"] = note
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())

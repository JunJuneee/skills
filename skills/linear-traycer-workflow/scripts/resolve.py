#!/usr/bin/env python3
"""이번 실행의 역할별 하네스·모델·추론 수준을 정책 파일에서 계산한다.

실행기와 조율자가 같은 결과를 쓰도록 계산을 한곳에 둔다. 표준 라이브러리만 쓴다.

    resolve.py --project seoulseeing --lane M
    resolve.py --project core-ser --lane L --exhausted claude --now 2026-11-22T23:30
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile

def git_blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


try:
    with open(__file__, "rb") as _source:
        CODE_ID = git_blob_id(_source.read())
except OSError:
    CODE_ID = None


HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_POLICY = os.path.join(os.path.dirname(HERE), "policy.json")
LOCAL_OVERRIDE = os.path.expanduser("~/.traycer/workflow-policy.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
# 검토 역할로 쓸 때의 등급. 적혀 있지 않은 계열은 호출하는 쪽의 기본값을 쓴다.
CHECK_TIER = {"deepseek": "heavy", "qwen": "std"}
# 주간 계열 짝. 이슈 지정 리뷰 계열과 교차 리뷰어(cross_reviewer)는 이 두 계열 안에서만 고른다.
DAY_PAIR = {"claude": "codex", "codex": "claude"}
CROSS_NOTE = "다른 계열이 쓴 코드가 PR에 있으면 cross_reviewer가 최종 head에서 PR 전체를 리뷰한다(receipt.py lineage로 확인)"


def merge(base, over):
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def load_policy(path=None, override="default"):
    if override == "default":
        override = LOCAL_OVERRIDE
    with open(path or DEFAULT_POLICY, encoding="utf-8") as f:
        policy = json.load(f)
    if override and os.path.exists(override):
        with open(override, encoding="utf-8") as f:
            policy = merge(policy, json.load(f))
    return policy


SWITCH_LINE = re.compile(r"""^\s*(?:export\s+)?NIGHT_ROSTER\s*=\s*(['"]?)(auto|on|off)\1\s*(?:#.*)?$""")


def parse_switch(text):
    """스위치 파일에서 마지막 유효한 대입만 읽는다. 주석과 다른 키는 무시한다."""
    value = None
    for line in text.splitlines():
        found = SWITCH_LINE.match(line)
        if found:
            value = found.group(2)
    return value


def policy_digest(policy):
    """병합된 정책의 지문. 발송 때와 같은 정책으로 대조하는지 확인하는 데 쓴다."""
    text = json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot_dir():
    return os.environ.get("TRAYCER_POLICY_SNAPSHOTS") or os.path.expanduser("~/.traycer/policy-snapshots")


def save_snapshot(policy):
    digest = policy_digest(policy)
    directory = snapshot_dir()
    path = os.path.join(directory, digest + ".json")
    temporary = None
    try:
        os.makedirs(directory, exist_ok=True)
        try:
            with open(path, encoding="utf-8") as existing:
                if policy_digest(json.load(existing)) == digest:
                    return digest
        except (OSError, ValueError, TypeError):
            pass
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as f:
            temporary = f.name
            json.dump(policy, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
        temporary = None
        return digest
    except OSError:
        return None
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def read_switch(policy, env=None):
    """NIGHT_ROSTER 값(auto|on|off). 파일이 우선이고, 없으면 환경변수, 그것도 없으면 auto."""
    path = os.path.expanduser(policy["night"]["switch_file"])
    value = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            value = parse_switch(f.read())
    if value is None:
        value = (os.environ if env is None else env).get("NIGHT_ROSTER")
    return value if value in ("auto", "on", "off") else "auto"


def read_burn(policy, env=None):
    """토큰을 태울 계열 설정(BURN_FAMILY·BURN_TIER·BURN_UNTIL). 파일이 우선이고, 없으면 환경변수. 끄면 None."""
    path = os.path.expanduser(policy.get("burn", {}).get("switch_file", "~/.traycer/burn.env"))
    values = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" in line:
                    key, value = line.split("=", 1)
                    values[key.strip()] = value.strip().strip("'\"")
    else:
        source = os.environ if env is None else env
        values = {k: source[k] for k in ("BURN_FAMILY", "BURN_TIER", "BURN_UNTIL") if source.get(k)}
    return parse_burn(values.get("BURN_FAMILY"), values.get("BURN_TIER"), values.get("BURN_UNTIL"))


def parse_burn(family, tier=None, until=None):
    """{"family", "tier", "until"} 또는 None. 계열은 claude|codex, 등급은 std|heavy, 기한은 시간대 있는 ISO 시각."""
    if not family or family == "off":
        return None
    if family not in ("claude", "codex"):
        raise ValueError("BURN_FAMILY는 claude|codex|off 중 하나: %s" % family)
    if tier not in (None, "", "std", "heavy"):
        raise ValueError("BURN_TIER는 std|heavy 중 하나: %s" % tier)
    out = {"family": family, "tier": tier or None, "until": None}
    if until:
        at = datetime.datetime.fromisoformat(until)
        if at.tzinfo is None:
            raise ValueError("BURN_UNTIL에는 시간대가 있어야 함: %s" % until)
        out["until"] = at.isoformat()
    return out


def burn_active(burn, now):
    return bool(burn) and (not burn.get("until") or now < datetime.datetime.fromisoformat(burn["until"]))


def is_night(policy, now):
    start, end = policy["night"]["window_kst"]
    hour = now.astimezone(KST).hour
    if start > end:  # 자정을 넘는 구간
        return hour >= start or hour < end
    return start <= hour < end


def role(policy, family, tier, effort=None):
    spec = policy["families"][family]
    model = spec["models"].get(tier) or spec["models"]["std"]
    out = {"family": family, "harness": spec["harness"], "model": model}
    if not spec.get("cn"):
        out["effort"] = effort or policy["effort"][tier]
    if spec.get("expect_version"):
        out["expect_version"] = spec["expect_version"]
    return out


def resolve(policy, project, lane, switch, now, exhausted=(), switches=0, burn=None, review_family=None):
    if review_family is not None and review_family not in DAY_PAIR:
        raise ValueError("review_family는 claude|codex 중 하나: %s" % review_family)
    exhausted = set(exhausted)
    burning = burn_active(burn, now)
    proj = policy["projects"].get(project, policy["default_project"])
    lane_cfg = policy["lanes"][lane]
    night = is_night(policy, now)
    # 중국 모델은 야간 구간(또는 스위치 on)에만 쓴다. 역할(구현·critique·리뷰)과 상관없이 같다.
    cn_any = proj["cn_allowed"] and switch != "off" and (switch == "on" or night)
    # 태울 계열이 켜져 있으면 그 계열이 구현의 첫 후보다(야간 중국 모델 구현보다 앞선다).
    cn_impl = cn_any and lane_cfg["cn_implement"] and not burning
    primary = burn["family"] if burning else proj["primary"]
    # 이슈가 리뷰 계열을 정했으면(라벨 review-claude·review-codex) 그 반대 계열이 구현 첫 후보다. 태우기보다 앞선다.
    if review_family:
        primary = DAY_PAIR[review_family]
    other = "claude" if primary == "codex" else "codex"

    out = {
        "resolver": CODE_ID,
        "project": project,
        "lane": lane,
        "night_roster": switch,
        "mode": "night_cn" if cn_impl else "day",
        "policy_version": policy["version"],
        "policy_digest": policy_digest(policy),
        "inputs": {"now": now.isoformat(), "exhausted": sorted(exhausted), "switches": switches, "burn": burn},
        "roles": {"cross_reviewer": None},
        "wait": [],
        "notes": [],
        "limits": {
            "review_rounds": lane_cfg["review_rounds"],
            "token_cap": lane_cfg["token_cap"],
            "session_context_cap": policy["session_context_cap"],
            "plan_approval": lane_cfg["plan_approval"],
            "stop_at": proj["stop_at"],
        },
    }
    out["inputs"]["review_family"] = review_family  # 이 키가 있으면 작성 계보 대조(D88b)를 거는 새 배정이다
    if review_family:
        out["notes"].append("이슈 지정 리뷰 계열: %s → 구현 첫 후보 %s" % (review_family, primary))
    if switches > policy["fallback"]["max_switches_per_issue"]:
        out["wait"].append("implement")
        out["notes"].append("이슈당 전환 횟수 상한을 넘어 대기한다")
        return out

    def first(candidates):
        return next((f for f in candidates if f not in exhausted), None)

    # 조율자는 주간 계열을 유지한다.
    coordinator = first([primary, other])
    if coordinator:
        out["roles"]["coordinator"] = role(policy, coordinator, "std")
    else:
        out["wait"].append("coordinator")

    chain = (["qwen"] if cn_impl else []) + [primary, other]
    impl = first(chain)
    if not impl:
        out["wait"].append("implement")
        return out
    tier = lane_cfg["implement_tier"]
    # 무거운 등급으로 태우는 중이면, 그 계열이 소진돼 다른 계열로 넘어가도 등급을 낮추지 않는다.
    if burning and burn.get("tier") == "heavy":
        tier = "heavy"
    out["roles"]["implement"] = role(policy, impl, tier)
    if burning:
        out["notes"].append("토큰 태우기: %s%s%s" % (burn["family"], " 무거운 등급" if tier == "heavy" else "",
                                                 " (" + burn["until"] + "까지)" if burn.get("until") else ""))
    if impl != chain[0]:
        skipped = chain[: chain.index(impl)]
        out["notes"].append("구현 전환: " + ", ".join(skipped) + " 소진 → " + impl)

    # 같은 계열은 마지막 수단이다. 더 높은 등급의 새 세션으로만, L 줄이 아닐 때만 쓰고 기록한다.
    def same_family(kind):
        if lane == "L" or tier == "heavy" or "heavy" not in policy["families"][impl]["models"]:
            return None
        picked = role(policy, impl, "heavy")
        picked["same_family"] = True
        out["notes"].append(kind + ": 다른 계열을 쓸 수 없어 같은 계열(" + impl + ")의 상위 모델을 새 세션으로 쓴다")
        return picked

    # 계획 critique: 계획을 쓴 계열과 다른 계열.
    count = lane_cfg["critics"]
    out["roles"]["critics"] = []
    if count:
        # L 줄의 critique는 중국 모델을 쓰지 않는다.
        cn_critics = ["deepseek", "qwen"] if cn_any and lane != "L" else []
        order = cn_critics + ["claude", "codex"] if cn_impl else ["claude", "codex"] + cn_critics
        critic = first([f for f in order if f != impl])
        if critic and count == 1:
            out["roles"]["critics"] = [role(policy, critic, CHECK_TIER.get(critic, "std"))]
        elif critic:
            out["roles"]["critics"] = [role(policy, critic, t) for t in ["heavy"] * (count - 1) + ["std"]]
        else:
            fallback = same_family("critique")
            if fallback:
                out["roles"]["critics"] = [fallback]
            else:
                out["wait"].append("critique")

    # 테스트 작성·검증 세션은 L 줄에만 둔다. 그 밖에는 구현 세션과 실행기 스크립트가 맡는다.
    if lane_cfg["separate_tests"]:
        spec = policy["test_roles"][impl]
        family = spec.get("family", impl)
        tester = role(policy, family, spec["tier"], spec.get("effort"))
        out["roles"]["test_writer"] = tester
        out["roles"]["verifier"] = dict(tester)

    # 최종 리뷰: 코드를 쓴 계열과 다른 계열.
    cn_reviewers = (["deepseek", "qwen"] if impl == "qwen" else ["qwen", "deepseek"]) if cn_any else []
    chain_r = [(f, CHECK_TIER.get(f, "heavy")) for f in cn_reviewers + ["claude", "codex"]]
    pick = next(((f, t) for f, t in chain_r if f != impl and f not in exhausted), None)
    if pick:
        out["roles"]["reviewer"] = role(policy, pick[0], pick[1])
        if pick != chain_r[0]:
            out["notes"].append("리뷰 전환: " + chain_r[0][0] + " 사용 불가 → " + pick[0])
    else:
        fallback = same_family("리뷰")
        if fallback:
            out["roles"]["reviewer"] = fallback
        else:
            out["wait"].append("review")
    # 교차 리뷰: 이번 구현이 아닌 다른 주간 계열이 쓴 코드가 PR에 있을 때 그 코드를 볼 리뷰어(D88b).
    cross = cross_reviewer(policy, impl, chain_r, exhausted)
    out["roles"]["cross_reviewer"] = cross
    if cross:
        out["notes"].append(CROSS_NOTE)
    out["escalation"] = escalation(policy, impl, tier, [primary, other], out["roles"].get("reviewer"), exhausted)
    return out


def cross_reviewer(policy, impl, chain_r, exhausted):
    """다른 주간 계열(claude↔codex)이 쓴 코드를 볼 리뷰어. 그 계열과 다르고 소진되지 않은 첫 계열이다.

    주간 계열만 고르므로(중국 모델 제외) 결과는 구현 계열이다. 구현이 주간 계열이 아니면 None이다.
    """
    author = DAY_PAIR.get(impl)
    if author is None:
        return None
    pick = next(((f, t) for f, t in chain_r if f in DAY_PAIR and f != author and f not in exhausted), None)
    return role(policy, pick[0], pick[1]) if pick else None


def escalation(policy, impl, tier, day_chain, reviewer, exhausted):
    """리뷰 2회째에 올릴 구현 모델. 올릴 곳이 없으면 None이다."""
    # 같은 계열 리뷰어는 구현보다 높은 등급이어야 하므로, 그 경우에는 구현을 올리지 않는다.
    if tier == "heavy" or (reviewer and reviewer.get("same_family")):
        return None
    if "heavy" in policy["families"][impl]["models"]:
        return role(policy, impl, "heavy")
    taken = {reviewer["family"]} if reviewer else set()
    family = next((f for f in day_chain if f not in exhausted and f not in taken), None)
    return role(policy, family, "heavy") if family else None


def parse_exhausted(text, policy):
    names = [x.strip() for x in text.split(",") if x.strip()]
    unknown = [x for x in names if x not in policy["families"]]
    if unknown:
        raise ValueError("알 수 없는 계열: " + ", ".join(unknown))
    return names


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", required=True)
    p.add_argument("--lane", choices=["S", "M", "L"])
    p.add_argument("--exhausted", default="", help="사용량이 소진된 계열을 쉼표로 (claude,codex,qwen,deepseek)")
    p.add_argument("--switches", type=int, default=0, help="이 이슈에서 이미 한 계열 전환 횟수")
    p.add_argument("--now", help="ISO 시각. 생략하면 현재 시각")
    p.add_argument("--night-roster", choices=["auto", "on", "off"], help="스위치 파일 대신 쓸 값")
    p.add_argument("--burn", help="스위치 파일 대신 쓸 태우기 설정: claude|codex|off[:heavy]")
    p.add_argument("--review-family", choices=["claude", "codex"], help="이슈가 정한 리뷰 계열(라벨 review-claude·review-codex)")
    p.add_argument("--policy")
    args = p.parse_args(argv)

    policy = load_policy(args.policy)
    now = datetime.datetime.fromisoformat(args.now) if args.now else datetime.datetime.now(KST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=KST)
    switch = args.night_roster or read_switch(policy)
    lane = args.lane or policy["default_lane"]
    try:
        exhausted = parse_exhausted(args.exhausted, policy)
    except ValueError as exc:
        p.error(str(exc))
    try:
        if args.burn:
            family, _, tier = args.burn.partition(":")
            burn = parse_burn(family, tier or None)
        else:
            burn = read_burn(policy)
    except ValueError as exc:
        p.error(str(exc))
    result = resolve(policy, args.project, lane, switch, now, exhausted, args.switches, burn, args.review_family)
    if args.policy is None and save_snapshot(policy) is None:
        result["notes"].append("정책 스냅숏을 남기지 못함: " + snapshot_dir())
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 3 if result["wait"] else 0


if __name__ == "__main__":
    sys.exit(main())

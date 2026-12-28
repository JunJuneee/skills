# 인입과 줄

어떤 이슈를 집고 어느 줄로 처리할지 정한다. 감시 실행기와 조율자가 같은 규칙을 쓰도록 판정은 `scripts/preflight.py`에 있고, 값은 [policy.json](../policy.json)의 `intake`에 있다. 라벨의 뜻은 [Linear 라벨 사용법](linear-labels.md)을 따른다.

## ready의 정의

아래를 모두 만족하는 이슈만 시작한다.

- 상태가 Todo다. Backlog 전체를 승인된 큐로 보지 않는다.
- 제어 라벨(`owner-action`, `needs-confirm`, `agent-hold`, `hold`, `blocked`, `agent-running`)이 없다.
- 에픽이나 하위 이슈가 있는 상위 이슈가 아니다.
- 이 이슈의 열린 PR이 없다. 있으면 새로 구현하지 않고 그 작업을 이어간다.
- blocks 관계의 선행 이슈가 모두 완료 또는 취소 상태다.
- 본문에서 완료 기준 목록을 찾을 수 있고, 체크되지 않은 항목이 하나 이상 있다.
- 대상 저장소가 하나로 정해진다.
- 이번 실행의 역할을 모두 채울 수 있다(`resolve.py`의 `wait`가 비어 있다).

## 선행 관계

선행 이슈는 Linear의 blocks 관계로만 인정한다. 본문에 "선행: JAY-N"처럼 적혀 있는데 관계가 없으면 사전 점검이 걸러낸다. 선행 제목 아래의 식별자는 모두, 그 밖의 줄에서는 "선행"·"requires" 같은 말 뒤에 나오는 식별자만 선행 선언으로 본다. 이때 실행하지 않고 관계를 연결하거나 문구를 고쳐야 한다고 남긴다. 이슈를 만드는 쪽(`linear-create`)은 선행 이슈를 본문에 적을 때 관계도 함께 만든다.

## 줄 정하기

| 줄 | 라벨 | 대상 |
| --- | --- | --- |
| S | `lane-s` | 원인이 이미 특정됐고 변경이 국소적이며 기존 테스트나 작은 회귀 테스트로 확인되는 수정 |
| M | `lane-m` 또는 라벨 없음 | 이슈가 목표·범위·완료 기준을 담고 있고 영향이 한정된 작업 |
| L | `lane-l` | 데이터 삭제나 복구가 어려운 마이그레이션, 인증·권한의 중대한 변경, 결제·금전 처리, 광범위한 구조 변경 |

- 줄은 사람이 라벨로 정한다. 라벨이 없으면 M이다. 실행기와 조율자는 줄을 S로 낮추지 않는다.
- 본문이나 제목에 정책의 고위험 단어가 있는데 줄 라벨이 없으면 실행하지 않고 줄 확인을 요청한다. 사람이 `lane-s`·`lane-m`·`lane-l` 중 하나를 붙이면 그 판단을 따른다. 단어는 자동 분류가 아니라 확인을 요청하는 계기다. 실제 영향과 복구 가능성으로 판단하며, 불명확하고 피해가 클 수 있으면 L로 본다.
- 진행 중에 영향이 커진 것을 알게 되면 줄을 올리고 올라간 줄의 critique와 승인을 채운다.

## 사전 점검 실행

실행기는 Linear에서 읽은 이슈를 아래 모양으로 바꿔 표준 입력으로 넘긴다. 모델을 부르지 않는다.

```json
{"identifier": "JAY-1", "title": "...", "description": "...", "state": "Todo",
 "labels": ["lane-m"], "children": 0, "has_open_pr": false,
 "blocked_by": [{"identifier": "JAY-0", "state_type": "completed"}],
 "repo": "JunJuneee/seoul-seeing"}
```

```bash
python3 scripts/preflight.py --project seoulseeing --exhausted codex < issue.json
```

| 종료 코드 | 뜻 | 처리 |
| --- | --- | --- |
| 0 | 실행 가능 | 출력의 `lane`과 `roster`로 계약을 만들어 시작한다 |
| 2 | 이슈 쪽 문제 | 시작하지 않는다. `reasons`를 한 줄로 기록하고, 이슈가 갱신될 때까지 다시 고르지 않는다 |
| 3 | 모델 대기 | 시작하지 않는다. 사용량이 회복되면 다시 점검한다 |

사람이 고쳐야 풀리는 사유(완료 기준 없음, 선행 관계 누락, 줄 확인)는 하루 두 번의 결정 목록에 올린다. 선행 이슈 대기와 모델 대기는 기계가 풀 수 있으므로 알리지 않는다.

## 실행기 연결

실행기는 원장의 스크립트를 명령으로 부르고 JSON만 주고받는다. 원장 코드를 import하지 않는다.

**프로젝트별 설정.** 상태 이름이나 완료 기준 제목이 다른 프로젝트는 정책의 `projects.<이름>`에 `ready_states`, `criteria_headings`를 적는다. 없으면 `intake`의 기본값을 쓴다.

**Linear 응답을 그대로 넘기기.** 실행기가 읽은 이슈 노드(`state{name type}`, `labels{nodes}`, `children`, `inverseRelations`)는 바꾸지 않고 넘길 수 있다. 대상 저장소와 열린 PR 여부는 실행기가 판정해 인자로 준다. 관계나 라벨을 일부만 읽었으면(`pageInfo.hasNextPage`) 실행하지 않는다.

```bash
python3 scripts/preflight.py --project core-ser --from-linear --repo SaladLabInc/x < node.json
```

**명세에 배정을 적는다.** 점검이 통과하면 출력의 `lane`, `roster`, `policy`를 실행 명세(manifest)에 같은 이름으로 적어 조율자에게 넘긴다. `policy`는 발송 때의 병합된 정책이고, 나중에 정책이 바뀌어도 영수증을 그때 정책으로 대조하는 데 쓴다. 조율자는 `roster.roles`와 `roster.limits`를 따르며 모델을 문장으로 고르지 않는다. 조율자 자신도 `roster.roles.coordinator`로 띄운다.

**완료 영수증.** 조율자는 끝낼 때 실제로 수행한 내용을 영수증에 적는다. 프로젝트의 기존 필드(`run_id`, `pr_number`, `head_sha` 등)는 그대로 두고 아래를 더한다.

```json
{"status": "completed", "lane": "M",
 "implement": {"family": "codex", "model": "gpt-6.1-terra", "session_id": "..."},
 "review": {"url": "https://github.com/o/r/pull/1#issuecomment-1", "family": "claude",
            "model": "claude-opus-5-5", "session_id": "...",
            "verified_from_transcript": true, "rounds": 2, "unresolved_valid_findings": 0,
            "round_heads": ["<1회째 리뷰가 본 40자리 head SHA>", "<2회째 head SHA>"]}}
```

`review.round_heads`는 회차마다 리뷰가 판정한 PR head SHA(40자리)를 순서대로 적은 목록이다. 길이는 `rounds`와 같고, 완료 영수증이면 마지막 항목이 `head_sha`와 같다. 차단 영수증의 `head_sha`는 마지막 리뷰 뒤에 올린 head일 수 있다. 이것도 2회째 뒤 변경으로 센다. 차단 영수증에 `head_sha`를 적으면 40자리 SHA여야 하고, 아니면 점검은 대조 불가(`unverifiable`)다. 원장은 이 목록으로 2회째 리뷰 뒤 구현이 바뀌었는지 본다. 3회째 이후 head가 모두 2회째와 같으면(코드 변경 없이 판정·결정을 기다렸다가 다시 확인한 리뷰) 상향을 요구하지 않는다. 또는 아래 D127 `review.rebase_only`가 확인되면 상향을 요구하지 않는다. 목록이 없거나 형식이 틀리면 바뀐 것으로 보고 상향 기록을 요구하며, 형식 오류는 그 자체로 거부 사유다 (JAY-719, 2026-12-01).

재개 실행(`agent-resume`)은 같은 PR의 앞 실행을 잇는다.

- `rounds`와 `round_heads`는 같은 PR에서 이어 센다. 앞 실행 영수증의 값을 이어 적는다. 그래서 차단·취소 영수증에도 `round_heads`를 남긴다. 앞 영수증에 `round_heads`가 없으면 PR에 게시된 회차별 리뷰(각 회차는 실제 SHA를 적어 게시한다)에서 채운다. 채울 수 없으면 적지 않는다. 그러면 3회째 이후 상향 기록이 필요하다.
- 예외: 앞 실행이 리뷰 상한(`blocked_kind: "review_limit"`)으로 끝났고 오너가 재개를 지시했으면(병합기 `owner-resume`) 그 지시가 새 상한을 준 것이다. 개인 제품에서 총괄 PO가 분류 ①이나 ④ 재개를 정해 병합기 `cap-triage`가 등록한 재개도 같다(D88a·D101, 같은 장부 기록으로 넘어온다). 실행기 실행에서는 manifest의 `job.owner_resume`(병합기 장부 기록, 실행기가 앞 실행 뒤의 재개만 넣는다)이 있을 때만 오너 재개이고, 댓글의 순서·문구·작성자로 다시 판단하지 않는다. 공장은 오너 계정으로 댓글을 쓰기 때문이다. 없으면 상한 차단은 그대로다. `job.owner_resume.note`(오너 원문, PO 등록이면 분류·결정 메모)가 고칠 지적·리뷰 횟수·멈출 조건을 더 좁게 정하면 그 범위만 하고, 권한은 넓히지 않는다 (D82, JAY-749, 2026-12-22). 이번 실행은 `rounds`와 `round_heads`를 1회째부터 다시 센다. 원장은 실행마다 받은 배정의 `limits.review_rounds`로 대조하기 때문이다. 상향 상태도 새로 시작한다. 새로 구현할 때는 새 배정의 `roles.implement`로 하고, 앞 실행의 상향을 다시 적지 않는다. 이번 실행의 2회째 리뷰가 본 head 뒤 head를 바꾸게 되면(계기 불문) 그 첫 커밋 전에 상향한다([상향 시점](review-loop.md#반복-상한과-넘기기)). 아래 상향 재기록은 이어 세는 재개에만 해당한다. 오너 지시 없이 재개된 실행(운영자 `agent-resume`, 기준 브랜치 실패 뒤 재개 등)은 아래 통합 재실행 예외에 해당하지 않으면 이어 센다.
- 예외(통합 재실행): 바로 앞 실행이 리뷰를 통과해 완료됐는데 병합기가 기준 브랜치와의 충돌로 그 실행을 되돌려 이번 실행이 시작됐으면, 이번 실행은 `rounds`와 `round_heads`를 1회째부터 다시 센다. 앞 실행의 회차는 통과로 끝났으므로 검수 실패가 아니고, 이번 실행이 리뷰받는 것은 충돌을 풀고 통합한 새 head이기 때문이다. 다음을 모두 확인했을 때만 적용한다. 하나라도 확인하지 못하면 이어 센다.
  1. 이번 manifest에 `job.resume_pr`가 있고 그 PR이 앞 실행 영수증의 PR(`pr_number`)과 같다.
  2. 같은 이슈에서 이번 실행 바로 앞에 발송된 실행의 `receipt.final.json`이 `status: "completed"`이고 `review.unresolved_valid_findings`가 0이다. 그 영수증에 `review.round_heads`가 있으면 마지막 항목이 그 영수증의 `head_sha`와 같다.
  3. 그 실행의 `completed_at` 뒤, 이번 실행 발송 전에 병합기(factory-merger)가 이 이슈에 충돌 되돌림 댓글('기준 브랜치(…)와 충돌해 병합하지 못했습니다 … (factory-merger, 누적 실패 N회)')을 남겼다. 오너·운영자가 붙인 `agent-resume`이나 기준 브랜치 실패 복구로 돌아온 재개는 해당하지 않는다.

  새로 셀 때는 위 오너 재개 예외와 같다. 상향 상태도 새로 시작하고, 고칠 때는 이번 배정의 `roles.implement`로 하며 앞 실행의 상향을 다시 적지 않는다. 이번 실행의 2회째 리뷰가 본 head 뒤 head를 바꾸게 되면(계기 불문) 그 첫 커밋 전에 상향한다([리뷰 반복 상한](review-loop.md#반복-상한과-넘기기)). `limits.review_rounds`에 닿았는데 유효한 지적이 남으면 지금처럼 `blocked_kind: "review_limit"`으로 차단하고 자동으로 다시 돌리지 않는다. 같은 이슈의 '완료 → 충돌 → 재실행' 반복은 병합기가 충돌을 그 이슈의 실패로 세어 3회째에 멈추고 needs-confirm을 붙여 끊는다. 이번 실행이 head를 바꾸지 않았으면(통합할 것이 없음) 이 예외가 아니라 아래 '같은 head의 회차 이어 적기'를 따른다. 새로 세었다는 것과 근거(앞 run_id와 그 완료, 병합기 댓글)를 PR의 첫 리뷰 회차 글과 이번 영수증의 차단 사유 또는 검증 근거에 적는다. 이번 실행이 차단·취소로 끝나면 영수증에 새로 센 `rounds`·`round_heads`를 남긴다(리뷰 전이면 `rounds: 0`, `round_heads: []`). 그 뒤의 재개는 이 값을 이어 센다. PR에 게시된 앞 실행의 회차로 채우지 않는다 (JAY-740, D78, 2026-12-16).
- 배정(roster)과 `fallback`은 실행마다 새로 계산된다. 이어 세는 재개에서 앞 실행이 구현을 올렸고 이번 실행도 그 상향 구현으로 고치면, 이번 영수증의 `fallback`에 `reason: "escalation"`을 다시 적는다. 다시 적는 escalation의 `at`은 **이번 실행이 상향 모델에 처음 위임한 배정의 `inputs.now`**다. 앞 실행의 `at`을 복사하지 않는다. 사용량 전환은 이번 실행에서 실제로 일어난 것만 적는다. 코드를 바꾸지 않고(수정·main 병합도 없음) 앞 실행의 최종 head를 그대로 이어받아 검증·리뷰만 했다면, 오너 재개를 포함해 `fallback` 첫 줄에 `{"role": "implement", "from": "<이번 roles.implement 계열>", "to": "<이어받은 계열>", "reason": "inherited", "from_run": "<앞 run_id>"}`를 적는다. 뒤에 implement 줄을 적지 않고 `at`·`policy_digest`도 적지 않는다. 같은 이슈의 먼저 발송된 실행이어야 하며, 원장이 앞 manifest의 배정 경로와 `receipt.final.json`을 재생해 구현 모델·상향 상태와 동일한 40자리 `head_sha`를 대조한다. 앞 영수증에 head가 없으면 인계할 수 없다. 앞 실행은 같은 project이며 lane이 이번과 같거나 높아야 한다. 앞 run 폴더·manifest·final 영수증·배정 파일은 symlink가 아니어야 하고 manifest와 final의 run_id가 from_run과 같아야 한다. final이 없으면 인계할 수 없다. 이어받은 구현이 상향이면 인계 체인 각 앞 영수증과 이번 영수증의 review.rounds 최댓값이 2 이상이어야 한다(없으면 0). 옛 배정(`roles.cross_reviewer` 키가 없음)에서는 이어받은 구현 계열이 이번 리뷰어와 같은 계열이고 배정이 same_family를 허용하지 않으면 inherited로 완료할 수 없다. 이번 배정 구현 모델로 다시 구현하거나 blocked로 끝낸다. 새 배정에서는 다른 계열 head를 이어받으면 `roles.cross_reviewer`가 주 리뷰어다(아래 '작성 계보와 교차 리뷰'). 이번 실행이 코드를 바꿨으면 inherited를 쓰지 않고 실제 구현 모델을 기록한다.
- `from_run`은 그 head를 직접 구현한 실행이거나, 그 head를 `inherited`로 이어받았다고 기록한 실행이다. 코드를 바꾸지 않고 끝난 재개 실행의 차단·취소 영수증에 `inherited` 기록이 없으면 그 실행은 인계 출처가 될 수 없다. 그 앞에서 head를 구현한 실행을 `from_run`으로 적는다. 앞 영수증에 `implement`가 없으면(D61 전 계약의 차단·취소 영수증) 원장은 앞 `fallback` 재생 결과(전환 기록이 없으면 앞 배정 구현 모델)를 앞 구현으로 본다. 단 앞 실행이 재개 실행(manifest `job.resume_pr`)이면 앞 영수증이 `inherited`로 시작할 때만 인정한다. 그 밖에는 '앞 영수증에 implement 없음'으로 거부한다. 완료 영수증에 `implement`가 없으면 인계할 수 없다 (JAY-727, D61, 2026-12-06).
- 이어 세는 재개에서 앞 실행이 이미 지금 head에 대한 독립 최종 리뷰(실제 SHA를 적어 PR에 게시, 리뷰 모델을 transcript로 확인, 미해결 유효 지적 0건)를 남겼고 이번 실행이 head를 바꾸지 않았다면 그 회차를 이어 적는다. 그 리뷰가 지금 head의 최종 리뷰다. 같은 head를 다시 리뷰해 회차를 늘리지 않는다. 늘리면 `limits.review_rounds`를 넘을 수 있다. 이번 영수증의 `review`에는 그 회차를 게시한 리뷰의 url·계열·모델·session_id를 적는다. 그 리뷰 모델이 이번 배정 `roles.reviewer`와 같아야 한다. 다르면 이번 배정 리뷰어로 한 번 더 리뷰하되, 그 회차가 상한을 넘으면 리뷰 상한 차단으로 끝낸다.

`fallback`의 선택 필드 `policy_digest`는 그 기록의 `to`를 계산한 정책 지문이다. 소진·태우기 종료가 아닐 때 정책 변경으로 배정이 바뀌면 `reason: "policy_change"`와 `at`, `policy_digest`를 기록하며 전환 횟수에 세지 않는다.

실행 도중 모델이 바뀌었으면 일어난 순서대로 `fallback`에 적고, `implement`·`review`에는 마지막에 실제로 수행한 계열과 모델을 적는다. `role`은 `implement`·`reviewer`·`critic`이다. `reason`은 사용량 소진이면 `usage`, 리뷰 2회째에 구현 모델을 `roster.escalation`으로 올렸으면 `escalation`이다(구현만, 한 번만).

`fallback`은 완료 영수증만의 필드가 아니다. 차단(`blocked`)·취소(`cancelled`) 영수증도 PR head가 있으면 `head_sha`(40자리)와 `implement` {family, model, session_id}를 적는다. `implement`는 그 head를 쓴 구현 세션이며 transcript로 확인한다. 코드를 바꾸지 않은 재개 실행이면 `fallback` 첫 줄에 `inherited`(`from_run`)를 적고 이어받은 실행의 `implement`를 그대로 옮긴다. 이어받은 영수증에 `implement`가 없으면(D61 전 영수증) 그 실행의 구현 세션 transcript로 family·model·session_id를 확인해 적는다. 확인할 수 없으면 `implement`를 적지 않는다. 그때는 `inherited` 기록이 체인으로 대조된다. 지어내지 않는다. 다음 재개 실행이 이어받을 근거다. 그때까지 일어난 전환과 상향을 같은 형식으로 남긴다. 차단 사유가 리뷰 상한이 아니어도(기준 브랜치 실패, 선행 이슈 대기, 오너 결정 등) 마찬가지다. `from`·`to`에는 모델 이름이 아니라 계열(`policy.json`의 `families` 키, 예: `codex`)을 적고 `role`을 빠뜨리지 않는다. 기록이 없거나 형식이 틀리면 평가기(factory-eval)가 상향 모델로 돈 구현 세션을 '상향 기록 누락' 또는 판정 불가로 잡는다 (JAY-598·639·644, 2026-11-30).

```json
{"implement": {"family": "claude", "model": "claude-sonnet-5-5", "session_id": "..."},
 "fallback": [{"role": "implement", "from": "codex", "to": "claude", "reason": "usage", "at": "..."}]}
```

```bash
python3 scripts/receipt.py validate --manifest manifest.json --receipt receipt.json
```

| 대조 | 통과 조건 |
| --- | --- |
| 구현 모델 | 전환 기록을 따라간 끝의 모델과 정확히 같음. 기록이 없으면 배정된 모델. 올린 모델은 `escalation` 기록이 있고 리뷰가 2회 이상이거나 `inherited`로 앞 실행의 상향을 대조했을 때 인정 |
| 리뷰 모델 | 배정된 리뷰어와 같음. 새 배정은 실제 구현 계열의 코드를 볼 리뷰어(구현 계열이 배정 구현이면 `reviewer`, 그 짝 계열이면 `cross_reviewer`) |
| 작성 계보(새 배정만) | 작성 계열마다 그 계열과 다른 계열의 통과 리뷰가 최종 head에 있음. 이번 구현 계열은 `review`, 그 밖의 계열은 `cross_reviews`의 `author` 항목 하나 |
| 전환 | `fallback`을 순서대로 다시 계산한다. 각 기록의 `from`이 그 시점에 실제로 돌던 계열이고 `to`가 다시 계산한 배정이어야 한다. 사용량 전환 횟수는 상한에 포함된다. 올린 뒤의 구현 전환은 다시 계산한 상향 대상으로만 갈 수 있고, 갈 곳이 없으면 완료가 아니라 대기다 |
| 전환(인계) | `inherited`는 첫 implement 줄로만 기록하며 앞 실행의 동일 head·구현 모델·상향 상태를 대조한다. 리뷰 배정은 이번 실행을 따른다 |
| 같은 계열 리뷰 | 배정이 `same_family`를 허용했고 영수증에도 `same_family: true`가 있음 |
| 실행 모델 확인 | `verified_from_transcript`가 참. Claude 별칭만 확인됐으면 `alias_only: true`를 적으며 최종 줄이 L이 아닐 때만 인정 |
| 리뷰 세션 | 구현 세션과 다른 `session_id` |
| 리뷰 횟수 | `limits.review_rounds` 이하이고 미해결 유효 지적 0건. 상한을 넘겼으면 완료가 아니라 차단으로 넘긴다 |
| 상향 | 리뷰가 3회 이상이고 올릴 대상이 있으면 `escalation` 기록 또는 `inherited`로 대조한 앞 실행의 상향 상태가 있어야 한다. 단 `round_heads`에서 3회째 이후 head가 모두 2회째와 같거나 `review.rebase_only`가 원장에서 확인되면 요구하지 않는다. `round_heads`가 있으면 길이가 `rounds`와 같고 모두 40자리 SHA이며 마지막이 `head_sha`와 같아야 한다 |
| 줄 | 명세의 줄과 같거나 높음 |

종료 코드는 0 통과, 2 불일치다. 형식이 틀리거나 읽을 수 없는 입력도 2다. PR 상태·head·Linear 상태는 이 스크립트가 보지 않고 실행기가 확인한다. `roster` 키가 아예 없는 명세(이 규칙 전에 발송된 실행)와 완료가 아닌 영수증은 대조하지 않고 통과시킨다. 명세에 `policy`가 없으면 현재 정책이 발송 때와 같을 때만 대조한다.

### 작성 계보와 교차 리뷰 (D88b, 새 배정만)

최종 head에서, PR에 코드를 쓴 계열 각각마다 그 계열과 다른 계열의 통과 리뷰가 있어야 한다. 이번 실행은 언제나 최종 head에서 새 리뷰를 한 번 이상 하며 리뷰를 생략하지 않는다. 이 규칙은 새 resolve.py가 만든 배정(`roles.cross_reviewer` 키와 `inputs.review_family` 키가 있음)에만 걸린다. 옛 배정은 위 표 그대로 대조한다.

- **작성 계열.** 원장이 runs 폴더(이번 run 폴더의 부모)에서 같은 `job.issue_id`이고 `job.created_at`이 이번 실행보다 이른 실행의 `receipt.final.json`을 직접 읽는다. 앞 실행마다 작성 계열은 `implement.family`, `fallback`의 implement 줄 `from`(inherited 제외, 한 실행 안의 사용량 전환으로 바뀌기 전 계열), 그 영수증의 `lineage.authors`(claude·codex 목록일 때)이고, 계열마다 한 구간이다. 40자리 `head_sha` 또는 정수 `pr_number`가 있는 실행의 구간을 센다. `fallback` 첫 줄이 `inherited`이면 `implement.family`에서만 온 구간은 세지 않는다. 두 영수증의 `pr_number`가 모두 정수이고 다르면 그 실행의 구간은 모두 세지 않는다. 앞 통과 면제도 계열마다 따로 본다. 여기에 이번 실행의 구현 계열, `fallback`의 implement 줄 `from`(inherited 제외), 영수증 `lineage.authors`를 더한다. 조율자는 원장이 못 보는 계열(영수증 없이 남은 커밋 등)을 `lineage.authors`로 **더하기만** 한다. 빼지 못한다.
- **앞 통과 면제.** 같은 PR의 앞 영수증 가운데 그 head에서 리뷰를 통과한 가장 늦은 것(`review`의 family·model·session_id가 문자열, 미해결 0, 회차 1 이상, transcript 확인 또는 별칭 규칙, 40자리 head, completed이거나 `round_heads` 마지막이 그 head)까지의 구간은, 작성 계열이 그 통과 리뷰 계열(completed면 같은 head의 `cross_reviews` 계열 포함) 가운데 하나와 다르면 면제한다.
- **확인.** 최종 리뷰 전에 `python3 scripts/receipt.py lineage --run-dir <이번 run 폴더> --pr <N>`을 돌린다. 출력의 `authors`가 작성 계열, `required`가 계열별 리뷰어(`null`이면 볼 리뷰어 없음)다. `segments`에 구간마다 센 이유나 빠진 이유(`why`: no_final, no_implement, inherited, no_head_or_pr, other_pr, passed_in <run>)가 있다.
- **리뷰어.** 이번 구현 계열의 코드는 `review`(주 리뷰)가 본다. 다른 작성 계열 a의 코드는 `roles.cross_reviewer`(a와 다른 계열 = 이번 구현 계열의 새 세션)가 같은 최종 head에서 PR 전체를 본다. 다른 계열 head를 inherited로 이어받았으면 그 계열이 실제 구현 계열이므로 `cross_reviewer`가 주 리뷰어다.
- **영수증.** 교차 리뷰는 작성 계열마다 한 항목이다.

```json
{"lineage": {"authors": ["codex"]},
 "cross_reviews": [{"author": "codex", "url": "https://github.com/o/r/pull/1#issuecomment-2",
                    "family": "claude", "model": "claude-opus-5-5", "session_id": "...",
                    "head_sha": "<영수증 head_sha와 같은 40자리>", "unresolved_valid_findings": 0,
                    "verified_from_transcript": true}]}
```

  `session_id`는 implement·review 세션과 달라야 한다. 필요 없는 항목은 무시한다.
- **계열 충돌로 멈춤.** 필요한 리뷰어가 없으면(`lineage`의 `required`가 `null`, 또는 옛 배정 실행이 다른 계열이 쓴 코드가 섞인 PR을 만남) 리뷰 전에 `status: "blocked"`, `blocked_kind: "review_family_conflict"`로 끝낸다. 이번 실행은 리뷰하지 않는다: `review`를 비우거나, `review.rounds`를 0으로 두거나, 바로 앞 실행 final의 `review` 기록을 `session_id`·`url`·`rounds`·`round_heads`까지 그대로 이어 적는다. 이 종류로 끝나고 이번 실행이 리뷰하지 않았을 때만 병합기 `owner-resume --reapply-after`가 같은 오너 지시를 다시 적용할 수 있다(오너가 준 회차는 쓰지 않은 것으로 본다). 재개 실행은 회차를 1부터 새로 세므로 회차 숫자가 같다는 것만으로는 인정하지 않는다. 새 세션·새 url이거나, 식별자가 없거나, 앞 실행 final을 못 읽으면 재적용을 거부한다(`reapply_conflict_reviewed`).
- **이슈별 리뷰 계열.** Linear 라벨 `review-claude`·`review-codex`(정책 `intake.review_family_labels`)를 사전 점검이 읽어 resolve `inputs.review_family`에 넣는다. 지정 계열 R이면 구현 첫 후보가 R이 아닌 계열이다(태우기·프로젝트 primary보다 앞선다). 라벨이 둘이면 실행하지 않는다. 병합기 `owner-resume`·`cap-triage`(①)의 `--review-family claude|codex`가 라벨을 단다.

## 실행 중 지킬 것

- 이슈 하나에 실행은 하나다. 같은 이슈를 고르는 실행기를 둘 이상 두지 않으며, 낮과 밤 모두 같은 실행기가 같은 규칙으로 고른다.
- 시작할 때 `agent-running`을 붙이고, 완료·차단·대기로 끝날 때 반드시 뗀다.
- 완료 확인이 정책의 `intake.slot_timeout_hours`를 넘겨 실패하면 알리고 슬롯을 비운다. 무기한 점유하지 않는다.
- 실행 결과 기록은 덮어쓰지 않고 이어 쓴다. 차단으로 끝난 실행이 나중에 완료되면 새 기록으로 남긴다.

### 리베이스·base 병합만 한 변경 근거(D127)

완료·차단 영수증 `review`에 선택 필드로 적는다. 없으면 기존 판정 그대로이며 옛 영수증은 소급하지 않는다.

```json
"rebase_only": {
  "round2_base": "<2회째 head가 올라앉은 base 커밋 40자리 hex>",
  "patch_id": "<git patch-id --stable 첫 필드 40자리 hex>",
  "heads": {"<2회째와 다른 이후 head 40자리 hex>": "<그 head의 base 커밋 40자리 hex>"}
}
```

`heads` 키 집합은 `round_heads[2:]`와 차단 시 마지막 리뷰 뒤 `head_sha` 가운데 2회째와 다른 head와 정확히 같아야 한다. 리베이스면 새 base 브랜치 커밋, 병합이면 병합해 들인 base 브랜치 커밋을 적는다. 모든 값은 40자리 hex다. 충돌 해결 없이 patch-id가 같고 아래 3-way 병합 tree 대조도 통과한 경우만 조율자가 상향 없이 직접 수행한다.

원장은 run 폴더의 symlink 아닌 `manifest.json`에서 `config.repo_path`·`config.base_branch`를 읽는다. core-ser는 `review.url`의 owner/repo에 해당하는 `config.base_branches["owner/repo"].base`와 `config.repositories_root/repo` 디렉터리를 쓴다. origin(https·ssh·.git 허용)은 리뷰 URL 저장소와 같아야 한다. 원장은 다음을 모두 직접 확인한다.

- `round2_base`가 2회째 head의 조상이고 각 base가 대응 head의 조상이다.
- `round2_base`가 각 base의 조상이며, 이 base들이 모두 `refs/remotes/origin/<base_branch>`에서 닿는다.
- 아래 고정 옵션 명령의 첫 필드가 기록한 patch-id와 같다(빈 diff 거부). patch-id는 공백을 정규화하므로 이것만으로 면제하지 않는다.
- 각 `git merge-base --all <base_k> <round2_head>` 결과가 정확히 `round2_base` 하나여야 한다.
- 새 base에 2회째 head를 `git merge-tree --write-tree <base_k> <round2_head>`로 충돌 없이 병합한 tree(rc 0)가 실제 `git rev-parse <head_k>^{tree}`와 같아야 한다. 이것이 내용 동일 판정의 정본이다. diff 정규화·raw 비교는 하지 않는다. 공백·gitlink·모드·변경 위치도 tree에 포함된다.


형식 오류는 완료 거부·차단 `unverifiable`다. 저장소·객체·manifest·git 실패는 대조 불가이며 완료에서는 상향 누락 이유에 확인 실패를 붙이고, 차단에서는 `unverifiable`로 구분한다. 확인 결과 patch-id·base 출처·tree가 다르거나 병합 충돌이면 기존처럼 상향 누락이다. git 검증 전체에 monotonic 기준 8초 공유 예산을 두고, 호출마다 min(10초, 남은 예산)으로 제한한다. 예산 소진은 대조 불가다.

조율자의 patch-id 기록 명령(2회째·각 이후 head에 동일 적용):

```sh
git -c core.attributesFile=/dev/null -c core.quotePath=true -c diff.suppressBlankEmpty=false diff --ignore-submodules=none --submodule=short --no-renames --full-index --binary --no-color --no-ext-diff --no-textconv --src-prefix=a/ --dst-prefix=b/ -U3 --diff-algorithm=myers --no-indent-heuristic --inter-hunk-context=0 --no-relative --word-diff=none --output-indicator-new=+ --output-indicator-old=- '--output-indicator-context= ' -O/dev/null --patch <base> <head> -- | git patch-id --stable
```

이 명령은 submodule 변경을 숨기지 않으며 알고리즘·문맥·출력 형식과 전역 attributes 파일을 고정한다. 원장은 동일 옵션으로 patch-id를 재계산한다. `GIT_*` 환경 변수와 전역·시스템 git 설정도 차단한다.

조율자는 push 전에 `git merge-base --all <base_k> <round2_head>`가 `round2_base` 하나인지 확인하고, `git merge-tree --write-tree <base_k> <round2_head>`의 tree와 `git rev-parse <head_k>^{tree}`를 비교한다. 리베이스 결과가 3-way 병합 tree와 다르면(드문 경우) 면제되지 않고 정상 상향이 필요하다.

merge-tree는 객체를 쓰므로 임시 objects 디렉터리를 `GIT_OBJECT_DIRECTORY`로, `git rev-parse --git-common-dir` 기준 실제 objects 경로를 `GIT_ALTERNATE_OBJECT_DIRECTORIES`로 지정한다(worktree도 공용 objects를 사용). 조율자도 이 격리 환경에서 확인하고 끝나면 임시 디렉터리를 삭제한다. 원장은 merge.renames=true, merge.directoryRenames=conflict, diff.renames=true, merge.renormalize=false, merge.default=text, merge.conflictStyle=merge, diff.algorithm=myers, core.attributesFile=/dev/null을 -c로 고정한다. 저장소 외부 merge driver는 false로 덮어써 실행하지 않고 충돌로 접는다.

임시 objects 환경을 설정하고 외부 merge driver 설정을 위와 같이 차단한 뒤 다음 고정 명령의 첫 출력을 비교한다.

```sh
git -c core.attributesFile=/dev/null -c merge.renames=true -c merge.directoryRenames=conflict -c diff.renames=true -c merge.renormalize=false -c merge.default=text -c merge.conflictStyle=merge -c diff.algorithm=myers merge-tree --write-tree <base_k> <round2_head>
git rev-parse <head_k>^{tree}
```

objects alternates 경로는 인용 없이 그대로 전달한다(한글·공백 허용). 콜론이 있거나 큰따옴표로 시작하거나 제어문자가 있는 경로는 merge-tree를 부르지 않고 대조 불가로 접는다. merge-tree rc 1은 stdout 첫 줄에 40자리 tree OID가 있고 stderr에 `error:`·`fatal:`로 시작하는 줄이 없을 때만 실제 충돌로 분류한다. OID 없음·다른 종료 코드·stderr 오류는 대조 불가이며, 정상 종료도 유효한 OID를 요구하며 stderr의 `error:`·`fatal:` 줄은 대조 불가다. 다른 git 단계의 객체 읽기 오류도 대조 불가다.

판정 근거는 rc와 엄격히 파싱한 stdout이다. stderr는 줄별로 `error:`·`fatal:`로 시작하는 줄만 오류로 보며 `warning:`·`hint:` 등 그 밖의 줄은 판정에 쓰지 않는다(경고 문구 목록 없음). alternates·객체 실패는 오류 줄이나 비어 있는/missing stdout으로 검출되며, 경고 자체는 결과 정확성을 바꾸지 않는다.

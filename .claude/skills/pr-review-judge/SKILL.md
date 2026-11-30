---
name: pr-review-judge
description: implementation child issue に紐づく PR をレビューし、linked issue の contract と PR diff / 証跡を照合して APPROVE / REQUEST_CHANGES / HUMAN_REVIEW_REQUIRED を判定する。verdict は `verdict` / `reviewed_head_sha` / `blockers` / `warnings` の最小 convention で呼び出し元へ返す（Issue #1873）。verdict コメントの GitHub 投稿は生の `gh pr review` を呼ばず、control-plane が通常の `gh pr comment --body-file` で行う。self-authored PR でも常に `event: COMMENT`。
---

# PR Review Judge（PRレビュー判定）

> **移管状況 (I-4-4D5)**: 本 Skill は移管元 `squne121/loop-protocol` tag `pre-split-agent-platform-20261020` (commit `6fa07b6a0ab932a62f08db6a8d521c0dfded2075`) の同名 Skill を最小差分で移管したもの。差分は `docs/dev/i4-4d5-pr-review-consumers-manifest.json` の `intentional_diff` に記録している。
>
> - **現行状態 (I-4-4D15, #115)**: 下記の「一時 disable」「no-dispatch」は D5/D13 時点の履歴記述。D15 の owner decision で `disable-model-invocation: true` は解除済みで、`pr-reviewer` SubAgent への `skills:` preload と main session からの明示 dispatch が可能（「Dispatched Read-only Review (D15)」）。verdict の GitHub 投稿・`impl-review-loop` の自動 dispatch・Final Gate は引き続き未承認。
> - **一時 disable**: frontmatter に `disable-model-invocation: true` を設定している（Claude Code 公式 Skill 仕様では、Claude の自動 invoke と SubAgent への preload が抑止される）。したがって `pr-reviewer.md` の `skills: [pr-review-judge]` による preload は **まだ有効ではない**。これは意図的な deferred であり、本番稼働の証明ではない。動作検証と下記の未移管依存が揃うまで解除しない。
> - **no-dispatch / no-publish / 手動 read-only 限定有効化 (I-4-4D13, #111)**: 手動 `/pr-review-judge` は disable では防げない。D13 の owner decision により、**ユーザーが対話的 Claude Code で明示的に `/pr-review-judge <PR>` を手動 invoke した場合に限り**、下記「Manual Read-only Review (D13)」で単一の既存 PR の read-only レビューを実行する。それ以外の経路（Claude 自身の自動 invoke、SubAgent への preload、loop からの dispatch）は引き続き **実行しない**（fail-closed）。Reviewer SubAgent の dispatch と、verdict の GitHub 投稿（`gh pr comment` 等の GitHub 書込）も **実行しない**。手動 read-only 経路が動いたことは、自動 loop・Final Gate・本番稼働の証明ではない。
> - **未移管の hard dependency**（実レビュー手順が参照するが本 repository には存在しない）: `pr-review-judge/scripts/ci_verdict_summary_v2.py` / `wait_pr_checks.py`、`implement-issue` Skill、`gemini-cli-headless-delegation` Skill、`docs/dev/workflow.md`、`docs/dev/schema-governance.md`、`.github/pull_request_template.md`。後続の runtime 結線工程の担当である（owner / rerun_condition は manifest の `unmigrated_references`）。`ci_verdict_summary.py` / `check_pr_review_gates.py`（D6, #99）、`validate_pr_body.py`（D7, #101）、`open-pr` Skill（D11, #108）、`scripts/allowed_paths_review_gate.py`、`impl-review-loop/scripts/wait_ci_checks.py` は移管済みで、手動 read-only 経路が使うのは `allowed_paths_review_gate.py` / `check_pr_review_gates.py` / `ci_verdict_summary.py` / `impl-review-loop/scripts/wait_ci_checks.py` / `validate_pr_body.py` のみ。 旧 Claude Code hook `.claude/hooks/pr_reviewer_guard.py` は I-4-4D8（#103）の owner decision により再移管しない（`pr-reviewer.md` の `hooks` は撤去済み）ため、未移管の依存としては扱わない。hook がなくても Bash を持つ Reviewer が変更コマンドを技術的に実行できないとは主張しない。
> - 現行の正本は `AGENTS.md` / `docs/dev/github-ops.md`。本文中の旧 repository の Issue・PR 番号、`docs/dev/workflow.md`、ゲーム固有の例は移管元の履歴記述であり、現行の実行認可や正本ではない。

## Manual Read-only Review (D13)

**適用条件**: ユーザー自身が対話的 Claude Code に明示的に `/pr-review-judge <PR番号|URL>` を入力した場合だけ、この節で単一の既存 PR を read-only でレビューする。（D15 (#115) 以降は、これに加えて下記「Dispatched Read-only Review (D15)」の main session 明示 dispatch 経路でも、この節の M1→M8 を実行する。）
D13 時点の方針: `disable-model-invocation: true` は維持する。Claude が自分でこの Skill を起動しない。SubAgent（`pr-reviewer` / `pr-reviewer-lite`）へは dispatch も preload もしない。**D15 (#115) の現行状態**: この D13 時点の `disable-model-invocation: true` 維持と SubAgent への dispatch／preload 禁止は、後述の「Dispatched Read-only Review (D15)」が定める main session の明示 dispatch 経路に限り上書きされている（`pr-reviewer-lite` と、それ以外の自動 invoke／loop dispatch は引き続き禁止）。Claude が自分でこの Skill を起動しない運用方針は維持する。
入力が無い・複数 PR・PR が存在しない場合は何もせず停止する。これは **運用指示** であり OS／権限による隔離ではない。CLI の tool permission だけで書込が技術的に拒否されるとは主張せず、実行した呼出しの観測で no-write を示す。

**native 証跡の取得**: PR 番号／URL だけで開始し、追加の user input は要求しない。D13/D15 の正規入口に限り、M3 で必要になった native facts は Reviewer 自身が「1) Linked Issue を特定」の固定 read-only GraphQL query で fresh 取得し、既存の実効 permission の下で照合する。取得が許可されない、取得不能、不完全または不一致なら、M3 で blocker を記録して `REQUEST_CHANGES` で停止する。

**禁止（reviewer 実行中）**: GraphQL mutation、REST 書込み、`gh pr comment|edit|review|create|merge|ready|close|reopen|update-branch`、`gh issue comment|edit|close|create`、
`git push|commit|merge|rebase|reset`、リポジトリのファイル編集、Bot／Broker／controlled `pr_*` route、追加認証・認証変更・permission 設定変更、verdict の GitHub 投稿。Procedure の「0) Self-authored PR ガード」と「6) verdict 投稿」は **この経路では実行しない**。
読取（`gh pr view|diff|checks`、`gh issue view`、`gh api` の GET、`gh repo view`、`git fetch`（D13 のローカル ref 取得のみ。D15 は caller が準備）、`git diff|log|merge-base|rev-parse|cat-file|show`）だけを使う。HTTP POST transport の例外は、D13/D15 の正規入口で M1 が確定した単一 PR に対する次の 2 つの固定 read-only GraphQL query と、それぞれのページ取得だけ。M3 は「1) Linked Issue を特定」の固定 query で native facts（`closingIssuesReferences`・`commits`・照合用 identity）を取得し、適用時の M8 の再確認でも同じ query だけを使う。M5 は既存 `ci_verdict_summary.py` の固定 `STATUS_CHECK_ROLLUP_QUERY` で current-head CI facts（`statusCheckRollup`・CheckRun provenance 等）を取得する。相互の代用はしない。Reviewer 自身が既存の実効 permission で取得・照合し、許可されない場合は迂回せず該当 step の blocker として停止する。その他の POST（`-f`/`-F`/`--input` 等の暗黙 POST を含む）・PATCH・PUT・DELETE は禁止する。

**手順（M1→M8 の順に実行し、省略・並べ替えをしない）**。`<owner>/<repo>` は M1 で確定した値のみを使う。

1. **M1 repo／PR identity**: `gh repo view --json nameWithOwner` と `gh pr view <PR> --json number,url,state,isDraft,isCrossRepository,headRefName,headRefOid,baseRefName,baseRefOid,title,body,closingIssuesReferences` を取得する。PR URL の repo が現在の repo と異なる、`isCrossRepository: true`、`state != OPEN`、取得失敗はいずれも blocker（`foreign_repository` 等）。以降 `headRefOid` を `reviewed_head_sha` とする。入力の `reviewed_head_sha` と異なれば stale として blocker。
2. **M2 linked Issue**: PR 本文の `Closes #N`／`Refs #N`（または `closingIssuesReferences`）から候補 `N` を取り、`gh issue view <N> --repo <owner>/<repo> --json number,url,state,body` を fresh 取得する。同一 repo の Issue か、`Outcome`／`Acceptance Criteria`／`Allowed Paths`／`Verification Commands` を持つ実装 Issue かを確認する。候補が複数なら対象契約と PR の対応を独立に照合し、根拠なく選ばない。特定不能・不正・foreign は blocker。
3. **M3 reference evaluator**: 「1) Linked Issue を特定」の `validate_pr_body.py --evaluate-reference-policy` を実際に実行し `decision`／`body_verdict`／`reason_code` を使って判定する（reviewer が本文の文字列から推測しない）。`nonclosing_required` かつ linked Issue が OPEN のときは、既定 `Refs` と旧 A1/A2 のいずれでも Reviewer 自身が下記の固定 query で全ページを取得・照合し、native auto-close risk check を実行する。facts を組み立てられない場合、実行不能・出力不正・`fail_closed`・`body_verdict: block|repair`、必要な native check が `clear` 以外の場合は blocker。「判断入力の照合」に従い、評価した本文の `pr_body_sha256` と linked Issue 本文の SHA-256、repo・PR・HEAD・base ref/OID・state・Draft・title、linked Issue identity・state、適用 reference facts／decision comment を束縛し、各 identity・本文 SHA-256 等の照合に使った値と結果を既存の M3 手順ログに記録する。M6/M7 では同じ判断入力（`$PR_JSON` 等）を使うか、fresh 再取得分をすべて照合してから使う。native check を実行した場合は同じログに全件の照合結果と既存の `status`／`reason_code`、採用メッセージの確認結果を、上の束縛と一緒に記録する（raw facts の受け渡しや出力 field の追加はしない）。
   - M3 手順ログには linked Issue の repo・番号／URL・state・本文 SHA-256 と、適用 decision comment の identity（`id`／`html_url`／`issue_url`）・本文 SHA-256・投稿者（`user.id`／`user.login`）・authority（`author_association`）の実測値と照合結果を残す。真正な非適用の場合も明記し、取得不能・欠落を非適用としない。
4. **M4 Allowed Paths**: live Issue の `## Allowed Paths` の path pattern を **そのまま** JSON 配列にし（省略形・説明文中の path を補完しない。解釈不能なら blocker）、D13 では `git fetch --no-tags origin "+refs/pull/<PR>/head:refs/remotes/pr-review/<PR>"` で head をローカルに取得し、base object が不足する場合は観測済み `baseRefOid` で取得する（移動し得る base ref 名は使わない）。D15 では caller が同じ対象を取得済みであることを前提とし、Reviewer は fetch せず、取得 ref の OID が M1 の HEAD と一致し、固定 HEAD/base の commit objects を読み取れることを確認する。欠落・不一致・実効 permission 拒否なら M4 で停止し、別の ref や親の申告で代用しない。この確認後に次を実行する。`status != ok`（`fail_closed`／`indeterminate`）は blocker。M3 で束縛した base OID と HEAD から得た `diff_base_sha` と固定比較範囲（比較基点から HEAD まで）を M4 で確定し、同じ束縛に加えて M4 手順ログに記録する。
   `uv run --locked python3 .claude/skills/pr-review-judge/scripts/allowed_paths_review_gate.py --pr-number <PR> --base-ref <baseRefName> --current-base-sha <baseRefOid> --head-sha <HEAD_SHA> --reviewed-head-sha <HEAD_SHA> --allowed-paths '<JSON>' --issue-number <N>`
5. **M5 head-scoped CI**: 「4) CI 証拠」の `wait_ci_checks.py` を、**M5 に限り** `--required --interval 1 --timeout-seconds 30` と `--head-sha <HEAD_SHA>` で実行する（節 4 の `--timeout-seconds 1` は M5 では使わない。helper は PR HEAD と required inventory の取得後、最初の checks 取得より前に経過時間を判定するため、GitHub API の読取りが 1 秒を超えると required が 0 件でも誤って `pending_timeout` になる。30 秒は API 遅延の許容上限であり CI 完了を待つ設定ではない。required 0 件の判定は最初の読取り完了後すぐ返り、inventory が非空で未 materialize の本当の pending は 30 秒後に `pending_timeout` として blocker のまま。helper の共通契約は変更しない）。(a) **effective required が非空**の場合（従来どおり）: `CI_WAIT_RESULT_V1.status == passed` かつ `current_head_sha == <HEAD_SHA>` のときだけ pass。(b) **effective required が 0 件と確認できる場合だけ（D14, #113）**: `status == no_checks` かつ `current_head_sha == <HEAD_SHA>` を「required 0 件」の証明とする（`wait_ci_checks.py` は Ruleset と Classic 双方の required inventory の取得に成功して空であり、かつ `gh pr checks --required` が 0 行のときだけ `no_checks` を返す。inventory の取得失敗・403・不正応答は `gh_error` 等の別 status、inventory が非空で未 materialize は `pending_timeout` になり、いずれも 0 件の証明にならない。`gh pr checks --required` 単独の error／空結果を 0 件の根拠にしない。required 設定は変更しない）。この (b) のときに限り、続く `ci_verdict_summary.py` が `exit 0`・`status == all_pass`・`errors == []`・`head_sha == expected_head_sha`・`checks` が非空で、既存の除外規則を適用した評価対象（`excluded_checks` の名前だけでは絞らない）の全件が current head で success（`failed_checks`／`pending_checks`／`stale_checks` が空）であることを確認できれば CI 条件を満たす。その場合 `warnings[]` に「required checks 0 件（inventory 空を確認）。CI は CheckRun 全件 success で評価（StatusContext＝旧 commit status は評価対象外）」と追記する。`pending_timeout`／`no_checks`（(b) の条件を満たさないもの）／`skipped_only`／`failed`／`cancelled`／`head_sha_changed`／`gh_error`／出力不正はすべて CI 不明または失敗として blocker（待って APPROVE に変えない）。(a)(b) いずれも続けて `ci_verdict_summary.py` を実行し、`exit != 0`（空 CI の `no_required_evidence`、pending、failed、skipped、stale、重複・曖昧結果を含む）は blocker。
   - **M5 の HEAD 照合**: summary の最上位 `head_sha` は PR HEAD。公開 `checks[].head_sha: null` は内部の `checkSuite.commit.oid` 欠落を意味しないが、`all_pass` 単独を個別の出所証明にも使わない。不明時は対象 commit の CheckRun を `filter=all` 付きの全ページ GET、または個別 CheckRun ID の GET で確認する。`excluded_checks` の名前だけで除外せず、ID・workflow・event・HEAD・結果を使って既存の除外／rerun 規則が実際に評価した行を識別する。Actions run を根拠にする場合は run ID・attempt・HEAD・状態と、該当 attempt の job ID から `check_run_url` 等で CheckRun ID への対応を確認する。正当に除外された shadow や旧 rerun を失敗扱いせず、評価対象行の出所を確定できなければ blocker。required inventory はこの照合から推測しない。
6. **M6 deterministic gate**: 「判断入力の照合」を行い、M3 と同一の PR／Issue 本文を末尾改行を保持して復元し、`check_pr_review_gates.py --rule all --pr-body="$PR_BODY" --pr-head-sha <HEAD_SHA> --local-head-sha <HEAD_SHA> --issue-body="$ISSUE_BODY"` を実行する（単独 rule は schema 検証で失敗する。`--ci-artifact` は旧形式 artifact が実在する場合だけ渡す）。出力が得られない（exit 2）は blocker。`g3`／`g4`／`g5` のいずれかが `fail`／`indeterminate` なら blocker とし `REQUEST_CHANGES` を返す（`g4` の head 不一致＝stale は常に blocker）。`g1`／`g2`／`g6` の `fail` は、理由（実 CI・証拠・Allowed Paths の不整合か、旧形式の必須 artifact 欠落による checker の fail-closed か）を区別して扱う。**manual 専用の適用条件（D14, #113）**: 次をすべて満たす場合に限り、その gate の fail を「旧形式 artifact 未提供のため未評価」として blocker から外してよい。(i) `minimal_context` が **欠落だけ**を示す（g1: `--ci-artifact` を渡していない場合の `G1: required --ci-artifact missing or unreadable`。artifact を渡して同文言なら読取不能な旧 artifact の実在として blocker、g2: `G2: no structured findings block found in PR body`、g6: `allowed_paths_gate block missing; producer_role field missing` の両方が欠落）。(ii) 対応する manual 証拠が肯定的に確認済み（g1→M5 の CI、g2→M7 の実 diff／AC evidence、g6→M4 の Allowed Paths gate `status == ok`）。(iii) `g4` が `pass`。(iv) PR 本文・添付に旧形式 artifact（findings を示唆する fenced block があるのに g2 が未検出な壊れた block を含む。`ci_test_selection/v1` の uncovered 指摘、findings block、`allowed_paths_gate`／`producer_role` の一部記載）が**実在して矛盾・不完全**な場合は欠落ではなく不整合として blocker のまま。未評価と判断した gate は **`PASS` と報告せず**、`warnings[]` に「旧 g1/g2/g6 は artifact 未提供のため未評価（manual M4／M5／M7 で代替確認）」と明記する。(i)〜(iv) のいずれかを満たせない gate の fail は blocker とし `REQUEST_CHANGES` を返す。ただし g2 が (i)(iii)(iv) を満たし、他に blocker がなく、(ii) の M7 だけが未実行の場合は、M6 で g2 の確定を保留して M7 に進む。この時点で g2 を `PASS`・警告・blocker のいずれにも確定しない。不正・読取不能な旧 artifact や他の blocker は保留・緩和しない。M4／M5／M7 のいずれかが否定的・証拠不足なら、旧 gate の扱いに関わらず `APPROVE` は禁止。旧 artifact を偽造せず、新しい判定器・wrapper・schema も作らない（共通 checker の `--rule all` の strict な fail-closed 挙動は変更せず、他の consumer に影響しない）。
7. **M7 diff と AC／evidence**: 「判断入力の照合」を行い、M4 が評価した固定 base/head と `diff_base_sha` で全変更範囲を固定し、Issue の各 AC を M3/M6 と同じ PR／Issue 本文（`pr_body_sha256` を再照合し、Issue 本文 SHA-256 も照合）の達成状況と実差分・CI 証跡に照合する（「5) PR Evidence / AC の一致」と下記の一次証拠の規則）。本文の自己申告だけを根拠にしない。明示 closing がある場合は、M5 の固定 HEAD の CI と適用 AC の実証（必須 runtime を含む）、実際の Issue 完了と明示された close 意図の一致をそれぞれ確認する。不明・未完・runtime 未検証なら closing は認めず blocker とする。scope 混入は blocker。immediate runtime AC の実 evidence が無い場合は未検証として `warnings[]` に残し、**このレビュー自身の出力をその PR の runtime evidence として数えない**。
   - **固定範囲と意味評価の担当**: `diff_base_sha` から固定 HEAD までの Git diff を正本とし、rename・削除・binary を含む全変更範囲を列挙する。`gh pr diff <PR>` を使うなら固定範囲と照合し、切断時は同じ objects をファイル・hunk/行範囲で分割する。各範囲に Reviewer 自身または実装担当から独立した照合担当の意味評価を対応づける。Reviewer は変更起因リスクを優先し、担当・範囲の欠落、資格、矛盾、欠陥を自分で判定する。inventory・hash・結論だけは意味評価ではない。対応を確定できない部分は自身で補うか未完了とする。
   - **manifest の意味差分**: 同じ固定 base/head の JSON を decode し、変更キーと埋込本文の差分を評価する。エスケープされた行の長さや raw blob hash を読了の代わりにしない。既存 parity の再構成・current pin 照合は意味評価と別に確認し、source/historical pin の改変を見逃さない。
   - **独立証跡の資格**: 実施者と独立性、repo／PR／HEAD／固定比較範囲／Issue 契約 SHA／該当 VC（逐語 command と digest）、各評価の一次証拠と個別結果を照合する。適格な範囲の読み直しや再実行は不要。未変更回帰を参照する場合は関係する実装・テスト・依存・環境条件の不変性を現 HEAD に対して確認し、他 HEAD の結果は補助資料に限る。current-head CI／独立 VC の authority と skip・fallback 禁止は `references/evidence-policy.md` に従い、古い結果を現 HEAD の PASS に変換しない。有限 Claim は「4.6b」を実行し、そこで参照する直接証拠規則と到達 marker の出力義務を適用する。テスト証拠で裏づける各 case は、識別・要求挙動の executable assertion・対応する肯定的な個別結果を確認する。Safety Claim の非テスト証拠や混在セルは `references/safety-claim-gate.md` に従い、各 subclaim を直接裏づける証拠ごとに評価する。aggregate PASS、例示、自己申告だけでは満たさない。
   - **Reviewer の最終判断**: M7 手順ログに変更範囲・Claim ごとの担当と一次証拠、再利用した部分と自分で追加確認した部分を残す。実装欠陥・証跡不足・環境制約（読取切断を含む）・審査未完了は区別し、証跡や読取だけの問題に新 commit や全 suite 再実行を求めない。
   - M6 で保留した g2 は M7 の結果後に確定する。実 diff／AC evidence の肯定的な確認が完了し、(i)〜(iv) をすべて満たす場合だけ「旧形式 artifact 未提供のため未評価」として M6 所定の `warnings[]` に記録する（`PASS` にはしない）。否定的・証拠不足・M7 未完了なら g2 は blocker とし `REQUEST_CHANGES` を返す。保留のまま M8 や verdict へ進まない。
8. **M8 verdict 直前の fresh 再照合と出力**: `gh pr view <PR> --json headRefOid` を再取得し、続く PR の REST GET（`repos/<owner>/<repo>/pulls/<PR>`）で `number`・`head.sha`・`base.repo.full_name`・`base.ref`（`baseRefName`）・`base.sha`（`baseRefOid`）・`state`・`draft`・`title`・`body` を同じ応答で取得する。REST の repo・PR と `jq -j '.body'` の SHA-256 を M3 の束縛と照合し、state（表記を正規化）・Draft・title も M1 と照合する。両方の HEAD、REST の base ref/OID が判断入力と同じで、観測した固定 OID と HEAD から求めた merge base が M4 の `diff_base_sha` と一致し、比較範囲も同一であることを確認する。base OID が変われば比較基点が同じでも不一致とする。
   - M2 と同じ対象指定で linked Issue を fresh 取得し、repo・Issue identity・state・正確な本文 SHA-256 を照合する（state は `OPEN`／`CLOSED` に正規化）。適用 decision comment は同じ REST GET で fresh 取得し、identity・正確な内容・投稿者・authority を照合する。Issue とコメントそれぞれの文字列 `body` は末尾改行を保持する `jq -j '.body'` の SHA-256 で比較する。コメントが非適用なら fresh PR 本文と reference facts が引き続き非適用であることを確認する。M8 手順ログには M3 と同じ項目の fresh 実測値と一致結果、または確認済みの非適用を記録する。
   - native check の適用時は「1) Linked Issue を特定」の同じ固定 query の全ページ、live merge settings、採用予定の方式・確定済みメッセージ（未定の `null` を含む）を fresh に確認する。GraphQL と REST の PR 束縛、全件性、closing relation の集合、順序を保った commit の OID・message、および `merge_settings`／`merge_method`／`final_squash_message` が M3/M6/M7 で使用した facts と一致することを確認する。native facts を M5 の CI facts で代用しない。
   - M3/M6/M7 で使用した全判断入力に対する fresh readback の照合値（本文は SHA-256）と結果を M8 手順ログに記録する。不一致（同一 HEAD の編集を含む）、取得不能・不完全なら `APPROVE` せず最初から再レビューする（既存の上限どおり 1 回まで。再び不一致・照合不能なら `HUMAN_REVIEW_REQUIRED` で停止する）。既存 permission で読取が拒否された場合は迂回・再試行せず `HUMAN_REVIEW_REQUIRED` で停止する。一連の読取は atomic snapshot や確認後の不変性を保証しない。merge 直前の native relation 再確認は別途必須。続いて結果を呼び出し元の会話に返す。

**verdict**: blocker があれば `REQUEST_CHANGES`。blocker が無く、semantic な判断や未検証の runtime AC が残る場合は `HUMAN_REVIEW_REQUIRED`。`APPROVE` は M1〜M8 がすべて完了し、blocker が 0 件で、CI が current head で `passed`（required 0 件が M5 (b) で確認できた場合は current head の全件 success）、reference／Allowed Paths が肯定的に確認でき、M8 で head が不変で、比較範囲を含む全判断入力の fresh 照合が完了したときに限る。不明・stale・foreign・欠落証跡・script 未接続・予期しない出力から `APPROVE` を出さない。

**出力（会話内のみ）**: 人間可読の要約、M1〜M8 を実行順に並べた手順ログ（各 step で実行したコマンドの種類と結果）、実行した read-only 呼出しの一覧、最小 YAML ブロック（`verdict`／`reviewed_head_sha`／`blockers`／`warnings`）。新しい schema field・wrapper・script は追加しない。GitHub にもファイルにも書かない。

## Dispatched Read-only Review (D15)

**適用条件**: 対話的 Claude Code の main session が、ユーザーの明示依頼に基づいて単一の既存 PR を指定し、`pr-reviewer` SubAgent を明示的に起動した場合だけ、この節で read-only レビューを行う。`pr-reviewer` は起動時に本 Skill を `skills:` で preload する（I-4-4D15, #115 の owner decision により `disable-model-invocation: true` を D15 限定で解除した）。

**解除の副作用（隠さない）**: `disable-model-invocation` を外したため、Claude が本 Skill を自動 invoke することが技術的に可能になった。これは自動 dispatch・`impl-review-loop` の自動稼働・verdict 投稿・Final Gate の承認を意味しない。運用指示だけで自動 invoke を技術的に完全阻止できるとは主張せず、新しい hook や権限 wrapper による保証も作らない。`impl-review-loop` Step1/Step2/Step4/Step5 の正規自動 dispatch は引き続き禁止する。

**手順**: 上記「Manual Read-only Review (D13)」の M1→M8（M5 (a)(b) と M6 の manual 適用条件を含む）を **同じ順序・同じ禁止事項で** 実行する。M1〜M8 を省略・並べ替えしない。PR 番号が無い・複数 PR・PR が存在しない場合は何もせず `insufficient_context` で停止する。

**caller の事前準備**: 対象 PR の固定 HEAD と実行 worktree を照合し、当該 HEAD の Skill と `pr-reviewer` Agent 定義（`skills:` の指定を含む）がそのコンテキストに配置されていることを確認する。M4 の比較 objects を準備し、そこで明示 dispatch する。実 preload 本文は既存のローカル transcript 等で容易に決定論的照合ができる場合だけ caller が照合する。取得不能なら未観測と記録し、追加計測や再実行は要求しない。旧 Skill の使用や対象不一致が明らかな場合は正規レビューとして扱わず、後からのファイル読取で preload を代用しない。

**Reviewer の責務**: M1 の対象 binding と M4 の object binding を含む M1〜M8 の独立審査に集中する。preload の出所を自己証明する必要はなく、その観測証跡がないことだけを理由に審査を止めない。明確な旧 Skill・対象不一致・実効 permission 拒否は既存の停止条件に従う。

**native 証跡の責務**: dispatch 元は既存の入力で単一 PR を指定する。親の raw ページの手渡しは不要で、Reviewer 自身が M3 で取得した fresh な応答だけを native 判定に使う。適用時は M8 でも自ら fresh 取得して再確認する。D13 と同じ固定 query・照合・停止条件を適用する。

**返却**: 最終応答は `verdict` / `reviewed_head_sha` / `blockers` / `warnings` の 4 field と、M1〜M8 各 step の証拠を main session へ返す。GitHub への verdict 投稿、`gh pr review`、PR／Issue への書込、ファイル編集は行わない。SubAgent の返答は main session が独立に照合する。レビュー自身の出力を、その PR の runtime evidence として数えない。終端（terminal completion）前に完了を主張しない。

## Input（入力）

- `PR番号` または `PR URL`（必須）
- `reviewed_head_sha`（任意）

## Procedure（最小化版）

### 0) Self-authored PR ガード

`PR author == 実行アカウント` の場合でも、投稿は常に通常の `gh pr comment --body-file`・`event: COMMENT` 相当固定（`--approve` / `--request-changes` を意味する formal review event は生成しない。専用 semantic publisher は使用しない。詳細は「6) verdict 投稿」参照）。

### 1) Linked Issue を特定（reference の判定は entrypoint の結果で決める、Issue #2878）

linked Issue は PR 本文の `Closes #N` だけでなく `Refs #N` からも特定する。ただし「この reference が妥当か」は reviewer が PR 本文の文字列から推測せず、
`open-pr` の単一 evaluator（`validate_pr_body.py`）の entrypoint 結果だけで決める。候補 Issue 番号 `N` は PR 本文が参照する `Closes #N` / `Refs #N`（または `closingIssuesReferences`）から取り、facts を gh で fresh 取得して実行する
（reviewer は Bash でファイルを書けないため、入力は process substitution で渡す。`decision_comment` は PR 本文に `Reference-Decision:` 行がある場合のみ `gh api repos/<owner>/<repo>/issues/comments/<id>` の `html_url` / `id` / `issue_url` / `author_association` / `body` を `url` / `id` / `issue_url` / `author_association` / `body` として渡し、無ければ `null`）。該当コメントは内容の SHA-256・identity（`id`／`html_url`／`issue_url`）と投稿者（`user.id`／`user.login`）・authority（`author_association`）も束縛する。本文・identity・投稿者・authority の欠落を許容せず、投稿者は照合だけに使い evaluator の既存 JSON には加えない。

**判断入力の照合**: M1/M2 の成功済み readback の `body`（文字列）は `$PR_JSON` / `$ISSUE_JSON` から `jq -j` で取り出し、各 SHA-256 を計算する（末尾改行を追加・削除しない）。readback の取得・検証失敗や型不一致を空本文に置き換えない。evaluator の repo・Issue・PR・`pr_body_sha256` をこの readback と照合し、適用 reference facts は evaluator に渡した `$REFERENCE_FACTS_JSON` と同じものを使う。

M6/M7 は M3 と同じ取得データを使う。別 Shell などで再取得する場合は、repo・PR・HEAD・base ref/OID・M4 の比較基点／範囲・PR state／Draft／title／本文 SHA-256・linked Issue identity／state／本文 SHA-256・適用 reference facts（decision comment の束縛と適用 native facts を含む）をすべて確認済みの内容と照合し、完全一致した場合だけ使う。取得不能・必要値の欠落・不一致は blocker。M4 の Allowed Paths と M7 の AC／evidence も、この Issue 本文を根拠にする。同一 shell 変数を手順間で保持する必要はなく、一時 JSON ファイルや永続化も行わない。

M6 の `--pr-body`／`--issue-body` はファイルではなく本文引数。Bash の `$(...)` で直接本文を取り出すと末尾改行を失うため、M6/M7 は検証済み JSON から次のように復元する（両方の `read` が成功し、`printf '%s'` で出力した各本文の SHA-256 が M3 と一致した場合だけ続行する）。

```bash
IFS= read -r -d '' PR_BODY < <(printf '%s' "$PR_JSON" | jq -ej '.body | select(type == "string" and (index("\u0000") == null)) | ., "\u0000"')
IFS= read -r -d '' ISSUE_BODY < <(printf '%s' "$ISSUE_JSON" | jq -ej '.body | select(type == "string" and (index("\u0000") == null)) | ., "\u0000"')
```

```bash
uv run --locked python3 .claude/skills/open-pr/scripts/validate_pr_body.py --evaluate-reference-policy --body-file <(printf '%s' "$PR_JSON" | jq -j '.body') --linked-issue <N> --linked-issue-body-file <(printf '%s' "$ISSUE_JSON" | jq -j '.body') --reference-facts-file <(printf '%s' "$REFERENCE_FACTS_JSON")
```

`$REFERENCE_FACTS_JSON` は `jq -n --arg repo <owner>/<repo> --arg state <OPEN|CLOSED> --argjson pr <PR番号> --argjson comment <decision_comment JSON | null> '{repo:$repo,issue_state:$state,pr_number:$pr,decision_comment:$comment}'` で組み立て、reference evaluator と native checker の両方に同一の内容を渡す。取得失敗を `null` に置き換えない。

出力は JSON object 1 つ（decision によらず exit 0）。上記 binding 照合後の判定 field は `decision`（`closing_required` / `nonclosing_required` / `fail_closed`）、`level`、`reason_code`、`body_verdict`（`valid` / `repair` / `block`）、`body_reason` のみ:

- `reason_code`: `issue_closed` / `a1_explicit_decision` / `a1_decision_invalid` / `a1_decision_ambiguous` / `a2_contract_deferred` / `default_refs` / `explicit_closing_reference` / `runtime_applicability_unresolved` / `facts_invalid`
- `body_verdict: valid` → linked Issue を `Closes` または `Refs` から特定したものとして扱い、`Closes` 不在だけを理由に `REQUEST_CHANGES` にしない（`nonclosing_required` では `Refs` が正しい reference）。Refs 経由でも linked Issue の `Outcome` / `Acceptance Criteria` / `Allowed Paths` / `Verification Commands` を取得し、AC / evidence を通常どおり評価する
- `closing_required` / `valid` は明示 closing の構文確認のみ。完了・マージ・クローズの承認ではない。従来の `repair`（非表示の closing など）は不正な参照として blocker。`Refs` から `Closes` を自動追記・変換しない
- `body_verdict: block`（`closing_for_other` / `closing_forbidden` / `reference_missing` / `reference_candidate_invalid`）→ blocker として `REQUEST_CHANGES`
- `decision: fail_closed`（A1 invalid / ambiguous、authority 不明、facts 不正）→ fail-closed。`blockers[]` に `reason_code` を記載して `REQUEST_CHANGES`（auto repair 前提にしない）
- entrypoint を実行できない、候補 Issue 番号が特定できない場合も fail-closed（`REQUEST_CHANGES`）

**native auto-close risk check（`decision: nonclosing_required` かつ linked Issue が OPEN のときに追加で実行する）**: `Refs` の本文は「本文は close しない」ことしか示さず、
GitHub の手動 closing relation（Development 欄）や、採用される merge message の closing keyword では Issue が close され得る。そこで本文の判定とは別に、同じ `validate_pr_body.py` の次の entrypoint を実行する
（evaluator の結果を再利用する pure 関数で、grammar は複製しない）。

**全件の取得と束縛**: D13/D15 の M3 と、native check 適用時の M8 で、この review の M1 が確定した単一 PR に対して Reviewer 自身が次の GitHub GraphQL query を実行する。raw 応答と実リクエスト変数は実行中だけ保持し、親・過去のレビュー・別 PR から受け取ったページでは代用しない。

```graphql
query($owner: String!, $name: String!, $number: Int!, $relationsAfter: String, $commitsAfter: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    pullRequest(number: $number) {
      number state isDraft headRefOid baseRefName baseRefOid title body
      closingIssuesReferences(first: 100, after: $relationsAfter) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes { number repository { nameWithOwner } }
      }
      commits(first: 100, after: $commitsAfter) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes { commit { oid message } }
      }
    }
  }
}
```

上の固定 query 全文のみを `$NATIVE_QUERY` に入れ、M1 で確定した repo/PR の値で `gh api graphql -f query="$NATIVE_QUERY" -f owner="$OWNER" -f name="$REPO_NAME" -F number="$PR_NUMBER"` を実行する。各続きのページは該当接続に `-f relationsAfter="$RELATIONS_CURSOR"`／`-f commitsAfter="$COMMITS_CURSOR"` を追加し、すでに終端の接続は最終リクエストと同じ `after` を維持する。query 文字列・対象を PR 本文などの未信頼入力で差し替えない。既存の実効 permission で許可されない場合は M3 の blocker（M8 なら照合不能）とし、別の tool・権限・コマンド表記や親の取得で迂回しない。

1. 初回 `after` は両方 `null`（引数省略）。以降は接続ごとに、実リクエストの `after` が直前の `endCursor` と一致する順で採用する。既に終端の接続を同じ `after` で再読取した場合、`totalCount`・`pageInfo`・`nodes` がその終端ページと同一であることを照合し、二重計上しない（不一致は blocker）。すべての raw 応答に対し GraphQL `errors` が無いこと（空配列は可）、repo・番号・state・Draft・HEAD・base ref/OID・title・本文が M1/M3 と一致することを確認する。partial `data` が存在しても非空 `errors` は blocker。本文は文字列かつ `jq -j` の SHA-256 が M3 と一致すること。全ページ採取後の同じ PR の REST GET でも repo・PR・state・Draft・HEAD・base ref/OID・title・本文を照合する。
2. 各接続の `nodes` が配列、`totalCount` が一定の非負整数、`hasNextPage` が真偽値であることを確認する。未終端は非空 `nodes` と非空・未使用の `endCursor` が必須。終端 `hasNextPage: false` まで読み、非空ページは非空・未使用の `endCursor` を要求する（空の接続は初回 `nodes: []`・`totalCount: 0`・`endCursor: null`・終端の場合のみ許可）。累積件数は未終端で `totalCount` 未満、終端で一致すること。null node、欠落・重複・型不一致、cursor 再使用、取得失敗、変動・不明を空や完了で代用しない。
3. `closingIssuesReferences` の各 `(repository.nameWithOwner, number)` は repo 大小文字を無視して一意、repo は `owner/name`、number は正整数。`commits` は OID が一意・有効、`message` が全文の文字列、総数が正で、順序を保持した末尾 commit の OID が固定 HEAD と一致すること。`gh pr view` の配列や REST commits の上限付き結果単独を全件性の根拠にしない。
4. 検査成功後だけ `closing_relations` に `{number, repository}` の配列、`closing_relations_complete` に `true`、`commit_messages` に確認済みの全文を順序どおり投影する。`pr_title` / `pr_body` は同一 readback の文字列、`merge_settings` は `gh api repos/<owner>/<repo>` の live な `allow_squash_merge` / `allow_merge_commit` / `allow_rebase_merge` / `squash_merge_commit_title` / `squash_merge_commit_message`（応答の `full_name` を照合）。`merge_method` は採用予定の方式（未定なら `null`）、`final_squash_message` は確定済みの title / body（無ければ `null`）。exact key と型の正本は `validate_pr_body.py` の `NATIVE_CLOSE_*_KEYS`。既存の手順ログに照合結果を残し、追加の schema や Reviewer 権限は作らない。

```bash
uv run --locked python3 .claude/skills/open-pr/scripts/validate_pr_body.py --evaluate-native-auto-close-risk --body-file <(printf '%s' "$PR_JSON" | jq -j '.body') --linked-issue <N> --linked-issue-body-file <(printf '%s' "$ISSUE_JSON" | jq -j '.body') --reference-facts-file <(printf '%s' "$REFERENCE_FACTS_JSON") --native-close-facts-file <(printf '%s' "$NATIVE_FACTS_JSON")
```

- `status: clear` → 本文以外の自動 close 経路が無いと確認できた状態。このときに限り「`Refs` なので Issue は OPEN のまま維持される」とみなす
- `status: blocked`（`native_relation_present` / `effective_message_closing_keyword`）→ blocker として `REQUEST_CHANGES`。`blockers[]` に `reason_code` と `findings` の具体的な矛盾を記載する
- `status: fail_closed`（facts / 設定 / relation 取得が不完全）→ fail-closed。`blockers[]` に `reason_code` を記載して `REQUEST_CHANGES`
- `status: not_applicable`（明示 closing の lane / CLOSED）→ 追加の判定なし
- この結果は review 時点のものである。merge 直前に人間が final native relation を必ず再確認する。最終採用 message も再検査するか、検証済み message を変更せず使う。message が同一でも relation の再確認は省略しない。PR / Issue 本文の hash だけでは保証にならない。

`pr-reviewer-lite` の allow-list は `Closes #N` の存在を要求するため、`Refs`-bound PR（`nonclosing_required`）は lite の適用対象外であり、この `pr-review-judge`（Sonnet `pr-reviewer`）で扱う（`pr-reviewer-lite.md` 自体は変更しない）。reference grammar と判定の正本は `validate_pr_body.py`。

### 2) Mergeability 取得

**Issue #1856（evidence authority cutover, Phase 1）**: `gh pr view --json mergeable,mergeStateStatus` を authoritative source として直接利用する（TEST_VERDICT_MACHINE の有無に依存しない）。BEHIND ルーティングは `merge_state_status == "BEHIND"` のみで判定し、`route_loop_verdict_v2()` は TEST_VERDICT の `branch_behind_main` を参照しない。

判定（review criteria 自体は変更しない。Issue #1873 で変わるのは transport のみ）:

- `mergeable == CONFLICTING` または `merge_state_status == DIRTY` → actual conflict。reviewer の verdict に
  関係なく `route_loop_verdict_v2()` が conflict hard stop する（#1860 Owner Decision）。reviewer 自身は
  この状態でも通常どおり判定してよい（reviewer の verdict は routing の入力の一つに過ぎず、conflict
  hard stop は live mergeability から独立に決まる）
- `BLOCKED` / `UNSTABLE` / `DRAFT` / `UNKNOWN` は Git conflict ではなく、reviewer が単独でこれらを理由に
  `REQUEST_CHANGES` にする必要はない（#1860 Owner Decision / PR #1871 P0-3）。required checks・branch
  protection の未充足自体は current-head required-CI evaluator（4) 参照）が独立に評価する
- `BEHIND` は衝突 blocker としない。`BEHIND` の update_branch 対応は reviewer が
  自己申告せず、control-plane が live mergeability から
  直接検出して `route_loop_verdict_v2()` で `update_branch` action を合成する（`step-5-mergeability-handling.md` 参照）
- `MERGEABLE` で `CLEAN`/`HAS_HOOKS`/`UNSTABLE`/`BLOCKED`/`BEHIND` → 次ステップ（PR review 自体の
  APPROVE/REQUEST_CHANGES 判定は AC/evidence 品質で決める。mergeability だけを理由に判定を変えない）

### 3) VC 証拠ポリシー（PR_REVIEW_JUDGE_VC_EVIDENCE_POLICY）

**Issue #1856（evidence authority cutover, Phase 1）**: authoritative な証拠は以下の2系列のみ。`TEST_VERDICT_MACHINE` は advisory（non-authoritative）に降格した（詳細は `references/evidence-policy.md`）。

1. `CI_CHECK_RUN_SCOPED`（current-head, `expected_head_sha` / `check_run_id` 束縛）
2. exact head SHA + literal command SHA256 に束縛された独立実行 Issue VC
3. 補助報告は `PR_BODY_SELF_REPORT`（単独では APPROVE 不可）
4. `TEST_VERDICT_MACHINE`（advisory のみ。APPROVE の必須条件にも REQUEST_CHANGES 回避の根拠にもしない）

- APPROVE 禁止条件
  - `verification_skipped_count > 0`
  - `SKIP:` / `exit 77`
  - `_*_fallback: true` など fallback/偽装成功
  - `CI_CHECK_RUN_SCOPED` head が stale、または missing / skipped / neutral / cancelled / unknown-classification

### 4) CI 証拠

**Issue #1856（evidence authority cutover, Phase 1 / AC11・AC12）**: required
check の存在有無・pass/fail 判定の canonical evaluator は
`.claude/skills/impl-review-loop/scripts/wait_ci_checks.py`
（`gh pr checks --required --json` で live required set を取得し、CheckRun /
StatusContext 双方を評価対象に含め、no-checks/skipped を fail-closed にする）
であり、pr-review-judge・pr-reviewer-lite・impl-review-loop Step 4 の 3 経路が
これを共有する。`ci_verdict_summary.py` はこれに加えて log excerpt 抽出・
artifact 保存等の詳細 provenance 収集を行う拡張レイヤーとして使用する
（raw `gh pr checks` は原則不使用）。

```bash
HEAD_SHA=$(gh pr view <PR番号> --json headRefOid --jq .headRefOid)

# canonical required-CI evaluator（3経路共通）
uv run --locked python3 .claude/skills/impl-review-loop/scripts/wait_ci_checks.py \
  --repo <owner>/<repo> --pr <PR番号> --head-sha "$HEAD_SHA" --required \
  --interval 1 --timeout-seconds 1

# 詳細 provenance（log excerpt / artifact）
uv run --locked python3 .claude/skills/pr-review-judge/scripts/ci_verdict_summary.py --pr <PR番号> --repo <owner>/<repo> --expected-head-sha "$HEAD_SHA"
```

`wait_ci_checks.py` の `CI_WAIT_RESULT_V1.status` が `no_checks` / `skipped_only` /
`failed` / `cancelled` / `pending_timeout` / `head_sha_changed` のいずれかであれば
fail-closed で `REQUEST_CHANGES` blocker とする。

`ci_verdict_summary.py` の exit code:

- `exit 0`: 補助証拠可
- `exit 10`: blocker（required checks が 0 件の場合の `no_required_evidence` を含む。
  Issue #1856 AC11 により 0 件を `all_pass` として通過させない）
- `exit 20`: CI 未確定 blocker
- `exit 30`: stale_head_sha blocker
- `exit 40`: gh error blocker

いずれのスクリプトも不可用時は `gh pr checks --required` fallback を明記した上で停止判断。

### 5) PR Evidence / AC の一致

- AC coverage: linked issue の各 AC が PR本文の `## 受け入れ条件の達成状況` に `[x]/[ ] + 根拠`
- Allowed Paths 遵守: 変更ファイルが contract の Allowed Paths 内
- 検証コマンド結果: 証拠付きで結果記載
- scope 混入（無関係修正）: blocker
- immediate runtime AC: `## Runtime Verification Evidence` と artifact/log 証跡

### 4.5) `Schema Consumer Inventory` の有無と妥当性を判定

PR が schema を変更しうると判断される場合:

- `Schema Change Applicability`（`schema_change/not_schema_change`）を確認
- `Schema Consumer Inventory` の存在・consumer 差分・compatibility 決定を確認

`schema_change` / `uncertain` だが表記不足なら `REQUEST_CHANGES`。

### 4.6) Safety Claim Gate（Safety Claim の判定ゲート）

`.claude/skills/**`, 権限・サンドボックス系差分、または安全ワード/本文条件を満たすと safety-sensitive。

`Safety-sensitive` 判定になった場合は `Safety Claim Matrix` を必須とする。

`Not controlled` 列が非空の際は bounded な主張であること、証跡一致、必要 follow-up があることを確認。

### 4.6b) Enumerated / Exhaustive Claim Evidence Coverage（有限列挙・全称 Claim の証拠基準、Issue #2765）

AC または Safety Claim Matrix の Claim が有限集合について all / each / 全対応 / 非回帰などの exhaustive completeness を主張する場合（単なる例示列挙は対象外）、aggregate な suite/class の PASS 件数のみを直接 coverage evidence として受理せず、各列挙ケースについて **case identity AND relevant executable assertion が PASS していること** を確認する（詳細: `references/ac-evidence-checks.md`）。skip / xfail / 未実行は AC が明示的に許可しない限り direct evidence にしない。Safety Claim Matrix は claim-to-evidence coverage とし、Evidence が test の場合のみ同 rule を適用する（詳細: `references/safety-claim-gate.md`）。1ケースでも欠落する場合は current-head CI が green でも `REQUEST_CHANGES` blocker とする。この判定ステップへ実際に到達した場合、出力に `PR_REVIEW_JUDGE_EVIDENCE_COVERAGE_RULE_APPLIED` を含める。

### 4.7) Clean-Room Review（grounded_research / 認証 surface 変更）

grounded_research 関連（`.claude/skills/gemini-cli-headless-delegation/**` の
provider 呼び出し・fan-out・grounding evidence 検証を含む差分）または AGY / OAuth
等の認証 surface に関する変更の PR は、**security-boundary reviewer** と
**experimental-validity reviewer** の 2 名独立 parallel review を要求する
（Issue #1776; #1494 敵対的再監査 follow-up）。

- **security-boundary reviewer**: 認証境界・権限境界・secret 取り扱いの安全性を
  判定する。security-boundary reviewer には実装者（implementation-worker）の
  raw transcript を渡さない。渡してよいのは Issue contract、PR diff、
  test result manifest、experiment manifest、public-safe artifact hash の
  みに限定する（clean-room 制約）。実装者の推論過程・自己申告コメントを
  そのまま信頼材料にしない。
- **experimental-validity reviewer**: 実験手順・evidence binding・causal claim
  の妥当性を判定する。`validate_agy_grounding_evidence.py` の
  `AGY_GROUNDING_EVIDENCE_VERDICT_V1`（`unsupported_claims[]` を含む）を
  一次情報源として使う。
- 2 名の判定が食い違う場合は `REQUEST_CHANGES` を優先する（fail-closed）。
- clean-room 制約（raw transcript 非共有）の遵守は verdict コメント内に
  明記し、merge-blocking な監査証跡として扱う。

### 5) verdict 決定

- blocker あり → `REQUEST_CHANGES`
- blocker なし → `APPROVE`

Issue #1873 以降、機械的に対応可能な不備（PR body hygiene 欠陥等。`nonclosing_required` の `Refs` は不備ではなく、closing の追記・変換は自動対応しない）を
`required_auto_actions` という専用構造化フィールドで自己申告しない。これらは具体的な内容を
`blockers[]` に記載した上で `REQUEST_CHANGES` を返す。
`BEHIND` の update_branch 対応も reviewer が申告せず、control-plane が live mergeability から
直接検出する。

`Safety Claim Matrix` と `Schema Consumer Inventory` の欠落は blocker として扱う。

mergeability（`mergeable` / `merge_state_status`）は verdict に含めない。control-plane が
`gh pr view` で直接取得し、`route_loop_verdict_v2()` の判定に使う。`verdict == APPROVE` は
reviewer 側の判定であり、実際にループを終了できるかどうか（旧 `merge_ready` 相当）は
`route_loop_verdict_v2()` が live mergeability から決定する終端条件である。

- `Draft PR` 自体は blocker ではない。`DRAFT` 状態は `route_loop_verdict_v2()` が
  `fail_closed`（defer to current-head CI evaluator。人間 escalation は自動で発生しない）として扱い、
  impl-review-loop はループを終了しない（#1860 Owner Decision / #1873 Delivery Rule: PR は Draft の
  まま人間の最終マージ判断へ残す設計であり、Draft 自体を human escalation の理由にしない）。

### 6) verdict 投稿

pr-reviewer（本 SubAgent）は `Edit`/`Write`/`MultiEdit` を持たず、Bash 経由のファイル書き込みも禁止されている（`disallowedTools`）。

- pr-reviewer は verdict 本文（人間可読 Markdown + 最小 YAML ブロック）と `verdict` / `reviewed_head_sha` / `blockers` / `warnings` を構造化出力として **呼び出し元（impl-review-loop control-plane）に返すのみ**。
- 呼び出し元（Write ツールを持つ trusted orchestrator）が、pr-reviewer の返した本文テキストをそのまま通常の `gh pr comment --body-file` で投稿する（専用 semantic publisher は使用しない）:

```bash
gh pr comment <PR番号> --repo <owner>/<repo> --body-file <本文テキストのパス>
```

- 投稿前後に `gh pr view --json headRefOid` で head をリードバックする。投稿後に head が変化していた場合は
  その投稿を stale note として扱い、fresh review を実行する（Safety Invariants）。
- self-authored でも常に `event: COMMENT` 相当の通常コメント投稿（`gh pr review --approve` / `--request-changes` は使わない）
- 生の `gh pr review` を直接呼び出してはならない（reviewer と呼び出し元の間の behavioral workflow contract。`local_main_branch_guard.sh` は現在 `.claude/settings.json` の `hooks.PreToolUse` に wiring されておらず（PR #1691, commit `f971a95d`）、この契約の technical enforcement authority ではない。command/routing/permission/prohibition の詳細は本 SKILL.md が owner — #1732）

## Output Contract（出力契約、Issue #1873 最小 convention）

最小に必要な fields:

- verdict 値: `verdict: APPROVE | REQUEST_CHANGES | HUMAN_REVIEW_REQUIRED`
- レビュー対象 head: `reviewed_head_sha`
- blocker 一覧: `blockers[]`
- 任意の補足: `warnings[]`

`merge_ready` / `mergeability` / `required_auto_actions` / `allowed_paths_gate` は出力に含めない
（新規の同等 schema field も追加しない。AC13）。`recommendations`（camelCase）も出さない。

### consumer_inventory（消費先一覧）

- `impl-review-loop` が本 `pr-review-judge` の出力（`reviewer_verdict`）を受け取り、
  control-plane が別途取得した `live_mergeability` と合わせて `route_loop_verdict_v2()` に渡す。
  `route: approved` の場合にループを終了する。
- Allowed Paths / contract 監査結果は `LOOP_VERDICT_V2.allowed_paths_gate` という専用フィールド
  ではなく、`status != ok` の場合に具体的な違反内容を `blockers[]` へ記載する形で受け渡す
  （`references/allowed-paths-gate.md` 参照）。
- production consumer（`route_loop_verdict_v2(reviewer_verdict, live_mergeability)`、2引数のみ。
  action は router 自身が単一合成する）の挙動は、待機条件（stale な issue 参照）ではなく、
  実装（`.claude/skills/impl-review-loop/scripts/route_loop_verdict_v2.py`）の以下 10 分岐で固定する
  （AC11。production fixture: `impl-review-loop/tests/fixtures/step5_routing_consumer/
  test_route_loop_verdict_v2.py` および `test_route_loop_verdict_v2_merge_state_status_only.py`）:

  1. `mergeable: CONFLICTING` → `conflict_hard_stop`（reviewer verdict に関係なく最優先）
  2. `merge_state_status: DIRTY` → `conflict_hard_stop`（同上）
  3. `verdict: HUMAN_REVIEW_REQUIRED` → `route_human_escalation`
  4. `verdict: REQUEST_CHANGES` → `continue_loop`
  5. `verdict: APPROVE` かつ `blockers` 非空 → `fail_closed`
     （reason_code: `approve_with_blockers_inconsistent`）
  6. `verdict: APPROVE` かつ `reviewed_head_sha` が live head と不一致 → `route_stale_head_rereview`
  7. `verdict: APPROVE` かつ `mergeable: UNKNOWN` または `merge_state_status: UNKNOWN`
     → `fail_closed`（reason_code: `mergeability_unknown`）
  8. `verdict: APPROVE` かつ `merge_state_status: BEHIND` → `route_to_update_branch`
     （`update_branch` action を router が合成、`rerun_required` は verification/pr_review 双方 true）
  9. `verdict: APPROVE` かつ `merge_state_status` が `BLOCKED`/`UNSTABLE`/`DRAFT`
     → `fail_closed`（current-head required-CI / branch-protection evaluator へ defer。
     人間 escalation は自動発生しない）
  10. `verdict: APPROVE` かつ `merge_state_status` が `CLEAN`/`HAS_HOOKS` かつ `mergeable: MERGEABLE`
      → `approved`

### ALLOWED_PATHS_GATE_RESULT_V1（Allowed Paths 判定結果、正本移譲先: references/allowed-paths-gate.md）

PR review 後に `allowed_paths_review_gate.py` を使って changed files の契約違反を再計算する。
canonical source（live linked issue 本文の扱い）・`status`（`ok | fail_closed | indeterminate`）の
意味・changed files source hierarchy・rename/copy provenance（`previous_filename`、Issue #1300）の
判定手順は `references/allowed-paths-gate.md` を正本とし、本節では複製しない。

## Output Constraint（OUTPUT_BUDGET_V1 出力制約）

出力上限は `docs/dev/agent-skill-boundaries.md#OUTPUT_BUDGET_V1` を遵守。

最小 convention のフィールド（`verdict` / `reviewed_head_sha` / `blockers` / `warnings`）は全て維持。

## Deterministic Processing Script の禁止事項（AC6）

`.claude/skills/pr-review-judge/scripts/` 配下の deterministic processing script（request
builder／validator／classifier／executor／renderer）は以下を行わない:

- semantic findings（コード品質・設計判断等の主観的知見）の自動生成
- `gh pr review` / `gh issue edit` 等の GitHub mutation の直接実行
- publisher（`open-pr` skill）が所有する hash／identity／TOCTOU gate の再実装
- test 専用の shadow implementation（pytest 検出による分岐等）

script が計算するのは G1–G5（`references/deterministic-gates.md`）等の決定論的 gate 判定のみであり、
`verdict` 自体（APPROVE/REQUEST_CHANGES の意味判断）は reviewer_verdict（本 SKILL.md の Procedure）が
決める。

**semantic findings 禁止と gate 集約の区別**: `check_pr_review_gates.py` の `finalize_verdict()`
（G1–G5 の機械的 gate boolean から `verdict: APPROVE/REQUEST_CHANGES` を決定論的に集約する既存関数）
は、上記で禁止する「semantic findings（コード品質・設計判断等の主観的知見）の自動生成」の対象では
ない。`finalize_verdict()` は LLM 呼び出しや外部 mutation を一切含まない純粋な boolean 集約
（`any(gate.status == FAIL for gate in gates)` の要約）であり、決定論的 gate 判定の範囲内に留まる。

## Reference Loading Map（読取条件）

- `references/evidence-policy.md`: 証拠優先度、`PR_BODY_SELF_REPORT_ONLY_APPROVE_PROHIBITED`、APPROVE 禁止条件。
- `references/ci-verdict-summary.md`: `ci_verdict_summary.py` の判定規則。
- `references/ac-evidence-checks.md`: AC coverage、Allowed Paths、runtime evidence、placeholder 判定、finite/exhaustive claim の case-level evidence coverage（Issue #2765）。
- `references/schema-consumer-gate.md`: schema_change_applicability と `Schema Consumer Inventory` 判定。
- `references/safety-claim-gate.md`: safety-sensitive 判定と `Safety Claim Matrix` 要件、claim-to-evidence coverage（Issue #2765）。
- `references/loop-verdict-v2-schema.md`: 最小 convention の必須フィールド。
- `references/allowed-paths-gate.md`: `ALLOWED_PATHS_GATE_RESULT_V1` の再計算手順。
- `references/required-auto-actions.md`: D5 の verbatim pin を保持する歴史資料。現行の自動対応手順では参照せず、上記「1) Linked Issue を特定」と Step 5 に従う。closing keyword の欠落だけを blocker にせず、参照 evaluator が拒否した本文を `Closes` の追記で自動修正しない。
- `references/verdict-output-template.md`: コメントテンプレート。
- `references/deterministic-gates.md`: G1–G5 の重要 gate。

## Verdict コメントテンプレート

````markdown
## Verdict: REQUEST_CHANGES

### Mergeability
- mergeable=<...>, merge_state_status=<...>

### Blockers
- "<issue summary>"

```yaml
verdict: REQUEST_CHANGES
reviewed_head_sha: "<HEAD_SHA>"
blockers:
  - "<issue summary>"
warnings: []
```
````

## Related（関連資料）

- 実装フロー: `.claude/skills/implement-issue/SKILL.md`
- 反復フロー: `.claude/skills/impl-review-loop/SKILL.md`
- reviewer agent: `.claude/agents/pr-reviewer.md`
- test runner agent: `.claude/agents/test-runner.md`
- PR template: `.github/pull_request_template.md`
- schema governance: `docs/dev/schema-governance.md`

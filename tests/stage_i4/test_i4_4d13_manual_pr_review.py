"""I-4-4D13 (#111): the explicit manual read-only PR review path of pr-review-judge.

What this module proves: the Skill text declares one ordered, read-only procedure that reuses the
existing helper CLIs, and those helper CLIs (run for real against isolated fixtures) answer
"not OK" for malformed / stale / foreign / unknown evidence, which the Skill maps to blockers.

What it does NOT prove: that a real interactive `/pr-review-judge <PR>` ran. That live runtime
acceptance (AC4) is recorded by a human-invoked run and stays UNVERIFIED until then; a fixture
result here is never a runtime PASS. No Reviewer SubAgent is dispatched, nothing is published.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEV = ROOT / "docs" / "dev"
MANIFEST = DEV / "i4-4d13-manual-pr-review-manifest.json"
CI = ROOT / ".github" / "workflows" / "ci.yml"
D5_MANIFEST = DEV / "i4-4d5-pr-review-consumers-manifest.json"
D8_MANIFEST = DEV / "i4-4d8-hookless-reviewer-manifest.json"
THIS = "tests/stage_i4/test_i4_4d13_manual_pr_review.py"
D13_JOB = "i4-4d13-manual-pr-review"
D13_MANIFEST_REL = "docs/dev/i4-4d13-manual-pr-review-manifest.json"
SK = ".claude/skills/pr-review-judge"
SKILL = f"{SK}/SKILL.md"
SCRIPTS = ROOT / SK / "scripts"
EVALUATOR = ".claude/skills/open-pr/scripts/validate_pr_body.py"
WAIT_CI = ".claude/skills/impl-review-loop/scripts/wait_ci_checks.py"
STEP_IDS = [f"M{i}" for i in range(1, 9)]
SECTION = "## Manual Read-only Review (D13)"
# Scripts that existed before D13 (no new judge / schema / wrapper may appear).
EXPECTED_SCRIPTS = {
    "allowed_paths_review_gate.py",
    "check_pr_review_gates.py",
    "ci_verdict_summary.py",
    "tests",
}
MUTATING = re.compile(
    r"gh (?:pr|issue) (?:comment|edit|review|create|merge|ready|close|reopen|update-branch)"
    r"|git (?:push|commit|merge|rebase|reset)"
    r"|gh api[^`]*(?:-X|--method)[ =]*(?:POST|PATCH|PUT|DELETE)"
    r"|gh api[^`]* -[fF] "
    r"|gh api[^`]*--input",
    re.IGNORECASE,
)


def _json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _load(rel: str, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def manifest() -> dict[str, Any]:
    return copy.deepcopy(_json(MANIFEST))


def frontmatter(text: str) -> dict[str, Any]:
    assert text.startswith("---\n")
    return yaml.safe_load(text.split("---\n", 2)[1]) or {}


# --- problem functions (pure: they return messages, [] means OK) -------------------------------


def manual_section(text: str) -> str:
    if SECTION not in text:
        return ""
    return text.split(SECTION, 1)[1].split("\n## ", 1)[0]


def split_section(section: str) -> tuple[str, dict[str, str], str]:
    """prohibition paragraph, {M1..M8: step text}, and the verdict / output paragraphs."""
    head, _, tail = section.partition("**手順")
    prohibition = head
    steps_part, _, rest = tail.partition("**verdict**")
    steps: dict[str, str] = {}
    pieces = re.split(r"(?m)^\d+\. \*\*(M\d) ", steps_part)
    for i in range(1, len(pieces) - 1, 2):
        steps[pieces[i]] = pieces[i + 1]
    return prohibition, steps, rest


# Check the authored procedure, not a parallel implementation of the Reviewer.
REVIEW_BINDING_TERMS = {
    "M2": ("--json number,url,state,body",),
    "M3": (
        "同じ判断入力",
        "fresh 再取得分をすべて照合してから使う",
        "linked Issue の repo・番号／URL・state・本文 SHA-256",
        "identity（`id`／`html_url`／`issue_url`）・本文 SHA-256",
        "投稿者（`user.id`／`user.login`）・authority（`author_association`）の実測値と照合結果",
        "取得不能・欠落を非適用としない",
    ),
    "M4": ("M3 で束縛した base OID と HEAD", "`diff_base_sha` と固定比較範囲"),
    "M6": ("判断入力の照合", '--pr-body="$PR_BODY"', '--issue-body="$ISSUE_BODY"'),
    "M7": ("判断入力の照合", "Issue 本文 SHA-256 も照合"),
    "M8": (
        "両方の HEAD、REST の base ref/OID が判断入力と同じ",
        "merge base が M4 の `diff_base_sha` と一致し、比較範囲も同一",
        "base OID が変われば比較基点が同じでも不一致",
        "linked Issue を fresh 取得し、repo・Issue identity・state・正確な本文 SHA-256 を照合",
        "適用 decision comment は同じ REST GET で fresh 取得し、identity・正確な内容・投稿者・authority を照合",
        "Issue とコメントそれぞれの文字列 `body` は末尾改行を保持する `jq -j '.body'` の SHA-256",
        "M8 手順ログには M3 と同じ項目の fresh 実測値と一致結果、または確認済みの非適用を記録",
        "同じ固定 query の全ページ、live merge settings",
        "closing relation の集合、順序を保った commit の OID・message",
        "`merge_settings`／`merge_method`／`final_squash_message` が M3/M6/M7 で使用した facts と一致",
        "取得不能・不完全なら `APPROVE` せず最初から再レビュー",
        "既存の上限どおり 1 回まで。再び不一致・照合不能なら `HUMAN_REVIEW_REQUIRED`",
        "atomic snapshot や確認後の不変性を保証しない",
    ),
}


def skill_problems(text: str) -> list[str]:
    problems: list[str] = []
    fm = frontmatter(text)
    if fm.get("name") != "pr-review-judge":
        problems.append("Skill name changed")
    # I-4-4D15 (#115): disable-model-invocation was released for D15 only; the current frontmatter
    # must not carry the key (neither true nor false). The D13 history lives in the manifests.
    if "disable-model-invocation" in fm:
        problems.append("disable-model-invocation must stay released (D15)")
    section = manual_section(text)
    if not section:
        return [*problems, "Manual Read-only Review (D13) section is missing"]
    prohibition, steps, rest = split_section(section)
    for needle in ("ユーザー自身", "明示的", "Claude が自分で", "preload"):
        if needle not in section:
            problems.append(f"manual-only trigger statement lost: {needle}")
    if list(steps) != STEP_IDS:
        problems.append(f"procedure steps are not exactly M1..M8 in order: {list(steps)}")
    # the helper CLIs are called in the declared order
    order = [
        ("M1", "gh repo view"),
        ("M1", "headRefOid"),
        ("M2", "gh issue view"),
        ("M3", "validate_pr_body.py"),
        ("M3", "--evaluate-reference-policy"),
        ("M4", "allowed_paths_review_gate.py"),
        ("M5", "wait_ci_checks.py"),
        ("M5", "ci_verdict_summary.py"),
        ("M6", "check_pr_review_gates.py"),
        ("M7", "gh pr diff"),
        ("M8", "headRefOid"),
    ]
    for step, needle in order:
        if needle not in steps.get(step, ""):
            problems.append(f"{step} no longer names {needle}")
    for step, terms in REVIEW_BINDING_TERMS.items():
        for term in terms:
            if term not in steps.get(step, ""):
                problems.append(f"{step} judgment binding lost: {term}")
    for status in (
        "pending_timeout",
        "no_checks",
        "skipped_only",
        "failed",
        "cancelled",
        "head_sha_changed",
        "gh_error",
    ):
        if status not in steps.get("M5", ""):
            problems.append(f"M5 does not treat CI status {status} as not-passed")
    if "== passed" not in steps.get("M5", "") or "current_head_sha" not in steps.get("M5", ""):
        problems.append("M5 must require status passed on the current head")
    for needle in ("fail_closed", "foreign", "stale", "indeterminate"):
        if needle not in "".join(steps.values()):
            problems.append(f"procedure lost the fail-closed marker {needle}")
    # read-only: no mutating command may appear outside the prohibition paragraph
    for step, body in {**steps, "verdict/output": rest}.items():
        if MUTATING.search(body):
            problems.append(f"{step} contains a GitHub / repository mutating command")
    for needle in ("gh pr comment|edit|review", "git push", "gh api"):
        if needle not in prohibition:
            problems.append(f"prohibition list lost {needle}")
    if "6) verdict 投稿" not in prohibition:
        problems.append("the verdict publication step is no longer excluded")
    if "OS／権限による隔離ではない" not in section:
        problems.append("the read-only rule is not labeled an operating instruction")
    if "技術的に拒否されるとは主張せず" not in section:
        problems.append("the no technical-denial claim was dropped")
    # verdict ladder
    if (
        "APPROVE" not in rest
        or "HUMAN_REVIEW_REQUIRED" not in rest
        or "REQUEST_CHANGES" not in rest
    ):
        problems.append("verdict ladder lost a value")
    for needle in ("blocker が 0 件", "M8 で head が不変", "stale", "foreign"):
        if needle not in rest:
            problems.append(f"APPROVE precondition lost: {needle}")
    for field in ("verdict", "reviewed_head_sha", "blockers", "warnings"):
        if field not in rest:
            problems.append(f"output contract lost {field}")
    if "新しい schema field・wrapper・script は追加しない" not in rest:
        problems.append("the no-new-schema/wrapper statement was dropped")
    # no dispatch
    if re.search(r"Agent\(|subagent_type|Task\(", section):
        problems.append("the manual path references a SubAgent dispatch call")
    return problems


def scripts_problems(root: Path) -> list[str]:
    present = {p.name for p in (root / SK / "scripts").iterdir() if p.name != "__pycache__"}
    extra = sorted(present - EXPECTED_SCRIPTS)
    return [f"new script under pr-review-judge/scripts: {extra}"] if extra else []


def boundary_problems(m: dict[str, Any]) -> list[str]:
    b = m["evidence_boundary"]
    problems = [f"{key} must be false" for key in m["boundary_false"] if b.get(key) is not False]
    if b.get("manual_skill_runtime") != "UNVERIFIED_UNTIL_HUMAN_INVOKE":
        problems.append("the live manual Skill runtime must stay UNVERIFIED in the fixture lane")
    if b.get("fixture_result_is_runtime_pass") is not False:
        problems.append("a fixture result must not be recorded as runtime PASS")
    return problems


def job_runs(ci_text: str, job: str) -> str | None:
    jobs = yaml.safe_load(ci_text)["jobs"]
    if job not in jobs:
        return None
    return "\n".join(s.get("run", "") for s in jobs[job].get("steps", []))


def lane_problems(ci_text: str, m: dict[str, Any]) -> list[str]:
    runs = job_runs(ci_text, D13_JOB)
    if runs is None:
        return [f"CI lane missing: {D13_JOB}"]
    problems: list[str] = []
    if f"run_stage1b1_tests.py {D13_MANIFEST_REL}" not in runs:
        problems.append("CI lane does not run its manifest")
    t = m["totals"]
    if f"{t['deferred']} deferred with reasons, {t['ran']} ran, 0 skipped" not in runs:
        problems.append("CI lane does not pin the manifest ran count")
    if "tests/stage_i4" not in runs:
        problems.append("CI lane does not run the closure tests")
    if "(skipped|xfailed|xpassed|deselected)" not in runs:
        problems.append("CI lane does not reject skip / xfail / deselect")
    return problems


def history_problems(d5: dict[str, Any], d8: dict[str, Any]) -> list[str]:
    """D5 / D8 keep their source pins and earlier records next to the D13 current state."""
    problems: list[str] = []
    rec5 = d5["documents"][SKILL]
    if rec5["source_blob_sha1"] != "db2ae9d1f17498fa358528f552974f7e2666c8fa":
        problems.append("D5 source blob pin changed")
    if rec5["source_sha256"] != "72017cd60d93bdcd9c38bc3c94e2e8f46b4c0aeba3aa90fdc229ae27fcde4f76":
        problems.append("D5 source sha256 pin changed")
    if rec5.get("historical_pre_d8", {}).get("moved_sha256") != (
        "7124a5777ed1a15c921ab70955d4c059dfc7c52d9bde789d14b7db43764d38e0"
    ):
        problems.append("D5-time moved_sha256 history was rewritten")
    pre13 = rec5.get("historical_pre_d13", {})
    if (
        pre13.get("moved_sha256")
        != "04a0555ce2898b9da61885a35c4b3065e014eeaf803119ab5526b70278532d52"
    ):
        problems.append("D8-time moved_sha256 (pre-D13) history is missing or rewritten")
    if rec5["moved_sha256"] == pre13.get("moved_sha256"):
        problems.append("D5 current moved_sha256 was not synchronized to D13")
    if not any("D13" in e["what"] for e in rec5["intentional_diff"]):
        problems.append("the D13 section is not recorded as an intentional_diff")
    rec8 = d8["documents"][SKILL]
    if rec8.get("d5_moved_sha256") != rec5["historical_pre_d8"]["moved_sha256"]:
        problems.append("D8 d5_moved_sha256 history was rewritten")
    if rec8.get("historical_pre_d13", {}).get("current_moved_sha256") != pre13.get("moved_sha256"):
        problems.append("D8 pre-D13 record is missing")
    if rec8["current_moved_sha256"] != rec5["moved_sha256"]:
        problems.append("D8 current hash is not synchronized with D5")
    return problems


# --- AC1: manual-only enablement, nothing else is opened ---------------------------------------


def test_ac1_skill_declares_the_ordered_read_only_manual_procedure() -> None:
    assert skill_problems((ROOT / SKILL).read_text(encoding="utf-8")) == []


def test_ac1_model_invocation_stays_disabled_and_nothing_is_preloaded_or_dispatched() -> None:
    # I-4-4D15 (#115): the D13-time disable is released for D15 only (current state); the D13
    # historical note is still asserted below.
    assert "disable-model-invocation" not in frontmatter((ROOT / SKILL).read_text(encoding="utf-8"))
    reviewer = frontmatter((ROOT / ".claude/agents/pr-reviewer.md").read_text(encoding="utf-8"))
    assert reviewer["skills"] == ["pr-review-judge"]  # declaration unchanged; preload is D15
    assert not (ROOT / ".claude/hooks").exists()
    assert not (ROOT / ".claude/settings.json").exists()
    note = (ROOT / SKILL).read_text(encoding="utf-8").split(SECTION, 1)[0]
    for needle in ("preload", "dispatch", "実行しない", "fail-closed", "本番稼働", "I-4-4D13"):
        assert needle in note


def test_ac1_no_new_judge_script_schema_or_wrapper_was_added() -> None:
    assert scripts_problems(ROOT) == []
    assert not list((ROOT / SK).glob("*.py"))
    assert not list((ROOT / SK / "references").glob("*manual*"))


# --- AC2: the reused helper CLIs return "not OK" for bad evidence ------------------------------


@pytest.fixture(scope="module")
def d7() -> Any:
    return _load("tests/stage_i4/test_i4_4d7_open_pr_reference_evaluator.py", "d13_d7")


def _case(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def test_ac2_reference_evaluator_accepts_only_a_valid_reference(tmp_path: Path, d7: Any) -> None:
    _, ok = d7.run_reference(_case(tmp_path, "ok"), f"Closes #{d7.ISSUE}\n")
    assert (ok["decision"], ok["body_verdict"]) == ("closing_required", "valid")
    _, refs = d7.run_reference(
        _case(tmp_path, "refs_only"), f"Refs #{d7.ISSUE}\n", issue_body=d7.NO_SECTION
    )
    assert (refs["decision"], refs["body_verdict"]) == ("nonclosing_required", "valid")
    # an Issue-less / other-Issue / closed-Issue closing reference is never valid
    for name, body, kwargs in (
        ("other", "Closes #331\n", {}),
        ("closed", f"Closes #{d7.ISSUE}\n", {"state": "CLOSED"}),
        ("refs_other", "Refs #331\n", {}),
        ("none", "no reference at all\n", {}),
    ):
        _, out = d7.run_reference(_case(tmp_path, name), body, **kwargs)
        assert out["body_verdict"] != "valid", name


def test_ac2_reference_evaluator_fails_closed_on_unusable_facts(tmp_path: Path, d7: Any) -> None:
    body = f"Closes #{d7.ISSUE}\n"
    _, missing = d7.run_reference(_case(tmp_path, "missing"), body, omit=("facts",))
    assert (missing["decision"], missing["reason_code"]) == ("fail_closed", "facts_invalid")
    _, malformed = d7.run_reference(
        _case(tmp_path, "malformed"), body, facts=["not", "an", "object"]
    )
    assert (malformed["decision"], malformed["reason_code"]) == ("fail_closed", "facts_invalid")

    # A body-only edit preserving the marker can leave the policy result unchanged. The
    # terminal procedure must compare independent M3/M8/body hashes, not just re-evaluate.
    comment = d7._comment()
    edited = {**comment, "body": comment["body"] + "追記された説明。\n"}
    pr_body = f"Refs #{d7.ISSUE}\n{d7.A1_LINE}\n"
    _, before = d7.run_reference(_case(tmp_path, "comment_before"), pr_body, comment=comment)
    _, after = d7.run_reference(_case(tmp_path, "comment_after"), pr_body, comment=edited)
    assert before == after
    assert (after["reason_code"], after["body_verdict"]) == ("a1_explicit_decision", "valid")
    assert (
        hashlib.sha256(comment["body"].encode()).digest()
        != hashlib.sha256(edited["body"].encode()).digest()
    )


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _repo_with_change(tmp_path: Path, changed: str) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "keep.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feature")
    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("b\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "change")
    return repo, base, _git(repo, "rev-parse", "HEAD")


def run_allowed_paths(
    repo: Path, base: str, head: str, allowed: list[str], *, reviewed: str | None = None
) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPTS / "allowed_paths_review_gate.py"),
            "--pr-number",
            "1",
            "--base-ref",
            "main",
            "--current-base-sha",
            base,
            "--head-sha",
            head,
            "--reviewed-head-sha",
            reviewed or head,
            "--allowed-paths",
            json.dumps(allowed),
            "--issue-number",
            "2",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip() else {}


def test_ac2_allowed_paths_gate_distinguishes_ok_violation_and_stale_head(tmp_path: Path) -> None:
    repo, base, head = _repo_with_change(tmp_path, "docs/in.md")
    rc, ok = run_allowed_paths(repo, base, head, ["docs/in.md"])
    assert (rc, ok["status"]) == (0, "ok")
    rc, bad = run_allowed_paths(repo, base, head, ["tests/only.py"])
    assert rc == 1 and bad["status"] == "fail_closed" and bad["violations"]
    stale = "0" * 40
    rc, st = run_allowed_paths(repo, base, head, ["docs/in.md"], reviewed=stale)
    assert rc == 1 and st["status"] != "ok"
    rc, invalid = run_allowed_paths(repo, base, head, ["../escape"])
    assert rc == 1 and invalid["status"] != "ok"


@pytest.fixture
def wait_ci(monkeypatch: pytest.MonkeyPatch) -> Any:
    module = _load(WAIT_CI, "d13_wait_ci_checks")
    monkeypatch.setattr(module, "shutil_which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(module, "fetch_required_inventory", lambda repo, pr: ({}, None, None))
    return module


def _ci_status(
    module: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    head: str,
    live_head: str,
    checks: list[dict[str, str]],
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(module, "get_current_head_sha", lambda repo, pr: (live_head, None, None))
    monkeypatch.setattr(module, "fetch_checks", lambda repo, pr: (checks, None, None))
    code = module.main(
        [
            "--repo",
            "owner/repo",
            "--pr",
            "1",
            "--head-sha",
            head,
            "--required",
            "--interval",
            "1",
            "--timeout-seconds",
            "1",
        ]
    )
    out = capsys.readouterr().out.strip()
    assert out.startswith("CI_WAIT_RESULT_V1_JSON=")
    return code, json.loads(out.split("=", 1)[1])


@pytest.mark.parametrize(
    ("checks", "live_head", "status"),
    [
        ([{"name": "t", "bucket": "pass"}], "abc", "passed"),
        ([{"name": "t", "bucket": "fail"}], "abc", "failed"),
        ([{"name": "t", "bucket": "cancel"}], "abc", "cancelled"),
        ([{"name": "t", "bucket": "skipping"}], "abc", "skipped_only"),
        ([{"name": "t", "bucket": "pass"}], "def", "head_sha_changed"),
        ([], "abc", "no_checks"),
        ([{"name": "t", "bucket": "pending"}], "abc", "pending_timeout"),
    ],
)
def test_ac2_head_scoped_ci_passes_only_for_a_passed_current_head(
    wait_ci: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    checks: list[dict[str, str]],
    live_head: str,
    status: str,
) -> None:
    code, payload = _ci_status(
        wait_ci, capsys, monkeypatch, head="abc", live_head=live_head, checks=checks
    )
    assert payload["status"] == status
    assert (code == 0) == (status == "passed")


def test_ac2_missing_gh_is_an_error_not_a_pass(
    wait_ci: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wait_ci, "shutil_which", lambda _: None)
    code = wait_ci.main(["--repo", "o/r", "--pr", "1", "--head-sha", "abc", "--required"])
    payload = json.loads(capsys.readouterr().out.strip().split("=", 1)[1])
    assert code != 0 and payload["status"] == "gh_error"


def test_ac2_deterministic_gate_reports_head_mismatch_and_never_exits_zero_on_missing_inputs(
    tmp_path: Path,
) -> None:
    script = SCRIPTS / "check_pr_review_gates.py"

    def run(pr_head: str, local_head: str) -> tuple[int, dict[str, str]]:
        proc = subprocess.run(
            [sys.executable, "-I", str(script), "--rule", "all", "--pr-body", "x"]
            + ["--pr-head-sha", pr_head, "--local-head-sha", local_head],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        out = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
        return proc.returncode, {g["gate_id"]: g["status"] for g in out.get("gates", [])}

    rc, same = run("abc", "abc")
    assert (
        rc == 1 and same["g4"] == "pass"
    )  # legacy g1/g2/g6 inputs are absent: checker fails closed
    assert {same["g1"], same["g2"], same["g6"]} == {"fail"}
    rc, mismatch = run("abc", "def")
    assert rc == 1 and mismatch["g4"] == "fail"
    text = (ROOT / SKILL).read_text(encoding="utf-8")
    _, steps, _ = split_section(manual_section(text))
    m6, m7 = steps["M6"], steps["M7"]
    # Negative control (kept through D14): a g1/g2/g6 fail is never silently read as PASS, never
    # demoted to a warning without the explicit manual-only conditions, and M4 / M5 / M7 stay
    # mandatory. The D14 conditions themselves are pinned in test_i4_4d14_manual_review_operability.py.
    assert "legacy_gate_input_missing" not in text
    assert "`g3`／`g4`／`g5` のいずれかが `fail`／`indeterminate` なら blocker とし" in m6
    assert "`PASS` と報告せず" in m6
    assert (
        "(i)〜(iv) のいずれかを満たせない gate の fail は blocker とし `REQUEST_CHANGES` を返す"
        in m6
    )
    assert "M4／M5／M7 のいずれかが否定的・証拠不足なら" in m6
    assert "`APPROVE` は禁止" in m6
    assert "偽造せず" in m6
    for needle in (
        "g2 が (i)(iii)(iv) を満たし、他に blocker がなく、(ii) の M7 だけが未実行",
        "M6 で g2 の確定を保留して M7 に進む",
        "g2 を `PASS`・警告・blocker のいずれにも確定しない",
        "不正・読取不能な旧 artifact や他の blocker は保留・緩和しない",
    ):
        assert needle in m6
    for needle in (
        "M6 で保留した g2 は M7 の結果後に確定",
        "実 diff／AC evidence の肯定的な確認が完了し、(i)〜(iv) をすべて満たす場合だけ",
        "M6 所定の `warnings[]` に記録する（`PASS` にはしない）",
        "否定的・証拠不足・M7 未完了なら g2 は blocker",
        "保留のまま M8 や verdict へ進まない",
    ):
        assert needle in m7


# --- AC3: writes are forbidden and the claim stays bounded -------------------------------------


def test_ac3_procedure_contains_no_mutating_command_and_lists_the_prohibitions() -> None:
    section = manual_section((ROOT / SKILL).read_text(encoding="utf-8"))
    prohibition, steps, rest = split_section(section)
    assert prohibition.count("gh pr comment|edit|review") == 1
    assert all(not MUTATING.search(body) for body in (*steps.values(), rest))
    for cmd in ("comment|edit|review|create|merge", "update-branch", "git push"):
        assert cmd in prohibition
    assert "Bot／Broker／controlled" in prohibition and "追加認証" in prohibition


def test_ac3_the_skill_does_not_claim_technical_write_denial() -> None:
    section = manual_section((ROOT / SKILL).read_text(encoding="utf-8"))
    assert "運用指示" in section and "主張せず" in section
    assert "OS／権限による隔離ではない" in section


# --- AC4 / AC6: the live runtime stays UNVERIFIED; nothing else is connected -------------------


def test_ac4_fixture_lane_records_the_live_manual_runtime_as_unverified(
    manifest: dict[str, Any],
) -> None:
    assert boundary_problems(manifest) == []
    assert manifest["runtime_acceptance"]["status"] == "UNVERIFIED_UNTIL_HUMAN_INVOKE"
    assert "/pr-review-judge" in manifest["runtime_acceptance"]["human_command_template"]


def test_ac4_output_contract_fields_and_step_log_are_declared() -> None:
    skill = (ROOT / SKILL).read_text(encoding="utf-8")
    _, steps, rest = split_section(manual_section(skill))
    for needle in ("verdict", "reviewed_head_sha", "blockers", "warnings", "M1〜M8", "手順ログ"):
        assert needle in rest
    assert "`pr_body_sha256`" in steps["M3"] and "`$PR_JSON`" in steps["M3"]
    assert '--pr-body="$PR_BODY"' in steps["M6"]
    assert "`pr_body_sha256` を再照合" in steps["M7"]
    assert "`jq -j '.body'` の SHA-256 を M3" in steps["M8"]
    assert "同一 HEAD の編集を含む" in steps["M8"]
    assert "closing keyword の欠落だけを blocker にせず" in skill
    assert "merge 直前に人間が final native relation を必ず再確認する" in skill
    assert "message が同一でも relation の再確認は省略しない" in skill
    manual = manual_section(skill)
    dispatch = skill.split("\n## Dispatched Read-only Review (D15)\n", 1)[1].split("\n## ", 1)[0]
    assert "PR 番号／URL だけで開始し" in manual
    assert "M3 で blocker を記録して `REQUEST_CHANGES` で停止" in manual
    assert "Reviewer 自身が下記の固定 query で全ページを取得・照合" in steps["M3"]
    assert "M1→M8" in dispatch and "同じ順序・同じ禁止事項で" in dispatch
    assert "Reviewer 自身が M3 で取得した fresh な応答だけ" in dispatch
    assert "main session が dispatch 前に" not in dispatch
    assert "既存の `pr-reviewer` 依頼文のレビュー証拠として渡す" not in dispatch
    dispatch_prohibition = (
        "GitHub への verdict 投稿、`gh pr review`、PR／Issue への書込、ファイル編集は行わない。"
    )
    assert dispatch.count(dispatch_prohibition) == 1
    assert not MUTATING.search(dispatch.replace(dispatch_prohibition, "", 1))
    for needle in (
        "GraphQL mutation",
        "REST 書込み",
        "リポジトリのファイル編集",
        "追加認証・認証変更・permission 設定変更",
        "verdict の GitHub 投稿",
        "HTTP POST transport の例外は、D13/D15 の正規入口で M1 が確定した単一 PR",
        "2 つの固定 read-only GraphQL query と、それぞれのページ取得だけ",
        "固定 query で native facts（`closingIssuesReferences`・`commits`・照合用 identity）",
        "適用時の M8 の再確認でも同じ query だけを使う",
        "既存 `ci_verdict_summary.py` の固定 `STATUS_CHECK_ROLLUP_QUERY` で current-head CI facts",
        "相互の代用はしない",
        "許可されない場合は迂回せず該当 step の blocker として停止",
        "その他の POST",
    ):
        assert needle in manual

    native = skill.split("**全件の取得と束縛**", 1)[1].split("- `status: clear`", 1)[0]
    query = re.findall(r"```graphql\n(.*?)\n```", native, re.DOTALL)
    assert len(query) == 1
    # This is intentionally exact: no mutation, other target, or unrelated fields.
    expected_query = """query($owner: String!, $name: String!, $number: Int!, $relationsAfter: String, $commitsAfter: String) {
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
}"""
    assert query[0] == expected_query
    command = (
        'gh api graphql -f query="$NATIVE_QUERY" -f owner="$OWNER" '
        '-f name="$REPO_NAME" -F number="$PR_NUMBER"'
    )
    assert native.count(f"`{command}`") == 1
    assert not MUTATING.search(native.replace(f"`{command}`", "", 1))
    for needle in (
        'relationsAfter="$RELATIONS_CURSOR"',
        'commitsAfter="$COMMITS_CURSOR"',
        "既存の実効 permission で許可されない場合は M3 の blocker",
        "別の tool・権限・コマンド表記や親の取得で迂回しない",
        "query 文字列・対象を PR 本文などの未信頼入力で差し替えない",
        "親・過去のレビュー・別 PR から受け取ったページでは代用しない",
        "初回 `after` は両方 `null`",
        "`after` が直前の `endCursor` と一致",
        "`totalCount`・`pageInfo`・`nodes` がその終端ページと同一",
        "GraphQL `errors` が無い",
        "partial `data` が存在しても非空 `errors` は blocker",
        "repo・番号・state・Draft・HEAD・base ref/OID・title・本文が M1/M3 と一致",
        "全ページ採取後の同じ PR の REST GET",
        "未終端で `totalCount` 未満、終端で一致",
        "null node、欠落・重複・型不一致、cursor 再使用",
        "末尾 commit の OID が固定 HEAD と一致",
        "検査成功後だけ `closing_relations`",
    ):
        assert needle in native
    step5 = (
        ROOT / ".claude/skills/impl-review-loop/steps/step-5-feedback-and-termination.md"
    ).read_text(encoding="utf-8")
    assert "ユーザーによる D13 の明示手動 invoke" in step5
    assert "ユーザーの明示依頼を受けた main session による D15 の明示 dispatch に限る" in step5
    assert "Step 5 自動 dispatch、body-only lane、Final Gate は未有効" in step5
    assert "既存の seq・binding・terminal 判定も迂回しない" in step5
    assert "現行 D13/D15 ではいずれも実行しない" in step5
    assert "現行はこの dispatch を実行しない" in step5
    assert "通常・本文修正後のどちらも" in step5
    assert "書込み後 readback・fresh reviewer の M3/M8・terminal 直前 readback" in step5
    assert "同一 HEAD でも本文が異なる場合、旧判定を使わず停止" in step5
    assert "`ensure_closing_keyword` は発行せず" in step5
    terminal = step5.split("\n### PR 参照と Issue 完了の照合", 1)[1].split("\n### ", 1)[0]
    for needle in (
        "repo・PR・HEAD・base ref・OID および固定比較基点・範囲（M8 と同じ規則）・state・Draft・title を独立に照合",
        "linked Issue を fresh に取得し、repo・番号／URL・state（M8 と同じ表記に正規化）・文字列 `body` の SHA-256 を当該 reviewer completion の M3 と M8 の両方の実測値と照合",
        "対象の A1 コメントを Reviewer と同じ REST GET で fresh に取得",
        "identity（`id`／`html_url`／`issue_url`）・本文 SHA-256・投稿者（`user.id`／`user.login`）・authority（`author_association`）も M3 と M8 の両方の実測値と照合",
        "Issue とコメントの本文は `jq -j '.body'` で末尾改行を保持して hash 化",
        "marker が同じでもコメント本文 SHA-256 が異なれば不一致",
        "照合済みの PR 本文と reference facts、および M3 と M8 の両方が非適用を示す",
        "Issue／コメントの必要値・型・取得結果・M3/M8 の照合証跡が欠けるか不一致なら、非適用や evaluator の `valid` で代用せず停止",
        "すべて一致した場合だけ、照合した同じ `$PR_JSON` の本文と fresh に取得して照合済みの Issue 本文・reference facts で `open-pr` の単一 evaluator を再実行",
        "同じ正規 Reviewer completion の M3 手順ログにある native check の `status: clear`",
        "control-plane は native facts の収集・再構成や native checker の再実行を行わない",
        "結果が欠落・不正・stale でも terminal approval に進めない",
        "本文 hash の一致は native relation の再確認ではない",
        "本文修正などの準備完了後に正規の D13/D15 で行った fresh review の M3/M8 に限る",
        "過去回のログは同一 HEAD／本文でも使わず",
        "Step 5 から自動 dispatch しない",
        "native facts の固定 GraphQL query は Reviewer の M3 と M8 の再照合に限る",
        "M5 の固定 CI query は CI facts 専用で、いずれも Step 5 から実行しない",
        "merge 直前には人間が最終 native relation と最終メッセージを再確認",
    ):
        assert needle in terminal
    assert "--evaluate-native-auto-close-risk" not in terminal
    assert "gh api graphql" not in terminal
    assert "`status`／`reason_code`" in steps["M3"]
    assert "raw facts の受け渡しや出力 field の追加はしない" in steps["M3"]
    assert "state（表記を正規化）・Draft・title も M1 と照合" in steps["M8"]

    binding = skill.split("**判断入力の照合**", 1)[1].split("出力は JSON object", 1)[0]
    for term in (
        "repo・PR・HEAD・base ref/OID・M4 の比較基点／範囲",
        "PR state／Draft／title／本文 SHA-256",
        "linked Issue identity／state／本文 SHA-256",
        "decision comment の束縛と適用 native facts",
        "完全一致した場合だけ使う。取得不能・必要値の欠落・不一致は blocker",
        "取得失敗を `null` に置き換えない",
    ):
        assert term in binding
    decision = skill.split("`decision_comment` は PR 本文", 1)[1].split("**判断入力の照合**", 1)[0]
    assert "`user.id`／`user.login`" in decision and "`author_association`" in decision
    assert "投稿者は照合だけに使い evaluator の既存 JSON には加えない" in decision

    # Execute the actual shell example for both bodies: byte equality matters even on a fixed HEAD.
    commands = re.findall(r"(?m)^IFS= read .+$", binding)
    assert len(commands) == 2
    for command, name in zip(commands, ("PR", "ISSUE"), strict=True):
        expected = "本文\n\n"
        for value in (expected, expected.rstrip("\n"), None, 7, "prefix\0suffix"):
            proc = subprocess.run(
                ["bash", "-ec", command + f"\nprintf '%s' \"${name}_BODY\""],
                env={**os.environ, f"{name}_JSON": json.dumps({"body": value})},
                capture_output=True,
                check=False,
                timeout=10,
            )
            if isinstance(value, str) and "\0" not in value:
                assert proc.returncode == 0, proc.stderr
                assert proc.stdout == value.encode()
                assert (
                    hashlib.sha256(proc.stdout).digest()
                    == hashlib.sha256(expected.encode()).digest()
                ) == (value == expected)
            else:
                assert proc.returncode != 0 and proc.stdout == b""


# --- AC5: manifest, history, CI lane ------------------------------------------------------------


def test_ac5_manifest_pins_files_counts_and_the_ci_lane(manifest: dict[str, Any]) -> None:
    for rel in manifest["required_files"]:
        assert (ROOT / rel).is_file(), rel
    assert THIS in manifest["test_files"]
    assert sum(manifest["expected_ran"].values()) == manifest["totals"]["ran"]
    assert manifest["expected_collect"] == manifest["expected_ran"]
    assert manifest["deferred_tests"] == [] and manifest["totals"]["skipped"] == 0
    assert lane_problems(CI.read_text(encoding="utf-8"), manifest) == []


def test_ac5_d5_d6_d8_source_pins_and_history_are_kept() -> None:
    assert history_problems(_json(D5_MANIFEST), _json(D8_MANIFEST)) == []


def test_ac5_the_module_adds_no_skip_xfail_or_deselect() -> None:
    text = Path(__file__).read_text(encoding="utf-8")
    decorator = "@pytest" + ".mark."
    call = "pytest" + "."
    for needle in (decorator + "skip", decorator + "xfail", call + "skip(", call + "xfail("):
        assert needle not in text


# --- negative controls: each regression is detected ---------------------------------------------


def _mutated(old: str, new: str) -> list[str]:
    text = (ROOT / SKILL).read_text(encoding="utf-8")
    assert text.count(old) >= 1, old
    # every occurrence is replaced so a mention that D14 repeats inside M5 cannot hide the removal
    return skill_problems(text.replace(old, new))


@pytest.mark.parametrize(
    ("old", "new", "expect"),
    [
        (
            "name: pr-review-judge\n",
            "name: pr-review-judge\ndisable-model-invocation: false\n",
            "disable-model",
        ),
        (
            "name: pr-review-judge\n",
            "name: pr-review-judge\ndisable-model-invocation: true\n",
            "disable-model",
        ),
        ("`wait_ci_checks.py`", "`other_ci.py`", "wait_ci_checks.py"),
        ("`validate_pr_body.py --evaluate-reference-policy`", "`x`", "validate_pr_body.py"),
        ("pending_timeout", "pt", "pending_timeout"),
        ("status == passed` かつ", "status` かつ", "status passed"),
        ("`gh pr view <PR> --json headRefOid` を再取得し", "head を", "headRefOid"),
        (
            "`uv run --locked python3 .claude/skills/pr-review-judge/scripts/allowed_paths_review_gate.py",
            "`x",
            "allowed_paths_review_gate.py",
        ),
        ("技術的に拒否されるとは主張せず", "技術的に拒否される", "technical-denial"),
        ("OS／権限による隔離ではない", "OS 隔離である", "operating instruction"),
        ("blocker が 0 件で、", "", "blocker が 0 件"),
        ("M8 で head が不変", "head", "M8 で head が不変"),
        ("新しい schema field・wrapper・script は追加しない", "", "no-new-schema"),
        ("`git push|commit|merge|rebase|reset`", "`x`", "git push"),
    ],
)
def test_neg_skill_regressions_are_detected(old: str, new: str, expect: str) -> None:
    assert any(expect in p for p in _mutated(old, new)), expect


def test_neg_a_publish_or_mutation_inside_the_procedure_is_detected() -> None:
    text = (ROOT / SKILL).read_text(encoding="utf-8")
    for injected in (
        "`gh pr comment 1 --body-file x`",
        "`gh pr review 1 --approve`",
        "`gh pr merge 1`",
        "`gh pr edit 1 --body x`",
        "`gh api -X POST repos/o/r/issues/1/comments`",
        "`gh api repos/o/r/issues/1/comments -f body=x`",
        "`git push origin HEAD`",
    ):
        mutated = text.replace("8. **M8 ", f"8. **M8 {injected} ", 1)
        assert any("mutating" in p for p in skill_problems(mutated)), injected


def test_neg_swapping_or_dropping_steps_and_dispatch_are_detected() -> None:
    text = (ROOT / SKILL).read_text(encoding="utf-8")
    swapped = text.replace("3. **M3 ", "3. **MX ", 1)
    assert any("M1..M8" in p for p in skill_problems(swapped))
    dropped = text.replace("7. **M7 ", "7. **M9 ", 1)
    assert any("M1..M8" in p for p in skill_problems(dropped))
    dispatch = text.replace("8. **M8 ", "8. **M8 Agent(subagent_type=pr-reviewer) ", 1)
    assert any("SubAgent dispatch" in p for p in skill_problems(dispatch))
    assert any("section is missing" in p for p in skill_problems(text.replace(SECTION, "## X", 1)))
    for step, terms in REVIEW_BINDING_TERMS.items():
        for term in terms:
            assert any(
                f"{step} judgment binding lost: {term}" in p for p in _mutated(term, "omitted")
            ), term


def test_neg_a_new_script_is_detected(tmp_path: Path) -> None:
    layout = tmp_path / SK / "scripts"
    layout.mkdir(parents=True)
    for name in EXPECTED_SCRIPTS:
        (layout / name).write_text("", encoding="utf-8")
    assert scripts_problems(tmp_path) == []
    (layout / "manual_review_judge.py").write_text("", encoding="utf-8")
    assert any("new script" in p for p in scripts_problems(tmp_path))


def test_neg_boundary_and_runtime_overclaims_are_detected(manifest: dict[str, Any]) -> None:
    for key in manifest["boundary_false"]:
        bad = copy.deepcopy(manifest)
        bad["evidence_boundary"][key] = True
        assert any(key in p for p in boundary_problems(bad)), key
    bad = copy.deepcopy(manifest)
    bad["evidence_boundary"]["manual_skill_runtime"] = "PASS"
    assert any("UNVERIFIED" in p for p in boundary_problems(bad))
    bad = copy.deepcopy(manifest)
    bad["evidence_boundary"]["fixture_result_is_runtime_pass"] = True
    assert any("runtime PASS" in p for p in boundary_problems(bad))


def test_neg_history_rewrites_and_lane_tampering_are_detected(manifest: dict[str, Any]) -> None:
    d5, d8 = _json(D5_MANIFEST), _json(D8_MANIFEST)
    assert history_problems(d5, d8) == []
    bad = copy.deepcopy(d5)
    bad["documents"][SKILL]["source_blob_sha1"] = "0" * 40
    assert any("source blob" in p for p in history_problems(bad, d8))
    bad = copy.deepcopy(d5)
    bad["documents"][SKILL]["historical_pre_d13"]["moved_sha256"] = "0" * 64
    assert any("pre-D13" in p for p in history_problems(bad, d8))
    bad = copy.deepcopy(d5)
    bad["documents"][SKILL]["intentional_diff"].pop(2)  # D5's Manual section record
    assert any("intentional_diff" in p for p in history_problems(bad, d8))
    bad8 = copy.deepcopy(d8)
    bad8["documents"][SKILL]["current_moved_sha256"] = "0" * 64
    assert any("not synchronized" in p for p in history_problems(d5, bad8))
    ci = CI.read_text(encoding="utf-8")
    assert any("lane missing" in p for p in lane_problems(ci.replace(D13_JOB, "other"), manifest))
    wrong = copy.deepcopy(manifest)
    wrong["totals"]["ran"] += 1
    assert any("ran count" in p for p in lane_problems(ci, wrong))

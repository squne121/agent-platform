#!/usr/bin/env python3
"""Root entry router: Stage 1a capability preflight and I-4 transition core.

The existing capability_preflight_result and sanitizer remain unchanged.
The restored root-owned transition accepts injected transport, review and
Step 1 callbacks. Production transport, CLI, reviewer selection and real
dispatch remain unmigrated. This module is not a production entry point.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol

DEFAULT_BUDGET_SECONDS = 30.0
WATCHDOG_GRACE_SECONDS = 2.0
MAX_STDERR_EXCERPT_CHARS = 500

# This local sanitizer deliberately mirrors the relevant behavior of
# `preflight_agy._redact_output_sample()` without importing a skill-local
# module across its fixture-copy boundary.
_KNOWN_CREDENTIAL_ENV_KEYS = (
    "AGY_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "ANTHROPIC_API_KEY",
    "HF_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
)
_OAUTH_URL_RE = re.compile(
    r"https?://[^\s\"'<>]*(?:accounts\.google\.com|oauth2?|/o/oauth)[^\s\"'<>]*",
    re.IGNORECASE,
)
_OAUTH_QUERY_PARAM_RE = re.compile(
    r"(?i)\b(code|state|token|access_token|refresh_token|id_token|authuser)=[^&\s\"'<>]+"
)
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\][^\x07]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~])")


def _sanitize_stderr_excerpt(value: str | bytes | None) -> str:
    """Return a redacted, display-safe stderr excerpt bounded by characters."""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = value or ""
    for key in _KNOWN_CREDENTIAL_ENV_KEYS:
        secret = os.environ.get(key)
        if secret:
            text = text.replace(secret, "<redacted>")
    text = re.sub(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,})\b", "<redacted>", text
    )
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer <redacted>", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "<redacted>", text)
    text = _OAUTH_URL_RE.sub("<redacted-oauth-url>", text)
    text = _OAUTH_QUERY_PARAM_RE.sub(lambda match: f"{match.group(1)}=<redacted>", text)
    text = _ANSI_ESCAPE_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_STDERR_EXCERPT_CHARS]


_ROUTE_V1_KEYS = (
    "route",
    "reason",
    "issue_number",
    "reviewed_body_sha256",
    "observed_live_body_sha256",
    "reviewed_base_sha",
    "observed_base_sha",
    "resume_from",
    "retry_count",
)


def capability_preflight_result(
    repo: str,
    planned_operations: "tuple[dict, ...] | list[dict]" = (),
) -> dict:
    """Invoke ``scripts/agent-ops/workflow_capability_preflight.py`` once and
    return the structured ``CLAUDE_GPT_WORKFLOW_CAPABILITIES_V1`` result
    verbatim (``decision`` / ``checks`` / ``reasons`` preserved -- Issue #2311
    P0-4/AC6/AC7). This is a module-level function (not a transport method)
    so callers such as ``workflow_start_entry.py`` can obtain the structured
    result without constructing a ``GhCliGitHubEntryTransport`` and without
    reimplementing the producer-invocation logic (Issue #2311 AC2).

    Issue #2651: the ``spark_mode``/``spark_fallback`` parameters are
    removed (GPT-5.3-Codex-Spark delegation is retired). This function's
    only callers are inside this same Issue's Allowed Paths and change
    together in this PR -- unlike ``workflow_capability_preflight.py::
    assess()``, no external pinned caller outside Allowed Paths depends on
    this function's keyword-argument shape.

    Read-only: the underlying script performs no GitHub mutation of its own
    (Issue #2273 AC12).

    Fail-closed by construction: a subprocess invocation failure (missing
    script, non-zero exit, timeout, OSError) or a malformed/non-JSON/
    non-dict stdout payload is never raised to the caller -- it is
    normalized into a synthetic ``decision: blocked`` result with a
    ``reasons`` entry describing the failure, so every caller sees the same
    3-value ``decision`` contract (``ready`` / ``degraded`` / ``blocked``)
    regardless of whether the producer itself declared ``blocked`` or the
    invocation failed outright (Issue #2311 AC3).
    """
    repo_root = Path(__file__).resolve().parents[4]
    preflight_script = repo_root / "scripts" / "agent-ops" / "workflow_capability_preflight.py"
    deadline_ns = time.monotonic_ns() + int(DEFAULT_BUDGET_SECONDS * 1_000_000_000)
    argv = [
        sys.executable,
        str(preflight_script),
        "--profile",
        "issue-to-impl",
        "--repo",
        repo,
        "--deadline-monotonic-ns",
        str(deadline_ns),
    ]
    planned_ops_path: Optional[str] = None
    try:
        if planned_operations:
            import tempfile

            tmp = tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".json",
                prefix="planned-operations-",
                delete=False,
                encoding="utf-8",
            )
            try:
                json.dump(list(planned_operations), tmp)
            finally:
                tmp.close()
            planned_ops_path = tmp.name
            argv.extend(["--planned-operations-json", planned_ops_path])

        remaining_seconds = max(
            0.001,
            (deadline_ns - time.monotonic_ns()) / 1_000_000_000,
        )
        parent_timeout = remaining_seconds + WATCHDOG_GRACE_SECONDS
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=parent_timeout,
            )
        except subprocess.TimeoutExpired:
            return {
                "decision": "blocked",
                "checks": {},
                "actor_capabilities": {},
                "reasons": ["producer_watchdog_timeout"],
            }
        except Exception as exc:  # noqa: BLE001 -- fail-closed transport boundary
            return {
                "decision": "blocked",
                "checks": {},
                "actor_capabilities": {},
                "reasons": [f"producer_invocation_failed:{exc.__class__.__name__}"],
            }
        if proc.returncode != 0:
            stderr_excerpt = _sanitize_stderr_excerpt(getattr(proc, "stderr", None))
            return {
                "decision": "blocked",
                "checks": {},
                "actor_capabilities": {},
                "reasons": [f"producer_invocation_failed:exit_{proc.returncode}:{stderr_excerpt}"],
            }
        try:
            result = json.loads(proc.stdout)
        except (json.JSONDecodeError, ValueError):
            return {
                "decision": "blocked",
                "checks": {},
                "actor_capabilities": {},
                "reasons": ["producer_result_malformed:non_json_stdout"],
            }
        if not isinstance(result, dict) or result.get("decision") not in (
            "ready",
            "degraded",
            "blocked",
        ):
            return {
                "decision": "blocked",
                "checks": {},
                "actor_capabilities": {},
                "reasons": ["producer_result_malformed:invalid_decision"],
            }
        return {
            "decision": result.get("decision"),
            "checks": result.get("checks", {}),
            # Issue #2340 AC2: forward the producer's actor/execution-substrate
            # -scoped capability results verbatim (empty dict default keeps this
            # backward compatible with any caller written before this Issue).
            "actor_capabilities": result.get("actor_capabilities", {}),
            "reasons": result.get("reasons", []),
        }
    finally:
        if planned_ops_path is not None:
            try:
                Path(planned_ops_path).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001 -- best-effort temp file cleanup
                pass


ROUTE_INVOKE = "invoke_impl_review_loop"


ROUTE_RERUN_CONTRACT_REVIEW = "rerun_contract_review"


ROUTE_RERUN_BASE_PREFLIGHT = "rerun_base_preflight"


ROUTE_STOP = "stop"


VALID_ROUTES = frozenset(
    {ROUTE_INVOKE, ROUTE_RERUN_CONTRACT_REVIEW, ROUTE_RERUN_BASE_PREFLIGHT, ROUTE_STOP}
)


MAX_BASE_PREFLIGHT_RETRIES = 3


def compute_body_sha256(body: str) -> str:
    """Canonicalization matches issue-contract-review's ``sha256_of``
    convention (``sha256:<64 hex>``) without importing that skill's module
    (Out of Scope: `.claude/skills/issue-contract-review/**` is not edited
    by this module -- see #2272 Out of Scope). ``run_root_transition`` DOES
    call that skill's existing ``run_once`` production entry point (a
    read-only current-run review invocation, not a parser/validator
    change)."""

    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def generate_root_invocation_nonce(prompt_id: Optional[str] = None) -> str:
    """Process-local correlation id for the current root invocation.

    NON-AUTHORITATIVE (P0-1): this value is used only to tag audit/log
    output. It is never compared against a prior value, never required to
    match anything, and never gates whether Step 1 is invoked. It is never
    restored across process restarts -- every call mints a fresh value (or
    derives a fresh ``prompt:<id>`` label from the CURRENT host-supplied
    prompt_id, itself never read from a file or persisted environment
    value).
    """

    if prompt_id:
        return f"prompt:{prompt_id}"
    return f"nonce:{uuid.uuid4().hex}"


@dataclass
class RootEntryRequest:
    issue_number: int
    capability_ok: bool
    live_fetch_ok: bool
    identity_ok: bool
    reviewed_body_sha256: Optional[str]
    reviewed_base_sha: Optional[str]
    observed_live_body_sha256: Optional[str]
    observed_base_sha: Optional[str]
    review_verdict: Optional[str]  # "go" | "blocked" | "request_changes" | None
    retry_count: int = 0
    mutation_partial_failure_phase: Optional[str] = None


def _route_result(
    req: RootEntryRequest,
    route: str,
    reason: str,
    *,
    resume_from: Optional[str] = None,
    retry_count: Optional[int] = None,
) -> dict:
    assert route in VALID_ROUTES, f"invalid route: {route}"
    return {
        "route": route,
        "reason": reason,
        "issue_number": req.issue_number,
        "reviewed_body_sha256": req.reviewed_body_sha256,
        "observed_live_body_sha256": req.observed_live_body_sha256,
        "reviewed_base_sha": req.reviewed_base_sha,
        "observed_base_sha": req.observed_base_sha,
        "resume_from": resume_from,
        "retry_count": req.retry_count if retry_count is None else retry_count,
    }


def _stop_route(
    issue_number: int,
    reason: str,
    *,
    reviewed_body_sha256: Optional[str] = None,
    observed_live_body_sha256: Optional[str] = None,
    reviewed_base_sha: Optional[str] = None,
    observed_base_sha: Optional[str] = None,
    resume_from: Optional[str] = None,
    retry_count: int = 0,
) -> dict:
    return {
        "route": ROUTE_STOP,
        "reason": reason,
        "issue_number": issue_number,
        "reviewed_body_sha256": reviewed_body_sha256,
        "observed_live_body_sha256": observed_live_body_sha256,
        "reviewed_base_sha": reviewed_base_sha,
        "observed_base_sha": observed_base_sha,
        "resume_from": resume_from,
        "retry_count": retry_count,
    }


_MUTATION_RESUME_POINTS = {
    "capability_preflight": "capability_preflight",
    "live_fetch": "live_fetch",
    "contract_review": "contract_review",
    "base_preflight": "base_preflight",
    "audit_comment": "audit_comment",
}


def resume_from_after_mutation_failure(failed_phase: str) -> str:
    """Fallback ``resume_from`` for phases that never perform a real
    mutation (capability_preflight/live_fetch/contract_review/
    base_preflight are read-only fetches; a "failure" there is just a fetch
    failure the normal capability/identity stop already covers). Kept for
    ``decide_root_entry_route``'s pure/no-I/O unit-test surface. The ONE
    phase this router actually mutates state for -- ``audit_comment`` -- is
    NOT resolved by this echo; ``run_root_transition`` resolves it via
    ``derive_resume_from_live_readback`` instead (AC10 fix, P1-1)."""

    return _MUTATION_RESUME_POINTS.get(failed_phase, failed_phase)


def compute_audit_invocation_marker(
    reviewed_body_sha256: Optional[str], reviewed_base_sha: Optional[str]
) -> str:
    """Deterministic marker derived purely from the values THIS invocation
    observes (body sha + base sha) -- never persisted, never caller-
    supplied, reproducible by any later call that observes the same live
    state. Used to identify whether a prior attempt's audit comment for
    this exact reviewed state was already published."""

    raw = f"{reviewed_body_sha256}:{reviewed_base_sha}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _audit_marker_tag(invocation_marker: str) -> str:
    return f"<!-- root-entry-audit-marker: {invocation_marker} -->"


def derive_resume_from_live_readback(
    transport: "GitHubEntryTransport", issue_number: int, invocation_marker: str
) -> str:
    """AC10 (P1-1 fix): after a partial ``audit_comment`` mutation failure,
    derive ``resume_from`` from a LIVE re-read of the issue's comments --
    not from the caller-supplied failure-phase string. If a comment
    carrying THIS marker (recomputed from the currently-observed body/base
    sha, not restored from any prior artifact) is present, report the
    historical marker classification. A marker alone does not authenticate
    its author or prove Step 1 completion. Missing and unreadable are
    different observations; neither can authorize a new implementation."""

    try:
        comments = transport.list_recent_comments(issue_number)
    except Exception:
        return "audit_comment"
    if not isinstance(comments, list) or any(not isinstance(body, str) for body in comments):
        return "audit_comment"
    marker_tag = _audit_marker_tag(invocation_marker)
    for body in comments:
        if isinstance(body, str) and marker_tag in body:
            return "post_audit_comment_complete"
    return "publish_audit_comment"


def decide_root_entry_route(req: RootEntryRequest) -> dict:
    """Pure routing decision function -- no I/O. AC1-AC6, AC10-AC13."""

    if req.mutation_partial_failure_phase:
        return _route_result(
            req,
            ROUTE_STOP,
            "mutation_partial_failure",
            resume_from=resume_from_after_mutation_failure(req.mutation_partial_failure_phase),
        )

    if not (req.capability_ok and req.live_fetch_ok and req.identity_ok):
        return _route_result(req, ROUTE_STOP, "capability_or_identity_unverifiable")

    if req.reviewed_body_sha256 != req.observed_live_body_sha256:
        return _route_result(req, ROUTE_RERUN_CONTRACT_REVIEW, "body_drift_detected")

    if req.reviewed_base_sha != req.observed_base_sha:
        if req.retry_count >= MAX_BASE_PREFLIGHT_RETRIES:
            return _route_result(
                req,
                ROUTE_STOP,
                "base_preflight_retry_exhausted",
                resume_from="base_preflight",
            )
        return _route_result(
            req,
            ROUTE_RERUN_BASE_PREFLIGHT,
            "base_sha_drift_detected",
            resume_from="base_preflight",
            retry_count=req.retry_count + 1,
        )

    if req.review_verdict in ("blocked", "request_changes"):
        return _route_result(req, ROUTE_STOP, f"review_verdict_{req.review_verdict}")

    if req.review_verdict == "go":
        return _route_result(req, ROUTE_INVOKE, "fresh_review_go_live_equality")

    return _route_result(req, ROUTE_STOP, "review_verdict_missing_or_unrecognized")


def validate_route_schema(route: object, *, expected_issue_number: int) -> Optional[str]:
    """In-process schema gate (P1-2). Runs in the SAME Python call as
    ``decide_root_entry_route`` within a single ``run_root_transition``
    invocation -- not a separate subprocess, not gated by
    any token. Rejects malformed/incomplete routes and cross-checks the
    issue number against the value this SAME invocation was called with
    (never a value read back out of the route object itself)."""

    if not isinstance(route, dict):
        return "invalid_route_type"
    if set(route.keys()) != set(_ROUTE_V1_KEYS):
        return "invalid_route_schema_keys"
    if route.get("route") not in VALID_ROUTES:
        return "invalid_route_value"
    if route.get("route") != ROUTE_INVOKE:
        return f"route_not_invoke:{route.get('route')}"
    issue_number = route.get("issue_number")
    if not isinstance(issue_number, int) or issue_number != expected_issue_number:
        return "missing_or_mismatched_issue_number"
    retry_count = route.get("retry_count")
    if not isinstance(retry_count, int) or retry_count < 0:
        return "invalid_retry_count"
    return None


class GitHubEntryTransport(Protocol):
    """Production-shape transport interface. ``GhCliGitHubEntryTransport``
    talks to the real GitHub API via ``gh``; tests inject
    ``FileBackedFakeGitHubEntryTransport``, which satisfies this same
    interface (dependency injection, not internal monkeypatching)."""

    def capability_preflight(self) -> bool: ...

    def fetch_live_issue(
        self, issue_number: int
    ) -> dict: ...  # {"body", "base_sha", "identity_ok", "fetch_ok"}

    def post_comment(self, issue_number: int, body: str) -> dict: ...  # {"ok", "comment_id"?}

    def canonical_repository_identity(self) -> str: ...

    def list_recent_comments(self, issue_number: int) -> list: ...


def publish_audit_comment_best_effort(
    transport: GitHubEntryTransport, issue_number: int, route: dict
) -> dict:
    """AC16: audit comment publish is best-effort and happens after the
    route has already been decided. Failure never mutates ``route`` and is
    only recorded as a warning."""

    try:
        marker = compute_audit_invocation_marker(
            route.get("reviewed_body_sha256"), route.get("reviewed_base_sha")
        )
        body = (
            "## root-owned entry router audit\n\n"
            f"route: {route['route']}\nreason: {route['reason']}\n\n"
            f"{_audit_marker_tag(marker)}\n"
        )
        result = transport.post_comment(issue_number, body)
        if isinstance(result, dict) and result.get("ok") is True:
            return {"published": True, "warning": None}
    except Exception:  # noqa: BLE001 - best-effort, never raises
        pass
    return {"published": False, "warning": "audit_publish_failed"}


def run_root_transition(
    *,
    issue_number: int,
    repo: str,
    transport: GitHubEntryTransport,
    contract_reviewer: Callable[..., dict],
    invoke_step1: Callable[[], object],
    mode: str,
    max_base_retries: int = MAX_BASE_PREFLIGHT_RETRIES,
    mutation_partial_failure_phase: Optional[str] = None,
    prompt_id: Optional[str] = None,
    publish_audit: bool = False,
    expected_repository_identity: Optional[str] = None,
) -> dict:
    """Single continuous root-owned entry point (P0-1/P0-2/P0-3/P1-1/P1-2
    fix). Every input that feeds the routing decision (live body, live base,
    review verdict, reviewed body hash) is fetched or computed by THIS call,
    never accepted as a caller-supplied claim. ``invoke_step1`` is called at
    most once, and only after live-derived equality and an exact schema
    check both pass within this same function call -- there is no route object,
    token, or envelope handed to a separate process/consumer for later
    replay (AC14/AC17/AC18 satisfied by construction: nothing here accepts a
    previously-produced route as input at all).

    Returns ``{"route": ROUTE_V1, "invoked": bool, "correlation_id": str,
    "audit": {...}}``. ``correlation_id`` is log-only (see
    ``generate_root_invocation_nonce``) and never gates ``invoked``.
    An explicit execute mode and callback are required. Invoked describes
    the synchronous callback call, not independently verified completion of
    implementation. The existing caller must validate its actual outcome.
    Audit is opt-in telemetry, never a basis for retrying Step 1.
    """

    correlation_id = generate_root_invocation_nonce(prompt_id)

    def _finish(route: dict, invoked: bool, *, audit_eligible: bool) -> dict:
        audit = {"published": None, "warning": None}
        if publish_audit and audit_eligible:
            audit = publish_audit_comment_best_effort(transport, issue_number, route)
        return {
            "route": route,
            "invoked": invoked,
            "correlation_id": correlation_id,
            "audit": audit,
        }

    # Non-audit partial failures retain their typed stop. An audit failure
    # occurs after the route/callback and can never authorize another start.
    if mutation_partial_failure_phase and mutation_partial_failure_phase != "audit_comment":
        route = _stop_route(
            issue_number,
            "mutation_partial_failure",
            resume_from=resume_from_after_mutation_failure(mutation_partial_failure_phase),
        )
        return _finish(route, False, audit_eligible=False)

    if mode != "execute" or not callable(invoke_step1):
        return _finish(
            _stop_route(issue_number, "explicit_execute_callback_required"),
            False,
            audit_eligible=False,
        )

    try:
        capability_ok = transport.capability_preflight() is True
    except Exception:
        capability_ok = False
    if not capability_ok:
        return _finish(
            _stop_route(issue_number, "capability_or_identity_unverifiable"),
            False,
            audit_eligible=False,
        )

    if (
        not isinstance(expected_repository_identity, str)
        or not expected_repository_identity.strip()
        or expected_repository_identity != expected_repository_identity.strip()
    ):
        return _finish(
            _stop_route(issue_number, "expected_repository_identity_required"),
            False,
            audit_eligible=False,
        )
    try:
        observed_identity = transport.canonical_repository_identity()
    except Exception:
        observed_identity = None
    if (
        not isinstance(repo, str)
        or not isinstance(observed_identity, str)
        or repo != expected_repository_identity
        or observed_identity != expected_repository_identity
    ):
        return _finish(
            _stop_route(issue_number, "repository_identity_mismatch"),
            False,
            audit_eligible=False,
        )

    def _fetch() -> tuple[bool, dict]:
        try:
            live = transport.fetch_live_issue(issue_number)
            ok = (
                isinstance(live, dict)
                and live.get("fetch_ok") is True
                and live.get("identity_ok") is True
                and isinstance(live.get("body"), str)
                and isinstance(live.get("base_sha"), str)
                and bool(live["base_sha"].strip())
            )
            if ok:
                # Reject unencodable text here, before review or routing.
                live["body"].encode("utf-8")
                live["base_sha"].encode("utf-8")
            return ok, live
        except Exception:
            return False, {}

    fetch_ok, live = _fetch()
    if not fetch_ok:
        return _finish(
            _stop_route(issue_number, "capability_or_identity_unverifiable"),
            False,
            audit_eligible=False,
        )

    if mutation_partial_failure_phase == "audit_comment":
        # A matching marker is merely an observation; neither its presence
        # nor its absence proves the implementation was or was not executed.
        # The real caller reconciles the existing run/Queue/worktree.
        observed_body = compute_body_sha256(live["body"])
        observed_base = live["base_sha"]
        marker = compute_audit_invocation_marker(observed_body, observed_base)
        evidence = derive_resume_from_live_readback(transport, issue_number, marker)
        reason = {
            "post_audit_comment_complete": "audit_marker_observed",
            "publish_audit_comment": "audit_marker_not_observed",
        }.get(evidence, "audit_comment_readback_unverified")
        return _finish(
            _stop_route(
                issue_number,
                reason,
                observed_live_body_sha256=observed_body,
                observed_base_sha=observed_base,
                resume_from="audit_comment",
            ),
            False,
            audit_eligible=False,
        )

    reviewed_base_sha = live["base_sha"]
    retry_count = 0
    route: dict = _stop_route(issue_number, "unreachable")

    while True:
        try:
            review_result = contract_reviewer(
                issue_number=issue_number, repo=repo, mode=mode, reviewed_head_sha=reviewed_base_sha
            )
        except Exception:
            return _finish(
                _stop_route(issue_number, "contract_reviewer_transport_failure"),
                False,
                audit_eligible=True,
            )

        if not isinstance(review_result, dict):
            return _finish(
                _stop_route(issue_number, "contract_reviewer_malformed_result"),
                False,
                audit_eligible=True,
            )

        idempotency = review_result.get("idempotency_check")
        if review_result.get("source") == "existing_go_comment" or (
            isinstance(idempotency, dict) and idempotency.get("deduped")
        ):
            return _finish(
                _stop_route(issue_number, "contract_reviewer_not_current_run"),
                False,
                audit_eligible=False,
            )

        # Older injected reviewers may omit these fields. When provided, they
        # must agree with this call; matching metadata does not prove provenance.
        for field, expected in (("mode", mode), ("issue_number", issue_number), ("repo", repo)):
            if field in review_result:
                value = review_result[field]
                if type(value) is not type(expected) or value != expected:
                    return _finish(
                        _stop_route(issue_number, "contract_reviewer_context_mismatch"),
                        False,
                        audit_eligible=False,
                    )

        current_vc = review_result.get("current_vc_result")
        if current_vc is not None and (
            not isinstance(current_vc, dict)
            or any(
                key in current_vc and current_vc[key] != reviewed_base_sha
                for key in ("head_sha", "reviewed_head_sha", "head_after_sha")
            )
        ):
            return _finish(
                _stop_route(issue_number, "contract_reviewer_context_mismatch"),
                False,
                audit_eligible=False,
            )

        reviewed_body_sha256 = review_result.get("body_sha256")
        if reviewed_body_sha256 is not None and not isinstance(reviewed_body_sha256, str):
            return _finish(
                _stop_route(issue_number, "contract_reviewer_malformed_result"),
                False,
                audit_eligible=False,
            )
        review_verdict = "go" if review_result.get("status") == "go" else "blocked"

        fetch_ok2, live2 = _fetch()
        if not fetch_ok2:
            return _finish(
                _stop_route(issue_number, "capability_or_identity_unverifiable"),
                False,
                audit_eligible=False,
            )

        observed_live_body_sha256 = compute_body_sha256(live2.get("body", ""))
        observed_base_sha = live2.get("base_sha")

        req = RootEntryRequest(
            issue_number=issue_number,
            capability_ok=True,
            live_fetch_ok=True,
            identity_ok=True,
            reviewed_body_sha256=reviewed_body_sha256,
            reviewed_base_sha=reviewed_base_sha,
            observed_live_body_sha256=observed_live_body_sha256,
            observed_base_sha=observed_base_sha,
            review_verdict=review_verdict,
            retry_count=retry_count,
        )
        route = decide_root_entry_route(req)

        if (
            route["route"] == ROUTE_RERUN_BASE_PREFLIGHT
            and route["retry_count"] <= max_base_retries
        ):
            # Root-owned retry counter: `retry_count` is a local loop
            # variable, never accepted from any caller, so it cannot be
            # reset externally (P1-1 fix). Re-pin to the freshly observed
            # base before the next attempt.
            retry_count = route["retry_count"]
            reviewed_base_sha = observed_base_sha
            continue
        break

    invoked = False
    if route["route"] == ROUTE_INVOKE:
        schema_error = validate_route_schema(route, expected_issue_number=issue_number)
        if schema_error is not None:
            route = _stop_route(
                issue_number,
                schema_error,
                reviewed_body_sha256=route.get("reviewed_body_sha256"),
                observed_live_body_sha256=route.get("observed_live_body_sha256"),
                reviewed_base_sha=route.get("reviewed_base_sha"),
                observed_base_sha=route.get("observed_base_sha"),
                retry_count=route.get("retry_count", 0),
            )
        else:
            invoke_step1()
            invoked = True

    return _finish(route, invoked, audit_eligible=True)

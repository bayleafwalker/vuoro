"""Orchestration: auto-accept -> poll accepted -> checkout -> apply ->
re-validate -> sign -> push -> open PR -> report.

Every step that could touch a real repository is behind `IntentSource` or
`ProviderClient`; this module holds no credential and makes no network call
of its own.

Only an `accepted` intent that carries its `Acceptor` is ever reconciled
(TS-16: the cloud caller only proposes). Acceptance is the operator's CLI
or an opt-in `AutoAcceptConfig` passed to this reconciler explicitly; with
none, `run_once` never accepts anything itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import logging
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import time

from .acceptance import (
    AutoAcceptConfig, apply_auto_accept, scope_admits, legacy_execution_excluded,
)
from .verification import PreflightRefused, validate_verification
from .diff_policy import (
    DiffPolicy,
    DiffPolicyViolation,
    check_changes,
    check_patch_is_text,
    check_patch_text,
    check_staged_content,
    is_git_control_path,
    is_unsupported_path,
    patch_paths,
    staged_changes,
)
from .git_ops import (
    CheckoutFailed,
    DiffDoesNotApply,
    checkout_at,
    commit_signed,
    ensure_commit,
    refuse_if_protected,
    same_change,
    stage_all,
    try_apply_diff,
)
from .intents import Acceptor, EffectIntent, IntentSource, OperatorAcceptor, PolicyAcceptor, canonical_digest, same_principal
from .provider import (
    BranchAlreadyExists,
    ProviderClient,
    ProviderCredentialRejected,
    PullRequest,
    PullRequestAlreadyExists,
    PullRequestResult,
)
from .signing import SigningKey, verify_commit

__all__ = [
    "DiffDoesNotApply",
    "Outcome",
    "Reconciler",
    "ReconcilerConfig",
    "RepositoryNotAllowlisted",
]


_log = logging.getLogger(__name__)

#: An intent id becomes part of a branch name and a push refspec, so only
#: plain ref-safe characters: no '.', ':', '/', '~', '^', '-' prefix, ...
_INTENT_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}")


class RepositoryNotAllowlisted(Exception):
    """The intent names a repository this reconciler will not touch."""


_EMPTY_DIFF_POLICY = DiffPolicy()


@dataclass(frozen=True)
class ReconcilerConfig:
    """What this reconciler is allowed to touch.

    `repository_allowlist` is checked before legacy Git or provider calls,
    so an intent for an unlisted repository never
    reaches git or the provider at all. `protected_branches` (plus each
    repository's default branch, always) is the second, independent guard
    against ever pushing a default/protected branch (the first is that
    `ProviderClient` has no merge or protected-push method to begin with).

    `diff_policies` is the reconciler's own per-repository diff policy; an
    unlisted repository gets the fail-closed empty one. It is applied to
    the result of applying the diff, whatever the edge already checked.
    """

    repository_allowlist: frozenset[str]
    protected_branches: frozenset[str] = frozenset({"main", "master"})
    branch_prefix: str = "vuoro-effect"
    diff_policies: Mapping[str, DiffPolicy] = field(default_factory=dict)
    #: How long an intent may keep being `deferred` (`provider-lookup-failed`)
    #: after its first deferral before it is recorded `failed`. It is failed
    #: only once this has elapsed AND a lookup for another intent on the same
    #: repository succeeded in the same poll: a forge-wide outage keeps
    #: deferring, never fails. The first-deferral time is held in memory by
    #: the `Reconciler`, so this assumes a long-lived process polling
    #: repeatedly; a process restarted for every poll never reaches the bound
    #: and defers indefinitely, so its caller must alert on repeated
    #: `deferred` outcomes.
    max_lookup_deferral_seconds: float = 1800.0

    #: Registered protected repositories use the durable protected executor.
    protected_repositories: frozenset[str] = frozenset()

    def __post_init__(self):
        if type(self.protected_repositories) is not frozenset or not all(
            type(repository) is str and repository
            for repository in self.protected_repositories
        ):
            raise ValueError("protected-repositories-invalid")

    def branch_for(self, intent: EffectIntent) -> str:
        return f"{self.branch_prefix}/{intent.intent_id}"

    def diff_policy_for(self, repository: str) -> DiffPolicy:
        return self.diff_policies.get(repository, _EMPTY_DIFF_POLICY)


@dataclass(frozen=True)
class Outcome:
    intent_id: str
    #: "applied" | "failed" | "duplicate" | "deferred" | "excluded". "excluded"
    #: is a local result only: protected effects never enter the legacy path.
    #: "duplicate" means
    #: another consumer created the intent's branch or PR first; nothing was
    #: recorded, and that consumer (or, if it dies, the next run) finishes
    #: the intent. "deferred" means a forge lookup (`provider-lookup-failed`)
    #: or a read of the auto-accept config (`policy-config-unreadable`)
    #: failed; nothing was recorded, so the intent stays accepted and the next
    #: poll retries it. Only the lookup failure can end in `failed`, see
    #: `max_lookup_deferral_seconds`; an unreadable config defers until the
    #: file parses again.
    state: str
    commit_sha: str | None = None
    pr_url: str | None = None
    reason: str | None = None
    acceptor: Acceptor | None = None


_POLICY_UNREADABLE = "policy-config-unreadable"


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Unrecorded(Exception):
    """End this intent's attempt without writing to `IntentSource`."""

    def __init__(self, state: str, reason: str, cause: str = "-") -> None:
        super().__init__(reason)
        self.state = state
        self.reason = reason
        #: The underlying exception's type name only (never its message).
        self.cause = cause


@dataclass(frozen=True)
class Reconciler:
    intent_source: IntentSource
    provider: ProviderClient
    signing_key: SigningKey
    config: ReconcilerConfig
    #: Opt-in auto-accept. `None` (the default) means off: `run_once` then
    #: only ever acts on intents an operator already accepted.
    auto_accept: AutoAcceptConfig | None = None
    _workdir_root: str | None = field(default=None, repr=False)
    #: Monotonic clock; injectable for tests.
    clock: Callable[[], float] = field(default=time.monotonic, repr=False, compare=False)
    #: intent id -> time of its first consecutive lookup deferral.
    _deferrals: dict[str, float] = field(default_factory=dict, repr=False, compare=False)
    #: Repositories with at least one successful lookup in the current poll.
    _reachable: set[str] = field(default_factory=set, repr=False, compare=False)

    async def run_once(self) -> list[Outcome]:
        """Apply auto-accept (if configured) to proposed intents, then poll
        once and reconcile every accepted intent. Returns one `Outcome` per
        accepted intent, in poll order; never raises for an individual
        intent's failure (that is reported and recorded, not propagated),
        nor for auto-accept or reporting failures (logged, and the cycle
        continues). Only a failing `poll_accepted` -- no work to do at
        all -- propagates."""

        try:
            auto_accept = self.auto_accept.reload() if self.auto_accept is not None else None
        except (OSError, ValueError):
            _log.exception("auto-accept: config is unreadable; skipping auto-accept this cycle")
            auto_accept = None
        await apply_auto_accept(
            self.intent_source, auto_accept,
            protected_repositories=self.config.protected_repositories,
        )
        intents = await self.intent_source.poll_accepted()
        self._reachable.clear()
        outcomes = []
        for intent in intents:
            try:
                outcomes.append(await self._process(intent))
            except _Refused as refused:
                outcomes.append(await self._fail(intent, refused.reason))
            except _Unrecorded as unrecorded:
                outcomes.append(await self._unrecorded(intent, unrecorded))
            except Exception as error:
                # One intent's unexpected failure never stops the others.
                outcomes.append(await self._fail(intent, f"internal-error: {type(error).__name__}"))
            if outcomes[-1].state != "deferred":
                self._deferrals.pop(intent.intent_id, None)
        # Decided after the whole poll, so a later intent's successful lookup
        # on the same repository counts.
        for index, (intent, outcome) in enumerate(zip(intents, outcomes, strict=True)):
            if outcome.state == "deferred" and self._deferral_expired(intent):
                self._deferrals.pop(intent.intent_id, None)
                outcomes[index] = await self._fail(intent, outcome.reason or "provider-lookup-failed")
        polled = {intent.intent_id for intent in intents}
        for stale in set(self._deferrals) - polled:
            del self._deferrals[stale]
        return outcomes

    def _deferral_expired(self, intent: EffectIntent) -> bool:
        first = self._deferrals.get(intent.intent_id)
        return (
            first is not None
            and self.clock() - first >= self.config.max_lookup_deferral_seconds
            and intent.repository in self._reachable
        )

    async def _process(self, intent: EffectIntent) -> Outcome:
        if legacy_execution_excluded(intent, self.config.protected_repositories):
            return Outcome(intent.intent_id, "excluded", reason="protected-executor-required")
        acceptor = intent.acceptor
        if acceptor is None:
            raise _Refused("no-acceptor")
        if isinstance(acceptor, OperatorAcceptor) and same_principal(
                acceptor.subject, intent.proposer_principal):
            raise _Refused("acceptor-is-proposer")
        if isinstance(acceptor, PolicyAcceptor):
            # Honour a policy acceptance only under the config as it is now.
            if self.auto_accept is None:
                raise _Refused("policy-acceptor-stale: auto-accept-not-configured")
            # Only a file that parses can say a policy is gone. Until one
            # does, the intent is neither honoured nor failed.
            try:
                current = self.auto_accept.reload()
            except (OSError, ValueError) as error:
                raise _Unrecorded("deferred", _POLICY_UNREADABLE, type(error).__name__) from None
            if not current.readable:
                raise _Unrecorded("deferred", _POLICY_UNREADABLE, "missing-or-empty")
            stale = current.stale_reason(acceptor)
            if stale is not None:
                raise _Refused(f"policy-acceptor-stale: {stale}")
            if not scope_admits(acceptor.scope, intent, ()):
                raise _Refused("outside-policy-scope")
        if not _INTENT_ID.fullmatch(intent.intent_id or ""):
            raise _Refused("invalid-intent-id")
        acceptance = intent.acceptance
        digest = canonical_digest(intent)
        if (acceptance is None or not re.fullmatch(r"[0-9a-f]{64}", intent.canonical_intent_digest)
                or digest != intent.canonical_intent_digest
                or acceptance.get("canonical_intent_digest") != digest
                or acceptance.get("intent_id") != intent.intent_id
                or acceptance.get("intent_revision") != intent.revision):
            raise _Refused("acceptance-digest-mismatch")
        if isinstance(acceptor, OperatorAcceptor) and acceptance.get("acceptor_principal") != acceptor.subject:
            raise _Refused("acceptance-principal-mismatch")
        if intent.effect_kind != "diff":
            raise _Refused("effect-kind-not-supported")
        if intent.repository not in self.config.repository_allowlist:
            raise _Refused("repository-not-allowlisted")

        await self._preflight(intent)

        branch = self.config.branch_for(intent)
        default_branch = self.provider.default_branch(intent.repository)
        try:
            refuse_if_protected(branch, self.config.protected_branches | {default_branch})
        except ValueError:
            raise _Refused("branch-is-protected") from None

        workdir = tempfile.mkdtemp(prefix="vuoro-reconciler-", dir=self._workdir_root)
        try:
            commit_sha = self._prepare_commit(intent, acceptor, workdir)
            try:
                await self._preflight(intent)
                result = await self._publish(intent, branch, default_branch, commit_sha, workdir)
            except ProviderCredentialRejected:
                raise _Refused("provider-credential-rejected") from None
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        commit_sha, pr = result

        try:
            await self.intent_source.report_applied(
                intent.intent_id, commit_sha=commit_sha, pr_url=pr.url, acceptor=acceptor,
                revision=intent.revision, canonical_intent_digest=intent.canonical_intent_digest
            )
        except Exception:
            # The branch and PR exist; a re-run finds them and reports again.
            _log.exception("report_applied failed for intent %s", intent.intent_id)
        return Outcome(intent.intent_id, "applied", commit_sha=commit_sha, pr_url=pr.url, acceptor=acceptor)

    async def _preflight(self, intent: EffectIntent) -> None:
        try:
            validate_verification(intent, required=False)
        except PreflightRefused as refused:
            raise _Refused(str(refused)) from None
        check = getattr(self.intent_source, "preflight", None)
        if check is None:
            # Older/custom sources may continue their visibly unbound legacy
            # intents. They cannot carry a new protected binding without the
            # current-state check implemented by the native owner source.
            if intent.release_digest is not None or intent.acceptance.get("verification") is not None:
                raise _Refused("protected-preflight-unavailable")
            return
        try:
            await check(intent)
        except PreflightRefused as refused:
            raise _Refused(str(refused)) from None

    async def _publish(
        self, intent: EffectIntent, branch: str, default_branch: str, commit_sha: str, workdir: str
    ) -> tuple[str, PullRequestResult]:
        """Push the branch and open its PR, resuming whatever an interrupted
        run left behind. The forge's branch and PR are the recovery key, but
        only once verified as this intent's own: a branch is reused only if
        its tip is signed by the reconciler's key and records the same
        change (tree, parents, message and trailers); a PR only if its base
        is the default branch and its head is that commit. A merged PR is
        success; a PR closed unmerged is a failure, never a reason to open
        another. Raises `_Unrecorded("duplicate", ...)` when another
        consumer created the branch or PR during this run."""

        repository = intent.repository
        existing = await self._lookup(repository, self.provider.find_branch(repository, branch))
        pr = await self._lookup(repository, self.provider.find_pull_request(repository, branch))

        if pr is not None and pr.state == "closed":
            # Rejected by a human: never re-open. But only our own closed PR
            # counts as that rejection; anything else is a mismatch.
            try:
                self._require_own_commit(
                    workdir, pr.head_ref or f"refs/heads/{branch}", pr.head_sha or "", commit_sha
                )
            except _Refused:
                raise _Refused("pull-request-mismatch") from None
            raise _Refused("pull-request-closed")
        if existing is not None:
            # An earlier run pushed this branch (crash after push, lost report).
            # If a PR from it was squash- or rebase-merged while the branch
            # was kept, this branch commit (not the squash commit) is what is
            # recorded as applied.
            self._require_own_commit(workdir, f"refs/heads/{branch}", existing, commit_sha)
            commit_sha = existing
        elif pr is not None and pr.state == "merged" and pr.head_sha:
            # Merged, then the branch was deleted. After a squash or rebase
            # merge the head is not on the default branch; the PR head ref
            # still reaches it.
            head_ref = pr.head_ref or f"refs/heads/{default_branch}"
            self._require_own_commit(workdir, head_ref, pr.head_sha, commit_sha)
            commit_sha = pr.head_sha

        if pr is not None:
            if pr.state not in ("open", "merged"):
                raise _Refused("pull-request-mismatch")
            if pr.base_branch != default_branch or pr.head_sha != commit_sha:
                raise _Refused("pull-request-mismatch")
            return commit_sha, pr

        if existing is None:
            await self._preflight(intent)
            try:
                await self.provider.push_branch(repository, branch, local_path=workdir)
            except BranchAlreadyExists:
                raise _Unrecorded("duplicate", "concurrent-consumer") from None
            except ProviderCredentialRejected:
                raise
            except Exception:
                raise _Refused("push-failed") from None
            # Someone may have opened a PR from our branch since we pushed:
            # they report it, not us.
            if await self._lookup(repository, self.provider.find_pull_request(repository, branch)) is not None:
                raise _Unrecorded("duplicate", "concurrent-consumer")

        request = PullRequest(
            repository=repository,
            branch=branch,
            base_branch=default_branch,
            title=intent.title,
            body=intent.rationale,
        )
        await self._preflight(intent)
        try:
            opened = await self.provider.open_pull_request(request)
        except PullRequestAlreadyExists:
            # Another consumer opened it between our lookup and our open.
            raise _Unrecorded("duplicate", "concurrent-consumer") from None
        except ProviderCredentialRejected:
            raise
        except Exception:
            raise _Refused("pull-request-failed") from None
        return commit_sha, opened

    async def _lookup(self, repository: str, call):
        """Await a forge lookup; a non-credential failure defers the intent
        (unrecorded, retried on the next poll) instead of failing it."""

        try:
            result = await call
        except ProviderCredentialRejected:
            raise
        except Exception as error:
            raise _Unrecorded("deferred", "provider-lookup-failed", type(error).__name__) from None
        self._reachable.add(repository)
        return result

    def _require_own_commit(self, workdir: str, ref: str, sha: str, candidate: str) -> None:
        """`sha` must be the reconciler's own signed commit of this very
        change; anything else (unsigned, foreign-signed, another intent's
        trailers) is never adopted as this intent's result."""

        if not (
            ensure_commit(workdir, sha, ref=ref)
            and verify_commit(workdir, sha, self.signing_key)
            and same_change(workdir, sha, candidate)
        ):
            raise _Refused("branch-exists-with-different-change")

    def _prepare_checkout(self, intent: EffectIntent, workdir: str):
        """Run the same artifact checks before verification or signing."""
        # Before anything is applied: no NUL byte, no binary hunk (by line
        # and by git's own parse -- git apply cannot be told to refuse
        # binary itself), and no path git would read as configuration (a
        # .gitattributes could re-label binary content or name a filter
        # driver for the `git add` below).
        try:
            check_patch_text(intent.unified_diff)
            check_patch_is_text(intent.unified_diff)
            for path in patch_paths(intent.unified_diff):
                if is_unsupported_path(path):
                    raise DiffPolicyViolation("unsupported-path", path)
                if is_git_control_path(path):
                    raise DiffPolicyViolation("git-control-file-refused", path)
        except DiffPolicyViolation as violation:
            raise _Refused(f"diff-policy-refused: {violation.code}") from None

        try:
            checkout_at(self.provider.clone_url(intent.repository), intent.base_commit, workdir)
        except CheckoutFailed as error:
            raise _Refused(f"checkout-failed: {error}") from None
        try:
            try_apply_diff(workdir, intent.unified_diff)
        except DiffDoesNotApply as error:
            raise _Refused(f"diff-does-not-apply: {error}") from None

        stage_all(workdir)
        try:
            changes = staged_changes(workdir)
            check_changes(changes, self.config.diff_policy_for(intent.repository))
            check_staged_content(workdir, changes)
        except DiffPolicyViolation as violation:
            raise _Refused(f"diff-policy-refused: {violation.code}") from None
        return changes

    def check_revision_basis(self, repository: str) -> dict:
        from .gitenv import run_git
        policy = self.config.diff_policy_for(repository)
        sources = {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                   for name in ("reconciler.py", "diff_policy.py", "git_ops.py", "gitenv.py")}
        version = run_git("--version", text=True)
        if version.returncode:
            raise PreflightRefused("git-version-unavailable")
        basis = {"schema": "vuoro-reconciler-artifact-checks/v1", "sources": sources,
                 "git_version": version.stdout.strip(),
                 "policy": {"path_allowlist": sorted(policy.path_allowlist),
                            "protected_path_patterns": sorted(policy.protected_path_patterns)}}
        return basis

    def _check_revision(self, repository: str) -> str:
        encoded = json.dumps(self.check_revision_basis(repository), sort_keys=True, separators=(",", ":")).encode()
        return "sha256:" + hashlib.sha256(encoded).hexdigest()

    def verify_proposed(self, intent: EffectIntent) -> list[dict[str, str]]:
        """Execute local artifact checks without acceptance, signing or publication."""
        if intent.repository not in self.config.repository_allowlist:
            raise PreflightRefused("repository-not-allowlisted")
        if (intent.acceptor is not None or intent.acceptance is not None
                or canonical_digest(intent) != intent.canonical_intent_digest):
            raise PreflightRefused("invalid-proposed-intent")
        revision = self._check_revision(intent.repository)
        try:
            with tempfile.TemporaryDirectory(prefix="vuoro-verify-", dir=self._workdir_root) as workdir:
                self._prepare_checkout(intent, workdir)
        except _Refused as refused:
            raise PreflightRefused(refused.reason) from None
        if self._check_revision(intent.repository) != revision:
            raise PreflightRefused("check-revision-changed")
        return [{"name": name, "revision": revision, "status": "passed"}
                for name in ("patch-text-and-path-safety", "clean-checkout-and-patch-application",
                             "staged-content-and-diff-policy")]

    def _prepare_commit(self, intent: EffectIntent, acceptor: Acceptor, workdir: str) -> str:
        """Validate the artifact with the shared checks, then sign locally."""
        changes = self._prepare_checkout(intent, workdir)
        if isinstance(acceptor, PolicyAcceptor) and not scope_admits(
            acceptor.scope, intent, [change.path for change in changes]
        ):
            raise _Refused("outside-policy-scope")

        try:
            return commit_signed(
                workdir,
                title=intent.title,
                rationale=intent.rationale,
                run_id=intent.run_id,
                intent_id=intent.intent_id,
                acceptor=acceptor,
                key=self.signing_key,
            )
        except Exception as error:
            raise _Refused(f"commit-failed: {error}") from None

    async def _unrecorded(self, intent: EffectIntent, unrecorded: _Unrecorded) -> Outcome:
        if unrecorded.reason == _POLICY_UNREADABLE:
            # Not a lookup failure: it neither starts nor continues that bound.
            self._deferrals.pop(intent.intent_id, None)
            _log.warning("deferring intent %s (%s, %s) until the config parses",
                         intent.intent_id, unrecorded.reason, unrecorded.cause)
        elif unrecorded.state == "deferred":
            first = self._deferrals.setdefault(intent.intent_id, self.clock())
            _log.warning(
                "deferring intent %s (%s, %s, deferred for %.0fs of %.0fs)",
                intent.intent_id,
                unrecorded.reason,
                unrecorded.cause,
                self.clock() - first,
                self.config.max_lookup_deferral_seconds,
            )
        return Outcome(intent.intent_id, unrecorded.state, reason=unrecorded.reason, acceptor=intent.acceptor)

    async def _fail(self, intent: EffectIntent, reason: str) -> Outcome:
        try:
            await self.intent_source.report_failed(intent.intent_id, reason=reason)
        except Exception:
            _log.exception("report_failed failed for intent %s (%s)", intent.intent_id, reason)
        return Outcome(intent.intent_id, "failed", reason=reason, acceptor=intent.acceptor)

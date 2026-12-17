"""Independent acceptance runner: baseline, candidate, regression, control.

The runner never reads a model's claim. It executes the operator's frozen
commands in two isolated copies and derives a three-value verdict from exit
codes plus the declared expectations.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from flowagent.core.hashing import digest

from .binding import UNBOUND, UNDETERMINED, assess_binding
from .isolation import (
    ISOLATION_POLICY_VERSION,
    IsolationPolicy,
    probe_backend,
    run_isolated,
)
from .trust import (
    TRUST_MODE_HOST_OWNED,
    VerifierAdmission,
    VerifierPolicy,
    admit_verifier,
    digest_file,
)
from .model import (
    ACCEPT,
    REJECT,
    UNKNOWN,
    AcceptanceContract,
    CheckResult,
    Verdict,
)

__all__ = ["evaluate_acceptance", "run_check"]

_ENV_DROP = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def _check_env(workspace: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if any(marker in upper for marker in _ENV_DROP):
            continue
        if name in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT"):
            env[name] = value
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(workspace), *(existing.split(os.pathsep) if existing else [])]
    )
    env["WORKSPACE"] = str(workspace)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_check(
    name: str,
    command: str,
    workspace: Path,
    *,
    expected: str,
    timeout_seconds: int,
    max_output_chars: int,
) -> CheckResult:
    """Run one command without a shell; return an inspectable check record."""
    started = time.monotonic()
    try:
        argv = shlex.split(str(command or ""))
    except ValueError as error:
        return CheckResult(
            name=name,
            command=str(command or ""),
            expected=expected,
            exit_code=None,
            passed=False,
            outcome="error",
            duration_ms=0,
            error=f"command could not be parsed: {error}"[:300],
        )
    if not argv:
        return CheckResult(
            name=name,
            command="",
            expected=expected,
            exit_code=None,
            passed=False,
            outcome="error",
            duration_ms=0,
            error="command is empty",
        )
    try:
        completed = subprocess.run(
            argv,
            cwd=str(workspace),
            env=_check_env(workspace),
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout_seconds)),
            check=False,
        )
        duration = int((time.monotonic() - started) * 1000)
        passed = completed.returncode == 0 if expected == "pass" else completed.returncode != 0
        return CheckResult(
            name=name,
            command=str(command),
            expected=expected,
            exit_code=completed.returncode,
            passed=passed,
            outcome="exit_0" if completed.returncode == 0 else "exit_nonzero",
            duration_ms=duration,
            stdout_tail=(completed.stdout or "")[-max_output_chars:],
            stderr_tail=(completed.stderr or "")[-max_output_chars:],
        )
    except subprocess.TimeoutExpired as error:
        duration = int((time.monotonic() - started) * 1000)
        stdout = (error.stdout or b"").decode("utf-8", errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
        stderr = (error.stderr or b"").decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
        return CheckResult(
            name=name,
            command=str(command),
            expected=expected,
            exit_code=None,
            passed=False,
            outcome="timeout",
            duration_ms=duration,
            stdout_tail=str(stdout)[-max_output_chars:],
            stderr_tail=str(stderr)[-max_output_chars:],
            error=f"timed out after {timeout_seconds}s",
        )
    except OSError as error:
        return CheckResult(
            name=name,
            command=str(command),
            expected=expected,
            exit_code=None,
            passed=False,
            outcome="error",
            duration_ms=int((time.monotonic() - started) * 1000),
            error=f"{type(error).__name__}: {error}"[:300],
        )


def _evidence(
    *,
    baseline_tree_hash: str,
    candidate_tree_hash: str,
    patch_sha256: str,
    contract: AcceptanceContract,
    checks: list[CheckResult],
    limitations: list[str],
    forbidden: list[str],
    binding: dict[str, Any] | None = None,
    verifier: dict[str, Any] | None = None,
    execution_mode: str = "host-fixture",
    isolation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "version": "fcode.acceptance-evidence/v3",
        "baseline_tree_hash": baseline_tree_hash,
        "candidate_tree_hash": candidate_tree_hash,
        "patch_sha256": patch_sha256,
        "contract_digest": contract.digest(),
        "checks": [item.to_dict() for item in checks],
        "limitations": list(limitations),
        "forbidden_paths_hit": list(forbidden),
        "binding": binding or {},
        "verifier": verifier or {},
        "execution_class": (
            "ISOLATED_EXECUTION" if execution_mode == "isolated"
            else "TRUSTED_FIXTURE_APPLICATION_ISOLATION"
        ),
        "execution_mode": execution_mode,
        "isolation": isolation or {},
    }
    return {**payload, "evidence_digest": digest(payload)}


# A non-zero exit is only a defect reproduction when the command ran and
# reported an observable behavioural failure. These markers mean the check
# itself could not run: a missing dependency, a broken import or syntax
# error, an unknown command. They are never counted as "the defect happened".
_ENV_MARKERS = (
    "ModuleNotFoundError", "ImportError", "SyntaxError", "IndentationError",
    "No module named", "INTERNALERROR", "unrecognized arguments",
    "ERROR collecting", "errors during collection", "ImportError while loading",
    "Permission denied", "command not found", "No such file or directory",
    "Errno 2",
)
_ASSERTION_MARKERS = (
    "Traceback", "AssertionError", "assert", "FAILED", "Error", "Exception",
    "fail", "expected", "mismatch",
)
_ENV_EXIT_CODES = {126, 127}


def classify_failure(result: CheckResult) -> str:
    """``assertion`` / ``environment`` / ``unclassified`` / ``""`` (passed)."""
    if result.outcome in ("timeout", "error"):
        return "environment"
    if result.outcome != "exit_nonzero":
        return ""
    text = f"{result.stderr_tail or ''}\n{result.stdout_tail or ''}"
    if result.exit_code in _ENV_EXIT_CODES:
        return "environment"
    if any(marker in text for marker in _ENV_MARKERS):
        return "environment"
    if any(marker in text for marker in _ASSERTION_MARKERS):
        return "assertion"
    return "unclassified"


def _tail(result: CheckResult, limit: int = 300) -> str:
    text = (result.stderr_tail or result.stdout_tail or "").strip()
    lines = [line for line in text.splitlines() if line.strip()]
    return (lines[-1] if lines else "")[:limit]


def _with_class(result: CheckResult) -> CheckResult:
    return replace(result, failure_class=classify_failure(result))


def _isolated_check(
    name: str,
    command: str,
    workspace: Path,
    *,
    expected: str,
    contract: AcceptanceContract,
    policy: IsolationPolicy,
) -> CheckResult:
    """Run one check inside the OS sandbox; return observations, not a verdict.

    The candidate/worktree never decides whether the check passed: it produced
    an exit code and some text, and the host compares those against the frozen
    expectation. Candidate-provided "PASS"/JSON strings are ordinary data.
    """
    try:
        argv = shlex.split(str(command or ""))
    except ValueError as error:
        return CheckResult(
            name=name, command=str(command), expected=expected, exit_code=None,
            passed=False, outcome="error", duration_ms=0,
            error=f"command could not be parsed: {error}"[:300],
        )
    if not argv:
        return CheckResult(
            name=name, command="", expected=expected, exit_code=None,
            passed=False, outcome="error", duration_ms=0, error="command is empty",
        )
    # A verifier only runs if admission already accepted it; the runner never
    # executes an arbitrary argv supplied by the candidate. The entry is an
    # absolute host path inside a trusted root (enforced before this point).
    # The worker may import the tree under test; the host sets this, the
    # candidate does not. HOME/TMPDIR already point inside the sandbox.
    observation = run_isolated(
        argv,
        workspace=workspace,
        policy=policy,
        timeout_seconds=int(contract.timeout_seconds),
        extra_env={
            "PYTHONPATH": str(workspace),
            "WORKSPACE": str(workspace),
        },
        # Deny writes anywhere in the run directory except this snapshot: the
        # case file, other snapshots and the verifier root stay untouched.
        guard_root=workspace.parent.parent,
    )
    if not observation.ran:
        return CheckResult(
            name=name, command=str(command), expected=expected, exit_code=None,
            passed=False, outcome="error", duration_ms=observation.duration_ms,
            error=f"{observation.reason_code}: {observation.reason}"[:300],
        )
    if observation.timeout:
        return CheckResult(
            name=name, command=str(command), expected=expected, exit_code=None,
            passed=False, outcome="timeout", duration_ms=observation.duration_ms,
            stdout_tail=observation.stdout_tail,
            stderr_tail=observation.stderr_tail,
            error="check exceeded its wall-clock budget inside the sandbox",
        )
    code = observation.exit_code
    passed = code == 0 if expected == "pass" else code != 0
    return CheckResult(
        name=name, command=str(command), expected=expected,
        exit_code=code, passed=passed,
        outcome="exit_0" if code == 0 else "exit_nonzero",
        duration_ms=observation.duration_ms,
        stdout_tail=observation.stdout_tail,
        stderr_tail=observation.stderr_tail,
    )


def evaluate_acceptance(
    baseline_root: Path,
    candidate_root: Path,
    *,
    baseline_tree_hash: str,
    candidate_tree_hash: str,
    patch_sha256: str,
    contract: AcceptanceContract,
    patch_paths: list[str] | tuple[str, ...] = (),
    limitations: list[str] | tuple[str, ...] = (),
    finding: dict[str, Any] | None = None,
    poc_records: list[dict[str, Any]] | None = None,
    verifier_policy: VerifierPolicy | None = None,
    execution_mode: str = "host-fixture",
    isolation_policy: IsolationPolicy | None = None,
) -> tuple[Verdict, dict[str, Any]]:
    """Run the frozen checks and return a verdict plus full evidence.

    ACCEPT needs three things at once: the verification command observes the
    registered finding (behaviour binding), the baseline shows the defect,
    and the same check passes on the candidate without breaking regression
    or the negative control. Anything else is REJECT (candidate proven bad
    under runnable checks) or UNKNOWN (evidence does not decide).
    """
    errors = contract.errors()
    if errors:
        # Nothing runs on this path, but the evidence must still say which
        # execution mode was asked for. Labelling it with the default mode
        # would claim a host-fixture run that never happened.
        evidence = _evidence(
            baseline_tree_hash=baseline_tree_hash,
            candidate_tree_hash=candidate_tree_hash,
            patch_sha256=patch_sha256,
            contract=contract,
            checks=[],
            limitations=list(limitations),
            forbidden=[],
            execution_mode=execution_mode,
            isolation={
                "policy": (isolation_policy or IsolationPolicy()).to_dict(),
                "policy_version": ISOLATION_POLICY_VERSION,
                "execution_mode": execution_mode,
                "backend": {
                    "available": None,
                    "reason": "not probed: contract failed validation, no check ran",
                },
            },
        )
        return Verdict(
            status=UNKNOWN,
            reason_codes=("INSUFFICIENT_EVIDENCE",),
            reasons=tuple(errors),
            next_steps=("补全验收契约的必填命令后重新提交",),
            evidence_digest=evidence["evidence_digest"],
            limitations=tuple(limitations),
        ), evidence

    workspace_root = Path(candidate_root).parent / "checks"
    shutil.rmtree(workspace_root, ignore_errors=True)
    workspace_root.mkdir(parents=True, exist_ok=True)
    policy = verifier_policy or VerifierPolicy.from_env()
    protected = [Path(baseline_root), Path(candidate_root)]
    admissions: dict[str, VerifierAdmission] = {}
    for name, command in (
        ("verification", contract.verification),
        ("regression", contract.regression),
        ("negative_control", contract.negative_control),
    ):
        admissions[name] = admit_verifier(
            command,
            workspace=Path(candidate_root),
            policy=policy,
            protected_roots=protected,
        )
    isolation_policy = isolation_policy or IsolationPolicy()
    isolation_evidence: dict[str, Any] = {
        "policy": isolation_policy.to_dict(),
        "policy_version": ISOLATION_POLICY_VERSION,
        "execution_mode": execution_mode,
    }
    if execution_mode == "isolated":
        backend = probe_backend(isolation_policy)
        isolation_evidence["backend"] = backend.to_dict()
        if not backend.available:
            # No silent fallback to a host subprocess.
            evidence = _evidence(
                baseline_tree_hash=baseline_tree_hash,
                candidate_tree_hash=candidate_tree_hash,
                patch_sha256=patch_sha256,
                contract=contract,
                checks=[],
                limitations=list(limitations),
                forbidden=[],
                execution_mode=execution_mode,
                isolation=isolation_evidence,
            )
            return Verdict(
                status=UNKNOWN,
                reason_codes=("ISOLATION_BACKEND_UNAVAILABLE",),
                reasons=(backend.reason[:300],),
                next_steps=("配置可用的隔离后端后重新提交；不会回退到宿主直接执行",),
                evidence_digest=evidence["evidence_digest"],
                limitations=tuple(limitations),
            ), evidence
    untrusted = {
        name: item for name, item in admissions.items() if not item.admitted
    }
    verifier_evidence = {
        "policy": policy.to_dict(),
        "commands": {name: item.to_dict() for name, item in admissions.items()},
        "execution_trust_mode": TRUST_MODE_HOST_OWNED if not untrusted else "rejected",
    }
    if untrusted:
        # Never fall back to the old permissive path: an unadmitted verifier
        # cannot decide ACCEPT, and nothing is executed under it.
        first = next(iter(untrusted.values()))
        evidence = _evidence(
            baseline_tree_hash=baseline_tree_hash,
            candidate_tree_hash=candidate_tree_hash,
            patch_sha256=patch_sha256,
            contract=contract,
            checks=[],
            limitations=list(limitations),
            forbidden=[],
            verifier=verifier_evidence,
            execution_mode=execution_mode,
            isolation=isolation_evidence,
        )
        details = "; ".join(
            f"{name}: {item.reason_code} — {item.reason}"
            for name, item in untrusted.items()
        )
        return Verdict(
            status=UNKNOWN,
            reason_codes=tuple(dict.fromkeys(item.reason_code for item in untrusted.values())),
            reasons=(details[:600],),
            next_steps=(
                "把验收脚本放到宿主配置的可信根目录（FCODE_ACCEPTANCE_VERIFIER_ROOTS），"
                "并用绝对路径引用；候选树内的脚本不能充当独立验收器",
            ),
            evidence_digest=evidence["evidence_digest"],
            limitations=tuple(limitations),
        ), evidence

    forbidden = [path for path in patch_paths if contract.forbids(path)]
    checks: list[CheckResult] = []
    if forbidden:
        verdict = Verdict(
            status=REJECT,
            reason_codes=("PATCH_FORBIDDEN_PATH",),
            reasons=(f"补丁修改了冻结的验收路径：{', '.join(forbidden)}",),
            next_steps=("只修改业务代码，不要改动测试或契约文件；重新提交候选",),
            evidence_digest="",
            limitations=tuple(limitations),
        )
        evidence = _evidence(
            baseline_tree_hash=baseline_tree_hash,
            candidate_tree_hash=candidate_tree_hash,
            patch_sha256=patch_sha256,
            contract=contract,
            checks=[],
            limitations=list(limitations),
            forbidden=forbidden,
        )
        return replace(verdict, evidence_digest=evidence["evidence_digest"]), evidence

    snapshot_counter = {"n": 0}

    def check(name: str, command: str, source: Path, expected: str) -> CheckResult:
        # Every check gets a fresh copy of its side: a regression that writes
        # files must not be visible to the negative control, and baseline and
        # candidate never share a writable tree.
        snapshot_counter["n"] += 1
        snapshot = workspace_root / f"{snapshot_counter['n']:02d}-{name}"
        shutil.rmtree(snapshot, ignore_errors=True)
        shutil.copytree(source, snapshot, symlinks=False)
        workspace = snapshot
        if execution_mode == "isolated":
            result = _isolated_check(
                name, command, workspace,
                expected=expected,
                contract=contract,
                policy=isolation_policy or IsolationPolicy(),
            )
        else:
            result = _with_class(run_check(
                name, command, workspace,
                expected=expected,
                timeout_seconds=contract.timeout_seconds,
                max_output_chars=contract.max_output_chars,
            ))
        checks.append(result)
        return result

    baseline_verification = check(
        "baseline_reproduction", contract.verification, baseline_root, contract.baseline_expect,
    )
    regression_baseline = check(
        "baseline_regression", contract.regression, baseline_root, "pass",
    )
    control_baseline = check(
        "baseline_negative_control", contract.negative_control, baseline_root, "pass",
    )
    candidate_verification = check(
        "candidate_verification", contract.verification, candidate_root, "pass",
    )
    regression_candidate = check(
        "candidate_regression", contract.regression, candidate_root,
        contract.regression_expect,
    )
    control_candidate = check(
        "candidate_negative_control", contract.negative_control, candidate_root,
        contract.negative_control_expect,
    )

    integrity: dict[str, str] = {}
    mutated: list[str] = []
    for name, admission in admissions.items():
        if not admission.entry:
            continue
        after = digest_file(Path(admission.entry))
        integrity[name] = after
        # Record both sides for every command, so "unchanged" and "not checked"
        # are distinguishable in evidence instead of both missing the field.
        verifier_evidence["commands"][name]["integrity_after"] = after
        verifier_evidence["commands"][name]["integrity_unchanged"] = (
            after == admission.entry_digest
        )
        if after != admission.entry_digest:
            mutated.append(name)
    if mutated:
        evidence = _evidence(
            baseline_tree_hash=baseline_tree_hash,
            candidate_tree_hash=candidate_tree_hash,
            patch_sha256=patch_sha256,
            contract=contract,
            checks=checks,
            limitations=list(limitations),
            forbidden=[],
            verifier=verifier_evidence,
        )
        return Verdict(
            status=UNKNOWN,
            reason_codes=("VERIFIER_INTEGRITY_VIOLATION",),
            reasons=("验收器内容在运行前后发生变化；本次结果不能作为裁决依据",),
            next_steps=("确认宿主 verifier 目录未被其他进程修改，然后重新提交",),
            evidence_digest=evidence["evidence_digest"],
            checks=tuple(checks),
            limitations=tuple(limitations),
        ), evidence

    binding = assess_binding(
        finding=finding or {},
        poc_records=poc_records,
        contract=contract,
        baseline_verification=baseline_verification,
        workspace=baseline_root,
        candidate_root=candidate_root,
        patch_paths=list(patch_paths),
    )

    codes: list[str] = []
    reasons: list[str] = []
    next_steps: list[str] = []

    def unknown(code: str, reason: str, *steps: str) -> None:
        codes.append(code)
        reasons.append(reason)
        next_steps.extend(steps)

    # 1. The check itself could not run on the baseline. That says nothing
    #    about the defect and must never be counted as a reproduction.
    for result in (baseline_verification, regression_baseline, control_baseline):
        if result.outcome in ("timeout", "error") or result.failure_class == "environment":
            unknown(
                "VERIFICATION_ENVIRONMENT_ERROR",
                f"{result.name}（{result.command}）在基线上无法运行："
                f"{result.error or _tail(result) or result.outcome}；这不是缺陷复现",
                "修复验证环境的依赖或命令路径后重新提交；在基线能运行之前不会产生裁决",
            )

    # 2. Does the verification command observe the registered finding?
    if not finding:
        unknown("BEHAVIOR_BINDING_MISSING", "没有登记的 finding，无法判断验收命令验证的是哪个缺陷",
                "从审计台选择一条 finding 后再提交候选")
    elif binding["status"] == UNBOUND:
        unknown("BEHAVIOR_BINDING_UNBOUND", *binding["missing"], *binding["next_steps"])
    elif binding["status"] == UNDETERMINED and baseline_verification.outcome == "exit_nonzero":
        unknown("BEHAVIOR_BINDING_UNDETERMINED", *binding["missing"], *binding["next_steps"])
    elif binding.get("confirmation_only"):
        # The operator's checkbox is a statement of intent, not a measurement.
        unknown(
            "BEHAVIOR_BINDING_CONFIRMATION_ONLY",
            "只有操作员确认，没有任何独立行为证据",
            "补充基线现象描述或让 finding 带上源码定位；勾选本身不能建立绑定",
        )
    elif binding.get("declared_only"):
        # A declared observation is the operator's sentence, not a measurement.
        # It may bind only when nothing the candidate produced could have
        # influenced the verdict: the verifier was admitted from a host root,
        # its digest is stable, and the patch touches none of its files. Any
        # overlap means the candidate reached into the judge.
        touched = {
            str(item.get("file") or "") for item in (binding.get("patch_touches") or [])
        }
        verifier_files = {
            str(Path(admission.entry).resolve())
            for admission in admissions.values() if admission.entry
        } | {
            str(Path(path).resolve())
            for admission in admissions.values()
            for path in admission.dependency_digests
        }
        overlap = sorted(
            path for path in touched
            if any(path and Path(path).name in Path(item).name for item in verifier_files)
        )
        if overlap:
            unknown(
                "VERIFIER_INTEGRITY_VIOLATION",
                f"候选补丁修改了验收器文件：{', '.join(overlap)}",
                "恢复验收器内容后重新提交；验收器只能由宿主维护",
            )
        else:
            binding["basis"] = "declared_observation_host_verifier"

    # 3. Baseline reproduction must be an observable behavioural failure.
    if contract.baseline_expect == "fail" and baseline_verification.outcome == "exit_0":
        unknown("BASELINE_NOT_REPRODUCED", "缺陷验证命令在基线上已经通过，基线没有呈现登记的缺陷",
                "确认验证命令触发的是登记的缺陷；若基线确实不再失败，先重新审计再决定是否需要补丁")
    elif contract.baseline_expect == "fail" and baseline_verification.outcome == "exit_nonzero" \
            and baseline_verification.failure_class == "unclassified":
        unknown("BASELINE_REPRODUCTION_UNCLEAR",
                f"基线以非零退出，但输出中没有可识别的失败断言：{_tail(baseline_verification) or '（无输出）'}",
                "让验证命令在失败时打印触发条件和实际观察到的值，使基线失败成为可核对的证据")
    elif contract.baseline_expect != "fail":
        unknown("BASELINE_NOT_REPRODUCED", "契约没有要求基线复现缺陷，无法证明候选修复了它",
                "把基线预期改为 fail，并用一条在基线上失败的检查重新提交")

    # 4. Baseline-side regression / control must run and pass.
    for result, code, label in (
        (regression_baseline, "BASELINE_REGRESSION_FAILED", "回归检查"),
        (control_baseline, "BASELINE_NEGATIVE_CONTROL_FAILED", "负对照检查"),
    ):
        if result.failure_class != "environment" and result.outcome not in ("timeout", "error") \
                and not result.passed:
            unknown(code, f"{label}在基线上没有通过：{_tail(result)}",
                    "回归与负对照必须在基线上通过，否则无法区分候选引入的变化")

    # 5. Candidate-side failures. A candidate run that cannot even import is
    #    a candidate failure when the same command ran on the baseline.
    def candidate_failure(result: CheckResult, code: str, what: str, step: str) -> None:
        if result.passed:
            return
        if result.outcome in ("timeout", "error"):
            unknown("VERIFICATION_ERROR", f"{result.name}: {result.error or result.outcome}",
                    "检查超时或无法启动；确认命令与超时时间后重新提交")
            return
        detail = _tail(result)
        if result.failure_class == "environment":
            detail = f"候选导致该检查无法运行（{detail or result.outcome}）"
        codes.append(code)
        reasons.append(f"{what}：{detail or result.outcome}")
        next_steps.append(step)

    candidate_failure(candidate_verification, "CANDIDATE_VERIFICATION_FAILED",
                      "同一检查在候选上仍然失败，补丁没有恢复登记缺陷的行为",
                      "修正补丁，使同一条缺陷检查在候选上通过；或放弃该候选")
    candidate_failure(regression_candidate, "CANDIDATE_REGRESSION_FAILED",
                      "补丁破坏了已登记的回归检查",
                      f"恢复回归检查 {contract.regression} 覆盖的行为，再重新提交")
    candidate_failure(control_candidate, "CANDIDATE_NEGATIVE_CONTROL_FAILED",
                      "补丁未能通过负对照，可能在掩盖症状",
                      "检查补丁是否用吞异常或特判让检查通过；修复根因后重新提交")

    unknown_codes = {
        "VERIFICATION_ENVIRONMENT_ERROR", "VERIFICATION_ERROR", "BEHAVIOR_BINDING_MISSING",
        "BEHAVIOR_BINDING_UNBOUND", "BEHAVIOR_BINDING_UNDETERMINED",
        "BASELINE_NOT_REPRODUCED", "BASELINE_REPRODUCTION_UNCLEAR",
        "BASELINE_REGRESSION_FAILED", "BASELINE_NEGATIVE_CONTROL_FAILED",
    }
    if unknown_codes.intersection(codes):
        status = UNKNOWN
    elif codes:
        status = REJECT
    else:
        status = ACCEPT
        codes = ["ACCEPTED"]
        reasons = [_accept_reason(binding, baseline_verification, candidate_verification)]
        next_steps = ["核对下方基线与候选的检查结果后批准；批准会绑定当前补丁、基线与候选内容"]

    evidence = _evidence(
        baseline_tree_hash=baseline_tree_hash,
        candidate_tree_hash=candidate_tree_hash,
        patch_sha256=patch_sha256,
        contract=contract,
        checks=checks,
        limitations=list(limitations),
        forbidden=[],
        binding=binding,
        verifier=verifier_evidence,
        execution_mode=execution_mode,
        isolation=isolation_evidence,
    )
    verdict = Verdict(
        status=status,
        reason_codes=tuple(dict.fromkeys(codes)),
        reasons=tuple(dict.fromkeys(reasons)),
        next_steps=tuple(dict.fromkeys(next_steps)),
        evidence_digest=evidence["evidence_digest"],
        checks=tuple(checks),
        limitations=tuple(limitations),
    )
    return verdict, evidence


def _accept_reason(binding: dict[str, Any], baseline: CheckResult,
                   candidate: CheckResult) -> str:
    where = "、".join(f"{item['file']}:{item['line']}" for item in binding.get("baseline_failure_at") or [])
    basis = {
        "baseline_failure_at_finding_location": "基线失败位置与登记缺陷一致",
        "declared_observation_present": "基线输出出现了你描述的缺陷现象",
        "operator_confirmed": "你已确认该检查复现的是这条 finding",
    }.get(str(binding.get("basis") or ""), "验收检查与登记缺陷已建立对应")
    if binding.get("basis") == "baseline_failure_at_finding_location" and where:
        return f"{basis}（{where}）；基线失败，同一检查在候选上通过，回归与负对照通过"
    return f"{basis}；基线失败，同一检查在候选上通过，回归与负对照通过"

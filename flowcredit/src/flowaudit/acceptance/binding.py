"""Behaviour binding: does the acceptance check observe *this* finding?

A finding id, a file name, a function name, a keyword or a command text can
all be shared by two different defects in the same file. None of them is
enough to say that a verification command exercises the registered defect.

This module derives the correspondence from evidence the runner already has:

* the finding's anchor (file/line/symbol) from the bundle or its POC record;
* where the baseline run of the verification command actually failed
  (traceback frames inside the target tree);
* which symbols the candidate patch changed;
* the observation the maintainer declared and whether the baseline output
  really contains it.

The result is a ``binding`` dict with a status (``BOUND``, ``UNBOUND``,
``UNDETERMINED``), the basis that produced it and concrete next steps. The
runner never turns an ``UNBOUND`` or ``UNDETERMINED`` binding into ACCEPT,
however well the checks passed.
"""

from __future__ import annotations

import ast
import difflib
import re
from pathlib import Path
from typing import Any

from .model import CheckResult

__all__ = [
    "BOUND",
    "UNBOUND",
    "UNDETERMINED",
    "assess_binding",
    "changed_symbols",
    "failure_locations",
    "finding_anchor",
    "symbol_at",
]

BOUND = "BOUND"
UNBOUND = "UNBOUND"
UNDETERMINED = "UNDETERMINED"

_SOURCE_EXT = (
    "py", "js", "jsx", "ts", "tsx", "go", "rs", "java", "rb", "php",
    "c", "cc", "cpp", "h", "hpp", "cs", "kt", "swift", "scala",
)
_FILE_RE = r"[\w./+-]+\.(?:" + "|".join(_SOURCE_EXT) + r")"
_LOCATION_RE = re.compile(rf"(?P<file>{_FILE_RE}):(?P<line>\d+)")
_FRAME_RE = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<symbol>[\w<>]+)')
_PYTEST_RE = re.compile(rf"^(?P<file>{_FILE_RE}):(?P<line>\d+): ", re.M)


def _first_location(container: Any) -> dict[str, Any] | None:
    """Read a structured ``{file|path, line, symbol?}`` location."""
    if not isinstance(container, dict):
        return None
    file = str(container.get("file") or container.get("path") or "").strip()
    try:
        line = int(container.get("line") or 0)
    except (TypeError, ValueError):
        line = 0
    if not file or line <= 0:
        return None
    return {"file": file, "line": line, "symbol": str(container.get("symbol") or "")}


def _evidence_locations(evidence: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in evidence if isinstance(evidence, list) else []:
        if not isinstance(item, dict):
            continue
        found = _first_location(item)
        if found:
            rows.append(found)
        summary = item.get("summary")
        if isinstance(summary, dict) and isinstance(summary.get("value"), list):
            for row in summary["value"]:
                found = _first_location(row)
                if found:
                    rows.append(found)
    return rows


def finding_anchor(finding: dict[str, Any], poc_records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Locate the defect the finding names, or say why it cannot be located."""
    anchor: dict[str, Any] = {"file": "", "line": 0, "symbol": "", "source": "none"}
    found = _first_location(finding.get("location")) if isinstance(finding, dict) else None
    if found:
        anchor.update(found, source="finding.location")
    else:
        for row in _evidence_locations((finding or {}).get("evidence")):
            anchor.update(row, source="finding.evidence")
            break
    if anchor["source"] == "none":
        for record in poc_records or []:
            if not isinstance(record, dict):
                continue
            rows = _first_location(record.get("location"))
            if rows:
                anchor.update(rows, source=f"poc:{record.get('poc_id', '')}".rstrip(":"))
                break
            rows_list = _evidence_locations([record])
            if rows_list:
                anchor.update(rows_list[0], source=f"poc:{record.get('poc_id', '')}".rstrip(":"))
                break
            match = _LOCATION_RE.search(str(record.get("notes") or ""))
            if match:
                anchor.update(
                    {"file": match.group("file"), "line": int(match.group("line"))},
                    source=f"poc-notes:{record.get('poc_id', '')}".rstrip(":"),
                )
                break
    if anchor["source"] == "none":
        return {**anchor, "missing": "finding 没有可用的位置信息（文件与行号）"}
    return anchor


def symbol_at(root: Path, file: str, line: int) -> str:
    """Innermost Python function/class containing ``line`` in ``root/file``."""
    path = Path(root) / str(file or "")
    if not path.is_file() or not str(file).endswith(".py") or line <= 0:
        return ""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return ""
    best: ast.AST | None = None
    best_span = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
            if node.lineno <= line <= end:
                span = end - node.lineno
                if best is None or span < best_span:
                    best, best_span = node, span
    return getattr(best, "name", "") if best is not None else ""


def _relative(file: str, workspace: Path) -> str:
    """Path of a frame relative to the copied target; "" when it is outside."""
    value = str(file or "")
    if not value:
        return ""
    try:
        resolved = Path(value).resolve()
    except OSError:
        resolved = Path(value)
    if resolved.is_absolute():
        try:
            return resolved.relative_to(Path(workspace).resolve()).as_posix()
        except ValueError:
            return ""  # the host-held check or a system library, not the target
    return value.replace("\\", "/").lstrip("./")


def failure_locations(check: CheckResult, workspace: Path) -> list[dict[str, Any]]:
    """Target-tree frames where the check failed (host script frames are dropped)."""
    text = f"{check.stderr_tail or ''}\n{check.stdout_tail or ''}"
    found: list[dict[str, Any]] = []
    for pattern in (_FRAME_RE, _PYTEST_RE):
        for match in pattern.finditer(text):
            relative = _relative(match.group("file"), workspace)
            if not relative:
                continue
            entry = {"file": relative, "line": int(match.group("line")),
                     "symbol": match.groupdict().get("symbol") or ""}
            if entry not in found:
                found.append(entry)
    for entry in found:
        if not entry["symbol"]:
            entry["symbol"] = symbol_at(workspace, entry["file"], entry["line"])
    return found


def _symbols_for_ranges(path: Path, ranges: list[tuple[int, int]]) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return []
    names: list[str] = []
    nodes = [node for node in ast.walk(tree)
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    for start, end in ranges:
        best = None
        best_span = 0
        for node in nodes:
            node_end = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
            if node.lineno <= end and node_end >= start:
                span = node_end - node.lineno
                if best is None or span < best_span:
                    best, best_span = node, span
        if best is not None and best.name not in names:
            names.append(best.name)
    return names


def changed_symbols(baseline_root: Path, candidate_root: Path,
                    paths: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
    """Which symbols (functions/classes) the patch changed, per file."""
    result: list[dict[str, Any]] = []
    for rel in dict.fromkeys(str(item) for item in paths):
        entry: dict[str, Any] = {"file": rel, "symbols": [], "lines": []}
        new_path = Path(candidate_root) / rel
        old_path = Path(baseline_root) / rel
        if new_path.is_file():
            new_lines = new_path.read_text(encoding="utf-8", errors="replace").splitlines()
            old_lines = (old_path.read_text(encoding="utf-8", errors="replace").splitlines()
                         if old_path.is_file() else [])
            matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
            ranges = [(j1 + 1, j2) for tag, _i1, _i2, j1, j2 in matcher.get_opcodes() if tag != "equal"]
            entry["lines"] = [[start, end] for start, end in ranges]
            if rel.endswith(".py"):
                entry["symbols"] = _symbols_for_ranges(new_path, ranges)
        else:
            entry["removed"] = True
        result.append(entry)
    return result


def _describe(anchor: dict[str, Any]) -> str:
    symbol = f" {anchor['symbol']}()" if anchor.get("symbol") else ""
    return f"{anchor['file']}:{anchor['line']}{symbol}"


def _location_hit(anchor: dict[str, Any], observed: list[dict[str, Any]]) -> bool:
    for item in observed:
        if item["file"] != anchor["file"]:
            continue
        if anchor.get("symbol") and item.get("symbol") == anchor["symbol"]:
            return True
        if abs(int(item["line"]) - int(anchor["line"])) <= 3:
            return True
    return False


def assess_binding(
    *,
    finding: dict[str, Any],
    poc_records: list[dict[str, Any]] | None,
    contract,
    baseline_verification: CheckResult,
    workspace: Path,
    candidate_root: Path,
    patch_paths: list[str] | tuple[str, ...],
) -> dict[str, Any]:
    """Decide whether the verification command observes the registered finding."""
    anchor = finding_anchor(finding, poc_records)
    if anchor["file"] and not anchor.get("symbol"):
        anchor["symbol"] = symbol_at(workspace, anchor["file"], int(anchor["line"]))
    observed = failure_locations(baseline_verification, workspace) if baseline_verification.outcome in ("exit_nonzero",) else []
    touches = changed_symbols(workspace, candidate_root, list(patch_paths))
    output = f"{baseline_verification.stdout_tail or ''}\n{baseline_verification.stderr_tail or ''}"
    signal = str(getattr(contract, "baseline_signal", "") or "").strip()
    confirmed = bool(getattr(contract, "behavior_confirmed", False))
    signal_present = bool(signal) and signal in output
    anchor_symbol = str(anchor.get("symbol") or "")
    signal_names_anchor = bool(signal_present and anchor_symbol and anchor_symbol in signal)

    binding: dict[str, Any] = {
        "status": UNDETERMINED,
        "basis": "",
        "anchor": anchor,
        "baseline_failure_at": observed[:6],
        "patch_touches": touches,
        "declared_signal": signal,
        "signal_observed": signal_present,
        "operator_confirmed": confirmed,
        "missing": [],
        "next_steps": [],
    }
    if baseline_verification.outcome not in ("exit_nonzero",):
        binding["status"] = UNDETERMINED
        binding["basis"] = "no_baseline_failure"
        binding["missing"].append("基线没有以可观察的方式失败，无法对照验收命令与登记缺陷")
        return binding

    touched = sorted({name for item in touches for name in item.get("symbols") or []})
    patch_text = "、".join(touched) if touched else "（未识别到函数级改动）"

    if anchor["file"]:
        anchor_text = _describe(anchor)
        if observed and _location_hit(anchor, observed):
            binding["status"] = BOUND
            binding["basis"] = "baseline_failure_at_finding_location"
        elif observed:
            where = "、".join(_describe(item) for item in observed[:3])
            binding["status"] = UNBOUND
            binding["basis"] = "baseline_failure_elsewhere"
            binding["missing"].append(
                f"验收命令在基线上的失败发生在 {where}，而登记的缺陷位于 {anchor_text}；"
                "现有检查验证的不是这条 finding 的行为")
            binding["next_steps"].append(
                f"补一条能触发 {anchor_text} 的检查：让它在基线上失败、在修复后通过，再用它提交候选")
            binding["next_steps"].append(
                f"或者确认 {anchor_text} 不是要验收的位置：先修正审计 finding 的定位，再重新提交")
            if confirmed:
                binding["operator_confirmed_overridden"] = True
                binding["missing"].append("操作员确认不能覆盖基线失败位置与缺陷位置不一致的事实")
            return binding
        # No target frame: the defect is observed by the host-held check (for
        # example a swallowed exception returning a value). Structural
        # corroboration comes next: did the patch modify the anchored defect
        # symbol? That is independent of the operator's sentence.
        if not observed and not signal_present and anchor_symbol \
                and anchor_symbol in touched:
            binding["status"] = BOUND
            binding["basis"] = "patch_touches_anchor"
            binding["next_steps"].append(
                f"候选补丁直接修改了缺陷符号 {anchor_symbol}()，且宿主检查通过；建议补一条基线现象描述以便交叉核对")
            return binding
        if not observed and not signal_present and anchor_symbol \
                and touched and anchor_symbol not in touched:
            binding["status"] = UNDETERMINED
            binding["basis"] = "patch_outside_anchor_without_observation"
            binding["missing"].append(
                f"候选补丁改动的是 {patch_text}，没有触及缺陷符号 {anchor_symbol}()；"
                "宿主检查也没有落在该位置，无法确认修复的是这条 finding")
            binding["next_steps"].append(
                f"补一条能观察 {anchor_symbol}() 行为的可信检查，或说明补丁为何在别的符号上修复此缺陷")
            return binding
        if signal_present and (signal_names_anchor or not anchor_symbol):
            binding["status"] = BOUND
            binding["basis"] = "declared_observation_present"
            binding["declared_only"] = True
        elif signal and not signal_present:
            binding["status"] = UNDETERMINED
            binding["basis"] = "declared_observation_absent"
            binding["missing"].append(
                f"你描述的基线现象“{signal}”没有出现在基线输出中；请按基线实际打印的内容改写")
            binding["next_steps"].append("查看基线检查的输出尾部，把其中能标识该缺陷的一句原文填入“基线应观察到的现象”")
        elif signal_present and anchor_symbol and not signal_names_anchor:
            binding["status"] = UNDETERMINED
            binding["basis"] = "declared_observation_names_other_symbol"
            binding["missing"].append(
                f"基线现象“{signal}”没有提到登记位置 {anchor_text}；现有证据不能说明该检查复现的是这条 finding")
            binding["next_steps"].append(f"补一条观察 {anchor_text} 行为的检查，并在基线上确认它会失败")
        elif confirmed:
            binding["status"] = BOUND
            binding["basis"] = "operator_confirmed"
            binding["declared_only"] = True
            binding["confirmation_only"] = True
            binding["next_steps"].append("本次依据操作员确认建立对应关系；建议补充基线现象描述以便下次自动核对")
        else:
            binding["status"] = UNDETERMINED
            binding["basis"] = "anchor_without_evidence"
            binding["missing"].append(
                f"基线失败没有落在 {anchor_text}，也没有可对照的基线现象描述或操作员确认")
            binding["next_steps"].append(
                f"在“基线应观察到的现象”里写下基线实际打印的、能标识 {anchor_text} 行为的一句话（须包含 {anchor_symbol or '该位置'}），"
                "或勾选“我确认该检查复现的就是这条 finding”")
    else:
        binding["missing"].append(anchor.get("missing") or "finding 没有可用的位置信息")
        if signal_present and anchor.get("symbol"):
            # The signal names a symbol: that is structural corroboration.
            binding["status"] = BOUND
            binding["basis"] = "declared_observation_names_symbol"
            binding["next_steps"].append("基线现象命中了缺陷符号；建议补源码定位以进一步收敛")
        elif signal_present:
            binding["status"] = BOUND
            binding["basis"] = "declared_observation_present"
            binding["declared_only"] = True
            binding["next_steps"].append("finding 缺少位置信息，本次仅凭基线现象描述建立对应关系；建议重新审计以取得定位")
        elif confirmed:
            binding["status"] = BOUND
            binding["basis"] = "operator_confirmed"
            binding["declared_only"] = True
            binding["confirmation_only"] = True
            binding["next_steps"].append("finding 缺少位置信息，本次依据操作员确认建立对应关系")
        else:
            binding["status"] = UNDETERMINED
            binding["basis"] = "anchor_unknown"
            binding["next_steps"].append(
                "在“基线应观察到的现象”里写下基线实际打印的、能标识该缺陷的一句话，"
                "或勾选“我确认该检查复现的就是这条 finding”")

    if binding["status"] == BOUND and anchor.get("symbol") and touched and anchor["symbol"] not in touched:
        binding["patch_outside_anchor"] = True
        binding["note"] = (
            f"候选补丁改动了 {patch_text}，没有直接改动登记位置 {_describe(anchor)}；"
            "行为检查通过即可，但请确认修复的是根因而非调用方")
    return binding

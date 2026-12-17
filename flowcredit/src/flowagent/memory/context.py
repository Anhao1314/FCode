"""Working memory: the observation summary the model is allowed to see.

Two design choices are worth defending in an interview.

**It is derived, not stored.** The context is rebuilt from the observation log
every round rather than mutated in place. A model that could mutate memory could
rewrite history; a derived view cannot drift from the record.

**It is compressed, not raw.** Each observation is reduced to the fields a
decision actually needs. Passing full tool output forward is how a context window
fills with text nobody reads — and it also makes the next action depend on
phrasing rather than on facts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import bisect
import hashlib
from typing import Any, Callable

from ..core.contracts import AgentError
from ..core.hashing import canonical_json
# Observation / SourceTrust / summary policy now live in core; memory only
# depends on core, never on the capability layer.
from ..core.observation import Observation, SourceTrust, VALID_SUMMARY_POLICIES

__all__ = [
    "DEFAULT_INSTRUCTION", "DEFAULT_SUMMARY_MAX_DEPTH", "DEFAULT_SUMMARY_HEAD",
    "DEFAULT_SUMMARY_TAIL", "RAW_MAX_CHARS", "OBSERVATION_ARGUMENTS_MAX_CHARS",
    "ObservationRecord", "SourceTrust", "WorkingMemory", "default_summarize",
    "detailed_summarize", "raw_summarize", "summarize_observation_arguments",
    "summarizer_for",
]

# ---- P0-1 压缩常量(集中定义,不散落) -------------------------------------
#: 嵌套展开的最大深度:超过该层的 dict 折叠为键名列表。
DEFAULT_SUMMARY_MAX_DEPTH = 2
#: 长字符串保留头/尾的字符数;总长 ≤ HEAD+TAIL 时不截断。
DEFAULT_SUMMARY_HEAD = 200
DEFAULT_SUMMARY_TAIL = 200
#: "raw" 策略的单条截断上限:不做结构化压缩,只防失控。
RAW_MAX_CHARS = 4_000

#: 观测参数投影:参数是工具调用的输入证据,不是模型输出。小参数原样保留;
#: 超过该字符数(规范化 JSON 计)时按字段保留头尾与哈希,避免一次超长
#: write_file/edit_file 让整个观测行压过上下文预算,导致同轮所有观测被折叠。
OBSERVATION_ARGUMENTS_MAX_CHARS = 1_200
OBSERVATION_ARGUMENT_STRING_HEAD = 160
OBSERVATION_ARGUMENT_STRING_TAIL = 120
OBSERVATION_ARGUMENT_MAX_KEYS = 24
OBSERVATION_ARGUMENT_MAX_ITEMS = 12
OBSERVATION_ARGUMENT_MAX_DEPTH = 4
OBSERVATION_ARGUMENT_FALLBACK_MAX_CHARS = 4_000

#: The kernel's default protocol wording. Read-only by construction, which is
#: exactly what the finance reference workload is: the frozen v10 prompt was
#: built against this string, so it is a constant, not a suggestion. A domain
#: whose work is to *write* supplies its own wording instead — a real model
#: obeys what it is told, and a read-only instruction makes it refuse the very
#: steps its plan requires (observed on a real run).
DEFAULT_INSTRUCTION = (
    "Propose exactly one read-only action. You cannot execute it, "
    "cannot mark the task complete, and cannot pass a financial value. "
    "The runtime decides when the evidence is sufficient."
)


def _short_argument_value(value: Any, limit: int = 24) -> str:
    """Bounded scalar preview for index rows without materialising big values."""
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, dict):
        keys = list(value)[:4]
        return "{" + ",".join(str(key) for key in keys) + "}"[:limit]
    if isinstance(value, (list, tuple)):
        return f"[{len(value)} items]"[:limit]
    return str(value)[:limit]


def _arguments_head(arguments: dict[str, Any], limit: int = 80) -> str:
    if not isinstance(arguments, dict):
        return _short_argument_value(arguments, limit)
    flat = " ".join(
        f"{key}={_short_argument_value(value)}" for key, value in arguments.items()
    )
    return flat[:limit]


def _argument_digest(value: Any) -> tuple[int, str]:
    text = canonical_json(value)
    return len(text), hashlib.sha256(text.encode("utf-8")).hexdigest()


def _project_argument_value(value: Any, depth: int = 0) -> Any:
    """Project one argument value into a bounded, hash-linked preview.

    Small values are returned unchanged. Long strings keep a head/tail plus
    length and SHA-256 of the exact original string; oversized containers keep
    a bounded prefix/suffix and a hash of the exact original container.
    """
    if isinstance(value, str):
        if len(value) <= (OBSERVATION_ARGUMENT_STRING_HEAD
                          + OBSERVATION_ARGUMENT_STRING_TAIL):
            return value
        return {
            "truncated": True,
            "chars": len(value),
            "head": value[:OBSERVATION_ARGUMENT_STRING_HEAD],
            "tail": value[-OBSERVATION_ARGUMENT_STRING_TAIL:],
            "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
        }
    if isinstance(value, dict):
        if depth >= OBSERVATION_ARGUMENT_MAX_DEPTH:
            chars, digest = _argument_digest(value)
            return {
                "truncated": True,
                "chars": chars,
                "keys": [str(key) for key in list(value)[:12]],
                "key_count": len(value),
                "sha256": digest,
            }
        items = list(value.items())
        projected: dict[str, Any] = {
            str(key): _project_argument_value(item, depth + 1)
            for key, item in items[:OBSERVATION_ARGUMENT_MAX_KEYS]
        }
        if len(items) > OBSERVATION_ARGUMENT_MAX_KEYS:
            projected["__omitted_keys__"] = len(items) - OBSERVATION_ARGUMENT_MAX_KEYS
        return projected
    if isinstance(value, (list, tuple)):
        if len(value) > OBSERVATION_ARGUMENT_MAX_ITEMS:
            chars, digest = _argument_digest(value)
            return {
                "truncated": True,
                "chars": chars,
                "count": len(value),
                "head": [
                    _project_argument_value(item, depth + 1)
                    for item in value[:6]
                ],
                "tail": [
                    _project_argument_value(item, depth + 1)
                    for item in value[-3:]
                ],
                "sha256": digest,
            }
        return [_project_argument_value(item, depth + 1) for item in value]
    return value


def summarize_observation_arguments(
    arguments: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(prompt_arguments, evidence_metadata)`` for an observation row.

    The durable record and chain event keep the full arguments. When the
    projection is lossy, the row carries ``arguments_truncated``,
    ``arguments_chars`` and ``arguments_sha256`` so the model and later
    recovery/recall can tell the preview is not the whole evidence and can
    point at the original argument payload. Arguments at or below the cap are
    returned byte-identical with empty metadata.
    """
    chars, digest = _argument_digest(arguments)
    if chars <= OBSERVATION_ARGUMENTS_MAX_CHARS:
        return arguments, {}
    metadata = {
        "arguments_truncated": True,
        "arguments_chars": chars,
        "arguments_sha256": digest,
    }
    if isinstance(arguments, dict):
        projected: Any = {
            str(key): _project_argument_value(value)
            for key, value in list(arguments.items())[:OBSERVATION_ARGUMENT_MAX_KEYS]
        }
        if len(arguments) > OBSERVATION_ARGUMENT_MAX_KEYS:
            projected["__omitted_keys__"] = (
                len(arguments) - OBSERVATION_ARGUMENT_MAX_KEYS
            )
        if len(canonical_json(projected)) <= OBSERVATION_ARGUMENT_FALLBACK_MAX_CHARS:
            return projected, metadata
    original = canonical_json(arguments)
    fallback = {
        "truncated": True,
        "chars": chars,
        "head": original[:1_600],
        "tail": original[-800:],
        "sha256": digest,
    }
    return fallback, metadata


def _clip(value: str) -> str:
    """长字符串的头尾保留规则(P0-1):≤400 原样;否则头 200 + 标记 + 尾 200。"""
    if len(value) <= DEFAULT_SUMMARY_HEAD + DEFAULT_SUMMARY_TAIL:
        return value
    omitted = len(value) - DEFAULT_SUMMARY_HEAD - DEFAULT_SUMMARY_TAIL
    return (value[:DEFAULT_SUMMARY_HEAD]
            + f"...[truncated {omitted} chars]..."
            + value[-DEFAULT_SUMMARY_TAIL:])


#: Cache-friendly ordering for non-frozen general contexts. The provider sees
#: stable contract/tool fields first, append-only observations next, and
#: per-round bookkeeping last. Finance contexts never take this path.
_CACHE_CONTEXT_ORDER = (
    "prompt_profile",
    "instruction",
    "tools",
    "objective",
    "handoff",
    "conversation",
    "prior_cases",
    "observations",
    "observation_index",
    "plan",
    "state",
    "goal_status",
    "goal_feedback",
    "operator_messages",
    "rejected_proposals",
    "verification_failures",
    "budget",
    "round",
    "intent",
)


def _cache_ordered_context(context: dict[str, Any]) -> dict[str, Any]:
    """Reorder a general context without changing its JSON content."""
    ordered: dict[str, Any] = {}
    for key in _CACHE_CONTEXT_ORDER:
        if key in context:
            ordered[key] = context[key]
    for key, value in context.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def _compact(value: Any, depth: int) -> Any:
    """P0-1 的结构化压缩:深度内保留一层键值/列表首项,超出折叠为键名/计数。"""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        return _clip(value)
    if depth <= 0:
        if isinstance(value, list):
            return {"count": len(value)}
        if isinstance(value, dict):
            return {"keys": sorted(value)[:8]}
        return str(value)[:120]
    if isinstance(value, list):
        if len(value) <= 3:
            return [_compact(item, DEFAULT_SUMMARY_MAX_DEPTH) for item in value]
        first = _compact(value[0], DEFAULT_SUMMARY_MAX_DEPTH)
        return [first, {"count": len(value)}]
    if isinstance(value, dict):
        return {key: _compact(item, depth - 1) for key, item in value.items()}
    return str(value)[:120]


def default_summarize(result: dict[str, Any]) -> dict[str, Any]:
    """Shape-based fallback — **byte-frozen legacy behavior**(见下)。

    冻结原因:finance 参考负载的观测经此函数压缩,SFT 金色哈希与
    test_sft_export 的字节保真测试钉住了它的输出。改进版压缩见
    :func:`detailed_summarize`(策略 "detailed");两个"默认"的关系:
    "default" = 向后兼容的旧形状压缩,"detailed" = P0-1 的修复,
    由新工具/审计域显式选用。

    原始行为(保持不变):Scalars survive whole (long strings as head +
    true length); lists become a count plus a peek at the first scalar
    item; nested objects become their sorted key list.
    """
    out: dict[str, Any] = {}
    for key, value in result.items():
        if value is None or isinstance(value, (str, int, float, bool)):
            if isinstance(value, str) and len(value) > 240:
                out[key] = {"head": value[:240], "chars": len(value)}
            else:
                out[key] = value
        elif isinstance(value, list):
            scalars = [item for item in value if isinstance(item, (str, int, float, bool))]
            entry: dict[str, Any] = {"count": len(value)}
            if scalars:
                first = scalars[0]
                entry["first"] = first[:240] if isinstance(first, str) else first
            out[key] = entry
        elif isinstance(value, dict):
            out[key] = {"keys": sorted(value)[:8]}
        else:
            out[key] = str(value)[:120]
    return out


def detailed_summarize(result: dict[str, Any]) -> dict[str, Any]:
    """P0-1 改进版压缩(策略 "detailed"),修复"模型失明"。

    与旧 default 的差异:列表首项全量(深度内)、其余项保留计数;短列表
    (≤3)全部保留;嵌套 dict 保留一层键值;长字符串头尾保留并带显式
    截断标记。深度与预算常量集中在本模块头部。
    """
    return {key: _compact(value, DEFAULT_SUMMARY_MAX_DEPTH)
            for key, value in result.items()}


def _raw_bound(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        if len(value) > RAW_MAX_CHARS:
            return {"head": value[:RAW_MAX_CHARS], "chars": len(value)}
        return value
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, dict):
        if depth >= 4:
            return {"keys": [str(key)[:120] for key in list(value)[:8]]}
        items = list(value.items())
        out = {str(key)[:120]: _raw_bound(child, depth + 1) for key, child in items[:60]}
        if len(items) > 60:
            out["…"] = f"+{len(items)-60} keys omitted"
        return out
    if isinstance(value, (list, tuple)):
        if depth >= 4:
            return {"count": len(value)}
        items = [_raw_bound(child, depth + 1) for child in list(value)[:60]]
        if len(value) > 60:
            items.append(f"…[+{len(value)-60} items]")
        return items
    return str(value)[:RAW_MAX_CHARS]


def raw_summarize(result: dict[str, Any]) -> dict[str, Any]:
    """"raw" 策略:不做结构化压缩,但递归限制任何嵌套字符串/列表。"""
    return {str(key)[:120]: _raw_bound(value) for key, value in result.items()}


def summarizer_for(spec) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """P0-1 策略分发:按 ToolSpec.summary_policy 返回压缩函数。

    duck-typed(不 import ToolSpec,避免 tools↔memory 反向耦合);
    未知策略 fail-closed。优先级:**已提供 summarize 实现 → 用实现**
    (向后兼容,finance 字节冻结依赖此条);显式策略覆盖实现
    ("raw"/"detailed" 压过自定义实现是有意的——作者改了主意)。
    """
    policy = getattr(spec, "summary_policy", "default")
    impl = getattr(spec, "summarize", None)
    if policy == "custom":
        if impl is None:
            raise AgentError(
                "TOOL_SUMMARY_POLICY_INVALID",
                f"{spec.name!r} declares summary_policy='custom' "
                "but provides no summarize implementation",
            )
        return impl
    if policy == "raw":
        return raw_summarize
    if policy == "detailed":
        return detailed_summarize
    if policy == "default":
        return impl if impl is not None else default_summarize
    raise AgentError(
        "TOOL_SUMMARY_POLICY_INVALID",
        f"{spec.name!r} has unknown summary_policy {policy!r}",
    )


@dataclass(frozen=True)
class PinPolicy:
    """P0-3 pin 集:pinned 观测在全量级保留,永不降为索引行。

    三个集合按"或"生效;event_kinds 由 loop 在构造观测行时传入事件类型
    (restore 重放时为链上事件类型)。全部结构化声明,不做模型判断。
    """

    tool_names: frozenset[str] = frozenset()
    event_kinds: frozenset[str] = frozenset()
    observation_ids: frozenset[str] = frozenset()

    def should_pin(self, record: "ObservationRecord",
                   event_kind: str | None = None) -> bool:
        if record.tool in self.tool_names:
            return True
        if event_kind is not None and event_kind in self.event_kinds:
            return True
        if record.result_hash and record.result_hash in self.observation_ids:
            return True
        return False


@dataclass(frozen=True)
class ObservationRecord:
    """One compressed observation, kept for the whole task."""

    round: int
    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    result_hash: str
    #: P0-2 来源可信度。旧事件缺该字段时按 EXTERNAL_UNTRUSTED 读取
    #: (fail-closed:不声明即不可信),旧链校验不受影响。
    source_trust: SourceTrust = SourceTrust.EXTERNAL_UNTRUSTED
    #: P0-3 该观测来源事件的类型(restore 重放时由 loop 传入)——
    #: PinPolicy.event_kinds 的匹配依据;增量字段,缺省 None。
    event_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "round": self.round,
            "tool": self.tool,
            "arguments": self.arguments,
            "result": self.result,
            "result_hash": self.result_hash,
            "trust": self.source_trust.value,
        }


@dataclass
class WorkingMemory:
    """Accumulates observations and derives the next context."""

    objective: str
    tool_catalog: list[dict[str, Any]]
    records: list[ObservationRecord] = field(default_factory=list)
    #: Frozen at delegation time and recorded in the chain. Re-ranking on every
    #: round would make the prompt depend on wall-clock time and on cases
    #: created by the run itself.
    prior_cases: list[dict[str, Any]] = field(default_factory=list)
    #: Per-tool compressors declared on their ToolSpecs (memory does not know
    #: tool names). Tools without one use :func:`default_summarize`.
    summarizers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = field(
        default_factory=dict
    )
    #: The domain's "what has been established so far" view. Registered on the
    #: DomainModule; without one a neutral fallback keeps the context honest.
    state_fn: Callable[[Any], dict[str, Any]] | None = None
    #: Character budget for the inlined compressed observations. Older rounds
    #: fold into ``observation_index`` rows — prompt-level forgetting while the
    #: store keeps everything (auditability is store-level, not prompt-level).
    observation_budget: int = 24_000
    #: Highest round folded into the index so far; the loop turns a fresh fold
    #: into a ``context_compacted`` chain event and clears the pending marker.
    folded_through: int = 0
    pending_compaction: dict[str, Any] | None = None
    #: P0-3 pin 集:pinned 观测保持全量且永不降为索引行。None = 无 pin
    #(语义与改动前等价:全部观测按非 pinned 处理)。
    pin_policy: "PinPolicy | None" = None
    #: P0-3 pinned 全量自身超预算时置位;loop 落 context_pin_overflow
    #: 事件(fail-open 仅限此情形:证据完整性优先于预算)。
    pending_pin_overflow: dict[str, Any] | None = None
    #: P1-1 增量 summary 缓存(SummaryCache|None)。None = 不缓存(默认,
    #: 语义与改动前完全一致)。缓存异常一律 fail-open 回退实时 summarize。
    summary_cache: Any = None
    #: P1-2 行构造增量化的已准备产物:每条记录只构造一次行(含全量行、
    #: 摘要行、索引行与字符数),以及 pinned/非 pinned 的累计量与前缀和。
    _prepared: list[dict[str, Any]] = field(default_factory=list)
    _pinned_rows: list[dict[str, Any]] = field(default_factory=list)
    _np_rows: list[dict[str, Any]] = field(default_factory=list)
    _np_prefix: list[int] = field(default_factory=list)
    _pinned_chars: int = 0
    _np_chars: int = 0
    _prepared_signature: Any = None
    #: P1-2 加固:每次 record() 追加后递增,用于签名暴露“记录列表发生过变更”。
    _records_version: int = 0
    #: P1-2 G:进程内 dict 介质(五元组 key 与 SQLite 版一致;无 TTL/LRU)。
    #: 生命周期依赖每任务新建 WorkingMemory;若未来引入跨任务复用,必须在
    #: 任务边界调用 _memo.clear() 或加条目上限,否则会跨任务累积。
    _memo: dict[tuple[str, str, str, str, int], dict[str, Any]] = field(
        default_factory=dict)
    #: P1-1 缓存指纹来源:tool → (summary_policy, summary_version)。由 loop
    #: 从 ToolSpec 装配;缺失时按 ("default", 1) 计(仍稳定)。
    summarizer_config: dict[str, tuple[str, int]] = field(default_factory=dict)
    #: The conversation a delegation was handed off from (chat → work bridge).
    #: Operator input, frozen in the task binding, sanitised by the console
    #: (role/text pairs, capped) — carried so temporal/place references in the
    #: objective ("周三", "当天", "到了后") resolve against what was actually
    #: said. Absent for direct delegations; the key then never appears in the
    #: context, so the finance v10 prompt bytes are untouched.
    conversation: list[dict[str, Any]] | None = None
    #: Mid-run operator notes ("顺便查一下 B"), refreshed from the chain by the
    #: loop once per round. Emitted only when non-empty, so a run without notes
    #: keeps byte-identical prompts — the finance v10 gate depends on that.
    operator_messages: list[dict[str, Any]] | None = None
    #: What this domain's planner is told each round. ``None`` keeps the
    #: read-only kernel wording (the v10 prompt was frozen against it); a
    #: domain that writes files or runs commands says so instead.
    instruction: str | None = None
    #: Which system-prompt profile this run is bound by (see
    #: :mod:`flowagent.providers.prompt`). ``None`` emits no key at all, so the
    #: contexts of a domain that did not select a profile are byte-identical to
    #: the ones the SFT golden hash was computed over. Only a domain whose
    #: behaviour contract differs from the default names one here.
    prompt_profile: str | None = None
    #: Proposals the gate refused for their *shape* (an argument that does not
    #: fit the tool's schema), with the error that refused them. Written by the
    #: loop so the next proposal can be corrected instead of the run ending —
    #: emitted only when non-empty, so runs that never hit one keep their bytes.
    rejected_proposals: list[dict[str, Any]] | None = None
    #: Host verification runs that failed, with the chain's own command result:
    #: exit code and a bounded output tail. Written by the loop's repair path so
    #: the model fixes the cause instead of the run dying on the first failed
    #: check — emitted only when non-empty, same byte-stability rule as above.
    verification_failures: list[dict[str, Any]] | None = None
    #: Host goal-gate feedback from earlier rounds: which user-requested
    #: deliverables are still missing and which intermediate artifacts exist.
    goal_feedback: list[dict[str, Any]] | None = None
    handoff: dict[str, Any] | None = None

    def record(self, round_no: int, observation: Observation,
               source_trust: "SourceTrust | None" = None,
               event_kind: str | None = None) -> ObservationRecord:
        """Append one observation and bump the records version.

        ``arguments``/``result`` 是顶层 dict 浅拷贝(dict(...));嵌套对象在
        记录后不得原地修改。需要修改时请先深拷贝,否则已缓存的行产物不会
        感知变化。
        """
        record = ObservationRecord(
            round=round_no,
            tool=observation.tool,
            arguments=dict(observation.arguments),
            result=dict(observation.result),
            result_hash=observation.result_hash,
            source_trust=source_trust or SourceTrust.EXTERNAL_UNTRUSTED,
            event_kind=event_kind,
        )
        self.records.append(record)
        self._records_version += 1
        return record

    # ------------------------------------------------------------------- state

    def state(self) -> dict[str, Any]:
        """The domain's derived state; neutral fallback without a state_fn."""
        if self.state_fn is not None:
            return self.state_fn(self.records)
        return {
            "rounds_recorded": len(self.records),
            "tools_used": sorted({record.tool for record in self.records}),
        }

    # ----------------------------------------------------------------- context

    def last_evidence(self) -> dict[str, Any] | None:
        """One compressed card for the policy packet, not the whole history."""
        if not self.records:
            return None
        record = self.records[-1]
        return {
            "round": record.round,
            "tool": record.tool,
            "arguments": dict(record.arguments),
            "summary": self._summarise(record),
        }

    # ------------------------------------------------------- policy-head views

    def observation_stats(self) -> dict[str, Any]:
        """Read-only observation-budget snapshot for the policy head."""
        self._prepare_rows()
        return {
            "records": len(self.records),
            "observation_chars": self._pinned_chars + self._np_chars,
            "budget_chars": self.observation_budget,
            "folded_through": self.folded_through,
            "pinned": len(self._pinned_rows),
            "non_pinned": len(self._np_rows),
        }

    def budget_pressure(self) -> float:
        """Fraction of the observation budget currently in use."""
        stats = self.observation_stats()
        return stats["observation_chars"] / max(1, int(stats["budget_chars"]))

    def policy_rows(self, limit: int = 40) -> list[dict[str, Any]]:
        """Compact observation rows for the memory policy head.

        These carry the same compressed view the main prompt already shows —
        never raw tool output. The id is the same 12-char prefix the index rows
        use, so a decision maps back without a second identifier space.
        """
        if limit <= 0 or not self.records:
            return []
        self._prepare_rows()
        rows: list[dict[str, Any]] = []
        for record in self.records[-limit:]:
            rows.append({
                "id": record.result_hash[:12],
                "round": record.round,
                "tool": record.tool,
                "arguments_head": _arguments_head(record.arguments),
                "summary_head": canonical_json(
                    self._summarise(record))[:240],
            })
        return rows

    def heuristic_intents(self) -> dict[str, str]:
        """What the deterministic fold would do with each observation *now*.

        ``pinned`` = full row, ``inline`` = summary row, ``folded`` = index
        row. This mirrors :meth:`build`'s boundary arithmetic without mutating
        the compaction cursors, so shadow comparison is read-only and calling
        it can never change a prompt.
        """
        self._prepare_rows()
        intents: dict[str, str] = {}
        if self._pinned_chars > self.observation_budget:
            # build() fail-opens here: every record stays inline.
            for entry in self._prepared:
                intents[entry["index_row"]["result_hash"]] = (
                    "pinned" if entry["pinned"] else "inline")
            return intents
        folded = 0
        if self._np_rows:
            budget_left = self.observation_budget - self._pinned_chars
            used = self._np_chars
            if used > budget_left:
                threshold = used - budget_left
                folded = bisect.bisect_left(self._np_prefix, threshold) + 1
                folded = min(folded, len(self._np_rows))
        np_index = 0
        for entry in self._prepared:
            obs_id = entry["index_row"]["result_hash"]
            if entry["pinned"]:
                intents[obs_id] = "pinned"
            else:
                intents[obs_id] = "folded" if np_index < folded else "inline"
                np_index += 1
        return intents

    def build(
        self,
        round_no: int,
        budget_snapshot: dict[str, Any],
        plan: Any | None = None,
    ) -> dict[str, Any]:
        """Return the context object handed to the provider this round.

        ``plan`` is the open-todo view, not the whole plan: the model needs to
        know what is left, not the history of how it got there.

        P0-3 三级折叠(替代原纯 FIFO 单档折叠):

        - 第 1 级(全量):pinned 观测保持全量(仅受 RAW_MAX_CHARS 单条
          上限保护)——证据完整性优先于预算;
        - 第 2 级(摘要):非 pinned 观测呈 summarize 产物(策略分发见
          summarizer_for);超预算时最老的非 pinned 摘要先降为索引行;
        - 第 3 级(索引行):仅当第 2 级后仍超预算才发生,pinned 永不降入。

        若只剩 pinned 全量仍超预算:不报错、不丢 pinned,记
        ``pending_pin_overflow``(loop 落 context_pin_overflow 事件)——
        fail-open 仅限此情形,理由:证据完整性优先于预算。

        无 pin_policy 时语义与改动前等价:全部观测按非 pinned 处理,
        索引行内容一致(round/tool/arguments_head/result_hash)。

        观测参数投影:durable 记录与链事件保留完整 arguments;进入 prompt 的
        全量/摘要行在参数超过 OBSERVATION_ARGUMENTS_MAX_CHARS 时只保留有界
        头尾与 arguments_chars/arguments_sha256,小参数原样不变。折叠可以把
        全部非 pinned 观测（甚至全部观测）降为索引行:此时 inline 为空，
        pending_compaction.inlined_from_round 记为 None，绝不访问 inline[-1]。
        """
        # P0-2:trust 字段只在选择了非默认 profile 的上下文中输出——
        # finance 参考负载的字节冻结(SFT 金色哈希)依赖缺省键的缺席语义;
        # 审计域(general 及后续 audit profile)则强制携带来源可信度。
        include_trust = self.prompt_profile is not None
        self._prepare_rows()
        pinned_rows = self._pinned_rows
        np_rows = self._np_rows
        inline: list[dict[str, Any]] = []
        index_rows: list[dict[str, Any]] = []

        pinned_chars = self._pinned_chars
        if pinned_chars > self.observation_budget:
            # fail-open(仅限此情形):证据完整性优先于预算。
            self.pending_pin_overflow = {
                "pinned_count": len(pinned_rows),
                "pinned_chars": pinned_chars,
                "budget": self.observation_budget,
            }
            inline = pinned_rows + np_rows
        else:
            budget_left = self.observation_budget - pinned_chars
            used = self._np_chars
            if used <= budget_left or not np_rows:
                inline = pinned_rows + np_rows
            else:
                # 第 3 级:最老的非 pinned 摘要先降为索引行,直到预算内。
                # 与全量重建算法逐字节等价:keep_from = 最小的 k≥1 使
                # 后缀和 ≤ budget_left(等价于旧循环的首次下穿)。
                threshold = used - budget_left
                keep_from = bisect.bisect_left(self._np_prefix, threshold) + 1
                keep_from = max(0, min(keep_from, len(np_rows)))
                inline_non_pinned = np_rows[keep_from:]
                inline = pinned_rows + inline_non_pinned
                index_rows = [entry["index_row"]
                              for entry in self._prepared if not entry["pinned"]][:keep_from]
                if index_rows:
                    last_folded = index_rows[-1]["round"]
                    if last_folded > self.folded_through:
                        # All non-pinned observations can be folded (no inline
                        # summary rows, and possibly no pinned rows either).
                        # Never dereference inline[-1] here: record the honest
                        # first still-inline non-pinned round, or None when the
                        # index covers every non-pinned observation.
                        first_inline = (
                            inline_non_pinned[0].get("round")
                            if inline_non_pinned else None
                        )
                        self.pending_compaction = {
                            "from_round": index_rows[0]["round"],
                            "through_round": last_folded,
                            "inlined_from_round": first_inline,
                            "folded_count": len(index_rows),
                            "pinned_count": len(pinned_rows),
                            "levels": {"full": len(pinned_rows),
                                       "summary": len(inline_non_pinned),
                                       "index": len(index_rows)},
                        }
                        self.folded_through = last_folded

        context = {
            "objective": self.objective,
            "round": round_no,
            "tools": self.tool_catalog,
            "plan": plan.to_context() if plan is not None else [],
            "state": self.state(),
            "observations": inline,
            "budget": budget_snapshot,
            "instruction": self.instruction or DEFAULT_INSTRUCTION,
        }
        if self.prompt_profile:
            # Emitted only when a domain selected one. See the field docstring:
            # the absent key is what keeps every finance context — and the SFT
            # golden hash computed over them — unchanged.
            context["prompt_profile"] = self.prompt_profile
        if index_rows:
            context["observation_index"] = index_rows
        if self.handoff:
            context["handoff"] = dict(self.handoff)
        if self.conversation:
            context["conversation"] = [
                {"role": item.get("role"), "text": item.get("text")}
                for item in self.conversation
                if item.get("role") in ("user", "assistant") and item.get("text")
            ]
        notes = [
            {
                "round": int(item.get("round") or 0),
                "text": str(item.get("text") or "")[:600],
                **({"steered": True} if item.get("steered") else {}),
                **({"omitted_before": item["omitted_before"]} if item.get("omitted_before") else {}),
            }
            for item in (self.operator_messages or [])
            if str(item.get("text") or "").strip()
        ]
        if notes:
            context["operator_messages"] = notes
        if self.rejected_proposals:
            context["rejected_proposals"] = [
                {
                    "tool": str(item.get("tool") or ""),
                    "code": str(item.get("code") or ""),
                    "message": str(item.get("message") or "")[:300],
                }
                for item in self.rejected_proposals[-3:]
            ]
        if self.verification_failures:
            # The host's own verification run failed. The command, the exit
            # code and a bounded output tail are the model's diagnosis input;
            # everything is a plain string or integer — chain-safe if a packet
            # hash ever covers it.
            context["verification_failures"] = [
                {
                    "round": int(item.get("round") or 0),
                    "code": str(item.get("code") or "")[:100],
                    "command": str(item.get("command") or "")[:200],
                    "exit_code": item.get("exit_code"),
                    "output": str(item.get("output") or "")[-600:],
                    "output_truncated": bool(item.get("output_truncated")),
                    "message": str(item.get("message") or "")[:200],
                }
                for item in self.verification_failures[-2:]
            ]
        if self.goal_feedback:
            context["goal_feedback"] = [
                {
                    "round": int(item.get("round") or 0),
                    "code": str(item.get("code") or "")[:100],
                    "message": str(item.get("message") or "")[:300],
                    "missing": [
                        {
                            "id": str(entry.get("id") or "")[:80],
                            "kind": str(entry.get("kind") or "")[:40],
                            "label": str(entry.get("label") or "")[:80],
                            "path": str(entry.get("path") or "")[:160],
                            "status": str(entry.get("status") or "")[:40],
                            "message": str(entry.get("message") or "")[:200],
                        }
                        for entry in (item.get("missing") or [])[:8]
                        if isinstance(entry, dict)
                    ],
                    "artifacts": [
                        {
                            "path": str(entry.get("path") or "")[:160],
                            "kind": str(entry.get("kind") or "")[:40],
                            "bytes": int(entry.get("bytes") or 0),
                        }
                        for entry in (item.get("artifacts") or [])[:8]
                        if isinstance(entry, dict)
                    ],
                }
                for item in self.goal_feedback[-2:]
            ]
        if self.prior_cases:
            context["prior_cases"] = [
                {
                    "run_id": hit.get("run_id"),
                    "objective": hit.get("objective"),
                    "outcome": hit.get("outcome"),
                    "summary": hit.get("summary"),
                    "chain_head": hit.get("chain_head"),
                    "score_bp": hit.get("score_bp"),
                }
                for hit in self.prior_cases[:3]
            ]
        if self.prompt_profile:
            # Non-frozen general profiles render with insertion order so the
            # provider sees stable contract/tool fields before per-round
            # bookkeeping. Finance contexts keep legacy insertion and canonical
            # sorted rendering to protect the SFT golden hash.
            return _cache_ordered_context(context)
        return context

    def _prepare_rows(self) -> None:
        """P1-2:只为新增观测构造一次行;历史行永不重建。

        每记录一次:全量行、摘要行、索引行、字符数;并增量维护 pinned/
        非 pinned 的累计字符与前缀和(折叠游标据此二分,不再每轮全量
        求和)。行产物不可变;游标只前进。pin 策略/summarizer 配置/profile
        若被替换(理论上不该发生),按签名重建全部产物(fail-safe)。
        """
        signature = (
            id(self.pin_policy),                           # PinPolicy: frozen dataclass
            tuple(sorted(self.summarizer_config.items())),  # 内容而非对象 id
            self.prompt_profile,
            self._records_version,
        )
        previous = self._prepared_signature
        # records_version 每次追加都会变化。若让“签名变化”直接清空行,
        # 每轮都会重建全部历史行,把 P1-2 增量化打回 O(N)/轮;因此只把
        # 前三项视为“影响行内容”的签名,追加交给下方 while 增量处理。
        content_changed = (previous is None or previous[:3] != signature[:3])
        if content_changed or len(self.records) < len(self._prepared):
            self._prepared.clear()
            self._pinned_rows.clear()
            self._np_rows.clear()
            self._np_prefix.clear()
            self._pinned_chars = 0
            self._np_chars = 0
        self._prepared_signature = signature
        include_trust = self.prompt_profile is not None
        while len(self._prepared) < len(self.records):
            record = self.records[len(self._prepared)]
            pinned = bool(self.pin_policy and self.pin_policy.should_pin(record))
            trust = ({"trust": record.source_trust.value}
                     if include_trust else {})
            arguments, argument_meta = summarize_observation_arguments(
                record.arguments)
            full = {
                "round": record.round,
                "tool": record.tool,
                "arguments": arguments,
                **argument_meta,
                "result": raw_summarize({"result": record.result})["result"],
                "result_hash": record.result_hash,
                **trust,
            }
            summary_row = {
                "round": record.round,
                "tool": record.tool,
                "arguments": arguments,
                **argument_meta,
                "summary": self._summarise(record),
                **trust,
            }
            index_row = {
                "round": record.round,
                "tool": record.tool,
                "arguments_head": _arguments_head(record.arguments),
                "result_hash": record.result_hash[:12],
            }
            self._prepared.append({"pinned": pinned, "full": full,
                                   "summary_row": summary_row,
                                   "index_row": index_row})
            if pinned:
                self._pinned_rows.append(full)
                self._pinned_chars += len(canonical_json(full))
            else:
                self._np_rows.append(summary_row)
                self._np_chars += len(canonical_json(summary_row))
                self._np_prefix.append(self._np_chars)

    def _summarise(self, record: ObservationRecord) -> dict[str, Any]:
        """Compress one observation to the fields a decision needs.

        The tool's own ``summarize`` contract wins; the shape-based default
        keeps unknown tools honest without the memory layer knowing tool names.

        P1-2 介质顺序:进程内 dict(_memo,默认启用,~0.1µs)→ SQLite
        summary_cache(默认关闭,显式传入才启用)→ 实时 summarize。
        所有缓存层都 fail-open:异常时回退实时计算,不中断 loop。
        """
        policy, version = self.summarizer_config.get(record.tool, ("default", 1))
        args_hash = hashlib.sha256(
            canonical_json(record.arguments).encode("utf-8")).hexdigest()
        key = (record.tool, args_hash, record.result_hash, policy, int(version))
        cached = self._memo.get(key)
        if cached is not None:
            return cached
        if self.summary_cache is not None:
            external = self.summary_cache.get(key)
            if external is not None:
                self._memo[key] = external
                return external
        summarizer = self.summarizers.get(record.tool)
        product = (summarizer(record.result) if summarizer is not None
                   else default_summarize(record.result))
        self._memo[key] = product
        if self.summary_cache is not None:
            self.summary_cache.put(key, product)
        return product

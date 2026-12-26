"""Run history, creation, control and persistence.

The manager owns the runs/ directory, resumes and reviews. It uses the runtime
host for execution and the shared catalog for model/budget facts, and exposes a
small surface the HTTP handler calls.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

from console_common import (
    CHAT_CONFIG_PATH,
    DOMAIN_KEY,
    EFFORT_LEVELS,
    FINISHED_STATUS,
    REVIEWABLE_STATUS,
    RUNS_DIR,
    TERMINAL_STATUS,
    VIEWER_DIR,
    _scaled_budget_for_prices,
    merged_provider_env,
    model_catalog,
    settings_provider_env,
)
from console_run_budget import budget_summary as _budget_summary
from console_runtime import Run, Runtime


class ProjectNotFoundError(ValueError):
    """The selected project disappeared after it was registered or bound."""

    code = "PROJECT_NOT_FOUND"


class RunManager:
    def __init__(
        self,
        runtime: Runtime | None,
        runtime_error: str,
        pace: float,
        approval_timeout: float = 300.0,
        local_endpoint: str | None = None,
        runs_dir: Path | None = None,
    ) -> None:
        self.runtime = runtime
        # Injected so a caller (the HTTP server, tests) can point the manager at
        # a temporary history without mutating a process-wide global.
        self.runs_dir = Path(runs_dir) if runs_dir is not None else RUNS_DIR
        self.runtime_error = runtime_error
        self.pace = pace
        self.approval_timeout = approval_timeout
        self.local_endpoint = local_endpoint
        #: Test/embedding seam: provider values the settings page supplied.
        #: ``None`` means "read the settings file on demand".
        self._settings_env: dict[str, str] | None = None
        self.runs: dict[str, Run] = {}
        self.order: list[str] = []
        self.case_index = runtime.CaseIndex() if runtime is not None else None
        self.fact_store = runtime.FactStore() if runtime is not None else None
        # The artifact book is the general domain's cross-task fact layer: which
        # file exists, produced by which run and round, with which hash. It sits
        # beside the run history (Application Support in the desktop bundle) and
        # is a projection of signed traces — rebuildable, never the only copy.
        self.artifact_book = None
        if runtime is not None:
            try:
                self.artifact_book = runtime.ArtifactBook(
                    self.runs_dir.parent / "artifacts.sqlite"
                )
            except Exception:  # noqa: BLE001 — memory must never take the console down
                traceback.print_exc()
        self.chat = None
        #: LangGraph 引擎的审批挂起会话：run_id → {"driver", "loop"}。
        #: 挂起时 run 线程已结束；决策端点据此以 Command(resume) 续跑图。
        self.graph_sessions: dict[str, dict] = {}
        if runtime is not None:
            try:
                # Chat lives next to the run history (Application Support in the
                # desktop bundle), so audit records survive app upgrades. The
                # settings file sits beside it and holds provider overrides —
                # including API keys — outside the repository.
                self.chat = runtime.ChatService(
                    self.runs_dir.parent / "chat.sqlite",
                    CHAT_CONFIG_PATH,
                    # New conversations own their files; legacy project reads stay explicit.
                    workspaces_root=self.runs_dir.parent / "chat-workspaces",
                    workspace_root=Path(runtime.repo or self.runs_dir.parent),
                )
                try:
                    retention = int(os.environ.get("FCODE_CHAT_RETENTION_DAYS", "0") or 0)
                except ValueError:
                    retention = 0
                if retention > 0:
                    archived = self.chat.archive_stale(retention)
                    if archived:
                        print(f"[console] archived {archived} chat thread(s) older than {retention} days")
                # A process that died mid-tool-call leaves chat_tool_started
                # without a result. This is the restart: close those calls as
                # unknown before anyone can resume the thread. Idempotent and
                # dispatch-free by construction.
                recovered = self.chat.recover_open_tool_calls()
                if recovered["recovered"]:
                    print(f"[console] recovered {len(recovered['recovered'])} "
                          f"interrupted chat tool call(s) as unknown")
            except Exception:  # noqa: BLE001 — chat must not take the console down
                traceback.print_exc()
        self._lock = threading.Lock()
        self._seq = 0
        # Initialize the MCP bridge slot before pending runs can start workers:
        # a restored run may reach RunDriver before the connection thread runs.
        self.mcp: dict[str, Any] = {"ready": False, "bridge": None}
        if self.chat is not None:
            # Chat reads the bridge lazily, so tools appear once the async
            # connect/reload completes instead of caching an empty context.
            self.chat.mcp_provider = lambda: self.mcp.get("bridge")
        # ``parents=True`` keeps this idempotent on hosts that broker Path.mkdir
        # to an external shim: some of those report EEXIST for an existing
        # directory when parents is omitted, even with exist_ok=True.
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        # Work 项目注册表：sqlite 住在 runs 目录旁，与 scheduler/governance 同级。
        # 项目只拥有身份/路径/验证命令；run 统计由 list_runs 组合，避免双事实源。
        try:
            from projects import ProjectStore

            self.projects = ProjectStore(self.runs_dir.parent / "projects.sqlite")
        except Exception:  # noqa: BLE001 — 项目存储故障不拖垮控制台
            traceback.print_exc()
            self.projects = None
        self._load_history()
        self._restore_pending()
        # 定时任务调度器：排程存 runs 目录旁的 scheduler.sqlite；到点经
        # mgr.create 走与手创运行完全相同的流水线（门控/预算/收据/链）。
        # runtime 不可用时排程仍可增删查看，只是到点跳过触发。
        try:
            from console_scheduler import Scheduler, SchedulerStore

            self.schedules = SchedulerStore(self.runs_dir.parent / "scheduler.sqlite")
            self.scheduler = Scheduler(self.schedules, self._scheduled_create)
            self.scheduler.start()
        except Exception:  # noqa: BLE001 — 调度器故障不拖垮控制台
            traceback.print_exc()
            self.schedules = None
            self.scheduler = None
        # The MCP bridge attaches whatever the host reviewed into mcp.json.
        # Connection happens off-thread: a hanging server must not delay boot,
        # and /api/mcp reports the honest per-server status meanwhile.
        if runtime is not None:
            config_path = os.environ.get("FCODE_MCP_CONFIG") or str(runtime.repo / "mcp.json")
            thread = threading.Thread(
                target=self._connect_mcp, args=(config_path,), name="mcp:bridge", daemon=True,
            )
            thread.start()

    def _connect_mcp(self, config_path: str) -> None:
        try:
            from flowagent.tools.mcp.bridge import McpBridge

            print(f"[mcp] connecting {config_path}", flush=True)
            bridge = McpBridge(config_path, cwd=self.runtime.repo if self.runtime else None)
            bridge.connect()
            self.mcp = {"ready": True, "bridge": bridge}
            print(f"[mcp] connected · {len(bridge.statuses())} server(s)", flush=True)
        except Exception as error:  # noqa: BLE001 — the bridge must never kill the console
            traceback.print_exc()
            self.mcp = {"ready": True, "bridge": None, "error": f"{type(error).__name__}: {error}"}

    def reload_mcp(self) -> None:
        """Reconnect MCP after mcp.json changes (plugin install/uninstall).

        The old bridge's subprocesses are stopped first; the new bridge comes
        up off-thread so a hanging server still cannot block the console. New
        runs pick up the refreshed specs through RunDriver.
        """
        old = self.mcp.get("bridge")
        if old is not None:
            try:
                old.disconnect()
            except Exception:  # noqa: BLE001 — teardown must not block reload
                traceback.print_exc()
        self.mcp = {"ready": False, "bridge": None}
        if self.runtime is None:
            return
        config_path = os.environ.get("FCODE_MCP_CONFIG") or str(self.runtime.repo / "mcp.json")
        print(f"[mcp] reload requested · {config_path}", flush=True)
        threading.Thread(
            target=self._connect_mcp, args=(config_path,), name="mcp:reload", daemon=True,
        ).start()

    def mcp_tools(self) -> list[dict]:
        """Honest MCP availability for the console (server-by-server)."""
        bridge = self.mcp.get("bridge")
        if bridge is None:
            error = self.mcp.get("error")
            return [{
                "server": "mcp",
                "connected": False,
                "tools": [],
                "refused": [],
                "reason": error or "no mcp.json configured",
            }]
        return bridge.statuses()

    def settings_env(self) -> dict[str, str]:
        """Provider values from the settings page (read on demand)."""
        if self._settings_env is not None:
            return dict(self._settings_env)
        return settings_provider_env()

    def local_model_endpoint(self) -> str | None:
        """Resolve local endpoint changes without a process restart."""
        env = merged_provider_env(self.settings_env())
        return str(env.get("FCODE_LOCAL_ENDPOINT", "")).strip() or self.local_endpoint

    def default_model(self) -> str:
        """One default for Work, Chat, governance and new schedule drafts."""
        explicit = os.environ.get("FCODE_DEFAULT_RUN_MODEL", "").strip()
        if explicit:
            return explicit
        if self.chat is not None:
            return self.chat.default_model()
        try:
            from flowagent.chat_config import load_chat_config

            return str(load_chat_config(CHAT_CONFIG_PATH).get("default_model") or "mock")
        except Exception:  # noqa: BLE001 — static mode has no provider package
            return "mock"

    def resolve_model(self, model_key: str | None, effort: str | None) -> tuple[str, str]:
        """Fail-closed model resolution for run creation.

        An unavailable or unknown selection raises with the same reason the
        catalog shows — creation never silently falls back to the mock.
        """
        if model_key in (None, "", "mock"):
            if effort not in (None, ""):
                raise ValueError("mock 模型不支持思考强度选择")
            return "mock", ""
        # The same catalog the menu shows: settings-page values included, so a
        # provider the operator configured in the app resolves here too.
        catalog = model_catalog(self.local_model_endpoint(), settings_env=self.settings_env())
        entry = next((m for m in catalog if m["key"] == model_key), None)
        if entry is None:
            raise ValueError(f"未知模型 {model_key!r}")
        if not entry["available"]:
            raise ValueError(entry["reason"] or f"模型 {model_key} 当前不可用")
        if not entry["supportsEffort"]:
            if effort not in (None, ""):
                raise ValueError(f"模型 {model_key} 不支持思考强度选择")
            return model_key, ""
        if effort not in (None, "", *EFFORT_LEVELS):
            raise ValueError("思考强度必须是 low、medium 或 high")
        # No choice means the provider's own default applies (Kimi's preset
        # pins "low"); forcing "medium" here silently raised both the cost and
        # the reasoning length, and a longer reasoning channel is what emptied
        # a real run's completion budget.
        return model_key, effort or ""

    def merge_chat_action(
        self,
        action: dict | None,
        *,
        goal: str | None = None,
        mode: str | None = None,
        sources: list | None = None,
    ) -> dict:
        """Operator edits on a chat proposal, under the model's own rules.

        The confirmation card lets the goal be rewritten and the mode switched;
        ``flowagent.chat.merge_action`` re-applies the parser's fail-closed
        checks, so an edited proposal can never become one the parser would
        have refused.
        """
        if self.runtime is None:
            raise ValueError("live mode is unavailable")
        return self.runtime.merge_action(action, goal=goal, mode=mode, sources=sources)

    def validate_delegation_spec(self, spec: dict | None, scenario) -> dict | None:
        """Validate operator delegation overrides before a run exists.

        Finance delegations carry ``scope`` (which corpus documents this run may
        read) and ``budget``. General delegations carry a mode: ``research``
        needs ``sources`` (the URLs fetch_url may visit); ``script`` needs
        neither (the plan writes and runs a script in the sandbox). ``budget``
        applies to both. All of it is fact in the task binding, consumed by
        the run thread — not decorative UI state.
        """
        if spec is None:
            return None
        if not isinstance(spec, dict):
            raise ValueError("spec must be an object")
        general = scenario.module != DOMAIN_KEY
        if general:
            from flowagent.task_contract import validate_contract_fields

            validate_contract_fields(spec, scenario)
            mode = str(spec.get("mode") or "research")
            if mode not in ("research", "script", "open", "subagent"):
                # ``open`` is the delegation whose plan the model extends; the
                # other two are blueprints and stay closed.
                raise ValueError("mode must be research, script or open")
            vision = spec.get("vision")
            if vision is not None and not isinstance(vision, bool):
                raise ValueError("vision must be boolean")
            if vision:
                from flowagent.providers.vision import load_vision_settings

                try:
                    load_vision_settings(
                        env=merged_provider_env(settings_provider_env()),
                    )
                except ValueError as error:
                    raise ValueError(
                        "vision is enabled but the vision model is not configured: "
                        f"{error}"
                    ) from error
            script_path = spec.get("scriptPath")
            if script_path is not None and (
                not isinstance(script_path, str)
                or not script_path.strip()
                or "/" in script_path
                or script_path.startswith(".")
            ):
                raise ValueError("scriptPath must be a bare workspace filename")
            # The declared engineering-result obligation, if any. Validated here as
            # well as at world construction so an operator typo is refused when
            # the run is created rather than after the work is done.
            if self.runtime is not None:
                try:
                    self.runtime.build_obligation(spec.get("verification"))
                except self.runtime.AgentError as error:
                    raise ValueError(f"{error.code}: {error.message}") from error
            # Coding contract (W2): validated here so an invalid shape is a 400
            # at creation, not a failed run after the work. requireVerification
            # is explicit by design — a contract that demands completion must
            # either name the command that proves it or say out loud that it
            # does not want command-backed verification.
            contract_spec = spec.get("codingContract")
            if contract_spec is not None:
                from flowagent.task_contract import MOTION_PROFILES

                if str(spec.get("fastProfile") or "") in MOTION_PROFILES:
                    raise ValueError(
                        "codingContract is not enforced by the motion capability runtime"
                    )
                try:
                    from flowagent.tools.general.coding_contract import (
                        normalize_coding_contract,
                    )

                    contract = normalize_coding_contract(contract_spec)
                except ValueError as error:
                    raise ValueError(f"codingContract is invalid: {error}") from error
                if contract and contract.get("require_verification") and spec.get("verification") is None:
                    raise ValueError(
                        "codingContract.requireVerification needs spec.verification; "
                        "declare the command or set requireVerification=false"
                    )
            project = spec.get("project")
            if project is not None:
                if mode != "open":
                    raise ValueError("a project delegation must use open mode")
                if self.runtime is None:
                    raise ValueError("live mode is unavailable")
                try:
                    spec["project"] = self.runtime.validate_project_spec(project)
                except ValueError as error:
                    raise ValueError(str(error)) from error
                project_path = spec["project"]["path"]
                # Registration/binding may be stale by the time a run starts.
                # Refuse synchronously instead of accepting a 202 whose driver
                # can only create a zero-round PROJECT_NOT_FOUND error record.
                if not os.path.isdir(project_path) or not os.access(project_path, os.R_OK):
                    raise ProjectNotFoundError(
                        f"project directory is not readable: {project_path}"
                    )
                if spec.get("verification") is None:
                    raise ValueError("a project delegation needs an independent verification command")
                spec.setdefault("reportPath", self.runtime.PROJECT_REPORT_PATH)
            sources = spec.get("sources")
            if sources is not None:
                if not isinstance(sources, list) or not all(isinstance(item, str) for item in sources):
                    raise ValueError("sources must be a list of URLs")
                if not 1 <= len(sources) <= 5:
                    raise ValueError("sources must list 1 to 5 URLs")
                if len(set(sources)) != len(sources):
                    raise ValueError("sources must not repeat a URL")
                for url in sources:
                    parsed = urlparse(url)
                    if parsed.scheme not in ("http", "https") or not parsed.hostname:
                        raise ValueError(f"sources contains a non-http(s) URL: {url[:120]!r}")
            elif mode == "research" and "scope" not in spec:
                # A research delegation without sources cannot plan a single
                # fetch; refuse at creation instead of failing mid-run. A
                # script delegation plans no fetch at all.
                raise ValueError("a research delegation needs spec.sources (1 to 5 URLs)")
            # Chat-to-work bridge: the conversation a delegation came from, so
            # "周三/当天/到了后" resolve against what the user actually said.
            # Capped hard — context travels, but cannot smuggle a payload.
            origin = spec.get("origin_thread")
            if origin is not None:
                if not isinstance(origin, dict):
                    raise ValueError("origin_thread must be an object")
                if origin.get("threadId") is not None and not isinstance(origin["threadId"], str):
                    raise ValueError("origin_thread.threadId must be a string")
                for field in ("threadTitle",):
                    if origin.get(field) is not None and not isinstance(origin[field], str):
                        raise ValueError(f"origin_thread.{field} must be a string")
                if "version" in origin:
                    from flowagent.core.contracts import AgentError
                    from flowagent.core.task_context import ORIGIN_VERSION, freeze_origin

                    if (origin["version"] != ORIGIN_VERSION or self.chat is None
                            or not origin.get("threadId") or not isinstance(origin.get("messageId"), str)
                            or set(origin) != {"version", "threadId", "messageId"}):
                        raise ValueError("无效的对话引用，请刷新后重新委托。")
                    try:
                        thread = self.chat.get_thread(origin["threadId"])
                    except AgentError as exc:
                        raise ValueError("对话不可读取，请刷新后重新委托。") from exc
                    spec["origin_thread"] = freeze_origin(thread, origin["messageId"], "user")
                else:
                    # Older clients still supply a bounded transcript.
                    messages = origin.get("messages")
                    if messages is None:
                        messages = []
                    if not isinstance(messages, list) or not all(
                        isinstance(item, dict) and item.get("role") in ("user", "assistant")
                        and isinstance(item.get("text"), str)
                        for item in messages
                    ):
                        raise ValueError("origin_thread.messages must be user/assistant objects")
                    if len(messages) > 24:
                        # The tail, not the head: "周三 / 当天 / 到了之后" resolve
                        # against the most recent turns.
                        messages = messages[-24:]
                    origin["messages"] = [
                        {"role": item["role"], "text": item["text"][:600]} for item in messages
                    ]
        else:
            if spec.get("project") is not None:
                raise ValueError("a project delegation requires a general-work template")
            if spec.get("codingContract") is not None:
                raise ValueError("codingContract requires a general-work template")
            scope = spec.get("scope")
            if scope is not None:
                if not isinstance(scope, list) or not all(isinstance(item, str) for item in scope):
                    raise ValueError("scope must be a list of document ids")
                if not scope:
                    raise ValueError("scope cannot be empty; omit it to use the full corpus")
                if len(set(scope)) != len(scope):
                    raise ValueError("scope cannot contain duplicate documents")
                known = {doc["id"] for doc in self.runtime.corpus(scenario.key)}
                unknown = [doc for doc in scope if doc not in known]
                if unknown:
                    raise ValueError(f"scope contains unknown documents: {', '.join(unknown)}")
        budget = spec.get("budget")
        if budget is not None:
            if not isinstance(budget, dict):
                raise ValueError("budget must be an object")
            required = ("maxCalls", "maxReads", "maxCostMicrousd")
            missing = [name for name in required if name not in budget]
            if missing:
                raise ValueError(f"budget is missing {', '.join(missing)}")
            for name in required:
                value = budget[name]
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ValueError(f"budget.{name} must be a positive integer")
        return spec

    def gov_explainer_provider(self, model_key: str | None = None):
        """解释层的裸补全 provider；不可用时返回 None（fail-closed）。

        解释层走与运行相同的 provider 纪律（目录可用性 + 价格 + 回执字段），
        但不接回执存储——它的产物进 governance.sqlite，不进审计包。
        mock 永远不可用：解释层不伪造模型输出。
        """
        from console_common import merged_provider_env
        from flowagent.providers.catalog import compat_settings_for
        from flowagent.providers.openai_compat import OpenAICompatProvider

        env = merged_provider_env(self.settings_env())
        key = str(model_key or self.default_model() or "").strip()
        if not key or key == "mock":
            return None
        entry = next((item for item in self.model_catalog_with_budget(None)
                      if item.get("key") == key and item.get("available")), None)
        if entry is None:
            return None
        settings = compat_settings_for(key, env=env)
        if settings is None:
            return None
        return OpenAICompatProvider.from_settings(settings)

    def model_catalog_with_budget(self, template_key: str | None) -> list[dict]:
        """模型清单 + 该模板下各自真实生效的预算顶（草稿预览的单一事实源）。"""
        models = model_catalog(self.local_model_endpoint(), settings_env=self.settings_env())
        limits = None
        if template_key and self.runtime is not None:
            try:
                limits = self.runtime.get_scenario(template_key).limits
            except Exception:  # noqa: BLE001 — unknown template: budget stays None
                limits = None
        if limits is None:
            return models
        out = []
        for m in models:
            entry = dict(m)
            entry["budget"] = self._budget_for_model(m, limits)
            out.append(entry)
        return out

    def _budget_for_model(self, m: dict, limits) -> dict | None:
        if m["key"] in ("mock", "local"):
            # 不产生外部计费，预算顶即模板草案
            return {
                "max_calls": limits.max_calls,
                "max_reads": limits.max_reads,
                "max_cost_microusd": limits.max_cost_microusd,
                "max_tokens": limits.max_tokens,
            }
        price = m.get("price")
        if not m.get("available") or not price:
            return None
        # 价格只用来判断这份上限能否容纳一次调用：不抬高操作者的成本 /
        # token 硬上限，也不再调低调用次数。菜单与创建、恢复共用这条路径；
        # 连一次预留都容纳不了时如实展示原因。
        from types import SimpleNamespace

        snapshot = SimpleNamespace(
            input_microusd_per_mtok=price["inputMicrousdPerMtok"],
            output_microusd_per_mtok=price["outputMicrousdPerMtok"],
        )
        try:
            return _scaled_budget_for_prices(
                limits, snapshot, int(m.get("maxCompletionTokens") or 512)
            )
        except ValueError as error:
            return {
                "max_calls": 0,
                "max_reads": limits.max_reads,
                "max_cost_microusd": limits.max_cost_microusd,
                "max_tokens": limits.max_tokens,
                "error": str(error),
            }

    # ------------------------------------------------------------- persistence

    #: What a run interrupted by a restart is labelled with. The trace stops
    #: where the process did; calling it ``running`` would promise work nobody
    #: is doing, and calling it ``failed`` would contradict the kernel's
    #: unknown-outcome rule.
    INTERRUPTED_NOTE = "进程重启时这次运行还在进行；轨迹停在进程消失的那一刻"

    def _scheduled_create(self, payload: dict) -> str:
        """调度器触发回调：与 POST /api/runs 同一条创建路径。"""
        template = str(payload.get("template") or "full")
        objective = str(payload.get("objective") or "").strip()
        approval = str(payload.get("approval") or "consequential")
        if self.runtime is not None:
            try:
                self.runtime.get_scenario(template)
            except Exception as error:
                raise ValueError(f"unknown template {template!r}") from error
        model, effort = self.resolve_model(payload.get("model") or "mock", payload.get("effort"))
        run = self.create(
            objective, template, approval, None,
            model_key=model, effort=effort, source="scheduled",
        )
        return run.id

    def _load_history(self) -> None:
        """Make runs from earlier processes visible again, read-only.

        The index, trace and task database all outlive the process. Ordinary
        history gets only an in-memory record: no thread, no observer, no
        re-ingest and no snapshot. A run with a durable operator wait is marked
        recoverable here; ``_restore_pending`` starts its worker after history
        loading. One damaged meta.json is skipped rather than
        taking the console's boot down with it — a half-written file must not
        hide the rest of the history.
        """
        for meta_path in sorted(self.runs_dir.glob("run-*/meta.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(meta, dict) or not str(meta.get("id") or "").strip():
                    continue
                recorded = str(meta.get("status") or "")
                interrupted = recorded not in FINISHED_STATUS
                candidate = meta.get("pending")
                recoverable = bool(
                    interrupted
                    and meta.get("taskId")
                    and isinstance(candidate, dict)
                    and candidate.get("id")
                    and (candidate.get("kind") == "question" or candidate.get("tool"))
                )
                pending = dict(candidate) if recoverable else None
                run = Run(
                    id=str(meta["id"]),
                    template=str(meta.get("template") or "?"),
                    objective=str(meta.get("objective") or ""),
                    created=str(meta.get("created") or ""),
                    pace=0.0,
                    status=recorded if recoverable else ("stopped" if interrupted else recorded),
                    rounds=int(meta.get("rounds") or 0),
                    event_count=int(meta.get("events") or 0),
                    trace_path=str(meta.get("tracePath") or ""),
                    trace_verified=bool(meta.get("verified", False)),
                    name=str(meta.get("name") or ""),
                    pinned=bool(meta.get("pinned", False)),
                    approval=str(meta.get("approval") or "consequential"),
                    task_id=str(meta.get("taskId") or ""),
                    model=str(meta.get("model") or "mock"),
                    effort=str(meta.get("effort") or ""),
                    cost=meta.get("cost"),
                    spec=meta.get("spec"),
                    source=str(meta.get("source") or "manual"),
                    project_id=str(meta.get("projectId") or ""),
                    pending=pending,
                    error="" if recoverable else (self.INTERRUPTED_NOTE if interrupted else str(meta.get("error") or "")),
                    finished=not recoverable,
                )
            except (OSError, ValueError, TypeError):
                continue
            self.runs[run.id] = run
            self.order.append(run.id)
        self.order.sort(key=lambda rid: self.runs[rid].created, reverse=True)

    def _restore_pending(self) -> None:
        """Resume only operator waits whose durable identity survived a restart."""
        if self.runtime is None:
            return
        from console_run_driver import RunDriver

        for run in list(self.runs.values()):
            if run.finished or not run.pending or not run.task_id:
                continue
            driver = RunDriver(self, run, recover_pending=dict(run.pending))
            threading.Thread(
                target=driver.execute, name=f"recover:{run.id}", daemon=True,
            ).start()

    def _ingest_memory(self, rt: Runtime, run: Run, final: dict) -> None:
        """Every projection of one finished trace, in one place.

        Cases answer "what did we do", facts answer the finance reference
        workload, artifacts answer "what exists and who produced it". All three
        are idempotent (a review re-exports the trace and ingests again), and
        none of them may kill a finished run.
        """
        if self.case_index is not None:
            try:
                self.case_index.upsert(final, run_id=run.id)
            except Exception:  # noqa: BLE001 — memory must never kill a run
                traceback.print_exc()
        if self.fact_store is not None:
            try:
                self.fact_store.upsert_run(
                    run_id=run.id,
                    facts=rt.project_facts(final, run_id=run.id),
                )
            except Exception:  # noqa: BLE001 — memory must never kill a run
                traceback.print_exc()
        if self.artifact_book is not None:
            try:
                self.artifact_book.ingest_trace(final, run_id=run.id)
            except Exception:  # noqa: BLE001 — memory must never kill a run
                traceback.print_exc()

    def _write_meta(self, run: Run) -> None:
        meta = run.to_json()
        meta["verified"] = run.trace_verified
        # Model and effort are not in the list payload (the menu does not need
        # them per row) but they must survive a restart: without them a
        # restored run resumed after the fact would silently fall back to the
        # offline mock.
        meta["model"] = run.model
        meta["effort"] = run.effort
        meta["error"] = run.error
        meta["pending"] = dict(run.pending) if run.pending else None
        try:
            (self.runs_dir / run.id / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

    # ------------------------------------------------------------------ public

    def list_runs(self, project_id: str | None = None) -> list[dict]:
        with self._lock:
            runs = [self.runs[rid] for rid in self.order]
        if project_id is not None:
            runs = [run for run in runs if run.project_id == project_id]
        return [run.to_json() for run in runs]

    def get(self, run_id: str) -> Run | None:
        return self.runs.get(run_id)

    # ------------------------------------------------------------------ projects

    def list_projects(self, *, include_archived: bool = False) -> list[dict]:
        """Projects plus run statistics composed from the runs themselves."""
        if self.projects is None:
            return []
        projects = self.projects.list(include_archived=include_archived)
        with self._lock:
            runs = list(self.runs.values())
        out: list[dict] = []
        for project in projects:
            mine = [run for run in runs if run.project_id == project["id"]]
            out.append({
                **project,
                "runs": len(mine),
                "running": sum(
                    1 for run in mine
                    if not run.finished and run.status == "running"
                ),
                "attention": sum(1 for run in mine if run.attention),
                "succeeded": sum(1 for run in mine if run.status == "succeeded"),
                "lastRunAt": max((run.created for run in mine), default=""),
            })
        out.sort(key=lambda item: item["lastRunAt"] or item["created"], reverse=True)
        return out

    def resolve_project_spec(
        self,
        spec: dict | None,
        project_id: str | None,
        scenario,
    ) -> dict | None:
        """Fill a delegation spec from its project before validation.

        The project is the authority for the directory path; the operator may
        override the verification command per run, but an empty string falls
        back to the project's command. A project run is always ``open`` mode —
        the run's plan extends within the project.
        """
        if not project_id:
            return spec
        if self.projects is None:
            raise ValueError("项目存储不可用")
        project = self.projects.get(str(project_id))
        if project is None or project.get("archived"):
            raise ValueError(f"项目不存在或已归档：{project_id}")
        if getattr(scenario, "module", "") == DOMAIN_KEY:
            raise ValueError("项目运行仅支持通用工作区")
        merged = dict(spec or {})
        merged["project"] = {"path": project["path"]}
        merged["project_id"] = project["id"]
        merged.setdefault("mode", "open")
        if merged.get("mode") != "open":
            raise ValueError("项目运行必须使用 open 模式")
        raw_verification = merged.get("verification")
        if isinstance(raw_verification, dict):
            verification = dict(raw_verification)
        else:
            text = str(
                raw_verification or project["verification"] or "").strip()
            if not text:
                raise ValueError("项目缺少验证命令：请先在项目设置中填写")
            try:
                parts = shlex.split(text)
            except ValueError as error:
                raise ValueError(f"验证命令无法解析：{error}") from error
            if not parts:
                raise ValueError("项目缺少验证命令：请先在项目设置中填写")
            # Mirror the composer's parseVerificationCommand: a bare program
            # plus args, no shell. build_obligation validates the rest.
            verification = {
                "name": f"项目测试：{' '.join(parts)}"[:200],
                "command": parts[0],
                "args": parts[1:],
                "expectExitCode": 0,
                "timeoutSeconds": 120,
            }
        merged["verification"] = verification
        return merged

    def assign_run_project(self, run_id: str, project_id: str | None) -> Run:
        """Move a run between projects after the fact (meta-only, not a chain fact)."""
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        target = str(project_id or "")
        if target:
            if self.projects is None:
                raise ValueError("项目存储不可用")
            project = self.projects.get(target)
            if project is None or project.get("archived"):
                raise ValueError(f"项目不存在或已归档：{target}")
        with run.lock:
            run.project_id = target
        self._write_meta(run)
        return run

    @staticmethod
    def _remove_worktree(run_dir: Path) -> None:
        """If ``run_dir/workspace`` is a git worktree, remove it properly.

        ``git worktree remove --force`` deletes the directory *and* the
        bookkeeping entry in the operator's repository; a plain ``rmtree``
        leaves ``.git/worktrees/<name>`` behind and the source keeps
        reporting the worktree as registered. Everything here is best effort:
        deleting a run must never fail because a worktree was already gone.
        """
        import subprocess

        workspace = Path(run_dir) / "workspace"
        if not workspace.is_dir():
            return
        probe = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=20,
        )
        if probe.returncode != 0:
            return
        common = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, timeout=20,
        )
        common_dir = (Path(str(common.stdout or "").strip()) if common.returncode == 0 else Path())
        if not common_dir.is_absolute():
            common_dir = (workspace / common_dir).resolve()
        if not common_dir.is_dir():
            return
        subprocess.run(
            ["git", "-C", str(common_dir.parent), "worktree", "remove", "--force", str(workspace)],
            capture_output=True, text=True, timeout=60,
        )
        subprocess.run(
            ["git", "-C", str(common_dir.parent), "worktree", "prune"],
            capture_output=True, text=True, timeout=60,
        )

    def delete(self, run_id: str) -> tuple[bool, str]:
        """Remove a finished run's record and directory. Running runs are refused."""
        with self._lock:
            run = self.runs.get(run_id)
            if run is None:
                return False, "no such run"
            if run.status == "running" and not run.finished:
                return False, "run is still running; stop it first"
            self.runs.pop(run_id, None)
            if run_id in self.order:
                self.order.remove(run_id)
        # A fast run's workspace is a git worktree of the operator's project;
        # deleting the directory without telling git leaves a stale entry in
        # their repository. Removing it first is what keeps the source clean.
        self._remove_worktree(self.runs_dir / run_id)
        shutil.rmtree(self.runs_dir / run_id, ignore_errors=True)
        if self.case_index is not None:
            try:
                self.case_index.tombstone(run_id)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        if self.artifact_book is not None:
            try:
                self.artifact_book.archive_run(run_id)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        if self.fact_store is not None:
            try:
                self.fact_store.tombstone_run(run_id)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        return True, ""

    def memory_summary(self) -> dict[str, Any]:
        """Read-only counts for the settings page; never includes case contents."""
        cases = self.case_index
        facts = self.fact_store
        return {
            "runs": len(self.runs),
            "cases": {
                "active": cases.count() if cases else 0,
                "total": cases.count(include_archived=True) if cases else 0,
            },
            "facts": {
                "active": facts.count() if facts else 0,
                "total": facts.count(include_archived=True) if facts else 0,
            },
            # The artifact book is the general domain's fact layer: which file
            # exists, produced by which run and round. Counts here; the browser
            # that opens them lands with the artifacts work.
            "artifacts": {
                "active": self.artifact_book.count(archived=False) if self.artifact_book else 0,
                "total": self.artifact_book.count() if self.artifact_book else 0,
            },
        }

    def review_profile(self, module: str = "", template: str = "", outcome: str = "") -> dict[str, Any]:
        """Project past review decisions from exported traces, read-only.

        The scan is on demand so a newly reviewed run is visible immediately and
        there is no second index to keep in sync. Unreadable or half-written
        traces are skipped: one damaged file must not hide the rest of the
        history. The projection itself lives in ``flowagent.review_profile``.
        """
        builder = getattr(self.runtime, "build_profile", None)
        if builder is None:
            # Static mode: the viewer still sits beside its source checkout.
            src = VIEWER_DIR.parent / "src"
            if str(src) not in sys.path and (src / "flowagent" / "__init__.py").exists():
                sys.path.insert(0, str(src))
            from flowagent.review_profile import build_profile

            builder = build_profile

        traces: list[tuple[str, dict]] = []
        for trace_path in sorted(self.runs_dir.glob("run-*/trace.json")):
            try:
                trace = json.loads(trace_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(trace, dict):
                traces.append((trace_path.parent.name, trace))
        return builder(traces, module=module, template=template, outcome=outcome)

    def resolve_task_spec(
        self, objective: str, template: str, spec: dict | None,
    ) -> dict | None:
        """Derive the canonical execution contract for any admission entry."""
        from flowagent.task_contract import resolve_task_contract

        return resolve_task_contract(template, objective, spec)

    def create(
        self,
        objective: str,
        template: str,
        approval: str = "consequential",
        spec: dict | None = None,
        model_key: str = "mock",
        effort: str = "",
        source: str = "manual",
        project_id: str = "",
        run_id: str = "",
    ) -> Run:
        spec = self.resolve_task_spec(objective, template, spec)
        with self._lock:
            self._seq += 1
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            # A subagent spawn needs the child id *before* creation so its
            # family grant can be committed first. Callers that do not supply
            # one keep the historical random id.
            run_id = str(run_id or "").strip() or f"run-{stamp}-{uuid.uuid4().hex[:4]}"
            if run_id in self.runs:
                raise ValueError(f"run id {run_id!r} already exists")
            run = Run(
                id=run_id,
                template=template,
                objective=objective,
                created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                pace=self.pace,
                approval=approval,
                spec=spec,
                model=model_key,
                effort=effort,
                source=source,
                project_id=str(project_id or ""),
            )
            self.runs[run_id] = run
            self.order.insert(0, run_id)
        (self.runs_dir / run.id).mkdir(parents=True, exist_ok=True)
        self._write_meta(run)
        thread = threading.Thread(target=self._run_thread, args=(run,), name=f"run:{run.id}", daemon=True)
        thread.start()
        return run

    def create_fix_run(
        self,
        objective: str,
        project_path: str,
        verification: str,
        model_key: str = "",
        effort: str = "",
    ) -> Run:
        """Create a Work repair run in an isolated project copy.

        Governance uses this as the Fixer's patch producer: the run writes only
        inside its imported project sandbox and publishes changes.patch; the
        target directory is not touched until the operator applies the patch.
        """
        if self.runtime is None:
            raise ValueError("live mode is unavailable")
        text = str(verification or "").strip()
        if not text:
            raise ValueError("fixer needs a verification command")
        try:
            parts = shlex.split(text)
        except ValueError as error:
            raise ValueError(f"verification command is invalid: {error}") from error
        if not parts:
            raise ValueError("fixer needs a verification command")
        path = Path(project_path).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("fixer project path must be an absolute directory")
        spec = {
            "mode": "open",
            "project": {"path": str(path.resolve())},
            "verification": {
                "name": f"修复验证：{' '.join(parts)}"[:200],
                "command": parts[0],
                "args": parts[1:],
                "expectExitCode": 0,
                "timeoutSeconds": 120,
            },
            "reportPath": self.runtime.PROJECT_REPORT_PATH,
        }
        scenario = self.runtime.get_scenario("general-research")
        self.validate_delegation_spec(spec, scenario)
        key, resolved_effort = self.resolve_model(model_key or None, effort or None)
        return self.create(
            objective, "general-research", "consequential", spec,
            model_key=key, effort=resolved_effort, source="governance-fix",
        )

    # ----------------------------------------------------- LangGraph 审批恢复

    def graph_approval_pending(self, run: Run) -> bool:
        """该 run 是否被 LangGraph 引擎在审批处挂起（决策端点的分流依据）。"""
        return (not run.finished) and run.id in self.graph_sessions

    def resume_graph_decision(
        self, run_id: str, approval_id: str, *, allow: bool, remember: bool,
    ) -> dict:
        """把操作员的审批决策以 Command(resume) 送回挂起的图。

        校验 pending id 与会话存在；run 线程已在挂起时结束，这里起新线程
        续跑图——下一个审批会再次挂起并登记，终态则走正常发布。"""
        run = self.get(run_id)
        session = self.graph_sessions.get(run_id)
        if run is None or session is None:
            return {"ok": False, "error": "no suspended graph session for this run"}
        pending = run.pending or {}
        if pending.get("id") != approval_id:
            return {"ok": False, "error": "no pending approval with that id"}
        if run.stop_requested:
            response = {"allow": False, "remember": False, "stop": True}
        else:
            response = {"allow": allow, "remember": remember}
        with run.lock:
            run.pending = None
            run.status = "running"
            run.bump()
        threading.Thread(
            target=self._graph_resume_thread,
            args=(run, session, response),
            name=f"graph-resume:{run_id}",
            daemon=True,
        ).start()
        return {"ok": True}

    def _graph_resume_thread(self, run: Run, session: dict, response: dict) -> None:
        try:
            session["driver"].resume_from_decision(response)
        except Exception:  # noqa: BLE001 — resume 线程的兜底（driver 内已尽力发布）
            traceback.print_exc()
            with run.lock:
                if run.status not in ("succeeded", "failed", "denied", "stopped", "error"):
                    run.status = "error"
                    run.finished = True
                run.bump()

    def resume(self, run: Run, *, limits: dict, extra_rounds: int = 6,
               request_id: str | None = None) -> Run:
        """Continue a run that stopped on a resource limit, without re-paying."""
        rt = self.runtime
        if rt is None:
            raise ValueError("live runtime is unavailable")
        if not run.finished:
            raise ValueError("run is still active")
        if not run.task_id:
            raise ValueError("run has no durable task to continue")
        db = self.runs_dir / run.id / "task.sqlite"
        store = rt.TaskStore(db)
        try:
            task = store.load(run.task_id)
        finally:
            store.close()
        code = (task.failure or {}).get("code", "")
        if task.status != "failed" or code not in ("BUDGET_EXCEEDED", "ROUND_LIMIT"):
            hint = (
                "; an unknown model outcome uses the explicit recovery entry "
                "POST /api/runs/{id}/recover instead"
                if task.status == "recovery_required" and code == "MODEL_OUTCOME_UNKNOWN"
                else ""
            )
            raise ValueError(f"run cannot be resumed from {task.status}/{code or 'no failure'}{hint}")
        with run.lock:
            run.finished = False
            run.status = "running"
            run.error = ""
            run.stop_requested = False
            run.pending = None
            run.bump()
        thread = threading.Thread(
            target=self._run_thread,
            args=(run,),
            kwargs={"resume_limits": limits, "extra_rounds": extra_rounds,
                    "resume_request_id": request_id},
            name=f"run:{run.id}",
            daemon=True,
        )
        thread.start()
        return run

    def recover_unknown(self, run: Run, *, limits: dict, extra_rounds: int = 40) -> Run:
        """Explicit operator recovery from a run whose model outcome is unknown.

        Only ``recovery_required`` + ``MODEL_OUTCOME_UNKNOWN`` is accepted. The
        driver then either reconciles against a signed receipt or records a
        ``model_reissued`` event with the double-billing risk before pricing a
        fresh round; this method never guesses the disputed call succeeded.
        """
        rt = self.runtime
        if rt is None:
            raise ValueError("live runtime is unavailable")
        if not run.finished:
            raise ValueError("run is still active")
        if not run.task_id:
            raise ValueError("run has no durable task to continue")
        db = self.runs_dir / run.id / "task.sqlite"
        store = rt.TaskStore(db)
        try:
            task = store.load(run.task_id)
        finally:
            store.close()
        code = (task.failure or {}).get("code", "")
        if task.status != "recovery_required" or code != "MODEL_OUTCOME_UNKNOWN":
            raise ValueError(
                f"run cannot be recovered from {task.status}/{code or 'no failure'}; "
                "only recovery_required/MODEL_OUTCOME_UNKNOWN qualifies"
            )
        with run.lock:
            run.finished = False
            run.status = "running"
            run.error = ""
            run.stop_requested = False
            run.pending = None
            run.bump()
        thread = threading.Thread(
            target=self._run_thread,
            args=(run,),
            kwargs={
                "resume_limits": limits,
                "extra_rounds": extra_rounds,
                "recover_unknown": True,
            },
            name=f"run:{run.id}",
            daemon=True,
        )
        thread.start()
        return run

    def record_review(self, run_id: str, decision: str, reason: str, reviewer: str) -> dict:
        """Append a human decision to a finished run and re-export its trace.

        This is a new event on the existing hash chain, not a status change:
        the run stays terminal, and the trace is rebuilt from the store so the
        reviewer's judgement sits beside the evidence it is judging.
        """
        rt = self.runtime
        if rt is None:
            raise ValueError("live runtime is unavailable")
        run = self.runs.get(run_id)
        if run is None:
            raise KeyError(run_id)
        with run.lock:
            status = run.status
            finished = run.finished
            task_id = run.task_id
        if not finished or status == "running":
            raise ValueError("run is still running; a review can only be recorded after it finishes")
        if status not in REVIEWABLE_STATUS:
            raise ValueError(f"run is {status}; only a terminal run can be reviewed")
        if not task_id:
            raise ValueError("run has no durable task to review")
        run_dir = self.runs_dir / run.id
        trace_path = run_dir / "trace.json"
        db = run_dir / "task.sqlite"
        if not trace_path.exists():
            raise ValueError("run has no trace.json; a review needs the exported trace")
        if not db.exists():
            raise ValueError("run has no task.sqlite; a review needs the durable event chain")
        try:
            trace = json.loads(trace_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot read trace.json: {exc}") from exc

        store = rt.TaskStore(db)
        try:
            try:
                final, event = rt.record_review(
                    store,
                    task_id,
                    trace,
                    decision=decision,
                    reason=reason,
                    reviewer=reviewer,
                )
            except rt.AgentError as exc:
                raise ValueError(f"cannot record review: {exc}") from exc
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001 — a damaged trace is a 409, not a crash
                raise ValueError(f"cannot record review: {type(exc).__name__}: {exc}") from exc
            rt.export_trace(final, trace_path)
            try:
                verification = rt.verify_trace(final)
                verified = bool(verification.get("ok", verification.get("valid", True)))
            except Exception:  # verification must never lose the recorded decision
                verified = False
            with run.lock:
                run.snapshot = final
                run.rounds = len(final["rounds"])
                run.event_count = len(final["events"])
                run.trace_path = f"runs/{run.id}/trace.json"
                run.trace_verified = verified
                run.cost = _budget_summary(final)
                run.bump()
            self._write_meta(run)
            self._ingest_memory(rt, run, final)
            return {
                "ok": True,
                "decision": decision,
                "sequence": event["sequence"],
                "event": {
                    "sequence": event["sequence"],
                    "type": event["type"],
                    "hash": event["hash"],
                },
                "tracePath": run.trace_path,
            }
        finally:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------- run driver

    def _build_provider(self, rt: Runtime, run: Run, scenario, receipts, issue):
        """Construct this run's proposal source from the operator's selection.

        mock keeps the console's own wiring (scenario policy + fault-injection
        receipts); every other provider goes through the demo factory so env
        validation, price snapshots, pacing and fault disclosure stay identical
        to the CLI path. Gating, budgets and auditing live in the runtime and
        are untouched by this choice.
        """
        if (run.model or "mock") == "mock":
            return rt.MockProvider(
                policy=scenario.policy,
                fail_at_call=scenario.fail_at_call,
                issue_receipt=issue if scenario.fail_at_call else None,
            )
        from flowagent.demo.provider_factory import build_provider

        return build_provider(
            run.model,
            scenario=scenario,
            receipts=receipts,
            endpoint=self.local_model_endpoint() if run.model == "local" else None,
            # 思考强度对任何 supportsEffort 的 provider 生效（创建时已校验）
            reasoning_effort=(run.effort or None) if run.model != "mock" else None,
            # 设置页保存的 provider 值：委托与对话走同一份配置
            env=merged_provider_env(self.settings_env()),
        )

    def _run_thread(
        self,
        run: Run,
        *,
        resume_limits: dict | None = None,
        extra_rounds: int = 6,
        resume_request_id: str | None = None,
        recover_unknown: bool = False,
    ) -> None:
        from console_run_driver import RunDriver

        RunDriver(
            self, run,
            resume_limits=resume_limits,
            extra_rounds=extra_rounds,
            resume_request_id=resume_request_id,
            recover_unknown=recover_unknown,
        ).execute()


# -------------------------------------------------------------------- observer

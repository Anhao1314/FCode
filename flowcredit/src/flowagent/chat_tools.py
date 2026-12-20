"""对话内工具循环的治理层（Agentic Chat · Phase 1+2）。

与 run 相同的纪律，换成对话的上下文：
- **只读工具**（`ls_workspace` / `search_codebase` / `read_file` /
  `grep_workspace` / `find_files` / `git_status`）在所有档位可直接执行；
- **写工具**（`write_file` / `edit_file` / `run_command`）需要逐调用审批——
  审批通道由 `chat_answer` 通过 ChatService 的 pending 注册表实现；拒绝/
  超时都是可见事件。写入会提交到工作区 git（每次写一个 commit，可回退）。
- **门是同一道**：`runtime.permissions.Permissions`（注册表/允许清单/效果
  类/参数 schema 五道检查）。权限显式构造，不依赖 run 的 Task
  （chat 的线程 Task 的 `allowed_tools` 创建后不可变）。
- **先记账后执行**：每个工具调用扣一次 read 预算；事件先落链再执行。
- **结果可复核**：观察结果带 `result_hash` 与 trust 入链，SSE 只发截断预览。

本模块提供构造、审批预览与执行函数；事件与流编排在 `chat_answer.py`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from urllib.parse import urlsplit

from .core.contracts import AgentError
from .providers.tool_schema import to_openai_tools
from .runtime.budget import Budget
from .runtime.permissions import Permissions, approval_match_key
from .runtime.tool_outcome import TOOL_OUTCOME_UNKNOWN, classify as classify_outcome
from .tools.general.commands import CommandPolicy
from .tools.general.fetch import UrlFetcher
from .tools.general.sandbox import WorkspaceSandbox
from .tools.general.tools import build_general_tools
from .tools.registry import ToolRegistry

__all__ = [
    "CHAT_TOOL_NAMES",
    "approval_required",
    "remember_key",
    "run_command_verdict",
    "fetch_url_info",
    "MAX_CALLS_PER_ROUND",
    "MAX_RESULT_CHARS",
    "build_chat_registry",
    "build_chat_permissions",
    "to_openai_tools",
    "execute_chat_tool",
]

#: 只读工具：任何档位直接执行。**只读**指不改变本工作区的字节，不是
#: "没有副作用"：它们读的是宿主自己的数据。browser_inspect 不在此列——它
#: 打开的是另一个服务，内容会进模型上下文（见 NETWORK_TOOLS）。
READ_TOOLS = ("ls_workspace", "search_codebase", "read_file",
              "grep_workspace", "find_files", "git_status")
#: 写工具：需要逐调用审批（APPROVAL_TOOLS 与 run 侧同集）。
#: job_control 与 terminal 成对：能启动后台任务就要能查看和停止它。
WRITE_TOOLS = ("write_file", "edit_file", "run_command", "terminal", "job_control")
#: 网络读取：逐调用审批（按 origin / 域名记住）。浏览一个环回预览与抓一个
#: URL 同类：读取另一个服务的数据并把它交给模型，宿主必须知道。
NETWORK_TOOLS = ("fetch_url", "browser_inspect")
#: Phase 1 名字保留：旧调用点用它表示"注册表允许的全部工具"。
CHAT_TOOL_NAMES = READ_TOOLS + WRITE_TOOLS + NETWORK_TOOLS
#: 与 run 侧同口径的审批集（fetch_url 单独按域处理）。
APPROVAL_TOOLS = WRITE_TOOLS

#: 单轮模型最多返回多少个工具调用（超出部分截断并显式标注）。
MAX_CALLS_PER_ROUND = 4

#: 单条工具结果进入模型上下文的截断长度（完整结果在链上）。
MAX_RESULT_CHARS = 4000


def build_chat_registry(workspace_root: str | Path,
                        extra_specs: tuple | list = ()) -> ToolRegistry:
    """工具注册表：general 的同一实现，过滤到只读 + 写 + 网络工具。

    ``extra_specs`` 是宿主显式挂载的 MCP 工具（已经由 bridge 按宿主配置
    分类）；它们与内置工具走同一个 registry / gate，不绕过审批。
    """
    sandbox = WorkspaceSandbox(Path(workspace_root))
    fetcher = UrlFetcher()
    specs = build_general_tools(sandbox, fetcher)
    allowed = set(READ_TOOLS) | set(WRITE_TOOLS) | set(NETWORK_TOOLS)
    selected = [spec for spec in specs if spec.name in allowed]
    selected.extend(extra_specs)
    return ToolRegistry(selected)


def build_chat_permissions(registry: ToolRegistry) -> Permissions:
    """显式权限：允许注册表里的工具，效果 read+write。

    注意：这里的"允许"只是注册表级白名单；逐调用审批由
    chat_answer 的 approval 通道按档位执行（consequential/all）。
    """
    allowed = list(registry.names)
    return Permissions(
        registry,
        allowed_tools=tuple(allowed),
        grant={"allowed_tools": list(allowed)},
        allowed_effects=("read", "write", "network"),
    )


def run_command_verdict(ctx, parsed: dict[str, Any]) -> dict[str, Any]:
    """run_command 的白名单判定（纯函数，不触文件系统/进程）。

    返回 argv、cwd、白名单判定（allowed/readonly/refused + 拒绝原因）。
    与 run 侧 classify 同语义：readonly=True 表示该命令可证只读。
    """
    sandbox = ctx.get("sandbox")
    command = str(parsed.get("command") or "")
    args = [str(a) for a in parsed.get("args") or []]
    argv = " ".join([command, *args])
    policy = CommandPolicy()
    try:
        rule, checked = policy.resolve(command, args, sandbox)
        readonly = policy.classify(command, args, sandbox) is False
        return {"argv": argv, "cwd": str(ctx.get("sandbox_root") or ""),
                "whitelist": "allowed", "readonly": readonly,
                "program": rule.program, "arg_policy": rule.arg_policy}
    except AgentError as error:
        return {"argv": argv, "whitelist": "refused",
                "reason": error.message, "code": error.code}


def fetch_url_info(parsed: dict[str, Any]) -> dict[str, Any]:
    """网络读取的审批信息：URL、域名与（有则）端口。"""
    url = str(parsed.get("url") or "")
    split = urlsplit(url)
    info: dict[str, Any] = {"url": url, "host": split.hostname or ""}
    try:
        if split.port:
            info["port"] = split.port
    except ValueError:
        info["port"] = None
    return info


def remember_key(name: str, parsed: dict[str, Any], workspace: str = "") -> str:
    """「允许并不再询问」的粒度——与运行侧同一个函数（runtime.permissions。
    approval_match_key）：run_command 覆盖全部参数并绑定工作区，fetch_url 按域名，
    写文件按路径，浏览器动作按动作+目标；terminal 等高风险工具永不记忆（返回空串）。

    旧实现把 terminal 按工具名记：对第一条 shell 命令点"不再询问"之后，本回合
    任意后续 shell 命令都不再审批。
    """
    return approval_match_key(name, parsed, workspace=workspace)


def approval_required(
    *,
    name: str,
    match_key: str,
    remembered: set[str] | frozenset[str],
    approval_mode: str,
    readonly_command: bool = False,
    mcp_write: bool = False,
) -> bool:
    """这一个调用是否需要操作员决策——对话侧的唯一判定。

    规则只有一条：``off`` 不审（门控与预算仍生效）；``all`` 全审；其余档位审
    写工具、网络读取与非只读 MCP 工具；可证只读的 ``run_command`` 在非
    ``all`` 档免审；已记住的键（见 :func:`remember_key`）不再问。MCP 工具
    永不记忆（``remember_key`` 返回空串），所以非只读 MCP 每次都要审批。
    抽成纯函数是为了让这条判定可以被直接测试，而不是在流里再写一份。
    """
    if approval_mode == "off":
        return False
    if match_key and match_key in remembered:
        return False
    if approval_mode == "all":
        return True
    if name in APPROVAL_TOOLS or name in NETWORK_TOOLS or mcp_write:
        return not (name == "run_command" and readonly_command)
    return False


def approval_preview(ctx, name: str, parsed: dict[str, Any]) -> dict[str, Any]:
    """审批卡预览：不给执行结果，只给"将发生什么"。

    edit_file → 真实 diff（sandbox.edit_preview，什么都不写）；
    write_file → 真实 diff（diff_preview 对比当前文件）+ 路径/字符数/哈希；
    run_command → 完整 argv + cwd + 白名单判定；
    fetch_url → URL 与域名；其余工具返回空对象（不审批）。
    """
    sandbox = ctx.get("sandbox") if isinstance(ctx, dict) else None
    try:
        if name == "edit_file" and sandbox is not None:
            return sandbox.edit_preview(
                str(parsed.get("path") or ""),
                str(parsed.get("old_text") or ""),
                str(parsed.get("new_text") or ""),
            )
        if name == "write_file" and sandbox is not None:
            content = str(parsed.get("content") or "")
            path = str(parsed.get("path") or "")
            append = bool(parsed.get("append"))
            info: dict[str, Any] = {
                "path": path, "append": append, "chunk_chars": len(content),
            }
            try:
                # The preview and the handler share one rule for the bytes that
                # will be written: append merges the existing text, and refusals
                # (over-cap, directory, oversized append) carry the same codes.
                # Approving this card therefore approves exactly what executes;
                # sha256_before / created are the precondition checked again
                # right before dispatch in case the file drifts while waiting.
                prepared = sandbox.effective_write_content(path, content, append=append)
                info.update({
                    "path": prepared["path"],
                    "content_chars": len(prepared["content"]),
                    "content_sha256": prepared["sha256_after"],
                    "created": prepared["created"],
                    "append": append,
                    "chunk_chars": len(content),
                    "sha256_before": prepared["sha256_before"],
                    "precondition": prepared["precondition"],
                })
                try:
                    # diff_preview 与 write 同一 jail/归一化——审批所见即所写。
                    info.update(sandbox.diff_preview(prepared["path"], prepared["content"]))
                except AgentError as error:
                    info["preview_error"] = error.message
            except AgentError as error:
                info["preview_error"] = error.message
            return info
        if name == "run_command":
            return run_command_verdict(ctx, parsed)
        if name in ("fetch_url", "browser_inspect"):
            return fetch_url_info(parsed)
    except Exception as error:  # noqa: BLE001 — 预览失败也要让操作员看到原因
        return {"preview_error": getattr(error, "message", str(error))}
    return {}


def execute_chat_tool(
    registry: ToolRegistry,
    permissions: Permissions,
    budget: Budget,
    name: str,
    arguments: str | dict[str, Any],
    tool_call_id: str = "",
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """门 → 扣 read 预算 → 执行。

    返回 ``(observation, error)``：成功时 error 为 None；拒绝/失败时 observation
    为 None，error 带 code/message（调用方负责落链与下发）。
    """
    try:
        parsed = arguments if isinstance(arguments, dict) else json.loads(arguments or "{}")
    except ValueError:
        return None, {"code": "TOOL_ARGUMENTS_INVALID", "message": "arguments is not valid JSON"}
    if not isinstance(parsed, dict):
        return None, {"code": "TOOL_ARGUMENTS_INVALID", "message": "arguments must be an object"}
    decision = permissions.gate(name, parsed)
    if not decision.allowed:
        return None, {"code": decision.code or "TOOL_DENIED",
                      "message": decision.reason or "tool call refused by the host gate"}
    try:
        budget.charge_read(tool_call_id=tool_call_id, source="chat-tool")
    except AgentError as error:
        return None, {"code": error.code, "message": error.message}
    try:
        observation = registry.execute(name, parsed)
    except AgentError as error:
        # The dispatch happened and the handler could not prove its effect
        # either way. Flattening this to {code, message} is what used to let
        # the model re-propose the same call; the marker travels with the
        # error so the loop can apply ``runtime.tool_outcome``.
        unknown = classify_outcome(name, error)
        flat = {"code": error.code, "message": error.message}
        if unknown is not None:
            flat.update(unknown.chain_detail())
        return None, flat
    return observation.to_dict(), None
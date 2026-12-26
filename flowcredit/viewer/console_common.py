"""Shared console configuration: paths, static guard and model catalog.

Kept separate from the HTTP handler and the run manager so the security
helpers can be unit-tested and imported without constructing a server.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlparse
import urllib.request

__all__ = ["main"]

#: The first domain module. Scenarios still come from demo fixtures; the
#: vocabulary of the runtime already comes from the module registry.
DOMAIN_KEY = "finance-research"

VIEWER_DIR = Path(__file__).resolve().parent
#: The desktop shell points this at the user's Application Support directory:
#: a packaged .app bundle is read-only, and run records belong to the user.
RUNS_DIR = Path(os.environ.get("FCODE_RUNS_DIR") or (VIEWER_DIR / "runs"))
#: Browser screenshots/DOM live outside the workspace: they are host evidence,
#: not project files. The tool and this server must resolve the same root.
BROWSER_DIR = Path(
    os.environ.get("FCODE_BROWSER_DIR") or (Path(tempfile.gettempdir()) / "fcode-browser")
)
os.environ.setdefault("FCODE_MEMORY_DB", str(RUNS_DIR.parent / "memory" / "cases.sqlite"))


def app_config_dir() -> Path:
    """User-scoped config that is never under the static root.

    Desktop bundles already run with ``FCODE_RUNS_DIR`` in Application Support;
    the repo server would otherwise put ``chat-config.json`` next to the served
    assets, where a plain GET could download an API key.
    """
    override = os.environ.get("FCODE_CONFIG_DIR", "").strip()
    if override:
        base = Path(override).expanduser()
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "FixAccept"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "FixAccept"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "fcode"
    base.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_config(base)
    return base


def _legacy_config_roots() -> list[Path]:
    if sys.platform == "darwin":
        support = Path.home() / "Library" / "Application Support"
        # FCode is the pre-rename directory and still the desktop data dir;
        # FixAccept is the current CLI/console default. Either may hold the
        # operator's provider blocks from an older build.
        return [support / "FCode", support / "FixAccept"]
    if os.name == "nt":
        support = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return [support / "FCode", support / "FixAccept"]
    return [Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "fcode"]


def _read_config_document(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != "fcode.chat-config/v1":
        return None
    providers = {}
    for key, block in (raw.get("providers") or {}).items():
        if not isinstance(block, dict):
            continue
        normalized = str(key).strip().lower()
        if not normalized or not normalized.isascii() or not normalized.isalnum():
            continue
        clean = {
            name: value for name, value in block.items()
            if name in {
                "api_key", "model", "base_url", "label", "kind", "supports_effort",
                "input_price_microusd_per_mtok", "output_price_microusd_per_mtok",
                "cache_hit_price_microusd_per_mtok", "price_as_of", "price_source",
                "min_interval_seconds", "max_completion_tokens",
                "completion_field", "temperature_mode", "json_mode", "stream",
                "supports_tools", "supports_parallel_tools", "supports_reasoning",
                "supports_effort", "reasoning_field", "max_context_tokens",
                "max_output_tokens",
            } and isinstance(value, (str, int, float)) and str(value).strip() != ""
        }
        if clean:
            providers[normalized] = clean
    default = raw.get("default_model")
    result = {"version": "fcode.chat-config/v1", "providers": providers}
    if isinstance(default, str) and default.strip():
        result["default_model"] = default.strip().lower()
    return result


def _merge_provider_documents(target: dict, other: dict) -> bool:
    """Fill only missing providers/fields; an explicit target value always wins."""
    changed = False
    providers = target.setdefault("providers", {})
    for key, block in (other.get("providers") or {}).items():
        if key not in providers:
            providers[key] = dict(block)
            changed = True
            continue
        for field, value in block.items():
            if field not in providers[key] or str(providers[key][field]).strip() == "":
                providers[key][field] = value
                changed = True
    if not target.get("default_model") and other.get("default_model"):
        target["default_model"] = other["default_model"]
        changed = True
    return changed


def _write_owner_config(path: Path, document: dict) -> None:
    text = json.dumps(document, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _migrate_legacy_config(base: Path) -> None:
    """Keep saved providers reachable across old/new config directories.

    Renaming the product and the desktop shell's old data/config split left
    valid provider blocks in several places (``FCode/chat-config.json``,
    ``FCode/config/chat-config.json``, ``FixAccept/chat-config.json``). The
    first migration copied a whole file only when the destination was absent;
    an existing destination with only Kimi silently hid DeepSeek. This routine
    preserves the byte-for-byte first copy for a brand-new target, then fills
    only missing providers/fields from legacy copies — never overwriting an
    operator's explicit value and never echoing a key.
    """
    if os.environ.get("FCODE_SKIP_LEGACY_CONFIG_MIGRATION") == "1":
        return
    roots = [root for root in _legacy_config_roots() if root.is_dir()]
    if not roots:
        return
    target = base / "chat-config.json"
    target_resolved = target.resolve()
    candidate_files: list[Path] = []
    for root in roots:
        for relative in ("chat-config.json", Path("config") / "chat-config.json"):
            source = root / relative
            if source.is_file():
                try:
                    if source.resolve() != target_resolved:
                        candidate_files.append(source)
                except OSError:
                    continue
    if not target.exists():
        for source in candidate_files:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                os.chmod(target, 0o600)
                break
            except OSError:
                continue
    if not target.is_file():
        return
    current = _read_config_document(target)
    if current is None:
        # Never overwrite an unreadable/foreign target file.
        return
    changed = False
    for source in candidate_files:
        other = _read_config_document(source)
        if other is not None and _merge_provider_documents(current, other):
            changed = True
    if changed:
        try:
            _write_owner_config(target, current)
        except OSError:
            pass


CHAT_CONFIG_PATH = app_config_dir() / "chat-config.json"
LEGACY_CHAT_CONFIG = VIEWER_DIR / "chat-config.json"

#: Bodies larger than this are refused before reading; no endpoint needs more.
MAX_REQUEST_BODY = 1_048_576


def run_trace_path(runs_dir: Path | str, run_id: str) -> Path | None:
    """The trace file of one run, or None if the id would leave the runs dir.

    Traces are served through the API, not as static files: ``runs/`` only
    resolves as a static path when the runs directory happens to sit inside the
    viewer root (the development default), while the desktop bundle keeps its
    runs in Application Support. This is the single place that decides which
    file a run's trace is, and it refuses any id that is not exactly one
    directory name inside the runs dir.
    """
    name = str(run_id or "").strip()
    if not name or name.startswith(".") or name != Path(name).name:
        return None
    root = Path(runs_dir).resolve()
    try:
        resolved = (root / name / "trace.json").resolve()
    except OSError:
        return None
    if resolved.parent.name != name or root not in resolved.parents:
        return None
    return resolved


def forbidden_static_path(path: str) -> bool:
    """Paths the static handler must never serve (configs, databases, temp)."""
    name = Path(path).name
    return (
        name.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm"))
        or name.startswith("chat-config.json")
        or name.endswith(".tmp")
    )


def migrate_legacy_chat_config() -> None:
    """Move an older viewer/chat-config.json out of the static root, once."""
    if os.environ.get("FCODE_SKIP_LEGACY_CONFIG_MIGRATION") == "1":
        return
    if not LEGACY_CHAT_CONFIG.exists():
        return
    try:
        if not CHAT_CONFIG_PATH.exists():
            CHAT_CONFIG_PATH.write_text(
                LEGACY_CHAT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8",
            )
            os.chmod(CHAT_CONFIG_PATH, 0o600)
        LEGACY_CHAT_CONFIG.unlink()
    except OSError as error:
        print(f"[console] WARNING: could not migrate {LEGACY_CHAT_CONFIG}: {error}")

TERMINAL_STATUS = ("succeeded", "failed", "denied", "recovery_required")
#: Run statuses a review may be recorded against. ``stopped`` and ``error`` are
#: terminal in the console even though the task itself ends as ``failed``.
REVIEWABLE_STATUS = ("succeeded", "failed", "denied", "stopped", "error")
#: Statuses a finished run can be *recorded* with: the union of both terminal
#: sets above (``recovery_required`` ends a task but is not reviewable, and a
#: stopped run is reviewable but not terminal in the task sense). Anything else
#: found in a meta.json means the process died mid-flight, and history is
#: restored as ``stopped`` with a note — never as ``running``, because nobody
#: is doing that work any more.
FINISHED_STATUS = tuple(dict.fromkeys(TERMINAL_STATUS + REVIEWABLE_STATUS))


# ---------------------------------------------------------------- model catalog

#: Effort levels accepted for providers that expose reasoning effort.
EFFORT_LEVELS = ("low", "medium", "high")
EFFORT_LABELS = {"low": "低", "medium": "中", "high": "高"}
#: Local-endpoint probes are cheap but not free; cache the answer for 60s.
LOCAL_PROBE_TIMEOUT = 0.5
LOCAL_PROBE_TTL = 60.0
_local_probe_cache: dict[str, tuple[float, bool]] = {}


def _probe_local_endpoint(endpoint: str) -> bool:
    """Use the same local availability probe as Chat and every other surface."""
    from flowagent.providers.catalog import probe_local_endpoint

    return probe_local_endpoint(endpoint)


def _scaled_budget_for_prices(limits, price, max_completion_tokens: int) -> dict:
    """在操作者给定的硬上限内适配真实价格（创建与恢复共用）。

    成本和 token 顶都只能保持或收紧，绝不因 provider 的实际价格而抬高。
    这里只回答一个问题：这份上限能不能容纳**一次**完整预留。容纳不了时，
    在发起任何付费调用之前拒绝启动，并报告所需最低预算。

    容纳得了，调用次数就保持操作者声明的值。次数是宿主的防死循环护栏，
    不再按最坏花费折算：真实运行每次调用只用约一千输出 token，按全额输出
    上限折算会把 120,000 token 的预算压成 3 次调用，任务没跑完先被饿死。
    硬上限不会因此被突破——运行时每次调用仍然单独经过「已结算 + 本次最坏
    预留 ≤ 上限」这道门（``Budget.charge_call``）。
    """
    est_prompt_tokens = 6_000
    per_call_tokens = est_prompt_tokens + max_completion_tokens
    per_call_microusd = (
        est_prompt_tokens * price.input_microusd_per_mtok
        + max_completion_tokens * price.output_microusd_per_mtok
        + 999_999
    ) // 1_000_000
    if per_call_microusd <= 0:
        # 免费自定义端点（操作员显式定价 0）：成本不构成约束，只剩 token
        # 顶约束容量。此前这里直接整除会 ZeroDivisionError，把免费端点
        # 挡在运行与预算预览之外。
        affordable_calls = limits.max_tokens // per_call_tokens
    else:
        affordable_calls = min(
            limits.max_cost_microusd // per_call_microusd,
            limits.max_tokens // per_call_tokens,
        )
    if affordable_calls < 1:
        raise ValueError(
            "预算不足以容纳一次模型调用："
            f"至少需要 {per_call_microusd} µUSD 和 {per_call_tokens} tokens"
        )
    return {
        "max_calls": limits.max_calls,
        "max_reads": limits.max_reads,
        "max_cost_microusd": limits.max_cost_microusd,
        "max_tokens": limits.max_tokens,
    }


def settings_provider_env() -> dict[str, str]:
    """Provider values saved in the settings page, as preset environment names.

    One settings page configures both surfaces. Before this, a key typed in
    the app could answer a conversation but could never start a delegation:
    the model menu listed Kimi as unavailable while the settings card held its
    key. Read from disk on demand, so a save takes effect without a restart.
    """
    try:
        from flowagent.chat_config import load_chat_config
        from flowagent.providers.catalog import settings_as_env
    except ImportError:  # pragma: no cover — static mode
        return {}
    try:
        config = load_chat_config(CHAT_CONFIG_PATH)
    except Exception:  # noqa: BLE001 — a damaged settings file must not empty the menu
        return {}
    return settings_as_env(
        (config.get("providers") or {}), vision=config.get("vision"),
    )


def merged_provider_env(settings_env: dict | None = None) -> dict:
    """Environment and user settings with explicit environment taking priority.

    The import stays inside the function: the viewer must still start in
    *static* mode, where the flowagent package is not on the path at all.
    """
    import os

    try:
        from flowagent.providers.catalog import merged_env
    except ImportError:  # pragma: no cover — static mode keeps the plain environment
        return dict(os.environ)
    return merged_env(settings_env)


def model_catalog(local_endpoint: str | None, settings_env: dict | None = None) -> list[dict]:
    """The selectable-model list, enumerated from what the host configured.

    The menu's single source of truth is the provider catalog: the offline
    mock, the local endpoint probe, the built-in presets (kimi, deepseek) and
    every prefix declared in FCODE_OPENAI_COMPAT_PROVIDERS, plus whatever the
    settings page saved (environment > user settings > defaults). An endpoint
    appears the moment its configuration is complete; an incomplete one
    appears with the exact reason it is unavailable, naming the surface that
    has to be fixed. Creation re-checks the same facts and fails closed.
    """
    try:
        from flowagent.providers.catalog import provider_catalog
    except ImportError:  # pragma: no cover — static mode; /api/models needs live anyway
        return []
    return provider_catalog(
        settings_env=settings_provider_env() if settings_env is None else settings_env,
        local_endpoint=local_endpoint,
        local_probe=(lambda: _probe_local_endpoint(local_endpoint)) if local_endpoint else None,
    )

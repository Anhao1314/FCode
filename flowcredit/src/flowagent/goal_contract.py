"""Host-derived goal contract: what the user asked for, kept apart from how.

The chat model, the planner and the executor all propose implementation
choices. Those choices must never silently replace the user's requested
outcome. This module derives a small, deterministic, chain-safe contract from
the user's own words (or the objective when there is no separate user turn):

* required final deliverables and their kinds (video, audio, image, document,
  data, web, or an explicit named file);
* acceptance is a host probe, never a model assertion;
* implementation choices (HTML preview, rendering script, recorder page) are
  not required deliverables unless the user explicitly named them.

The contract is an input to the runtime's completion gate and to the model's
context (``goal_status``), not a plan. It does not choose tools, prompts or
steps for the model.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Mapping

__all__ = [
    "GOAL_CONTRACT_VERSION",
    "MAX_GOAL_CHARS",
    "derive_goal_contract",
    "goal_contract_for",
    "normalize_goal_contract",
    "origin_user_goal",
]

GOAL_CONTRACT_VERSION = "fcode.goal-contract/v1"
MAX_GOAL_CHARS = 2_000
MAX_DELIVERABLES = 8

#: Kind table. Order is deterministic: video, audio, image, document, data,
#: web. Extensions are lower-case. ``probe`` names the host verifier.
_KINDS: dict[str, dict[str, Any]] = {
    "video": {
        "label": "视频",
        "extensions": ("mp4", "webm", "mov", "mkv", "avi", "m4v"),
        "keywords": (r"视频", r"短片", r"影片", r"录像", r"\bvideo\b", r"\bclip\b",
                     r"\b(?:mp4|webm|mov|mkv|avi|m4v)\b"),
    },
    "audio": {
        "label": "音频",
        "extensions": ("mp3", "wav", "ogg", "m4a", "flac", "aac"),
        "keywords": (r"音频", r"音乐", r"配音", r"语音", r"\baudio\b", r"\bmusic\b", r"\bvoice\b",
                     r"\b(?:mp3|wav|ogg|m4a|flac|aac)\b"),
    },
    "image": {
        "label": "图片",
        "extensions": ("png", "jpg", "jpeg", "webp", "bmp", "gif", "svg"),
        "keywords": (r"图片", r"图像", r"海报", r"封面", r"照片", r"插画",
                     r"\bimage\b", r"\bpicture\b", r"\bphoto\b", r"\bposter\b",
                     r"\b(?:png|jpe?g|webp|gif|bmp)\b"),
    },
    "document": {
        "label": "文档",
        "extensions": ("md", "markdown", "txt", "pdf", "docx", "rtf"),
        "keywords": (r"报告", r"文档", r"论文", r"说明文件", r"\breport\b",
                     r"\bdocument\b", r"\breadme\b", r"\b(?:pdf|docx|markdown)\b"),
    },
    "data": {
        "label": "数据文件",
        "extensions": ("csv", "tsv", "json", "jsonl", "xlsx", "xls"),
        "keywords": (r"数据表", r"表格文件", r"\bcsv\b", r"\bexcel\b", r"\bxlsx\b"),
    },
    "web": {
        "label": "网页",
        "extensions": ("html", "htm"),
        "keywords": (r"网页", r"页面", r"网站", r"\bwebpage\b", r"\bweb page\b",
                     r"\bwebsite\b", r"\bhtml\b"),
    },
}

#: Extensions that map to a generic existing-file deliverable when explicitly
#: named after a creation verb. (Known media kinds take precedence.)
_FILE_EXTENSIONS = (
    "py", "js", "ts", "tsx", "jsx", "sh", "css", "sql", "zip", "tar", "gz",
    "yaml", "yml", "toml", "ini", "log", "diff", "patch",
)
_ALL_EXTENSIONS = tuple(dict.fromkeys(
    ext for meta in _KINDS.values() for ext in meta["extensions"]
)) + _FILE_EXTENSIONS
_EXT_TO_KIND: dict[str, str] = {
    ext: kind for kind, meta in _KINDS.items() for ext in meta["extensions"]
}
for _ext in _FILE_EXTENSIONS:
    _EXT_TO_KIND.setdefault(_ext, "file")

_CREATE_VERB = re.compile(
    r"(?:改做|改为|改成|换成|换为|给我|只要|另加|附上|再加|加上|再做|生成|创建|新建|制作|输出|导出|保存|写入|产出|渲染|录制|拍摄|编辑|合成|实现|开发|"
    r"做完|做一个|做个|写一份|写一个|写个|写|编写|整理成|转成|转换为|"
    r"\b(?:generate|create|make|produce|render|record|export|save|write|output|"
    r"switch to|change to|give me|add|build|draw|design|develop|compose|convert|transcode)\b)",
    re.IGNORECASE,
)
_REFERENCE_BEFORE = re.compile(
    r"(?:参考|读取|输入|使用|基于|依据|根据|from|read|using|based\s+on|input)\s*$",
    re.IGNORECASE,
)
_CLAUSE_SPLIT = re.compile(r"[。；;！!？?\n,，]+")
# Interpret revisions before scanning for output nouns. A cancelled clause
# must not become a positive requirement merely because it contains "生成".
_NEGATIVE = re.compile(
    r"^(?:请|我)?(?:不要再?|不用再?|不需要再?|无需|取消|放弃|别再?|停止|不做|去掉)"
    r"|^(?:please\s+)?(?:do not|don't|no longer|cancel|skip|drop|stop)\b", re.I,
)
_REPLACE = re.compile(
    r"(?:改做|改成|改为|换成|换为|只要|\b(?:switch to|change to|instead make|instead create)\b)", re.I,
)
_ADDITIVE = re.compile(r"^(?:另外|还要|再加|再做|再生成|另加|加上|附上|同时|并且|also\b|add\b)", re.I)


def _positive_clauses(text: str) -> list[str]:
    clauses = []
    for raw in _CLAUSE_SPLIT.split(text):
        part = _URL_RE.sub(" ", raw).strip()
        if not part:
            continue
        replacement = _REPLACE.search(part)
        if _NEGATIVE.match(part) and not replacement:
            continue
        if replacement and not re.match(r"^(?:不要|不用|别)(?:改|换)", part):
            part = part[replacement.start():]
            clauses.clear()
        if not _NEGATIVE.match(part):
            clauses.append(part)
    return clauses


def _withdraws_goal(text: str) -> bool:
    return any(_NEGATIVE.match(c.strip()) and (
        any(_kind_mentioned(c, k) for k in _KINDS) or _PATH_RE.search(c)
        or re.fullmatch(r"(?:取消|停止|算了|不用了|不做了|别做了|取消任务|cancel|stop)", c.strip(), re.I)
    ) for c in _CLAUSE_SPLIT.split(text))


_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:"
    + "|".join(sorted(_ALL_EXTENSIONS, key=len, reverse=True))
    + r"))(?=$|[\s\"'“”‘’、；;，,。：:）)\]】]|[\u4e00-\u9fff])",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
#: "视频播放器 / 图片编辑器" mention a product built around a kind, not the kind
#: itself. Stop those suffixes from turning into a deliverable requirement.
_KIND_USE_SUFFIX = {
    "video": re.compile(
        r"^(?:播放器|播放|编辑|编辑器|处理|分析|识别|推荐|压缩|上传|下载|生成模型|模型|"
        r"软件|应用|平台|工具|服务|player|editor|app|tool|service|model)",
        re.IGNORECASE,
    ),
    "audio": re.compile(
        r"^(?:播放器|播放|编辑|编辑器|处理|识别|合成|软件|应用|平台|工具|服务|"
        r"player|editor|app|tool|service|model)",
        re.IGNORECASE,
    ),
    "image": re.compile(
        r"^(?:浏览器|查看器|编辑|编辑器|处理|识别|压缩|分类|软件|应用|平台|工具|服务|"
        r"viewer|editor|browser|app|tool|service|model)",
        re.IGNORECASE,
    ),
    "web": re.compile(
        r"^(?:服务器|框架|模板|组件|爬虫|抓取|分析|server|framework|template|scraper)",
        re.IGNORECASE,
    ),
}


def _clean_text(value: Any) -> str:
    return str(value or "").strip()[:MAX_GOAL_CHARS]


def _normalise_path(raw: str) -> str | None:
    text = str(raw or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        return None
    while text.startswith("./"):
        text = text[2:]
    path = PurePosixPath(text)
    if (path.is_absolute() or not path.parts or text.startswith("~")
            or any(part in ("", ".", "..") for part in path.parts)):
        return None
    return "/".join(path.parts)


_REFERENCE_NEAR = re.compile(
    r"(?:读取|输入|参考|基于|依据|使用|从|来自|read|using|input|from|based\s+on)\s*$",
    re.IGNORECASE,
)


def _kind_mentioned(clause: str, kind: str) -> bool:
    suffix = _KIND_USE_SUFFIX.get(kind)
    for pattern in _KINDS[kind]["keywords"]:
        for match in re.finditer(pattern, clause, re.IGNORECASE):
            if match.start() > 0 and clause[match.start() - 1] == ".":
                # A kind word that is only a filename extension ("data.csv")
                # was already handled by explicit-path extraction.
                continue
            before = clause[max(0, match.start() - 18):match.start()]
            if _REFERENCE_NEAR.search(before):
                continue
            if suffix is not None:
                tail = clause[match.end():match.end() + 12]
                if suffix.match(tail.strip()):
                    continue
            return True
    return False


def _deliverable(kind: str, path: str = "") -> dict[str, Any]:
    if kind in _KINDS:
        meta = _KINDS[kind]
        extensions = list(meta["extensions"])
        label = meta["label"]
    else:
        kind = "file"
        extensions = list(_FILE_EXTENSIONS)
        label = "文件"
    ident = kind if not path else f"{kind}:{path}"
    return {
        "id": ident[:120],
        "kind": kind,
        "label": label,
        "path": path,
        "required": True,
        "extensions": extensions,
        "acceptance": "host-probe",
    }


def derive_goal_contract(goal_text: str, *, source: str = "objective") -> dict[str, Any] | None:
    """Derive a deterministic contract from the user's goal text.

    Returns ``None`` when the text does not ask for a concrete deliverable.
    Implementation words such as "HTML" alone are not treated as a video/image
    requirement; a requested kind or an explicitly named output file is.
    """
    text = _clean_text(goal_text)
    if not text:
        return None
    deliverables: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, path: str = "") -> None:
        if len(deliverables) >= MAX_DELIVERABLES:
            return
        key = (kind, path)
        if key in seen:
            return
        seen.add(key)
        deliverables.append(_deliverable(kind, path))

    for clause in _positive_clauses(text):
        has_create = bool(_CREATE_VERB.search(clause))
        explicit_kinds: set[str] = set()
        if has_create:
            for match in _PATH_RE.finditer(clause):
                path = _normalise_path(match.group(1))
                if path is None:
                    continue
                before = clause[max(0, match.start() - 26):match.start()]
                if _REFERENCE_BEFORE.search(before):
                    continue
                if not _CREATE_VERB.search(before):
                    continue
                ext = path.rsplit(".", 1)[-1].lower()
                kind = _EXT_TO_KIND.get(ext)
                if kind is None:
                    continue
                add(kind, path)
                explicit_kinds.add(kind)
        if has_create:
            for kind in _KINDS:
                if kind in explicit_kinds:
                    continue
                if _kind_mentioned(clause, kind):
                    add(kind)
    if not deliverables:
        return None
    return {
        "version": GOAL_CONTRACT_VERSION,
        "statement": text,
        "deliverables": deliverables,
        "source": "user-goal" if source == "user-goal" else "objective",
    }


def origin_user_goal(origin_thread: Mapping[str, Any] | None) -> str:
    """The authoritative user goal frozen in a chat origin, if any.

    Prefer the most recent user turn that actually names a requested
    deliverable; a follow-up such as "为什么出错" or "继续" must not erase the
    earlier goal. If no user turn names a deliverable, return the last user
    turn verbatim so callers can still fall back to the execution objective.
    """
    if not isinstance(origin_thread, Mapping):
        return ""
    messages = origin_thread.get("messages")
    if not isinstance(messages, list):
        return ""
    last_user = ""
    additions: list[str] = []
    for item in reversed(messages):
        if not isinstance(item, Mapping) or item.get("role") != "user":
            continue
        text = _clean_text(item.get("text"))
        if not text:
            continue
        if not last_user:
            last_user = text
        if derive_goal_contract(text, source="user-goal") is not None:
            additions.append(text)
            if not _ADDITIVE.match(text) or _REPLACE.search(text) or _withdraws_goal(text):
                break
        elif _withdraws_goal(text):
            # Never resurrect a superseded request through objective fallback.
            return "；".join(reversed(additions)) if additions else text
    if not additions:
        return last_user
    combined = "；".join(reversed(additions))
    if len(combined) > MAX_GOAL_CHARS:
        raise ValueError("多轮目标过长，请在确认卡中明确最终交付物")
    return combined


def goal_contract_for(
    *,
    user_goal: str = "",
    objective: str = "",
    source: str = "objective",
) -> dict[str, Any] | None:
    """Prefer the user's own words; fall back to the execution objective.

    A model-written objective may add detail or even narrow the plan; when the
    original user turn is available it is authoritative. If the user's turn is
    too vague to name a deliverable (e.g. "继续"), the objective is the only
    concrete text left, so it is used as a fallback.
    """
    primary_text = _clean_text(user_goal)
    if primary_text:
        primary = derive_goal_contract(primary_text, source="user-goal")
        if primary is not None:
            return primary
        if _withdraws_goal(primary_text):
            raise ValueError("原交付目标已取消，请重新确认当前需要交付的内容")
    secondary = _clean_text(objective)
    if secondary and secondary != primary_text:
        secondary_contract = derive_goal_contract(secondary, source=source)
        if secondary_contract is not None:
            return secondary_contract
    return None


def normalize_goal_contract(raw: Any) -> dict[str, Any] | None:
    """Validate a stored contract; fail closed on malformed shapes."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("goalContract must be an object")
    version = raw.get("version")
    if version != GOAL_CONTRACT_VERSION:
        raise ValueError("unsupported goalContract version")
    statement = raw.get("statement")
    if not isinstance(statement, str) or not statement.strip():
        raise ValueError("goalContract.statement must be a non-empty string")
    if len(statement) > MAX_GOAL_CHARS:
        raise ValueError(f"goalContract.statement exceeds {MAX_GOAL_CHARS} characters")
    items = raw.get("deliverables")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_DELIVERABLES:
        raise ValueError("goalContract.deliverables must contain 1 to 8 entries")
    deliverables: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("goalContract deliverable must be an object")
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in _KINDS and kind != "file":
            raise ValueError(f"unsupported goalContract deliverable kind: {kind!r}")
        path = _normalise_path(str(item.get("path") or ""))
        if item.get("path") not in (None, "") and path is None:
            raise ValueError("goalContract deliverable path must stay inside the workspace")
        path = path or ""
        key = (kind, path)
        if key in seen:
            continue
        seen.add(key)
        expected = _deliverable(kind, path)
        expected["required"] = bool(item.get("required", True))
        deliverables.append(expected)
    if not deliverables:
        raise ValueError("goalContract has no unique deliverables")
    return {
        "version": GOAL_CONTRACT_VERSION,
        "statement": statement.strip(),
        "deliverables": deliverables,
        "source": str(raw.get("source") or "objective")[:40],
    }

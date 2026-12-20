"""Local Work investigations. Never promote a run or approve a patch here."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path, cap):
    if path.is_symlink() or not path.is_file():
        raise ValueError("缺少原始记录")
    with path.open("rb") as f:
        raw = f.read(cap + 1)
    if len(raw) > cap:
        raise ValueError("记录超过检查上限")
    return raw


def _check_commit(folder, trace, head):
    """Exported terminal fields are outside the event chain. Bind them to Work."""
    from flowagent.core.hashing import digest

    path = folder / "task.sqlite"
    if not path.is_file() or any(Path(str(path) + suffix).is_symlink()
                                 for suffix in ("", "-wal", "-shm", "-journal")):
        raise ValueError("任务记录不可用")
    task_id = trace["task"]["id"]
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute("SELECT head_hash, body, body_hash, sequence, status FROM task "
                         "WHERE id=? AND length(body)<=16777216", (task_id,)).fetchone()
    if row is None or row[0] != head:
        raise ValueError("任务链头不一致")
    body = json.loads(row[1])
    if (digest(body) != row[2] or row[2] != trace["events"][-1]["payload"]["body_hash"]
            or body["id"] != task_id or body["sequence"] != row[3] or body["status"] != row[4]
            or row[3] != len(trace["events"])):
        raise ValueError("任务快照不一致")
    fields = ("status", "sequence", "failure", "result")
    expected = {k: body.get(k) for k in fields}
    events = trace["events"]
    # Older drivers exported the failure payload but persisted it only in
    # the event immediately preceding task_failed. Require that exact payload
    # and a verified chain bound to the stored head. Never rewrite old data.
    if (row[4] == "failed" and expected["result"] is None and len(events) >= 2
            and events[-1]["type"] == "task_failed"
            and events[-2]["type"] == "capability_failed"):
        from flowagent.trajectory.exporter import verify_trace

        partial = events[-2]["payload"]["detail"]
        final = events[-1]["payload"]["detail"]
        if (verify_trace(trace)["head_hash"] != head
                or partial.get("status") not in ("failed", "cancelled")
                or not partial.get("child_run_id")
                or partial["child_run_id"] != final.get("child_run_id")
                or partial.get("stage") != final.get("stage")
                or partial.get("reason") != final.get("code")
                or (expected["failure"] or {}).get("code") != (final.get("code") or "CAPABILITY_FAILED")):
            raise ValueError("历史能力失败证据不一致")
        expected["result"] = partial
    if digest(expected) != digest({k: trace["terminal"].get(k) for k in fields}):
        raise ValueError("交付结果与任务记录不一致")


def _artifacts(terminal):
    result = terminal.get("result") or {}
    failure = terminal.get("failure") or {}
    goal = result.get("goal") or failure.get("goal") or {}
    required = [r.get("evidence") or {} for r in (goal.get("required") or [])[:20]
                if isinstance(r, dict)]
    seen = set()
    items = []
    candidates = required + (goal.get("artifacts") or [])[:20]
    candidates += (result.get("results") or [])[:20] + [result.get("artifact"), result]
    for a in candidates:
        if not isinstance(a, dict):
            continue
        name = a.get("path")
        if not isinstance(name, str) or not name or len(name) > 400 or name in seen:
            continue
        seen.add(name)
        digest = str(a.get("sha256") or "")
        items.append({"path": name, "sha256": digest if re.fullmatch("[a-f0-9]{64}", digest) else ""})
        if len(items) >= 8:
            break
    return items


def _inspect(root, items):
    from flowagent.tools.general.artifact_probe import _inside, probe_artifact
    deadline = time.monotonic() + 12
    remaining = 512 * 1024 * 1024
    for item in items:
        name = item["path"]
        item.update(state="unknown", note="缺少原件或超出检查范围")
        if root.is_symlink() or not root.is_dir() or time.monotonic() >= deadline:
            continue
        try:
            path = _inside(root, name)
            if not path or not path.is_file() or path.is_symlink():
                continue
            size = path.stat().st_size
            if size > remaining:
                continue
            remaining -= size
            check = probe_artifact(root, name, deadline=deadline)
            actual = check.get("sha256") or ""
            item.update(observed=actual, probe=check.get("probe"), video=check.get("video") or {})
            if not actual:
                item["note"] = check.get("reason") or "无法核验原件"
            elif item["sha256"] and item["sha256"] != actual:
                item.update(state="changed", note="与交付时的文件摘要不同")
            elif not check.get("verified"):
                item.update(state="unverified", note=check.get("reason") or "检查未通过")
            elif not item["sha256"]:
                item["note"] = "可读取，缺少历史摘要，无法确认是原件"
            else:
                note = "摘要相符，视频抽样有变化" if item["video"] else "摘要相符，基础文件检查通过"
                item.update(state="sampled", note=note)
        except (ValueError, OSError, RuntimeError, KeyError):
            item["note"] = "无法完成原件检查"


def _plan(evidence):
    """Draft a test plan, never a command. No model or tools are dispatched."""
    steps = []
    if evidence["chain"] != "intact":
        steps.append("先核对原始轨迹和任务标识，证据不完整时暂停验收。")
    if evidence["status"] != "succeeded":
        steps.append("复现终止点 " + (evidence["failure"] or evidence["status"]) + "，保留失败样本，与修复后同一输入对照。")
    if any(a.get("video") or a["path"].lower().endswith((".avi", ".mp4", ".webm", ".mov", ".mkv"))
           for a in evidence["artifacts"]):
        steps += ["对照原片与候选的首、中、尾帧，逐项核对主体、动作和时长。",
                  "以全黑、静止和仅有文件头的样本作负对照，正常动态视频作回归对照。"]
    elif evidence["artifacts"]:
        steps.append("逐项对照交付摘要与需求，在隔离副本中复现，并以缺失或错误文件作负对照。")
    else:
        steps.append("补充可复现输入与预期行为，用同一测试对照基线和候选，再跑受影响的回归测试。")
    return steps


class WorkCases:
    def __init__(self, manager, chat):
        self.manager = manager
        self.chat = chat
        self.root = Path(manager.runs_dir).resolve()
        self.db = self.root.parent / "governance-cases.sqlite"
        self.lock = threading.Lock()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY, thread TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL, updated TEXT NOT NULL, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS checks (
                    seq INTEGER PRIMARY KEY, id TEXT NOT NULL, at TEXT NOT NULL,
                    evidence TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS case_checks ON checks(id,seq);
            """)

    def _capture(self, rid, run):
        folder = self.root / rid
        path = folder / "trace.json"
        data = dict(runId=rid, status=run.status, objective=str(run.objective)[:800],
                    project=str(getattr(run, "project_id", "") or "")[:120],
                    trace="", chain="unknown", artifacts=[], failure="", head="")
        try:
            if folder.is_symlink() or folder.resolve() != folder:
                raise ValueError("无效运行目录")
            raw = _read(path, 16 * 1024 * 1024)
            data["trace"] = _sha(raw)
            trace = json.loads(raw)
            terminal = trace.get("terminal") or {}
            if (not run.task_id or trace["task"]["id"] != run.task_id or
                    terminal.get("status") != run.status):
                raise ValueError("运行与轨迹不一致")
            proof = self.manager.runtime.verify_trace(trace)
            if proof.get("verified") is not True:
                raise ValueError("链未核实")
            _check_commit(folder, trace, proof["head_hash"])
            from flowagent.delivery import delivery_result
            items = _artifacts({**terminal, "result": delivery_result(trace)})
            _inspect(folder / "workspace", items)
            if folder.is_symlink() or _sha(_read(path, 16 * 1024 * 1024)) != data["trace"]:
                raise ValueError("检查期间轨迹变化")
            _check_commit(folder, trace, proof["head_hash"])
            data.update(chain="intact", head=str(proof["head_hash"])[:64], artifacts=items,
                        failure=str((terminal.get("failure") or {}).get("code") or "")[:96])
        except Exception as exc:
            # Incomplete history is itself an investigation, never a pass.
            data["error"] = type(exc).__name__
        data["plan"] = _plan(data)
        return data

    def open(self, rid, *, recheck=False):
        if not isinstance(rid, str) or not re.fullmatch(r"run-[a-zA-Z0-9_.-]{1,100}", rid):
            raise ValueError("无效运行编号")
        if not self.lock.acquire(blocking=False):
            raise ValueError("正在复核其他交付，请稍后再试")
        try:
            with closing(sqlite3.connect(self.db)) as db, db:
                previous = db.execute("SELECT thread FROM cases WHERE id=?", (rid,)).fetchone()
                if previous and not recheck:
                    return self.detail(rid)
                if recheck and not previous:
                    raise ValueError("案例不存在")
                run = self.manager.get(rid)
                if not run or not run.finished or run.status not in (
                        "failed", "succeeded", "denied", "stopped", "cancelled", "error"):
                    raise ValueError("仅支持已结束的 Work 运行")
                version = getattr(run, "version", None)
                data = self._capture(rid, run)
                if (self.manager.get(rid) is not run or not run.finished
                        or run.status != data["status"] or getattr(run, "version", None) != version):
                    raise ValueError("运行已经变化，请刷新")
                state = "待人工复核"
                if data["chain"] != "intact" or not data["artifacts"]:
                    state = "证据不足"
                if data["status"] != "succeeded":
                    state = "待排查"
                elif any(a["state"] != "sampled" for a in data["artifacts"]):
                    state = "原件待核实"
                stamp = _now()
                if not previous:
                    title = data["objective"][:72] or rid
                    thread = self.chat.create_investigation(title)
                    db.execute("INSERT INTO cases VALUES(?,?,?,?,?)", (rid, thread, title, stamp, state))
                else:
                    db.execute("UPDATE cases SET updated=?,state=? WHERE id=?", (stamp, state, rid))
                db.execute("INSERT INTO checks(id,at,evidence) VALUES(?,?,?)",
                           (rid, stamp, json.dumps(data, ensure_ascii=False)))
        finally:
            self.lock.release()
        return self.detail(rid)

    def detail(self, rid=None, *, thread=None):
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute("SELECT id,thread,title,updated,state FROM cases WHERE "
                             + ("thread=?" if thread else "id=?"), (thread or rid,)).fetchone()
            if not row:
                return None
            checks = db.execute("SELECT seq,at,evidence FROM checks WHERE id=? ORDER BY seq DESC LIMIT 10",
                                (row[0],)).fetchall()
        return dict(id=row[0], thread=row[1], title=row[2], updated=row[3], state=row[4],
                    evidence=json.loads(checks[0][2]),
                    history=[dict(seq=n, at=at, trace=json.loads(body)["trace"],
                                  artifacts=[a["state"] for a in json.loads(body)["artifacts"]])
                             for n, at, body in checks])

    def recent(self, offset=0):
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT id,thread,title,updated,state FROM cases "
                              "ORDER BY updated DESC,id LIMIT 21 OFFSET ?", (offset,)).fetchall()
        return {"items": [dict(id=r, thread=t, title=s, updated=u, state=v)
                          for r,t,s,u,v in rows[:20]], "more": len(rows)>20}


def post_work_case(handler):
    service = getattr(handler, "work_cases", None)
    if not service:
        return handler._json({"error": "治理案例服务不可用"}, 503)
    body = handler._read_body()
    if not isinstance(body, dict) or set(body) - {"runId", "recheck"} or type(body.get("recheck", False)) is not bool:
        return handler._json({"error": "无效的交接请求"}, 400)
    try:
        return handler._json(service.open(body.get("runId"), recheck=body.get("recheck", False)))
    except ValueError as exc:
        return handler._json({"error": str(exc)}, 409)

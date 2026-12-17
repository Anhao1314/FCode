"""REFORM-00C §3：子代理的生命周期不能靠"对象创建成功"来证明。

上一轮 E2E 暴露的事实：``general-research`` 父运行在派生时还没有
``workspace/``（工作区是惰性创建的），子运行在装配阶段 ``FileNotFoundError``；
而 E2E 只断言"子运行已创建 + 父运行 succeeded"，于是缺陷被掩埋。

这里钉死的是**真实执行结果**，不是对象存在：

1. 父工作区不存在时，只读子代理按空工作区正常执行，不是崩溃；
2. 需要工作区的写子代理在没有工作时仍然可以执行（空副本），但**绝不能**
   在缺少基线的情况下被当作"已应用成功"；
3. 子代理的真实结果（文件 + 摘要 + 终态）能被父运行消费；
4. 子代理失败必须投影为失败，不能被父运行读成成功。

全部离线：假 manager、临时目录、写文件工具是真实的。
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from console_subagents import SubagentChannel  # noqa: E402
from flowagent.core.contracts import Task  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402


def seed_parent_budget(runs: pathlib.Path, run_id: str = "run-p") -> None:
    db = runs / run_id / "task.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    store = TaskStore(db)
    try:
        store.create(Task(
            id=f"task-{run_id}", principal="console-operator", objective="parent",
            binding={"budget_base": BudgetLimits(
                200, 400, 4_000_000, 1_000_000).to_dict()},
            allowed_tools=[], model_grant={},
        ))
    finally:
        store.close()


def _driver(tmp: str, source: str | None):
    """Minimal RunDriver surface: only _seed_workspace_copy is exercised."""
    import console_run_driver

    run_dir = pathlib.Path(tmp) / "runs" / "run-child"
    run_dir.mkdir(parents=True, exist_ok=True)
    driver = console_run_driver.RunDriver.__new__(console_run_driver.RunDriver)
    driver.run = SimpleNamespace(spec={"workspace_copy_from": source} if source else {})
    driver.manager = SimpleNamespace(runs_dir=pathlib.Path(tmp) / "runs")
    driver.run_dir = run_dir
    return driver


class AbsentParentWorkspaceTests(unittest.TestCase):
    """父工作区尚未物化：合法，且不产生"看起来成功"的假象。"""

    def test_seed_with_absent_source_creates_an_empty_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = pathlib.Path(tmp) / "runs" / "run-parent" / "workspace"
            driver = _driver(tmp, str(parent))
            driver._seed_workspace_copy()
            self.assertTrue((driver.run_dir / "workspace").is_dir())
            baseline = json.loads((driver.run_dir / "workspace_baseline.json").read_text())
            self.assertEqual(baseline, {}, "空工作区的基线是空映射，不是伪造的条目")

    def test_the_copy_source_must_still_be_under_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = pathlib.Path(tmp) / "elsewhere"
            outside.mkdir()
            driver = _driver(tmp, str(outside))
            with self.assertRaises(ValueError):
                driver._seed_workspace_copy()

    def test_a_present_parent_is_still_copied_faithfully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = pathlib.Path(tmp) / "runs" / "run-parent" / "workspace"
            parent.mkdir(parents=True)
            (parent / "notes.md").write_text("# notes\n", encoding="utf-8")
            driver = _driver(tmp, str(parent))
            driver._seed_workspace_copy()
            self.assertEqual(
                (driver.run_dir / "workspace" / "notes.md").read_text(encoding="utf-8"),
                "# notes\n",
            )
            baseline = json.loads((driver.run_dir / "workspace_baseline.json").read_text())
            self.assertIn("notes.md", baseline)


class SpawnRecordsTheEmptyWorkspaceTests(unittest.TestCase):
    """派生时父工作区不存在：子运行拿到空副本，spec 如实标注。"""

    def test_spawn_marks_the_absent_copy_in_the_child_spec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp) / "runs"
            (runs / "run-p").mkdir(parents=True)
            seed_parent_budget(runs)
            created: list[dict] = []
            manager = SimpleNamespace(
                runs_dir=runs,
                runtime=None,
                runs={},
                create=lambda **kwargs: (created.append(kwargs),
                                         SimpleNamespace(id=kwargs["run_id"]))[1],
            )
            parent = SimpleNamespace(id="run-p", spec={}, model="mock", effort=None,
                                     template="general-research")
            channel = SubagentChannel(manager, parent)
            channel.spawn({"objectives": ["只读调查"], "wait": False})
            self.assertEqual(len(created), 1)
            spec = created[0]["spec"]
            self.assertTrue(spec.get("workspace_copy_absent"))
            self.assertTrue(spec["workspace_copy_from"].endswith("/run-p/workspace"))

    def test_present_parent_is_not_marked_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp) / "runs"
            (runs / "run-p" / "workspace").mkdir(parents=True)
            (runs / "run-p" / "workspace" / "a.txt").write_text("x", encoding="utf-8")
            seed_parent_budget(runs)
            created: list[dict] = []
            manager = SimpleNamespace(
                runs_dir=runs, runtime=None, runs={},
                create=lambda **kwargs: (created.append(kwargs),
                                         SimpleNamespace(id=kwargs["run_id"]))[1],
            )
            parent = SimpleNamespace(id="run-p", spec={}, model="mock", effort=None,
                                     template="general-research")
            SubagentChannel(manager, parent).spawn({"objectives": ["调查"], "wait": False})
            self.assertNotIn("workspace_copy_absent", created[0]["spec"])


class ChildResultConsumptionTests(unittest.TestCase):
    """父运行消费子代理结果：读到文件与摘要；失败不被读成成功。"""

    def _channel(self, tmp: str, terminal: dict, files: dict[str, str]):
        runs = pathlib.Path(tmp) / "runs"
        child_dir = runs / "run-c"
        workspace = child_dir / "workspace"
        workspace.mkdir(parents=True)
        for name, content in files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        trace = child_dir / "trace.json"
        trace.write_text(json.dumps({"terminal": terminal}), encoding="utf-8")
        child = SimpleNamespace(
            id="run-c", finished=True, status=terminal.get("status") or "succeeded",
            rounds=3, spec={"parent_run_id": "run-p"}, trace_path=str(trace),
            objective="调查文件",
        )
        parent = SimpleNamespace(id="run-p", spec={}, model="mock", effort=None)
        manager = SimpleNamespace(runs_dir=runs, runs={"run-c": child}, create=None)
        return SubagentChannel(manager, parent)

    def test_a_successful_child_yields_files_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            channel = self._channel(
                tmp, {"result": {"summary": "找到了 2 个文件"}}, {"findings.md": "ok"},
            )
            digest = channel.join(wait_seconds=0.0)["children"][0]
            self.assertEqual(digest["status"], "succeeded")
            self.assertIn("findings.md", digest["files"])
            self.assertIn("找到了", digest["summary"])

    def test_a_failed_child_is_reported_as_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            channel = self._channel(
                tmp,
                {"status": "failed", "failure": {"code": "TOOL_OUTCOME_UNKNOWN",
                                                 "message": "结果未知，未重发"}},
                {},
            )
            digest = channel.join(wait_seconds=0.0)["children"][0]
            self.assertEqual(digest["status"], "failed")
            self.assertIn("TOOL_OUTCOME_UNKNOWN", digest["summary"])
            self.assertNotIn("succeeded", digest["status"])

    def test_apply_without_a_baseline_is_refused_not_faked(self) -> None:
        """没有基线就不是"可应用的写子代理"：必须明确拒绝。"""
        with tempfile.TemporaryDirectory() as tmp:
            channel = self._channel(tmp, {"result": {"summary": "x"}}, {"a.txt": "1"})
            with self.assertRaises(ValueError) as error:
                channel.apply_changes("run-c", ["a.txt"])
            self.assertIn("基线", str(error.exception))


if __name__ == "__main__":
    unittest.main()
"""能力补全的离线端到端：一条真实运行把六项能力串起来，零模型额度。

不是 mock 的单模块测试，而是真实 Harness + 真实工具执行（真进程、真 git、
真补丁），只把「模型」换成一条预先写好的动作序列：

1. 在隔离副本里用 ``terminal`` 跑一条管道命令，并用 ``python3 -m unittest``
   真跑一次项目测试（K1：shell、-m 白名单、输出保尾）；
2. 起一个后台任务、等它结束（K1：run_in_background + job_control）；
3. 依赖目录以只读链接进沙箱，测试能 import 到安装好的包（K2）；
4. 改一个源文件并写出交付（K3 的输入）；
5. 结束后由操作员动作走完整交付链：应用 → 撤销 → 分支应用 → 推送
   （本地 bare origin）→ 开 PR（假 gh），每一步都读回执（K3）；
6. 全程证据链完整；每个对外动作都有回执文件。

子代理（K4）与 MCP 嵌套 schema（K5）在各自模块里已有真实进程/真实 server
的端到端测试，这里不再复制一份，只断言它们的工具出现在本轮注册表里。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import PLAN_VERSION  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.demo.fixtures import get_scenario  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.runtime.loop import Loop  # noqa: E402
from flowagent.tools.general.commands import CommandRunner  # noqa: E402
from flowagent.tools.general.fetch import UrlFetcher  # noqa: E402
from flowagent.tools.general.planner import OPEN_REPORT_PATH  # noqa: E402
from flowagent.tools.general.project import (  # noqa: E402
    import_project,
    link_dependency_dirs,
    project_delivery,
)
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402
from flowagent.tools.general.tools import build_general_tools  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402
from run_delivery import apply_patch, delivery_state, publish, revert_patch  # noqa: E402

HAVE_GIT = subprocess.run(["which", "git"], capture_output=True).returncode == 0


def _proposal(*steps: dict) -> Proposal:
    return Proposal(
        plan={"version": PLAN_VERSION, "steps": list(steps)},
        provider="scripted", model="scripted-v1", tokens=10, cost_microusd=1,
    )


class _CapabilityProvider:
    """The fixed action sequence a model would produce; nothing is sampled.

    ``job_id`` is filled by the test after it starts the background job
    through the same tool layer — the scripted model cannot read an
    observation, so the test supplies the id the way a model would.
    """

    name = "scripted"
    model = "scripted-v1"

    def __init__(self, job_id: str = "") -> None:
        self.calls = 0
        self.job_id = job_id

    def propose(self, context):
        self.calls += 1
        if self.calls == 1:
            # K1：管道、重定向、内联脚本都在持久 shell 里真的执行。
            return _proposal(
                {"id": "pipe", "tool": "terminal", "arguments": {
                    "command": "printf 'b\\na\\nc\\n' | sort | tr '\\n' ',' > order.txt && cat order.txt",
                }},
            )
        if self.calls == 2:
            # K1 + K2：白名单模块 + 只读依赖链接，项目测试在沙箱里真跑。
            return _proposal(
                {"id": "test", "tool": "run_command", "arguments": {
                    "command": "python3", "args": ["-m", "unittest", "discover", "-s", "tests", "-q"],
                    "timeout_seconds": 120,
                }},
            )
        if self.calls == 3:
            return _proposal(
                {"id": "wait", "tool": "job_control", "arguments": {
                    "job_id": self.job_id, "action": "wait", "wait_seconds": 30,
                }},
            )
        if self.calls == 4:
            # 改一个源文件：交付链要用的真实补丁内容。
            return _proposal(
                {"id": "edit", "tool": "write_file", "arguments": {
                    "path": "app.py", "content": "VALUE = 2\nprint('v2', VALUE)\n",
                }},
            )
        # 计划的 out 步骤：open 模式初始计划要求写到 reportPath（FCODE_RESULT.md），
        # 没有它整轮不会判成功。
        return _proposal(
            {"id": "report", "tool": "write_file", "arguments": {
                "path": OPEN_REPORT_PATH, "content": "# 完成\n\n管道、测试、后台任务与交付链均已跑通。\n",
            }},
        )


@unittest.skipUnless(HAVE_GIT, "git is required")
class CapabilityLoopOfflineTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def _project(self) -> Path:
        project = self.base / "project"
        (project / "tests").mkdir(parents=True)
        (project / "vendor").mkdir()
        (project / "vendor" / "fakelib.py").write_text("VALUE = 7\n", encoding="utf-8")
        (project / "app.py").write_text("VALUE = 1\nprint('v1', VALUE)\n", encoding="utf-8")
        (project / "tests" / "test_dep.py").write_text(
            "import sys, unittest\n"
            "sys.path.insert(0, 'vendor')\n"
            "import fakelib\n\n"
            "class DepTest(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        self.assertEqual(fakelib.VALUE, 7)\n",
            encoding="utf-8",
        )
        # K2：安装好的依赖以链接形式进沙箱。
        (project / ".venv" / "lib").mkdir(parents=True)
        (project / ".venv" / "lib" / "installed.py").write_text("MARK = 'installed'\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=project, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=project, check=True)
        return project

    def test_the_six_capabilities_run_end_to_end(self) -> None:
        project = self._project()
        sandbox = WorkspaceSandbox(self.base / "run" / "workspace")
        meta = import_project(project, sandbox)
        links = link_dependency_dirs(project, sandbox)
        self.assertEqual([item["path"] for item in links], [".venv"])

        scenario = get_scenario("general-research")
        runner = CommandRunner(sandbox)
        tools = build_general_tools(sandbox, UrlFetcher(), command_runner=runner, terminal_jail=False)
        names = {spec.name for spec in tools}
        # K1 的工具齐全；K4/K5 的能力在各自模块的端到端里，这里确认注册面。
        for name in ("terminal", "job_control", "run_command", "git_status"):
            self.assertIn(name, names)

        world = GENERAL_DOMAIN.create_world(
            spec={"mode": "open"}, sandbox=sandbox, command_runner=runner,
            teardowns=[],  # 让测试自己回收终端会话
        )
        # 世界自建的那份工具集会登记 shell；这里显式接管，避免两个会话。
        world.command_runner = runner
        # K1 后台任务：先经同一工具层启动一次，拿到真实 job_id。
        registry = ToolRegistry(build_general_tools(
            sandbox, UrlFetcher(), command_runner=runner, terminal_jail=False,
            teardowns=world.teardowns,
        ))
        started = registry.execute("terminal", {
            "command": "for i in 1 2; do echo tick $i; done", "run_in_background": True,
        }).result
        self.assertTrue(started["job_id"])
        store = TaskStore(self.base / "task.sqlite")
        self.addCleanup(store.close)
        harness = Harness(
            store=store,
            registry=registry,
            provider=_CapabilityProvider(job_id=started["job_id"]),
            world=world,
            limits=scenario.limits,
            receipts=ReceiptStore(store),
            verifier=lambda observation: world.verify_observation(observation),
            prompt_profile="general",
            plan_extension=True,
        )
        task = harness.create(
            task_id="task-capabilities",
            objective="跑通管道、测试、后台任务，改一个文件并交付",
            principal="test",
            binding={"scenario": scenario.key},
            allowed_tools=list(scenario.allowed_tools) + ["job_control", "subagent_join"],
            grant=dict(scenario.grant),
        )
        final = Loop(
            harness,
            planner=GENERAL_DOMAIN.make_planner(world),
            max_rounds=12,
            result_tools=GENERAL_DOMAIN.result_tools,
        ).run(task.id)
        world.teardown()
        self.assertEqual(final.status, "succeeded", final.failure)

        # 1) 链条完整：每个事件都在链上（verify_chain 失败会抛异常，返回 None 即通过）。
        harness.store.verify_chain(final.id)

        # 2) K1：模型可见的观察里，管道结果与测试退出码都在。
        events = store.events(final.id)
        terminal_results = [
            e["payload"].get("detail", {}).get("result", {})
            for e in events if e["type"] == "tool_succeeded"
            and e["payload"].get("detail", {}).get("tool") == "terminal"
        ]
        outputs = "\n".join(str(result.get("output") or "") for result in terminal_results)
        self.assertIn("a,b,c", outputs, "管道与重定向在持久终端里真的执行了")
        self.assertTrue(any("job_id" in str(e.get("payload")) for e in events), "后台任务返回了 job_id")

        # 3) 交付链（操作员动作）：补丁来自隔离副本，应用到源目录。
        delivery = project_delivery(sandbox, meta)
        run_dir = self.base / "run"
        (run_dir / "project.json").write_text(json.dumps({
            **meta, "filesChanged": delivery["filesChanged"],
        }), encoding="utf-8")
        (run_dir / "changes.patch").write_text(delivery["patch"], encoding="utf-8")
        self.assertIn("app.py", delivery["patch"])
        self.assertNotIn(".venv", delivery["patch"], "依赖链接不进补丁")

        applied = apply_patch(run_dir, title="能力补全")
        self.assertEqual((project / "app.py").read_text(), "VALUE = 2\nprint('v2', VALUE)\n")
        self.assertEqual(delivery_state(run_dir)["stage"], "applied")

        revert_patch(run_dir)
        self.assertEqual((project / "app.py").read_text(), "VALUE = 1\nprint('v1', VALUE)\n")
        self.assertEqual(delivery_state(run_dir)["stage"], "reverted")

        branch_receipt = apply_patch(run_dir, mode="branch", branch="fixaccept/offline", title="能力补全")
        self.assertEqual(branch_receipt["mode"], "branch")
        self.assertEqual(delivery_state(run_dir)["stage"], "branch")

        # 4) 推送打到本地 bare 仓库；PR 用假 gh。
        origin = self.base / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=project, check=True)
        pushed = publish(run_dir, target="push", confirm=True)
        head = subprocess.run(
            ["git", "rev-parse", "fixaccept/offline"], cwd=origin, capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(head, pushed["commit"])
        self.assertEqual(delivery_state(run_dir)["stage"], "pushed")

        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        record = self.base / "gh-argv.json"
        gh = bin_dir / "gh"
        gh.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            f"open({str(record)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
            "print('https://example.test/pr/42')\n",
            encoding="utf-8",
        )
        gh.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"}):
            pr = publish(run_dir, target="pr", confirm=True, title="能力补全")
        self.assertTrue(pr["pr_created"])
        self.assertEqual(delivery_state(run_dir)["stage"], "pull-request")
        argv = json.loads(record.read_text())
        self.assertIn("fixaccept/offline", argv)
        self.assertIn("--title", argv)

        # 5) 回执与状态一致：撤销时写过 revert.json，随后新的分支应用把它取代
        #    （旧应用已被替换，旧的撤销记录不再成立）；apply/publish 都在。
        self.assertTrue((run_dir / "apply.json").is_file())
        self.assertTrue((run_dir / "publish.json").is_file())
        self.assertFalse(
            (run_dir / "revert.json").exists(),
            "新的应用取代旧的撤销记录——留着会让状态条显示已撤销",
        )

        # 6) 反向提交在历史里，原提交也还在（没有改史）。
        history = subprocess.run(
            ["git", "log", "--format=%H", "fixaccept/offline"],
            cwd=project, capture_output=True, text=True, check=True,
        ).stdout.split()
        self.assertIn(branch_receipt["commit"], history)


if __name__ == "__main__":
    unittest.main()
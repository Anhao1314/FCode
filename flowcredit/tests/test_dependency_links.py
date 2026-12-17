"""依赖只读复用：隔离副本没有 node_modules/.venv，测试就跑不起来。

拷贝项目时依赖目录被排除（它们可能有几百 MB、也可能含机器相关的二进制），
所以沙箱里 `npm test` 与 `.venv/bin/pytest` 以前不可能成功。现在把源项目的
依赖目录以符号链接放进副本，并且：

* 补丁里不能出现这些链接（``git add`` 的 pathspec 按名字排除）；
* 副本里已经存在的依赖目录（跑出来的产物）不被覆盖；
* 子代理拷贝照抄链接而不是拷 500 MB，基线哈希快照跳过它们。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.tools.general.project import (  # noqa: E402
    DEPENDENCY_DIRS,
    import_project,
    link_dependency_dirs,
    project_delivery,
)
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402

HAVE_GIT = subprocess.run(["which", "git"], capture_output=True).returncode == 0


def _fake_deps(project: Path) -> None:
    (project / "node_modules" / "left-pad").mkdir(parents=True)
    (project / "node_modules" / "left-pad" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    (project / ".venv" / "bin").mkdir(parents=True)
    (project / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")


class LinkDependencyDirsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}\n", encoding="utf-8")

    def test_links_the_roots_of_both_ecosystems(self) -> None:
        _fake_deps(self.project)
        workspace = WorkspaceSandbox(self.base / "run" / "workspace")
        links = link_dependency_dirs(self.project, workspace)

        self.assertEqual([item["path"] for item in links], ["node_modules", ".venv"])
        for name in ("node_modules", ".venv"):
            link = workspace.root / name
            self.assertTrue(link.is_symlink(), f"{name} 必须是链接而不是拷贝")
            self.assertEqual(link.resolve(), (self.project / name).resolve())
        # 真实可读：链接能穿透到源项目的内容。
        self.assertTrue((workspace.root / "node_modules" / "left-pad" / "index.js").is_file())

    def test_links_nested_projects_one_level_down(self) -> None:
        web = self.project / "web"
        web.mkdir()
        (web / "node_modules" / "x").mkdir(parents=True)
        workspace = WorkspaceSandbox(self.base / "run" / "workspace")
        links = link_dependency_dirs(self.project, workspace)
        self.assertEqual([item["path"] for item in links], ["web/node_modules"])
        self.assertTrue((workspace.root / "web" / "node_modules").is_symlink())

    def test_an_existing_destination_is_kept(self) -> None:
        _fake_deps(self.project)
        workspace = WorkspaceSandbox(self.base / "run" / "workspace")
        (workspace.root / "node_modules").mkdir(parents=True)
        (workspace.root / "node_modules" / "from-run.txt").write_text("mine\n", encoding="utf-8")
        links = link_dependency_dirs(self.project, workspace)
        self.assertNotIn("node_modules", [item["path"] for item in links])
        self.assertFalse((workspace.root / "node_modules").is_symlink())
        self.assertTrue((workspace.root / "node_modules" / "from-run.txt").is_file())

    def test_no_dependencies_is_not_an_error(self) -> None:
        workspace = WorkspaceSandbox(self.base / "run" / "workspace")
        self.assertEqual(link_dependency_dirs(self.project, workspace), [])

    def test_a_symlinked_source_directory_is_not_followed(self) -> None:
        real = self.base / "real_modules"
        real.mkdir()
        (self.project / "node_modules").symlink_to(real, target_is_directory=True)
        workspace = WorkspaceSandbox(self.base / "run" / "workspace")
        self.assertEqual(link_dependency_dirs(self.project, workspace), [], "源自身的链接不重复链")

    def test_a_missing_source_is_not_an_error(self) -> None:
        workspace = WorkspaceSandbox(self.base / "run" / "workspace")
        self.assertEqual(link_dependency_dirs(self.base / "nope", workspace), [])


@unittest.skipUnless(HAVE_GIT, "git is required")
class DeliveryExclusionTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "app.py").write_text("print('v1')\n", encoding="utf-8")
        _fake_deps(self.project)
        self.sandbox = WorkspaceSandbox(self.base / "run" / "workspace")
        self.meta = import_project(self.project, self.sandbox)

    def test_import_skips_dependency_directories(self) -> None:
        self.assertFalse((self.sandbox.root / "node_modules").exists())
        self.assertFalse((self.sandbox.root / ".venv").exists())

    def test_the_patch_never_carries_a_dependency_link(self) -> None:
        links = link_dependency_dirs(self.project, self.sandbox)
        self.assertEqual(len(links), 2)
        self.sandbox.write("app.py", "print('v2')\n")
        delivery = project_delivery(self.sandbox, self.meta)
        self.assertIn("app.py", delivery["patch"])
        for name in DEPENDENCY_DIRS:
            self.assertNotIn(f"b/{name}", delivery["patch"], f"{name} 链接不能进补丁")
            self.assertNotIn(f"a/{name}", delivery["patch"])
        self.assertEqual([item["path"] for item in delivery["filesChanged"]], ["app.py"])

    def test_git_status_stays_readable_with_links_present(self) -> None:
        link_dependency_dirs(self.project, self.sandbox)
        status = self.sandbox._git(self.sandbox.root, "status", "--porcelain")
        self.assertEqual(status.strip(), "", "链接不应出现在工作区状态里")
        dirty = self.sandbox._git(self.sandbox.root, "check-ignore", "node_modules")
        self.assertTrue(dirty.strip().endswith("node_modules"))


class SubagentCopyTest(unittest.TestCase):
    """子代理工作区照抄链接而不是拷依赖树，基线哈希也不含链接目录。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_snapshot_skips_dependency_links(self) -> None:
        from console_subagents import snapshot_hashes

        workspace = self.base / "ws"
        (workspace / "src").mkdir(parents=True)
        (workspace / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        real = self.base / "node_modules"
        (real / "pkg").mkdir(parents=True)
        (real / "pkg" / "index.js").write_text("1\n", encoding="utf-8")
        (workspace / "node_modules").symlink_to(real, target_is_directory=True)
        snapshot = snapshot_hashes(workspace)
        self.assertEqual(list(snapshot), ["src/a.py"])


if __name__ == "__main__":
    unittest.main()
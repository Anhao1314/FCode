"""交付闭环：应用 → 撤销 / 分支 → 推送 → 开 PR。

全部离线：推送打到本地 bare 仓库当 origin，开 PR 用一个 PATH 上的假 ``gh``，
不需要网络也不需要模型。每个对外动作都必须留下回执，状态从回执读出来。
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

from run_delivery import (  # noqa: E402
    DeliveryError,
    apply_patch,
    delivery_state,
    publish,
    revert_patch,
)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=check)


def _init_repo(path: Path, files: dict[str, str]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "t")
    for rel, text in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")


def _make_patch(base_files: dict[str, str], changed_files: dict[str, str]) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp) / "scratch"
        _init_repo(scratch, base_files)
        for rel, text in changed_files.items():
            target = scratch / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        _git(scratch, "add", "-A")
        return subprocess.run(
            ["git", "diff", "--cached", "--binary"], cwd=str(scratch),
            capture_output=True, text=True, check=True,
        ).stdout


def _setup(tmp: Path, *, patch: str, source_files: dict[str, str] | None = None,
           files_changed: list[str] | None = None) -> tuple[Path, Path]:
    runs_dir = tmp / "runs"
    run_dir = runs_dir / "run-1"
    run_dir.mkdir(parents=True)
    source = tmp / "project"
    base = source_files if source_files is not None else {"app.py": "old\n"}
    _init_repo(source, base)
    changed = files_changed if files_changed is not None else [{"status": "M", "path": "app.py"}]
    (run_dir / "project.json").write_text(json.dumps({
        "source": str(source), "filesChanged": changed,
    }), encoding="utf-8")
    (run_dir / "changes.patch").write_text(patch, encoding="utf-8")
    return run_dir, source


class ApplyAndRevertTest(unittest.TestCase):
    def test_working_tree_apply_then_revert_restores_bytes(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(Path(tmp), patch=patch)
            receipt = apply_patch(run_dir, title="修一个 bug")
            self.assertEqual(receipt["mode"], "working-tree")
            self.assertEqual((source / "app.py").read_text(), "new\n")
            # 应用前快照存在，且记录的是"应用前"的内容。
            backup = run_dir / "apply-backup"
            self.assertEqual((backup / "files" / "app.py").read_text(), "old\n")
            manifest = json.loads((backup / "manifest.json").read_text())
            self.assertEqual(len(manifest["files"]["app.py"]["sha256"]), 64)

            revert = revert_patch(run_dir)
            self.assertEqual(revert["mode"], "working-tree")
            self.assertEqual((source / "app.py").read_text(), "old\n")
            self.assertEqual(delivery_state(run_dir)["stage"], "reverted")

    def test_apply_twice_is_refused_until_reverted(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            apply_patch(run_dir)
            with self.assertRaises(DeliveryError) as ctx:
                apply_patch(run_dir)
            self.assertEqual(ctx.exception.status, 409)
            self.assertIn("revert", ctx.exception.message)
            revert_patch(run_dir)
            apply_patch(run_dir)  # 撤销之后可以再应用

    def test_revert_without_apply_is_refused(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            with self.assertRaises(DeliveryError) as ctx:
                revert_patch(run_dir)
            self.assertEqual(ctx.exception.status, 409)

    def test_a_conflicting_source_is_untouched(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(Path(tmp), patch=patch)
            (source / "app.py").write_text("changed meanwhile\n", encoding="utf-8")
            with self.assertRaises(DeliveryError) as ctx:
                apply_patch(run_dir)
            self.assertEqual(ctx.exception.status, 409)
            self.assertTrue(ctx.exception.detail.get("conflict"))
            self.assertEqual((source / "app.py").read_text(), "changed meanwhile\n")
            self.assertFalse((run_dir / "apply.json").exists(), "失败不落回执")

    def test_revert_refuses_when_a_file_changed_after_apply(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(Path(tmp), patch=patch)
            apply_patch(run_dir)
            (source / "app.py").write_text("human edit after apply\n", encoding="utf-8")
            with self.assertRaises(DeliveryError) as ctx:
                revert_patch(run_dir)
            self.assertEqual(ctx.exception.status, 409)
            self.assertEqual(
                (source / "app.py").read_text(), "human edit after apply\n",
                "拒绝撤销而不是删掉应用之后的人工改动",
            )

    def test_new_file_is_removed_by_revert(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"added.txt": "hello\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(
                Path(tmp), patch=patch, files_changed=[{"status": "A", "path": "added.txt"}],
            )
            apply_patch(run_dir)
            self.assertEqual((source / "added.txt").read_text(), "hello\n")
            revert_patch(run_dir)
            self.assertFalse((source / "added.txt").exists())

    def test_subdirectory_project_applies_from_the_repo_root(self) -> None:
        """项目是仓库子目录时，new-file 补丁必须从仓库根应用（否则被静默跳过）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _init_repo(root, {"README.md": "x\n"})
            source = root / "pkg"
            source.mkdir()
            (source / "app.py").write_text("old\n", encoding="utf-8")
            _git(root, "add", "-A")
            _git(root, "commit", "-q", "-m", "pkg")
            patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n", "added.txt": "hello\n"})
            runs_dir = Path(tmp) / "runs"
            run_dir = runs_dir / "run-1"
            run_dir.mkdir(parents=True)
            (run_dir / "project.json").write_text(json.dumps({
                "source": str(source),
                "filesChanged": [{"status": "M", "path": "app.py"}, {"status": "A", "path": "added.txt"}],
            }), encoding="utf-8")
            (run_dir / "changes.patch").write_text(patch, encoding="utf-8")

            apply_patch(run_dir)
            self.assertEqual((source / "app.py").read_text(), "new\n")
            self.assertEqual((source / "added.txt").read_text(), "hello\n", "new-file 不能被跳过")

    def test_paths_outside_the_source_are_refused(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(
                Path(tmp), patch=patch, files_changed=[{"status": "M", "path": "../escape.py"}],
            )
            with self.assertRaises(DeliveryError) as ctx:
                apply_patch(run_dir)
            self.assertEqual(ctx.exception.status, 400)


class BranchApplyTest(unittest.TestCase):
    def test_branch_mode_creates_a_branch_and_one_commit(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(Path(tmp), patch=patch)
            receipt = apply_patch(run_dir, mode="branch", branch="fixaccept/demo", title="修一个 bug")
            self.assertEqual(receipt["branch"], "fixaccept/demo")
            self.assertEqual(_git(source, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "fixaccept/demo")
            self.assertEqual(_git(source, "rev-list", "--count", "HEAD").stdout.strip(), "2")
            message = _git(source, "log", "-1", "--format=%s%n%b").stdout
            self.assertIn("修一个 bug", message)
            self.assertIn("patch", message)
            self.assertEqual(delivery_state(run_dir)["stage"], "branch")

    def test_an_existing_branch_is_refused(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(Path(tmp), patch=patch)
            _git(source, "branch", "taken")
            with self.assertRaises(DeliveryError) as ctx:
                apply_patch(run_dir, mode="branch", branch="taken")
            self.assertEqual(ctx.exception.status, 409)

    def test_a_bad_branch_name_is_refused_before_git_runs(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            with self.assertRaises(DeliveryError) as ctx:
                apply_patch(run_dir, mode="branch", branch="bad..name")
            self.assertEqual(ctx.exception.status, 400)

    def test_revert_adds_a_commit_and_never_rewrites_history(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, source = _setup(Path(tmp), patch=patch)
            applied = apply_patch(run_dir, mode="branch", branch="fixaccept/demo")
            before = _git(source, "rev-list", "--count", "HEAD").stdout.strip()
            revert_patch(run_dir)
            after = _git(source, "rev-list", "--count", "HEAD").stdout.strip()
            self.assertEqual(int(after), int(before) + 1, "撤销是追加反向提交")
            self.assertEqual((source / "app.py").read_text(), "old\n")
            # 原来的提交还在历史里。
            log = _git(source, "log", "--format=%H").stdout.split()
            self.assertIn(applied["commit"], log)
            self.assertEqual(delivery_state(run_dir)["stage"], "reverted")


class PublishTest(unittest.TestCase):
    def _bare_origin(self, tmp: Path) -> Path:
        origin = tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        return origin

    def test_push_requires_confirmation(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            apply_patch(run_dir, mode="branch", branch="fixaccept/demo")
            with self.assertRaises(DeliveryError) as ctx:
                publish(run_dir, target="push")
            self.assertEqual(ctx.exception.status, 400)
            self.assertTrue(ctx.exception.detail.get("needs_confirmation"))

    def test_publish_needs_a_branch_apply(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            apply_patch(run_dir)  # working-tree
            with self.assertRaises(DeliveryError) as ctx:
                publish(run_dir, target="push", confirm=True)
            self.assertEqual(ctx.exception.status, 409)

    def test_push_to_a_local_origin_and_open_a_pr(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir, source = _setup(tmp_path, patch=patch)
            origin = self._bare_origin(tmp_path)
            _git(source, "remote", "add", "origin", str(origin))
            apply_patch(run_dir, mode="branch", branch="fixaccept/demo")

            pushed = publish(run_dir, target="push", confirm=True)
            self.assertTrue(pushed["pushed_at"])
            self.assertEqual(
                _git(origin, "rev-parse", "fixaccept/demo").stdout.strip(), pushed["commit"],
            )
            self.assertEqual(delivery_state(run_dir)["stage"], "pushed")

            # 假 gh：把参数记下来，打印一个 PR URL。
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            record = tmp_path / "gh-args.json"
            gh = bin_dir / "gh"
            gh.write_text(
                "#!/usr/bin/env python3\nimport json, sys\n"
                f"open({str(record)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                "print('https://example.test/pr/1')\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"}):
                receipt = publish(run_dir, target="pr", confirm=True, title="修一个 bug")
            self.assertTrue(receipt["pr_created"])
            self.assertEqual(receipt["pr_url"], "https://example.test/pr/1")
            argv = json.loads(record.read_text())
            self.assertEqual(argv[:2], ["pr", "create"])
            self.assertIn("--head", argv)
            self.assertIn("fixaccept/demo", argv)
            self.assertEqual(delivery_state(run_dir)["stage"], "pull-request")

    def test_without_gh_the_compare_url_is_reported(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir, source = _setup(tmp_path, patch=patch)
            origin = self._bare_origin(tmp_path)
            _git(source, "remote", "add", "origin", str(origin))
            apply_patch(run_dir, mode="branch", branch="fixaccept/demo")
            publish(run_dir, target="push", confirm=True)
            empty = tmp_path / "empty-bin"
            empty.mkdir()
            with mock.patch.dict(os.environ, {"PATH": str(empty)}):
                receipt = publish(run_dir, target="pr", confirm=True)
            self.assertFalse(receipt["pr_created"])
            # 本地路径的 origin 没有网页版 compare 视图：不编造链接，如实说明。
            self.assertEqual(receipt["compare_url"], "")
            self.assertIn("gh is not installed", receipt["reason"])

    def test_an_http_remote_yields_a_compare_url(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir, source = _setup(tmp_path, patch=patch)
            origin = self._bare_origin(tmp_path)
            _git(source, "remote", "add", "origin", str(origin))
            _git(source, "remote", "set-url", "origin", "https://example.test/team/repo.git")
            apply_patch(run_dir, mode="branch", branch="fixaccept/demo")
            from run_delivery import _compare_url

            self.assertEqual(
                _compare_url(source, "origin", "fixaccept/demo", None),
                "https://example.test/team/repo/compare/main...fixaccept/demo?expand=1",
            )

    def test_pr_before_push_is_refused(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            apply_patch(run_dir, mode="branch", branch="fixaccept/demo")
            with self.assertRaises(DeliveryError) as ctx:
                publish(run_dir, target="pr", confirm=True)
            self.assertEqual(ctx.exception.status, 409)


class DeliveryStateTest(unittest.TestCase):
    def test_state_is_read_from_receipts_not_memory(self) -> None:
        patch = _make_patch({"app.py": "old\n"}, {"app.py": "new\n"})
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = _setup(Path(tmp), patch=patch)
            self.assertEqual(delivery_state(run_dir)["stage"], "not-applied")
            apply_patch(run_dir)
            self.assertEqual(delivery_state(run_dir)["stage"], "applied")
            # 重新读一遍（模拟控制台重启）：状态不变。
            self.assertEqual(delivery_state(run_dir)["stage"], "applied")

    def test_a_corrupt_receipt_reads_as_not_applied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-1"
            run_dir.mkdir(parents=True)
            (run_dir / "apply.json").write_text("{not json", encoding="utf-8")
            self.assertEqual(delivery_state(run_dir)["stage"], "not-applied")


if __name__ == "__main__":
    unittest.main()
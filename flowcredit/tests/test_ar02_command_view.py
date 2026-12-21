import tempfile
import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from flowagent.delivery import build_delivery
from flowagent.memory.artifacts import project_artifacts


class CommandProjection(unittest.TestCase):
    def test_failed_command_receipts_survive_official_view(self):
        detail = {"tool": "run_command", "round": 1, "result": {
            "stdout": "not-proof.txt", "new_hashes": {
                "a.txt": {"sha256": "a"*64, "bytes": 7},
                "b.txt": "b"*64, "ignored.txt": {"bytes": 1}}}}
        trace = {"events": [{"type": "tool_succeeded", "sequence": 2,
                             "payload": {"detail": detail}}],
                 "rounds": [{"index": 1, "observation": detail}],
                 "terminal": {"status": "failed"}}
        with tempfile.TemporaryDirectory() as tmp:
            view = build_delivery(tmp, trace)
        self.assertEqual({x["path"]: x["state"] for x in view["items"]},
                         {"a.txt": "written", "b.txt": "written"})
        self.assertEqual(len(project_artifacts(trace, run_id="sample")), 2)

    def test_real_nonzero_script_leaves_unverified_output(self):
        from flowagent.tools.general.world import GeneralWorld
        from flowagent.tools.general.sandbox import WorkspaceSandbox
        from flowagent.tools.registry import ToolRegistry
        with tempfile.TemporaryDirectory() as tmp:
            box = WorkspaceSandbox(Path(tmp) / "ws")
            box.ensure()
            box.write("job.py", "from pathlib import Path\nPath('partial.txt').write_text('part')\nraise SystemExit(1)\n")
            world = GeneralWorld({"mode": "open"}, sandbox=box)
            try:
                tools = ToolRegistry(world.build_tools())
                obs = tools.execute("run_command", {"command": "python3", "args": ["job.py"]})
                self.assertEqual(obs.result["exit_code"], 1)
                trace = {"rounds": [{"index": 1, "observation": obs.to_dict()}],
                         "terminal": {"status": "failed"}}
                rows = build_delivery(tmp, trace)["items"]
                self.assertEqual([(x["path"], x["state"]) for x in rows], [("partial.txt", "written")])
                self.assertEqual(rows[0]["expected"]["sha256"], box.read("partial.txt")["sha256"])
            finally:
                world.teardown()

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

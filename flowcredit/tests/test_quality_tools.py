"""External quality collectors: bounded facts, no findings, honest gaps."""

from __future__ import annotations

import json
import pathlib
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowaudit.rea.quality_tools import (  # noqa: E402
    merge_external_facts,
    neutralize_external_facts,
    scan_external_quality,
)
from flowaudit.vulns import engine  # noqa: E402


def _script(path: pathlib.Path, body: str) -> pathlib.Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _tools(tmp: pathlib.Path) -> dict[str, str]:
    lizard = _script(tmp / "fake-lizard", """
import sys
if "--version" in sys.argv:
    print("9.9.9")
else:
    print('1,21,100,1,90,"tangled@1-90@src/app.js","src/app.js","tangled","",1,90,20')
""")
    jscpd = _script(tmp / "fake-jscpd", """
import json, pathlib, sys
if "--version" in sys.argv:
    print("jscpd 9.9.8")
    raise SystemExit
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
out.mkdir(parents=True, exist_ok=True)
(out / "jscpd-report.json").write_text(json.dumps({
  "duplicates": [{
    "firstFile": {"name": "src/a.py", "start": 1, "end": 12},
    "secondFile": {"name": "src/b.py", "start": 1, "end": 12},
    "lines": 12, "tokens": 80, "format": "python", "kind": "exact",
    "fragment": "SHOULD NOT ENTER FACTS",
  }],
  "statistics": {"total": {"clones": 1, "duplicatedLines": 12,
                            "duplicatedTokens": 80, "lines": 24,
                            "tokens": 160, "percentage": 50.0}},
}), encoding="utf-8")
""")
    ast_grep = _script(tmp / "fake-ast-grep", """
import json, sys
if "--version" in sys.argv:
    print("ast-grep 9.9.7")
else:
    print(json.dumps([
      {"file": "src/app.js", "ruleId": "vibe-silent-catch-js",
       "message": "empty catch block", "severity": "warning",
       "range": {"start": {"line": 3, "column": 0}}},
      {"file": "src/app.js", "ruleId": "vibe-placeholder-throw-js",
       "message": "placeholder", "severity": "warning",
       "range": {"start": {"line": 4, "column": 0}}},
    ]))
""")
    return {
        "FCODE_LIZARD_BIN": str(lizard),
        "FCODE_JSCPD_BIN": str(jscpd),
        "FCODE_AST_GREP_BIN": str(ast_grep),
    }


class ExternalCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name) / "target"
        (self.root / "src").mkdir(parents=True)
        for name in ("app.js", "a.py", "b.py"):
            (self.root / "src" / name).write_text("// fixture\n", encoding="utf-8")
        self.env = _tools(pathlib.Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_all_three_collect_bounded_facts(self) -> None:
        result = scan_external_quality(self.root, env=self.env)
        self.assertEqual(
            [tool["status"] for tool in result["tools"]],
            ["executed", "executed", "executed"],
        )
        self.assertEqual(result["tools"][0]["version"], "9.9.9")
        self.assertEqual(result["lizard"]["complex_functions"][0]["path"], "src/app.js")
        self.assertEqual(result["lizard"]["complex_functions"][0]["ccn"], 21)
        self.assertEqual(result["jscpd"]["clones"][0]["path_a"], "src/a.py")
        self.assertEqual(result["jscpd"]["percentage_bp"], 5000)
        self.assertNotIn("fragment", json.dumps(result))
        self.assertEqual(result["ast_grep"]["silent_catches"][0]["line"], 4)
        self.assertEqual(result["ast_grep"]["placeholder_stubs"][0]["name"], "placeholder-throw")

    def test_missing_binaries_are_unavailable_not_clean(self) -> None:
        with mock.patch("flowaudit.rea.quality_tools.shutil.which", return_value=None), \
                mock.patch("flowaudit.rea.quality_tools.importlib.util.find_spec", return_value=None):
            result = scan_external_quality(self.root, env={"PATH": "/nonexistent"})
        self.assertEqual(
            [tool["status"] for tool in result["tools"]],
            ["unavailable", "unavailable", "unavailable"],
        )
        self.assertEqual(merge_external_facts({}, result), {})

    def test_merge_keeps_native_rules_and_control_clears_rows(self) -> None:
        result = scan_external_quality(self.root, env=self.env)
        native = {
            "placeholder_stubs": [],
            "silent_catches": [],
            "issue_files": [],
        }
        extras = merge_external_facts(native, result)
        self.assertEqual(
            [item["source"] for item in native["silent_catches"]],
            ["ast-grep"],
        )
        self.assertEqual(native["placeholder_stubs"][0]["source"], "ast-grep")
        self.assertEqual(
            sorted(extras),
            ["ast_grep", "jscpd", "lizard"],
        )
        control = {key: json.loads(json.dumps(value)) for key, value in extras.items()}
        neutralize_external_facts(control)
        for tool in control.values():
            for field in ("complex_functions", "god_functions", "clones",
                          "silent_catches", "placeholder_stubs"):
                self.assertEqual(tool.get(field, []), [])
            self.assertEqual(tool["status"], "executed")

    def test_new_rules_match_external_facts_and_control_stays_clean(self) -> None:
        result = scan_external_quality(self.root, env=self.env)
        native = {"placeholder_stubs": [], "silent_catches": [], "issue_files": []}
        extras = merge_external_facts(native, result)
        ruleset = engine.load_ruleset(ROOT / "audit-rules")
        hits = {
            candidate.rule_id
            for candidate in engine.rea_scan({"host": {"vibe_scan": native, **extras}}, ruleset)
        }
        self.assertIn("RULE-VIBE01-004", hits)
        self.assertIn("RULE-VIBE01-005", hits)
        self.assertIn("RULE-VIBE05-003", hits)
        self.assertIn("RULE-VIBE05-004", hits)
        self.assertIn("RULE-VIBE03-001", hits)
        control = {key: json.loads(json.dumps(value)) for key, value in extras.items()}
        neutralize_external_facts(control)
        clean_native = {
            "placeholder_stubs": [], "silent_catches": [], "issue_files": [],
        }
        clean = engine.rea_scan(
            {"host": {"vibe_scan": clean_native, **control}}, ruleset,
        )
        self.assertEqual(
            [candidate.rule_id for candidate in clean if candidate.rule_id.startswith("RULE-VIBE")],
            [],
        )

    def test_cli_bundle_records_external_findings_and_provenance(self) -> None:
        from flowaudit import cli

        external = scan_external_quality(self.root, env=self.env)
        out = pathlib.Path(self._tmp.name) / "bundle"
        with mock.patch("flowaudit.cli.scan_external_quality", return_value=external):
            rc = cli.main([
                "audit", str(self.root), "--quality-tools",
                "--out", str(out), "--operator", "external-test",
            ])
        self.assertEqual(rc, 0)
        bundle = json.loads((out / "audit-bundle.json").read_text(encoding="utf-8"))
        ids = {finding["rule_id"] for finding in bundle["findings"]}
        self.assertTrue({
            "RULE-VIBE01-004", "RULE-VIBE01-005",
            "RULE-VIBE05-003", "RULE-VIBE05-004",
        } <= ids)
        self.assertEqual(
            [tool["status"] for tool in bundle["toolchain"]["quality_tools"]],
            ["executed", "executed", "executed"],
        )
        for ref in bundle["poc_evidence_refs"]:
            record = json.loads((out / f"{ref}.json").read_text(encoding="utf-8"))
            if record["rule_id"] in {
                "RULE-VIBE01-004", "RULE-VIBE01-005", "RULE-VIBE05-004",
            }:
                self.assertEqual(record["negative_control"]["result"], "as_expected")
                self.assertEqual(record["replay"]["outcome"], "finding")


if __name__ == "__main__":
    unittest.main()

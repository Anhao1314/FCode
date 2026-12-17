# External quality facts (optional)

The governance VIBE scanner is dependency-free: `flowaudit.rea.vibe` parses
the target with the standard library. Three optional CLIs fill gaps that the
native scanner deliberately does not cover:

| tool | license | facts |
| --- | --- | --- |
| `lizard` | MIT-style | non-Python function length, CCN, cognitive complexity |
| `jscpd` | MIT | cross-file token/line clones |
| `ast-grep` | MIT | structural empty catches and placeholder throws |

They are **fact collectors, not judges**. Their rows enter
`facts.host` (or supplement `vibe_scan` for ast-grep) and the existing rule
engine plus host oracle still decide whether a row becomes a finding.

## Enable

```bash
# explicit per-audit switch
python -m flowaudit.cli audit <target> --quality-tools

# or let the UI audit job inherit the setting
FCODE_QUALITY_TOOLS=1 python viewer/server.py --repo . --port 8642
```

Binary overrides (recommended for reproducibility):

```bash
export FCODE_LIZARD_BIN=/path/to/lizard
export FCODE_JSCPD_BIN=/path/to/jscpd
export FCODE_AST_GREP_BIN=/path/to/ast-grep
```

If a binary is absent or fails, the tool is recorded as `unavailable` or
`failed` in `vibe_scan.external_tools`; the corresponding rule resolves to
`not_applicable`, never to a fake clean `executed` result. The native scan
still runs.

## Facts and rules

- `host.lizard.complex_functions` / `god_functions` →
  `RULE-VIBE01-004` / `RULE-VIBE01-005` (non-Python).
- `host.jscpd.clones` → `RULE-VIBE05-004` (cross-file duplicate block).
- `host.ast_grep.placeholder_stubs` is merged into
  `vibe_scan.placeholder_stubs` (existing `RULE-VIBE05-003`).
- `host.ast_grep.silent_catches` is merged into
  `vibe_scan.silent_catches` (existing `RULE-VIBE03-001`).

Negative controls keep the tool status/version but clear every offender row,
so an oracle that always reports still fails the control.

## Bounds

Each adapter has a 120-second timeout, a bounded stdout/report size, only
file/line/metric rows (no source fragments), and a 50-row cap per fact group.
`jscpd` runs with `--min-tokens 50 --min-lines 6 --max-size 512kb` and skips
common dependency/build directories. Test files are excluded from external
quality findings.

# Contributing to FCode

Read [AGENTS.md](AGENTS.md), [architecture](flowcredit/docs/architecture.md), and the [documentation index](flowcredit/docs/README.md). The runnable project remains in `flowcredit/`.

Use Python 3.11+ and Node 20 for the existing CI. From `flowcredit/`:

```bash
python3 scripts/check_docs.py
python3 -m unittest discover -s tests -q
node --test viewer/tests/*.test.js
python3 demo.py all
```

For browser regression, install the declared development dependencies in `viewer/` and the required Playwright browsers, then run `npx playwright test` there. For the full local gate see `python3 scripts/gate.py`. Do not mix generated evidence, local databases, credentials or unrelated changes into a contribution. Preserve negative results and frozen contracts. Paid or live evaluation requires explicit authorization; report its evidence separately.

See [CI](https://github.com/Anhao1314/FCode/actions) for actual run status. Do not treat an old test count as proof of a new revision.

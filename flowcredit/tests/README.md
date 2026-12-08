# Verification map

Run from `flowcredit/`:

```bash
python3 -m unittest discover -s tests -q
node --test viewer/tests/*.test.js
python3 demo.py all
python3 scripts/check_docs.py
```

Python unit/scenario tests cover the kernel, audit domain, permissions, budget, recovery and API behavior. Frontend pure-function checks live in [viewer/tests](../viewer/tests); browser scenarios in [viewer/e2e](../viewer/e2e). The existing [Python CI](../../.github/workflows/python.yml) runs four OS/Python matrix legs and Node tests; Playwright is a separate local check. See [gate](../scripts/gate.py) for the broader gate.

Regression counts are derived from a specific executed run, not a static marketing number. Preserve hidden tests, fixtures and explicit negative cases.

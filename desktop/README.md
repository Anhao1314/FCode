# FCode desktop packaging

Two existing packaging entry points serve different purposes. Keep both until a tested migration establishes equivalence.

| Path | Role |
| --- | --- |
| [root app](app.py) · [spec](fcode.spec) · [build](build.sh) | Repository-level packaging and GitHub Actions desktop builds |
| [internal app](../flowcredit/desktop/app.py) · [internal build](../flowcredit/desktop/build.sh) | Development/smoke packaging path |

From the repository root, the existing desktop workflow uses `python -m pip install -r desktop/requirements.txt`, then `pyinstaller --clean --noconfirm fcode.spec` inside this directory. See [.github/workflows/desktop.yml](../.github/workflows/desktop.yml) for the exact platform steps. The older [architecture map](../flowcredit/docs/architecture-map.md) records differences between implementations; recheck current source before merging. Packaging success is not a functional acceptance test on every OS.

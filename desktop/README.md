# FCode desktop packaging

Two existing packaging entry points serve different purposes. Keep both until a tested migration establishes equivalence.

| Path | Role |
| --- | --- |
| [root app](app.py) · [spec](fcode.spec) · [build](build.sh) | Repository-level packaging and GitHub Actions desktop builds |
| [internal app](../flowcredit/desktop/app.py) · [internal build](../flowcredit/desktop/build.sh) | Development/smoke packaging path |

From the repository root, the existing desktop workflow uses `python -m pip install -r desktop/requirements.txt`, then `pyinstaller --clean --noconfirm fcode.spec` inside this directory. See [.github/workflows/desktop.yml](../.github/workflows/desktop.yml) for the exact platform steps. The older [architecture map](../flowcredit/docs/architecture-map.md) records differences between implementations; recheck current source before merging. Packaging success is not a functional acceptance test on every OS.

## Test the packaged app

Run `python desktop/smoke.py` from the repository root after building. The desktop workflow runs the same check before archiving the app. It checks the native product metadata against the version in [flowagent](../flowcredit/src/flowagent/__init__.py), launches the packaged executable with a temporary profile, and waits for the local server to confirm its identity. A hidden WebView checks that the chat composer is visible in Work, opens Governance and returns to Work. This checks startup and navigation without sending a model request.

[The staging code](bundle_assets.py) collects runtime Python sources and browser assets recursively, including the app and audit modules. Add new asset types to the collector and cover them in [the bundle tests](../flowcredit/tests/test_desktop_bundle.py). Keep local profiles, credentials, test output and dependencies out of the staged tree.

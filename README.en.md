<p align="center">
  <img src=".github/assets/fcode.svg" width="100%" alt="FCode · Local-first agent runtime. Two writes to answer.txt, only one passes verification." />
</p>

<p align="center">
  <strong>Run an agent locally. Control what it can change. Verify the result.</strong>
</p>

<p align="center">
  <a href="README.md">中文</a> · <a href="#quick-start">Quick start</a> · <a href="flowcredit/docs/showcase/README.md">Screenshots</a> · <a href="flowcredit/docs/README.md">Docs</a>
</p>

[FCode v1.0.0 release notes](flowcredit/docs/CHANGELOG.md) · [Desktop downloads](https://github.com/Anhao1314/FCode/releases/tag/v1.0.0)

## Two writes, one accepted result

The task was to write `release=verified` to `answer.txt`. Both offline runs ended with `succeeded`. An independent verifier opened each file to check its contents.

| File diff | Verifier |
| --- | --- |
| [`release=verified`](flowcredit/artifacts/runtime-benchmark/latest/tasks/single-file-modify/workspace.diff) | ✅ [Pass](flowcredit/artifacts/runtime-benchmark/latest/tasks/single-file-modify/verifier.json) |
| [`release=wrong`](flowcredit/artifacts/runtime-benchmark/latest/tasks/model-success-verifier-reject/workspace.diff) | ❌ [Fail](flowcredit/artifacts/runtime-benchmark/latest/tasks/model-success-verifier-reject/verifier.json) |

**A receipt proves a write happened. The acceptance criteria tell you whether it was the right write.** The second case deliberately supplies a wrong answer to test whether the verifier catches it after the agent claims success.

## Quick start

Use Python 3.11+ on macOS or Linux. After cloning, these examples run offline with the standard library alone. No API key is required.

```bash
git clone https://github.com/Anhao1314/FCode.git
cd FCode/flowcredit
python3 demo.py crash --fast
```

The demo interrupts a task and resumes it from recorded events. Look for **`NO REPEAT`**, then check the call sequence and the trace integrity result at the end.

<details>
<summary><strong>Reproduce the two writes</strong></summary>

Run this in the same directory. Each invocation uses a new temporary directory to preserve earlier results.

```bash
out="$(mktemp -d)"
PYTHONPATH=src python3 -m flowagent.benchmark --output "$out" \
  --task single-file-modify --task model-success-verifier-reject
cat "$out/summary.md"
```

Both rows show `succeeded` under `Runtime`. The `Verifier` column reads `True` and `False`. Both rows show `True` under `Expected verdict` because the second rejection was intentional.

</details>

<details>
<summary><strong>Open the console or audit a sample project</strong></summary>

Start the server from `flowcredit/`. Pick a free port if 8683 is in use.

```bash
python3 scripts/start_fcode.py
```

Open [Work](http://127.0.0.1:8683/) or [Audit](http://127.0.0.1:8683/#/audit). In 1.0.0, you can replay tool calls alongside provider-supplied reasoning, approve writes, and inspect file receipts. Press Ctrl+C to stop the server.

You can also audit the bundled sample from the command line.

```bash
python3 audit.py audit fixtures/demo-target
```

For authorized artifacts, see the [REA adapter](flowcredit/docs/integration-rea.md) (`--adapter rea`). To connect a model, see [provider configuration](flowcredit/docs/openai-compat.md), [DeepSeek](flowcredit/docs/deepseek.md) or [Kimi](flowcredit/docs/kimi.md).

</details>

## How a task runs

Suppose you want an agent to fix a failing test while leaving the tests untouched. A coding contract can restrict writable paths. The host runs the configured checks, and you can review the diff before accepting the change.

| Stage | What FCode does | What you can inspect |
| --- | --- | --- |
| [Chat and Work](flowcredit/docs/work-mode.md) | Keeps questions in chat and tracks execution in a run | Goal, project directory, plan and timeline |
| [Tools and permissions](flowcredit/docs/threat-model.md) | Checks proposed arguments, scope, budget and approvals | Requested permissions and blocked actions |
| [Coding and verification](flowcredit/docs/work-coding-benchmark.md) | Runs configured checks and limits repair attempts | File changes, exit codes and failure reasons |
| [Recovery](flowcredit/docs/runtime-benchmark.md) | Rebuilds progress from events and reconciles uncertain outcomes | Which actions ran and which outcomes remain unknown |

[Governance](flowcredit/GOVERNANCE.md) covers review and repair decisions. [Audit](flowcredit/docs/audit-methodology.md) connects findings to rules and supporting evidence. Chat and some tasks have no dedicated verifier. Check which tests actually ran before interpreting a result.

## Reading the benchmark

These figures come from the [archived benchmark](flowcredit/artifacts/runtime-benchmark/latest/summary.md). See the [manifest](flowcredit/artifacts/runtime-benchmark/latest/run_manifest.json) (`71ffadf`). In **OFFLINE_SCRIPTED** runs, a script proposes actions and the runtime executes tools. The results measure runtime behavior. Live-model coding performance requires a separate evaluation.

| Check | Result | Interpretation |
| --- | ---: | --- |
| Cases behaving as expected | **19/19** | Includes required denials and the rejected delivery |
| Independent verifier passes | **18/19** | The wrong write above stays in the denominator |
| Recovery after SIGKILL | **3/3** | Interruptions before dispatch, after a write and after result commit |
| Handling of unknown outcomes | **3/3** | No blind retries of uncertain operations |

[Raw metrics](flowcredit/artifacts/runtime-benchmark/latest/summary.json) · [General tasks](flowcredit/docs/general-benchmark.md) · [Coding tasks](flowcredit/docs/work-coding-benchmark.md)

## Explore the code

- **Runtime**　[flowagent](flowcredit/src/flowagent/README.md) · [Architecture](flowcredit/docs/architecture.md) · [Context and memory](flowcredit/docs/context-management.md) · [Artifact checks](flowcredit/docs/capabilities.md)
- **Application**　[Web console](flowcredit/viewer/README.md) · [Desktop builds](desktop/README.md) · [flowaudit](flowcredit/src/flowaudit/README.md)
- **Research**　[Tests](flowcredit/tests/README.md) · [Labs](flowcredit/labs/README.md) · [Training assets](flowcredit/sft/README.md) · [Contributing](CONTRIBUTING.md)

[`flowcredit/`](flowcredit/README.md) is the historical directory name for FCode. The FlowCredit finance project is maintained separately.

> **Scope**　FCode primarily runs a single agent. Application permissions do not provide OS isolation, and recovery cannot undo arbitrary external effects. [Computer use](flowcredit/docs/computer-use.md) requires explicit consent. [Vision](flowcredit/docs/vision.md) provides observations for review.

---

[Apache 2.0](LICENSE) · [CI](https://github.com/Anhao1314/FCode/actions) · [Agent guidelines](AGENTS.md) · [Archived prototype](archive/README.md) · [Report an issue](https://github.com/Anhao1314/FCode/issues)

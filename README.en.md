<div align="center">

# FCode

**Evidence-Native Agent Runtime**

Intelligence proposes. Evidence decides.

[中文](README.md) · [Quick start](#quick-start) · [Documentation](flowcredit/docs/README.md) · [Evidence](flowcredit/artifacts/README.md)

</div>

---

## 🎯 Why FCode?

A model saying a task is done does not establish that the work is done.

FCode is a local-first agent runtime for turning model proposals into governed, recoverable and inspectable actions. It connects task contracts, permissions, budgets, tool execution, verification and recovery. Originally developed around defect-fix acceptance (FixAccept), it now includes general execution, Work, Governance and Audit surfaces. Finance is a reference domain, not the identity of the runtime.

## 🧠 Architecture

```text
User goal
   ├─ Chat → Answer + receipt
   └─ Work → Model proposal
                  ↓
         Host gates: schema / scope / permission / budget / approval
                  ↓
              Tool execution
                  ↓
         Artifact checks / independent verifier
                  ├─ PASS → result + evidence
                  └─ FAIL → bounded repair / honest stop
```

The model proposes; the host gates, executes and verifies; people retain decision authority. Typed capabilities advance through artifact checks and bounded repair. Not every Chat answer or Work task has an independent domain verifier.

## ⚙️ Capabilities

| Area | Documentation |
| --- | --- |
| Chat and Work | [Work mode](flowcredit/docs/work-mode.md) |
| Coding contracts and repair | [Coding benchmark](flowcredit/docs/work-coding-benchmark.md) |
| Context and memory | [Context management](flowcredit/docs/context-management.md) |
| Typed capability execution | [Capability runtime](flowcredit/docs/capabilities.md) |
| Governance and audit | [Audit methodology](flowcredit/docs/audit-methodology.md) |
| Optional computer and vision tools | [Computer Use](flowcredit/docs/computer-use.md) · [Vision](flowcredit/docs/vision.md) |
| Providers | [OpenAI-compatible API](flowcredit/docs/openai-compat.md) · [Kimi](flowcredit/docs/kimi.md) · [DeepSeek](flowcredit/docs/deepseek.md) |

[Actual interface screenshots](flowcredit/docs/showcase/README.md) · [Capability map](flowcredit/docs/capability-map.md)

<a id="quick-start"></a>
## 🚀 Quick start

Python 3.11+. The offline demo uses only the standard library, with no API key.

```bash
git clone https://github.com/Anhao1314/FCode.git
cd FCode/flowcredit
python3 demo.py all
python3 viewer/server.py --repo . --port 8642
```

Open [the local Work console](http://127.0.0.1:8642/). To audit the bundled fixture:

```bash
python3 audit.py audit fixtures/demo-target
```

Audit lives at `#/audit`. Authorized artifact review supports `--adapter rea`; see [REA](flowcredit/docs/integration-rea.md). Desktop packaging, online providers and optional browser/vision tools have separate requirements and authorization.

## 🔬 Evidence & evaluation

Historical archived Runtime benchmark (**OFFLINE_SCRIPTED**, not live-model performance or a new rerun):

| Metric | Recorded result |
| --- | ---: |
| Expected case outcomes | 19/19 |
| Independent verifier | 18/19 |
| SIGKILL recovery | 3/3 |
| Unknown-outcome handling | 3/3 |
| Replay equivalence on non-tampered cases | 18/18 |
| Unauthorized / duplicate side effects | 0 / 0 |

The intentionally incorrect delivery stays in the verifier denominator. See the [original summary](flowcredit/artifacts/runtime-benchmark/latest/summary.json) and [manifest](flowcredit/artifacts/runtime-benchmark/latest/run_manifest.json) for the tested commit.

The [runtime benchmark](flowcredit/docs/runtime-benchmark.md) (19 tasks), [general benchmark](flowcredit/docs/general-benchmark.md) (27 tasks) and [coding benchmark](flowcredit/docs/work-coding-benchmark.md) (12 tasks) have distinct purposes and denominators. Task counts are not pass counts. Live-model results require a separate measured run. [CI](https://github.com/Anhao1314/FCode/actions) records engineering regression results.

## 📂 Repository

| Path | Role |
| --- | --- |
| [flowcredit/](flowcredit/README.md) | Runnable FCode project; legacy directory name |
| [flowagent](flowcredit/src/flowagent/README.md) · [flowaudit](flowcredit/src/flowaudit/README.md) | Runtime and audit domain |
| [viewer](flowcredit/viewer/README.md) · [desktop](desktop/README.md) | Console and packaging |
| [tests](flowcredit/tests/README.md) · [scripts](flowcredit/scripts/README.md) | Verification and maintenance |
| [artifacts](flowcredit/artifacts/README.md) · [labs](flowcredit/labs/README.md) · [sft](flowcredit/sft/README.md) | Evidence and experiments |
| [docs](flowcredit/docs/README.md) · [archive](archive/README.md) | Documentation and frozen Node.js prototype |

The legacy `flowcredit/` directory is unrelated to the separate economic-research repository. The Python package identifiers `flowagent` and `flowaudit` remain unchanged for compatibility.

## 🧭 Boundaries

The core is primarily a single-agent runtime, not a production multi-agent fleet. Application-level gates are not OS-level isolation; recovery does not undo arbitrary external effects. Vision is advisory, computer control requires explicit consent, and engineering regression tests are not proof of model quality or user benefit.

---

**If it cannot be verified, it is not done.**

[Apache-2.0](LICENSE) · [Agent guidelines](AGENTS.md) · [Contributing](CONTRIBUTING.md)

Independent open-source research, not an official model-provider product.

# flowagent — FCode execution kernel

| Area | Responsibility |
| --- | --- |
| [core](core) | Contracts, event storage, hashes and receipts |
| [runtime](runtime) · [harness](harness) | Loop, permissions, budget, recovery and execution |
| [capabilities](capabilities) | Typed capability contracts and artifact gates |
| [providers](providers) · [tools](tools) | Model adapters and governed tools |
| [memory](memory) · [trajectory](trajectory) | Context, event projection and replay |
| [decisions](decisions) · [domains](domains) | Decision and domain-specific logic |
| [benchmark](benchmark) · [evaluation](evaluation) · [sft](sft) | Runtime tests, task evaluation and training-data research |
| [demo](demo) · [chat.py](chat.py) | Offline scenarios and dialogue |

[Architecture](../../docs/architecture.md) · [Capability map](../../docs/capability-map.md). The package name is stable. Do not equate an event receipt with verified task success.

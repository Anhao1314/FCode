# flowaudit — audit domain

| Area | Responsibility |
| --- | --- |
| [cli.py](cli.py) · [targets](targets) | Audit entry and target adapters |
| [vulns](vulns) · [poc](poc) | Rule evaluation and constrained reproduction |
| [rea](rea) · [bundle.py](bundle.py) | Artifact facts and evidence bundles |
| [report](report) · [session.py](session.py) | Reporting and session records |

[Rules](../../audit-rules/README.md) · [Methodology](../../docs/audit-methodology.md) · [Threat model](../../docs/threat-model.md) · [Governance](../../GOVERNANCE.md). Audit targets are read-only unless separately authorized repair is requested. Zero findings are not a general safety guarantee.

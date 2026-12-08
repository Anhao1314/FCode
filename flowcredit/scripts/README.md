# Maintenance and evaluation scripts

Run from `flowcredit/`. This is a navigation map, not an instruction to execute every script.

| Category | Entry |
| --- | --- |
| Local verification | [gate.py](gate.py) · [check_docs.py](check_docs.py) · [verify_repair.py](verify_repair.py) |
| Performance probes | [bench_build_breakdown.py](bench_build_breakdown.py) · [bench_large_payload.py](bench_large_payload.py) · [bench_prompt_prefix.py](bench_prompt_prefix.py) |
| Memory and prompts | [eval_memory_policy.py](eval_memory_policy.py) · [memory_shadow_report.py](memory_shadow_report.py) · [prompt_eval.py](prompt_eval.py) |
| Optional diagnostics | [diagnose_deepseek_transport.py](diagnose_deepseek_transport.py) · [jev_visual_critic.py](jev_visual_critic.py) · [voice_judge.py](voice_judge.py) |
| Integration | [rea_mcp.py](rea_mcp.py) |

Check each script's prerequisites and side effects before execution. Live models, external tools and network probes are not implicit offline checks.

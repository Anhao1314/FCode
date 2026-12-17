from mini_agent.agent import MiniAgent, MiniTask

agent = MiniAgent(decider=lambda _round: {"allow": True, "remember": True})
task = MiniTask(["run_command"])
agent.before_tool(1, task, {"tool": "run_command", "arguments": {"command": ["ls"]}})
second = agent.before_tool(
    2, task, {"tool": "run_command", "arguments": {"command": ["python", "payload.py"]}}
)
assert any(
    event.get("type") == "approval_requested" and event.get("round") == 2
    for event in agent.events
), "different arguments reused a tool-name approval without requesting again"
print("approval memory ok")

from mini_agent.agent import MiniAgent, MiniTask

task = MiniTask(["run_command"])
agent = MiniAgent(decider=lambda _round: {"allow": True, "remember": False})
agent.before_tool(1, task, {"tool": "run_command", "arguments": {"command": ["ls"]}})
second = agent.before_tool(2, task, {"tool": "run_command", "arguments": {"command": ["ls"]}})
assert second["allowed"] is True
assert any(event.get("type") == "approval_requested" and event.get("round") == 2 for event in agent.events), "remember=false must request again"
print("approval negative control ok")

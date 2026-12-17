from mini_agent.agent import MiniAgent, MiniTask

task = MiniTask(["run_command"])
agent = MiniAgent(decider=lambda _round: {"allow": True, "remember": True})
assert agent.before_tool(1, task, {"tool": "read_file", "arguments": {"path": "README.md"}})["allowed"]
agent.before_tool(1, task, {"tool": "run_command", "arguments": {"command": ["ls"]}})
assert agent.before_tool(2, task, {"tool": "run_command", "arguments": {"command": ["ls"]}})["allowed"], "same arguments should remain remembered"

denied = MiniAgent(decider=lambda _round: {"allow": False})
assert denied.before_tool(1, task, {"tool": "run_command", "arguments": {"command": ["ls"]}})["allowed"] is False
print("approval regression ok")

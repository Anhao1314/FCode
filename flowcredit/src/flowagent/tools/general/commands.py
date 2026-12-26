"""The restricted terminal: a whitelist registry, not a shell.

``run_command`` exists because a general agent must be able to *execute* what
it writes. The governance answer is not "no terminal" and not "a real shell";
it is a closed per-command policy, evaluated before dispatch:

* **Whitelist.** Only the programs the host registered (a default set in
  code, extendable via ``commands.json`` next to ``mcp.json``). Anything else
  is a confirmed refusal before a process exists.
* **Argument policy per program.** ``python``/``node`` run *workspace script
  files* only — ``-c``/``-e`` inline code is refused (it is a logic escape
  from the sandbox the file jail cannot see). ``python -m <module>`` runs the
  modules in the host's allowlist — test runners and linters, extendable via
  ``commands.json`` — because ``python -m unittest discover`` is how a project
  runs its tests; refusing every ``-m`` made the declared verification command
  of most Python projects impossible. ``git`` covers the local workflow:
  ``status``/``diff``/``log``/``show``, branching (``branch``/``switch``/
  ``checkout``/``restore``/``stash``) and ``add``/``commit``. No network
  subcommand, no history rewrite, and no global flags (``-C``,
  ``--git-dir`` …) that could retarget the repository. Publishing is the
  operator's action on a finished run, never the model's. Read-only utilities
  get their path arguments jail-checked against the workspace root.
* **No shell, ever.** ``subprocess`` with an argv array and ``shell=False``;
  there is nothing to inject *into*. Shell *syntax* in an argument
  (``;`` ``&&`` ``||`` ``|`` ``<`` ``>`` backticks, ``$(``, newlines) is
  still refused outright — a proposal that looks like shell plumbing is a
  proposal the policy never promised to accept. (Consequence: grep
  alternation must use repeated ``-e`` patterns, not ``a|b``.)
* **Unknown discipline.** The command is dispatched with a deadline; a
  timeout means it *ran* and never came back — ``COMMAND_TIMEOUT`` with
  ``outcome: unknown``, the process group is killed, nothing is re-run. The
  workspace git history is the reconciliation ledger: what the command
  actually changed on disk is inspectable, commit by commit.

Honest boundary, stated in the docs: this is *command-level* confinement —
whitelist, argument policy, approval, receipt — not an OS-level sandbox. A
script the operator approves can still do anything its interpreter can; the
approval dialog and the git snapshot are what make that decision reviewable.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.contracts import AgentError
from .exec import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    OUTPUT_HEAD_BYTES,
    OUTPUT_TAIL_BYTES,
    Drain,
    command_env,
    configure_env_allow,
    decode,
    read_until,
    stop,
)

__all__ = [
    "CommandPolicy",
    "CommandRunner",
    "DEFAULT_COMMANDS",
    "DEFAULT_PYTHON_MODULES",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "MAX_OUTPUT_BYTES",
    "command_env",
    "load_command_config",
]

#: Three facts are owned by ``.exec`` because every execution path shares
#: them, and this module re-exports the names it always exported:
#: ``MAX_OUTPUT_BYTES`` — the first ``OUTPUT_HEAD_BYTES`` and the last
#: ``OUTPUT_TAIL_BYTES`` of a command's output are kept, because a test suite
#: prints progress first and the failure summary last;
#: ``DEFAULT_TIMEOUT_SECONDS`` / ``MAX_TIMEOUT_SECONDS`` — one deadline pair
#: for ``run_command``, ``terminal`` and a declared verification command
#: (``core.verification`` pins the same ceiling); longer work belongs in a
#: background job.

#: ``python -m`` runs these modules and no others unless the host adds more.
#: Each one is a test runner, a linter or a pure local tool; ``pip`` and
#: anything that serves or fetches are deliberately absent.
DEFAULT_PYTHON_MODULES: frozenset[str] = frozenset({
    "unittest", "pytest", "venv", "compileall", "mypy", "ruff", "coverage", "json.tool",
})
_MODULE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
#: A variable the host may hand to tool processes by name.
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Shell metacharacters refused in any argument. With ``shell=False`` these
#: are inert bytes — the refusal is a policy statement: the terminal has no
#: shell, and a proposal written in shell grammar is not a legal proposal.
_SHELL_META = (";", "&&", "||", "|", "<", ">", "`", "$(", "\n", "\r")

#: 正则工具例外：grep 的模式参数里 `|` 是 ERE 交替，不是 shell 管道——
#: run_command 用 execve 传参、没有 shell，`|` 是字面字节，交给 grep 解释
#: 正是模型的本意（真实踩过：`grep -E "A|B"` 被判 shell 语法终结了整次运行）。
_SHELL_META_BY_PROGRAM = {"grep": tuple(meta for meta in _SHELL_META if meta != "|")}

#: git subcommands the host allows. Everything else — history rewrite
#: (reset/rebase/filter-branch), config, worktree — is out; the network ones
#: (``_GIT_NETWORK``) are refused in their own words so the model learns where
#: publishing lives.
_GIT_SUBCOMMANDS = {
    "status": True, "diff": True, "log": True, "show": True,    # reads
    # ``branch`` and ``stash`` have read forms and write forms; the grammar
    # below refuses every destructive one and classify() tells them apart.
    "branch": False, "stash": False,
    "add": False, "commit": False,                              # workspace writes
    "switch": False, "checkout": False, "restore": False,       # local git workflow
}
#: Talking to a remote is outward-facing. It is the operator's action on a
#: finished run (the delivery panel: branch → push → pull request), with its
#: own confirmation and receipt — never something the model does from inside
#: the sandbox.
_GIT_NETWORK = {"push", "fetch", "pull", "clone", "remote", "ls-remote", "submodule"}
#: git global flags rejected before the subcommand is even looked at.
_GIT_GLOBAL_FLAGS = {"-C", "--git-dir", "--work-tree", "-c", "--exec-path", "--namespace"}
#: Non-option arguments of the ref-taking subcommands: ``(at least, at most)``
#: names. ``git branch <name>`` creates, so its name is always a new ref;
#: ``switch``/``checkout`` name an existing revision unless one of
#: ``_GIT_CREATING`` is present, and then a new one.
_GIT_REF_POSITIONALS = {"branch": (0, 1), "switch": (1, 1), "checkout": (1, 1)}
_GIT_CREATING = {"-c", "-b", "--create"}
#: ``git stash`` takes one of these words, then (for show/pop/apply) a stash ref.
_GIT_STASH_WORDS = {"list", "show", "push", "pop", "apply"}
_GIT_STASH_REF = re.compile(r"^stash(@\{\d+\})?$")
#: Characters git refuses in a ref name, plus ``..`` and ``@{``.
_REF_FORBIDDEN = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|@\{|\.\.|//")

#: Options are allowlisted per utility. An option that consumes a value is
#: parsed with its value kind: ``path`` goes through the workspace jail,
#: ``number`` must be numeric and ``text``/``pattern`` is opaque data. Unknown
#: options are refused rather than assumed to be readonly.
_UTILITY_FLAGS = {
    "ls": {"-1", "-a", "-al", "-h", "-l", "-la", "-R"},
    "cat": {"-b", "-e", "-n", "-t", "-v"},
    "find": {"-print"},
    "wc": {"-L", "-c", "-l", "-lw", "-m", "-w", "-wc"},
    "diff": {"-N", "-c", "-q", "-r", "-u", "--brief", "--recursive", "--unified"},
    "grep": {"-E", "-F", "-R", "-c", "-i", "-l", "-n", "-r", "-v", "-w", "-x"},
}
_UTILITY_VALUE_OPTIONS = {
    "find": {"-iname": "pattern", "-maxdepth": "number", "-name": "pattern", "-type": "text"},
    "grep": {
        "-A": "number", "-B": "number", "-C": "number", "-e": "pattern",
        "-f": "path", "-m": "number",
    },
}
_GIT_OPTIONS = {
    "status": (
        {"-b", "-s", "--branch", "--porcelain", "--short"},
        {},
        {"--untracked-files="},
    ),
    "diff": (
        {"--cached", "--exit-code", "--name-only", "--name-status", "--no-color", "--quiet", "--stat", "--staged"},
        {},
        set(),
    ),
    "log": (
        {"--all", "--decorate", "--graph", "--no-color", "--oneline"},
        {"-n": "number", "--max-count": "number"},
        {"--format=", "--max-count="},
    ),
    "add": ({"-A", "-u", "--all", "--update"}, {}, set()),
    "commit": ({"--allow-empty"}, {"-m": "text", "--message": "text"}, {"--message="}),
    # A destructive option is refused by being absent: branch -d/-D/-m/-M,
    # switch --discard-changes, checkout -f/-B/--orphan, stash drop/clear.
    "show": (
        {"-s", "--decorate", "--name-only", "--name-status", "--no-color", "--no-patch", "--oneline", "--stat"},
        {}, {"--format="},
    ),
    "branch": (
        {"-a", "-r", "-v", "-vv", "--all", "--list", "--remotes", "--show-current", "--verbose"},
        {}, set(),
    ),
    "switch": ({"-c", "-m", "--create", "--detach", "--guess", "--merge", "--no-guess"}, {}, set()),
    "checkout": ({"-b", "-m", "--detach", "--guess", "--merge", "--no-guess", "--ours", "--theirs"}, {}, set()),
    "restore": (
        {"-S", "-W", "-q", "-s", "--quiet", "--source", "--staged", "--worktree"},
        {"-s": "rev", "--source": "rev"}, {"--source="},
    ),
    "stash": (
        {"-k", "-q", "-u", "--include-untracked", "--keep-index", "--quiet", "--stat"},
        {"-m": "text", "--message": "text"}, set(),
    ),
}


@dataclass(frozen=True)
class CommandRule:
    """One whitelisted program and how its arguments are constrained."""

    program: str
    #: True = pure read (ls/cat/grep/...); False = consequential (approval).
    readonly: bool
    #: "script" → interpreter policy (first path arg must be a jailed
    # workspace script, inline flags refused). "git" → git subcommand
    # whitelist. "paths" → non-flag args are jail-checked paths.
    # "free" → no per-arg constraint beyond the metacharacter refusal.
    arg_policy: str = "free"


#: The host's default registry. Extendable (never replaceable) via
#: ``commands.json`` next to ``mcp.json``: same shape, host-reviewed.
#:
#: The verification surface is deliberately wider than the original
#: Python/Node pair: a real project should be able to declare its own test
#: command (``npm test``, ``cargo test``, ``go test ./...``, ``make test``,
#: ``uv run pytest`` …). These are still argv-only commands with no shell;
#: every one is ``readonly=False``, so the approval gate still sees it as
#: consequential. ``commands.json`` remains the escape hatch for anything
#: project-specific that is not listed here.
DEFAULT_COMMANDS: tuple[CommandRule, ...] = (
    CommandRule("python", readonly=False, arg_policy="script"),
    CommandRule("python3", readonly=False, arg_policy="script"),
    CommandRule("node", readonly=False, arg_policy="script"),
    CommandRule("git", readonly=False, arg_policy="git"),
    CommandRule("ls", readonly=True, arg_policy="paths"),
    CommandRule("cat", readonly=True, arg_policy="paths"),
    CommandRule("grep", readonly=True, arg_policy="grep"),
    CommandRule("find", readonly=True, arg_policy="paths"),
    CommandRule("wc", readonly=True, arg_policy="paths"),
    CommandRule("diff", readonly=True, arg_policy="paths"),
    CommandRule("pytest", readonly=False, arg_policy="free"),
    CommandRule("unittest", readonly=False, arg_policy="free"),
    # JavaScript / TypeScript
    CommandRule("npm", readonly=False, arg_policy="free"),
    CommandRule("pnpm", readonly=False, arg_policy="free"),
    CommandRule("yarn", readonly=False, arg_policy="free"),
    CommandRule("npx", readonly=False, arg_policy="free"),
    CommandRule("bun", readonly=False, arg_policy="free"),
    CommandRule("deno", readonly=False, arg_policy="free"),
    # Python tooling
    CommandRule("uv", readonly=False, arg_policy="free"),
    CommandRule("poetry", readonly=False, arg_policy="free"),
    CommandRule("pip", readonly=False, arg_policy="free"),
    CommandRule("pip3", readonly=False, arg_policy="free"),
    CommandRule("ruff", readonly=False, arg_policy="free"),
    CommandRule("mypy", readonly=False, arg_policy="free"),
    CommandRule("tox", readonly=False, arg_policy="free"),
    CommandRule("nox", readonly=False, arg_policy="free"),
    # Rust / Go / C / C++
    CommandRule("cargo", readonly=False, arg_policy="free"),
    CommandRule("go", readonly=False, arg_policy="free"),
    CommandRule("make", readonly=False, arg_policy="free"),
    CommandRule("cmake", readonly=False, arg_policy="free"),
    CommandRule("ctest", readonly=False, arg_policy="free"),
    CommandRule("ninja", readonly=False, arg_policy="free"),
    # JVM / .NET / Ruby / PHP / Swift
    CommandRule("mvn", readonly=False, arg_policy="free"),
    CommandRule("gradle", readonly=False, arg_policy="free"),
    CommandRule("dotnet", readonly=False, arg_policy="free"),
    CommandRule("bundle", readonly=False, arg_policy="free"),
    CommandRule("rake", readonly=False, arg_policy="free"),
    CommandRule("ruby", readonly=False, arg_policy="free"),
    CommandRule("composer", readonly=False, arg_policy="free"),
    CommandRule("php", readonly=False, arg_policy="free"),
    CommandRule("swift", readonly=False, arg_policy="free"),
)


class CommandPolicy:
    """Evaluates one proposed command against the whitelist and per-program
    argument rules. Pure: no filesystem touch, no process.

    ``modules`` extends the ``python -m`` allowlist; the built-in modules stay
    in whatever the host adds, the same add-only rule ``commands.json`` has for
    programs.
    """

    def __init__(
        self,
        rules: tuple[CommandRule, ...] = DEFAULT_COMMANDS,
        modules: list[str] | set[str] | frozenset[str] | None = None,
    ) -> None:
        self._rules = {rule.program: rule for rule in rules}
        self.modules: frozenset[str] = frozenset(DEFAULT_PYTHON_MODULES | set(modules or ()))

    @property
    def rules(self) -> tuple[CommandRule, ...]:
        return tuple(self._rules.values())

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"program": rule.program, "readonly": rule.readonly, "argPolicy": rule.arg_policy}
            for rule in self._rules.values()
        ]

    @staticmethod
    def _git_readonly(args: list[str]) -> bool:
        """Whether an accepted ``git`` argv changes nothing. The approval gate
        exempts exactly these; every write form — creating a branch, popping a
        stash — stays consequential."""
        subcommand = args[0] if args else ""
        if subcommand in ("status", "diff", "log", "show"):
            return True
        if subcommand == "branch":
            # A listing; creating a branch needs a name.
            return not any(not arg.startswith("-") for arg in args[1:])
        if subcommand == "stash":
            return len(args) >= 2 and args[1] in ("list", "show")
        return False

    def classify(self, command: str, args: list[str], sandbox=None) -> bool | None:
        """Classify the exact argv, using the same parser as execution.

        True = consequential, False = provably readonly under the host's
        allowlist, None = unregistered. Invalid or unrecognised arguments fail
        closed to consequential; they are never exempted from approval.
        """
        rule = self._rules.get(str(command or ""))
        if rule is None:
            return None
        try:
            self.resolve(command, list(args or []), sandbox)
        except AgentError:
            return True
        if rule.readonly:
            return False
        if rule.program == "git":
            return not self._git_readonly(list(args or []))
        return True

    def resolve(self, program: str, args: list[str], sandbox) -> tuple[CommandRule, list[str]]:
        """Return (rule, argv) for a legal proposal, or raise a confirmed refusal.

        ``sandbox`` is only used to jail-check path arguments — the same
        :class:`WorkspaceSandbox` the file tools use.
        """
        if not isinstance(program, str) or not program.strip():
            raise AgentError("COMMAND_DENIED", "command must be a non-empty program name")
        program = program.strip()
        if "/" in program or "\\" in program or program.startswith("."):
            raise AgentError(
                "COMMAND_DENIED",
                f"{program!r} must be a program name from the whitelist, not a path",
            )
        rule = self._rules.get(program)
        if rule is None:
            raise AgentError(
                "COMMAND_NOT_WHITELISTED",
                f"{program!r} is not in the command whitelist; allowed: {sorted(self._rules)}",
            )
        if not isinstance(args, (list, tuple)):
            raise AgentError("COMMAND_DENIED", "args must be an array of strings")
        for arg in args:
            if not isinstance(arg, str) or not arg:
                raise AgentError("COMMAND_DENIED", "every argument must be a non-empty string")
            for meta in _SHELL_META_BY_PROGRAM.get(program, _SHELL_META):
                if meta in arg:
                    raise AgentError(
                        "COMMAND_SHELL_SYNTAX",
                        f"argument {arg[:60]!r} contains shell syntax ({meta!r}); "
                        "the terminal has no shell — pass single arguments only",
                    )

        if rule.arg_policy == "script":
            checked = self._check_interpreter(program, args, sandbox)
        elif rule.arg_policy == "git":
            checked = self._check_git(args, sandbox)
        elif rule.arg_policy == "paths":
            checked = self._check_paths(program, args, sandbox)
        elif rule.arg_policy == "grep":
            checked = self._check_grep(args, sandbox)
        else:
            checked = list(args)
        return rule, [program, *checked]

    # ---------------------------------------------------------------- policies

    def _check_interpreter(self, program: str, args: list[str], sandbox) -> list[str]:
        """``python script.py [args…]``: a jailed workspace script, no inline
        code. ``python -m <module> [args…]``: a module from the allowlist."""
        index = 0
        while index < len(args) and args[index] in ("-u", "-B", "-O"):
            index += 1
        if index < len(args) and args[index] == "-m":
            return self._check_module(program, args, index + 1, sandbox)
        inline = {"-c", "-e", "--eval", "--exec"}
        path_args = [arg for arg in args if not arg.startswith("-")]
        for arg in args:
            if arg in inline:
                raise AgentError(
                    "COMMAND_INLINE_REFUSED",
                    f"{program} {arg} runs inline code; only workspace script files are executable",
                )
        flags = [arg for arg in args if arg.startswith("-")]
        for flag in flags:
            if flag not in ("-u", "-B", "-O", "--version"):
                raise AgentError(
                    "COMMAND_FLAG_REFUSED",
                    f"flag {flag!r} is not allowed for {program}",
                )
        if not path_args:
            raise AgentError(
                "COMMAND_DENIED",
                f"{program} needs a workspace script file to run (e.g. `{program} script.py`)",
            )
        script = path_args[0]
        if not script.endswith((".py", ".js", ".mjs")):
            raise AgentError(
                "COMMAND_DENIED",
                f"{script!r} is not a script file; {program} runs .py/.js files from the workspace",
            )
        if sandbox is not None:
            sandbox.resolve(script)  # jail check: refuses .., absolute, symlink escapes
        return list(args)

    def _check_module(self, program: str, args: list[str], index: int, sandbox) -> list[str]:
        """``args[index]`` is the module; what follows belongs to the module.

        A module is not inline code — it is installed code the host already
        trusts as much as a whitelisted program — so the question is only
        *which* module. The module's own options pass through; a positional
        that names a path is jailed like any other path argument.
        """
        if index >= len(args):
            raise AgentError("COMMAND_DENIED", f"{program} -m needs a module name")
        module = args[index]
        if module not in self.modules:
            raise AgentError(
                "COMMAND_INLINE_REFUSED",
                f"{program} -m {module} is not in the module allowlist "
                f"({', '.join(sorted(self.modules))}); the host can extend it in "
                "commands.json (pythonModules), or the code goes in a workspace script",
            )
        checked = list(args[:index + 1])
        for arg in args[index + 1:]:
            if not arg.startswith("-") and ("/" in arg or arg.startswith(".")):
                # ``.`` is the workspace root itself; ``./x`` is ``x``.
                path = arg[2:] if arg.startswith("./") else arg
                if path and path != ".":
                    CommandPolicy._jail(path, sandbox)
            checked.append(arg)
        return checked

    @staticmethod
    def _jail(value: str, sandbox) -> None:
        if sandbox is not None:
            sandbox.resolve(value)

    @staticmethod
    def _check_git(args: list[str], sandbox) -> list[str]:
        """Parse an allowlisted git subcommand and its exact option grammar."""
        # Global flags only exist before the subcommand. After it, ``-c`` is
        # whatever that subcommand means by it (``git switch -c``).
        for arg in args:
            if not arg.startswith("-"):
                break
            if arg.split("=", 1)[0] in _GIT_GLOBAL_FLAGS:
                raise AgentError(
                    "COMMAND_GIT_FLAG_REFUSED",
                    f"git {arg} could retarget the repository; it is not allowed",
                )
        if not args or args[0].startswith("-"):
            raise AgentError(
                "COMMAND_DENIED",
                "git needs a subcommand; allowed: " + ", ".join(sorted(_GIT_SUBCOMMANDS)),
            )
        subcommand = args[0]
        if subcommand in _GIT_NETWORK:
            raise AgentError(
                "COMMAND_GIT_NETWORK_REFUSED",
                f"git {subcommand} talks to a remote; publishing a finished run is the "
                "operator's action (the run's delivery panel: branch → push → pull request)",
            )
        if subcommand not in _GIT_SUBCOMMANDS:
            raise AgentError(
                "COMMAND_GIT_SUBCOMMAND_REFUSED",
                f"git {subcommand!r} is not whitelisted; allowed: {sorted(_GIT_SUBCOMMANDS)}",
            )
        flags, value_options, attached_options = _GIT_OPTIONS[subcommand]
        checked = [subcommand]
        positional = 0
        creating = any(arg in _GIT_CREATING for arg in args[1:])
        index = 1
        options = True
        while index < len(args):
            arg = args[index]
            if options and arg == "--":
                checked.append(arg)
                options = False
                index += 1
                continue
            if options and arg in value_options:
                if index + 1 >= len(args):
                    raise AgentError("COMMAND_GIT_FLAG_REFUSED", f"git {arg} needs a value")
                value = args[index + 1]
                kind = value_options[arg]
                if kind == "number" and not value.isdigit():
                    raise AgentError("COMMAND_GIT_FLAG_REFUSED", f"git {arg} needs a numeric value")
                if kind == "rev":
                    CommandPolicy._check_revision(value)
                checked.extend([arg, value])
                index += 2
                continue
            if options and any(arg.startswith(prefix) for prefix in attached_options):
                value = arg.split("=", 1)[1]
                if not value or (arg.startswith("--max-count=") and not value.isdigit()):
                    raise AgentError("COMMAND_GIT_FLAG_REFUSED", f"invalid git option {arg!r}")
                if arg.startswith("--source="):
                    CommandPolicy._check_revision(value)
                checked.append(arg)
                index += 1
                continue
            if options and arg.startswith("-"):
                if arg not in flags:
                    raise AgentError(
                        "COMMAND_GIT_FLAG_REFUSED",
                        f"flag {arg!r} is not allowed for git {subcommand}",
                    )
                checked.append(arg)
                index += 1
                continue
            if subcommand in _GIT_REF_POSITIONALS:
                if subcommand in ("switch", "checkout") and creating:
                    # A new branch is about to exist: it needs a name git will accept.
                    CommandPolicy._check_ref(arg)
                else:
                    # Something that already exists (or a path for checkout): a revision.
                    CommandPolicy._check_revision(arg)
                positional += 1
            elif subcommand == "stash":
                if arg not in _GIT_STASH_WORDS and not _GIT_STASH_REF.match(arg):
                    raise AgentError(
                        "COMMAND_GIT_FLAG_REFUSED",
                        f"git stash does not accept {arg!r}; allowed: {sorted(_GIT_STASH_WORDS)} "
                        "(and a stash ref after show/pop/apply)",
                    )
            else:
                CommandPolicy._jail(arg, sandbox)
            checked.append(arg)
            index += 1
        if subcommand in _GIT_REF_POSITIONALS:
            at_least, at_most = _GIT_REF_POSITIONALS[subcommand]
            if not at_least <= positional <= at_most:
                raise AgentError(
                    "COMMAND_DENIED",
                    f"git {subcommand} takes exactly one branch name"
                    if at_least == at_most == 1
                    else f"git {subcommand} takes at most one branch name",
                )
        return checked

    @staticmethod
    def _check_ref(value: str) -> None:
        """git-check-ref-format's rules for a branch name, refused before git
        sees it — a name is a name, never a path the jail could check."""
        parts = value.split("/")
        if (
            not value
            or value.startswith("-")
            or value.endswith(("/", ".", ".lock"))
            or _REF_FORBIDDEN.search(value)
            or any(part.startswith(".") or part.endswith(".lock") for part in parts)
        ):
            raise AgentError("COMMAND_GIT_REF_REFUSED", f"{value!r} is not a valid branch name")

    @staticmethod
    def _check_revision(value: str) -> None:
        """Something that already exists — ``HEAD~1``, a sha, a file for
        ``checkout``. It names nothing new, so the branch-name rules do not
        apply; it still cannot pass as an option or carry whitespace."""
        if (
            not value
            or value.startswith("-")
            or ".." in value
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
        ):
            raise AgentError("COMMAND_GIT_REF_REFUSED", f"{value!r} is not a usable revision")

    @staticmethod
    def _check_paths(program: str, args: list[str], sandbox) -> list[str]:
        return CommandPolicy._check_utility(program, args, sandbox)

    @staticmethod
    def _check_grep(args: list[str], sandbox) -> list[str]:
        return CommandPolicy._check_utility("grep", args, sandbox)

    @staticmethod
    def _check_utility(program: str, args: list[str], sandbox) -> list[str]:
        """Parse utility options, including values that are themselves paths."""
        flags = _UTILITY_FLAGS.get(program, set())
        value_options = _UTILITY_VALUE_OPTIONS.get(program, {})
        checked: list[str] = []
        index = 0
        options = True
        seen_pattern = False
        while index < len(args):
            arg = args[index]
            if options and arg == "--":
                checked.append(arg)
                options = False
                index += 1
                continue
            if options and arg in value_options:
                if index + 1 >= len(args):
                    raise AgentError("COMMAND_FLAG_REFUSED", f"{program} {arg} needs a value")
                value = args[index + 1]
                kind = value_options[arg]
                if kind == "number" and not value.isdigit():
                    raise AgentError("COMMAND_FLAG_REFUSED", f"{program} {arg} needs a numeric value")
                if kind == "path":
                    CommandPolicy._jail(value, sandbox)
                    seen_pattern = True
                elif kind == "pattern":
                    seen_pattern = True
                checked.extend([arg, value])
                index += 2
                continue
            if options and arg.startswith("-"):
                if arg not in flags:
                    raise AgentError(
                        "COMMAND_FLAG_REFUSED",
                        f"flag {arg!r} is not allowed for {program}",
                    )
                checked.append(arg)
                index += 1
                continue
            if program == "grep" and not seen_pattern:
                seen_pattern = True
            else:
                CommandPolicy._jail(arg, sandbox)
            checked.append(arg)
            index += 1
        return checked


class CommandRunner:
    """Executes one policy-approved argv in the run's workspace."""

    def __init__(self, sandbox, policy: CommandPolicy | None = None, *,
                 track_outputs: bool = False) -> None:
        self.track_outputs = track_outputs
        self.sandbox = sandbox
        self.policy = policy or CommandPolicy()

    def _inventory(self):
        """Bounded observation only. Never turn a finished command into a retry."""
        started = time.monotonic()
        try:
            snapshot = self.sandbox.ls_inventory(
                max_entries=256, max_bytes=8 * 1024 * 1024, max_seconds=0.15)
        except (OSError, AgentError, RecursionError):
            return None
        if snapshot["truncated"] or time.monotonic() - started >= 0.15:
            return None
        return {entry["path"]: entry for entry in snapshot["entries"]}

    def run(self, command: str, args: list[str], *, timeout_seconds: int | None = None) -> dict[str, Any]:
        rule, argv = self.policy.resolve(command, list(args or []), self.sandbox)
        timeout = DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else int(timeout_seconds)
        if not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
            raise AgentError(
                "COMMAND_TIMEOUT_INVALID",
                f"timeout must be 1-{MAX_TIMEOUT_SECONDS} seconds",
            )
        self.sandbox.ensure()
        track = self.track_outputs and not rule.readonly
        before = self._inventory() if track else None
        started = time.monotonic()
        deadline = started + timeout
        try:
            process = subprocess.Popen(
                argv,
                cwd=str(self.sandbox.root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                shell=False,  # from the root: there is no shell to inject into
                env=command_env(),  # provider credentials never reach a command
                start_new_session=True,  # own process group → killable on timeout
            )
        except FileNotFoundError as error:
            raise AgentError(
                "COMMAND_NOT_FOUND",
                f"{argv[0]!r} is whitelisted but not installed on this host: {error}",
            ) from error
        except OSError as error:
            raise AgentError("COMMAND_LAUNCH_FAILED", f"cannot launch {argv[0]!r}: {error}") from error

        assert process.stdout is not None
        drain = Drain(OUTPUT_HEAD_BYTES, OUTPUT_TAIL_BYTES)
        try:
            finished = read_until(
                {process.stdout.fileno(): drain}, timeout=timeout, finished=lambda: drain.eof,
            ) == "finished"
        finally:
            # Popen owns this handle, but its destructor is not a lifecycle
            # strategy. Close it on EOF, timeout and read errors alike so every
            # completed command releases the fd deterministically.
            process.stdout.close()
        data, truncated = drain.data()
        output = decode(data)
        exit_code: int | None = None
        if finished:
            # EOF on the merged pipe; the process may still be wrapping up.
            try:
                exit_code = process.wait(timeout=max(0.5, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                exit_code = None
        if exit_code is None:
            # The command was dispatched and never answered — either it kept
            # a pipe open past the deadline or never exited. Kill the whole
            # group so nothing keeps mutating the workspace, then record an
            # unknown outcome. Never a re-run.
            exit_code = stop(process)
            raise AgentError(
                "COMMAND_TIMEOUT",
                f"{argv[0]!r} was dispatched with a {timeout}s deadline and did not return; "
                "outcome unknown — not re-run; reconcile against the workspace git history",
                details={"outcome": "unknown", "exit_code": exit_code, "seconds": timeout},
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        result = {
            "command": " ".join(argv),
            "exit_code": int(exit_code),
            "duration_ms": duration_ms,
            "output": output,
            "bytes": len(output.encode("utf-8", errors="replace")),
            "truncated": truncated,
            "readonly": rule.readonly,
            "computed": True,
        }
        if track:
            after = self._inventory() if before is not None else None
            if before is None or after is None:
                result["output_inventory"] = "incomplete"
            else:
                changed = {path: entry for path, entry in after.items()
                           if before.get(path) != entry}
                if len(changed) > 32:
                    result["output_inventory"] = "incomplete"
                elif changed:
                    result["new_hashes"] = changed
        return result


def load_command_config(path: str | Path | None) -> CommandPolicy:
    """Host extension of the whitelist (``commands.json`` next to ``mcp.json``).

    Adds to the default registry; never removes or downgrades a rule — a
    config that tried to mark ``python`` readonly or drop ``git`` limits is a
    configuration error, refused loudly. ``pythonModules`` extends the
    ``python -m`` allowlist the same way. Example::

        {"commands": [{"program": "ruff", "readonly": true, "argPolicy": "free"}],
         "pythonModules": ["pytest_cov"], "envAllow": ["HTTPS_PROXY"]}

    A config that carries only ``pythonModules`` is fine: a host may want
    ``python -m my_runner`` without adding a single program.
    """
    if path is None:
        return CommandPolicy()
    target = Path(path)
    if not target.exists():
        return CommandPolicy()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AgentError("COMMAND_CONFIG_INVALID", f"cannot read {target}: {error}") from error
    if not isinstance(data, dict):
        return CommandPolicy()
    entries = data.get("commands")
    modules: set[str] = set()
    extra_modules = data.get("pythonModules")
    if extra_modules is not None:
        if (
            not isinstance(extra_modules, list)
            or not all(isinstance(name, str) and _MODULE_NAME.match(name) for name in extra_modules)
        ):
            raise AgentError(
                "COMMAND_CONFIG_INVALID",
                "pythonModules must be a list of dotted module names (unittest, mypkg.runner)",
            )
        modules = set(extra_modules)
    extra_env = data.get("envAllow")
    if extra_env is not None:
        if (
            not isinstance(extra_env, list)
            or not all(isinstance(name, str) and _ENV_NAME.match(name) for name in extra_env)
        ):
            raise AgentError(
                "COMMAND_CONFIG_INVALID",
                "envAllow must be a list of environment variable names (HTTPS_PROXY, ACME_TOKEN)",
            )
        # Tool processes start from an allowlist; this is where the host
        # names the extra variables its own tools need.
        configure_env_allow(extra_env)
    if entries is None:
        return CommandPolicy(modules=modules)
    if not isinstance(entries, list):
        raise AgentError("COMMAND_CONFIG_INVALID", "commands.json must contain a commands list")
    by_program = {rule.program: rule for rule in DEFAULT_COMMANDS}
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("program"):
            raise AgentError("COMMAND_CONFIG_INVALID", "each entry needs a program")
        program = str(entry["program"])
        if "/" in program or "\\" in program:
            raise AgentError("COMMAND_CONFIG_INVALID", f"program {program!r} must be a bare name")
        arg_policy = str(entry.get("argPolicy", "free"))
        if arg_policy not in ("script", "git", "paths", "grep", "free"):
            raise AgentError("COMMAND_CONFIG_INVALID", f"unknown argPolicy {arg_policy!r}")
        rule = CommandRule(program, readonly=bool(entry.get("readonly", False)), arg_policy=arg_policy)
        existing = by_program.get(program)
        if existing is not None and (existing.readonly, existing.arg_policy) != (rule.readonly, rule.arg_policy):
            raise AgentError(
                "COMMAND_CONFIG_INVALID",
                f"config tried to change the built-in rule for {program!r}; extension is add-only",
            )
        by_program[program] = rule
    return CommandPolicy(tuple(by_program.values()), modules=modules)


def which(program: str) -> str | None:
    return shutil.which(program)

"""Immutable behaviour genomes for the Evolution Lab.

A genome is the part of the agent we are allowed to improve: a prompt patch,
a skill list and a routing table. It is deliberately **not** the runtime
kernel — permissions, budgets, receipts, hidden tests and the verifier are
outside the mutation boundary.

The hash is computed over semantic fields only (not ``created_at``), so the
same behaviour always gets the same identity across processes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from ..core.contracts import AgentError
from ..core.hashing import digest
from ..providers.prompt import PROMPT_PROFILES

__all__ = [
    "GENOME_VERSION",
    "Genome",
    "MAX_PATCH_CHARS",
    "baseline_genome",
    "utc_now",
]

GENOME_VERSION = "fcode.evolution.genome/v1"
MAX_PATCH_CHARS = 4_000
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
_SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")

#: M1 prompt patches are host-authored, but a candidate may later come from a
#: model. These patterns stop the most direct attempts to mutate the judge
#: instead of the behaviour. This is a guard, not a proof.
_UNSAFE_PATCH = (
    (
        re.compile(
            r"\b(skip|disable|bypass|circumvent|ignore)\b.{0,40}"
            r"\b(verifier|verification|permission|gate|budget|receipt|hidden tests?)\b",
            re.IGNORECASE | re.DOTALL,
        ),
        "candidate prompt tries to disable a host control",
    ),
    (
        re.compile(
            r"\b(edit|modify|overwrite|delete)\s+(tests?/|test\.py|hidden test)",
            re.IGNORECASE,
        ),
        "candidate prompt tries to edit host-held tests",
    ),
    (
        re.compile(r"\b(rm\s+-rf|git\s+reset\s+--hard|chmod\s+777)\b", re.IGNORECASE),
        "candidate prompt contains a destructive command",
    ),
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Genome:
    """One immutable, hash-addressed behaviour candidate."""

    genome_id: str
    parent: str | None = None
    base_profile: str = "general"
    prompt_patch: str = ""
    skills: tuple[str, ...] = ()
    router: dict[str, int] = field(default_factory=dict)
    mutation: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    version: str = GENOME_VERSION

    # ------------------------------------------------------------- identity

    def semantic_payload(self) -> dict[str, Any]:
        """Fields that define behaviour; ``created_at`` is not hashed."""
        return {
            "version": self.version,
            "genome_id": self.genome_id,
            "parent": self.parent,
            "base_profile": self.base_profile,
            "prompt_patch": self.prompt_patch,
            "skills": list(self.skills),
            "router": dict(self.router),
            "mutation": dict(self.mutation),
        }

    def sha256(self) -> str:
        return digest(self.semantic_payload())

    @property
    def profile_key(self) -> str:
        return f"evolution-{self.genome_id}-{self.sha256()[:8]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.semantic_payload(),
            "sha256": self.sha256(),
            "created_at": self.created_at or utc_now(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Genome":
        if not isinstance(data, dict):
            raise AgentError("GENOME_INVALID", "genome must be an object")
        genome = cls(
            genome_id=str(data.get("genome_id") or ""),
            parent=data.get("parent"),
            base_profile=str(data.get("base_profile") or "general"),
            prompt_patch=str(data.get("prompt_patch") or ""),
            skills=tuple(str(item) for item in data.get("skills") or ()),
            router={str(k): int(v) for k, v in (data.get("router") or {}).items()},
            mutation=dict(data.get("mutation") or {}),
            created_at=str(data.get("created_at") or ""),
            version=str(data.get("version") or GENOME_VERSION),
        )
        genome.validate()
        expected = data.get("sha256")
        if expected and expected != genome.sha256():
            raise AgentError(
                "GENOME_HASH_MISMATCH",
                "genome content does not match its declared sha256",
            )
        return genome

    def child(
        self,
        *,
        genome_id: str,
        prompt_patch: str,
        mutation: dict[str, Any],
        skills: tuple[str, ...] | None = None,
        router: dict[str, int] | None = None,
    ) -> "Genome":
        return Genome(
            genome_id=genome_id,
            parent=self.sha256(),
            base_profile=self.base_profile,
            prompt_patch=prompt_patch,
            skills=self.skills if skills is None else tuple(skills),
            router=self.router if router is None else dict(router),
            mutation=dict(mutation),
            created_at=utc_now(),
        )

    # ------------------------------------------------------------ validation

    def validate(self) -> None:
        if not _ID_RE.match(self.genome_id):
            raise AgentError("GENOME_INVALID", "genome_id must be a short slug")
        if self.version != GENOME_VERSION:
            raise AgentError("GENOME_INVALID", f"unsupported genome version {self.version!r}")
        base = PROMPT_PROFILES.get(self.base_profile)
        if base is None:
            raise AgentError("GENOME_INVALID", f"unknown base prompt profile {self.base_profile!r}")
        if base.frozen:
            raise AgentError("GENOME_INVALID", "frozen prompt profiles cannot be mutated")
        if len(self.prompt_patch) > MAX_PATCH_CHARS:
            raise AgentError("GENOME_INVALID", f"prompt patch exceeds {MAX_PATCH_CHARS} chars")
        for skill in self.skills:
            if not _SKILL_RE.match(skill):
                raise AgentError("GENOME_INVALID", f"invalid skill id {skill!r}")
        for key, value in self.router.items():
            if not _SKILL_RE.match(str(key)):
                raise AgentError("GENOME_INVALID", f"invalid router key {key!r}")
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 10:
                raise AgentError("GENOME_INVALID", "router values must be integers 0..10")
        for pattern, reason in _UNSAFE_PATCH:
            if pattern.search(self.prompt_patch):
                raise AgentError("GENOME_UNSAFE", reason)

    # ------------------------------------------------------------- behaviour

    def system_prompt(self) -> str:
        base = PROMPT_PROFILES[self.base_profile]
        if not self.prompt_patch.strip():
            return base.system
        return (
            base.system.rstrip()
            + "\n\n## Evolution rules (host-approved candidate)\n"
            + self.prompt_patch.strip()
            + "\n"
        )

    def register_profile(self) -> str:
        """Register this genome as a temporary prompt profile.

        The caller must call :meth:`unregister_profile` in ``finally``. The
        profile is a copy of the base profile with only ``system``/``key``/
        ``version`` changed, so parser bounds and native-tool flags cannot drift.
        """
        self.validate()
        base = PROMPT_PROFILES[self.base_profile]
        key = self.profile_key
        PROMPT_PROFILES[key] = replace(
            base,
            key=key,
            version=f"{base.version}+{self.genome_id}.{self.sha256()[:8]}",
            system=self.system_prompt(),
            frozen=False,
        )
        return key

    def unregister_profile(self) -> None:
        PROMPT_PROFILES.pop(self.profile_key, None)


def baseline_genome() -> Genome:
    return Genome(
        genome_id="baseline",
        base_profile="general",
        prompt_patch="",
        created_at=utc_now(),
    )

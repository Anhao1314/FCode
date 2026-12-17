"""FCode Evolution Lab — evidence-gated self-improvement (M1).

Evolves the soft layer (prompt/skills/router), never the runtime kernel.
"""

from .arena import DEFAULT_TASK_IDS, evaluate
from .genome import GENOME_VERSION, Genome, baseline_genome
from .lab import EvolutionLab
from .ledger import EvolutionLedger
from .mutation import FailureCluster, Mutation, mine_failure_clusters, propose_mutations
from .selection import compare

__all__ = [
    "DEFAULT_TASK_IDS",
    "EvolutionLab",
    "EvolutionLedger",
    "FailureCluster",
    "GENOME_VERSION",
    "Genome",
    "Mutation",
    "baseline_genome",
    "compare",
    "evaluate",
    "mine_failure_clusters",
    "propose_mutations",
]

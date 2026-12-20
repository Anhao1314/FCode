"""Advisory System One decisions for FixAccept.

Nothing in this package is allowed to turn a host verifier's ``fail`` into a
``pass``.  It exists to answer narrow, typed questions about a state (including
an image) and to make uncertainty explicit.
"""

from __future__ import annotations

__all__ = ["contracts", "service", "jev_visual"]

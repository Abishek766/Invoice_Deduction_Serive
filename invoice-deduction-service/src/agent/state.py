"""Re-export DeductionState from its canonical location in src/schemas/state.py."""

from __future__ import annotations

from src.schemas.state import (  # noqa: F401 — re-exported for backward compat
    DeductionState,
    merge_resolved_fields,
    merge_unresolved_fields,
)

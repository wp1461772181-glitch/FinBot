"""The single switch for forecasting's automatic revisions (shared by both official monitors)."""

from __future__ import annotations

import os


def automatic_revisions_enabled() -> bool:
    """Whether a new official filing may trigger an automatic forecast revision.

    Forecasting is frozen (owner, 2026-11-29): the default is off, so the background ``forecast`` model role
    is not spent on its own.  Set ``FORECAST_AUTOMATIC_REVISIONS=on`` to turn it back on.  Jobs the owner
    starts himself are unaffected, and jobs already queued stay as they are.
    """
    return os.getenv("FORECAST_AUTOMATIC_REVISIONS", "off").strip().lower() in {"1", "true", "yes", "on"}

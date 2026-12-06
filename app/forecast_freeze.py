"""Forecasting is frozen (owner, 2026-11-29): the switch for automatic revisions (shared by both official monitors), and the one for
what the chat model is offered of it."""

from __future__ import annotations

import os


def automatic_revisions_enabled() -> bool:
    """Whether a new official filing may trigger an automatic forecast revision.

    Forecasting is frozen (owner, 2026-11-29): the default is off, so the background ``forecast`` model role
    is not spent on its own.  Set ``FORECAST_AUTOMATIC_REVISIONS=on`` to turn it back on.  Jobs the owner
    starts himself are unaffected, and jobs already queued stay as they are.
    """
    return os.getenv("FORECAST_AUTOMATIC_REVISIONS", "off").strip().lower() in {"1", "true", "yes", "on"}


def model_tools_offered() -> bool:
    """Whether the chat model is offered forecasting: the ``query_latest_forecast`` read and the ``forecast``, ``revise_forecast`` and
    ``start_historical_replay`` operations.

    Off by default (owner, 2026-12-06): no forecast has been made since 2026-11-04, and the model read the saved ones 17 times in
    thirty days, a month-old forecast answered as if it were current.  The pages and their routes are untouched (a job he starts
    there runs as before); a card already waiting can still be pressed.  ``FORECAST_MODEL_TOOLS=on`` offers them again.  Read once,
    when the kernel is imported: the tool list and the ``act`` directory are part of the cached prefix.
    """
    return os.getenv("FORECAST_MODEL_TOOLS", "off").strip().lower() in {"1", "true", "yes", "on"}

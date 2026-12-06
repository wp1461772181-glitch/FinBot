"""The API process keeps FinBot's own INFO logs (12-06: uvicorn configures only its loggers, so every app log.info was dropped)."""
import logging

from app.main import configure_app_logging


def test_app_loggers_get_a_handler_at_info_and_third_party_ones_stay_quiet(monkeypatch):
    root, app_logger = logging.getLogger(), logging.getLogger("app")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(app_logger, "handlers", [])
    monkeypatch.setattr(app_logger, "level", logging.NOTSET)
    monkeypatch.setattr(app_logger, "propagate", True)
    httpx_level = logging.getLogger("httpx").getEffectiveLevel()

    assert configure_app_logging() is True
    assert len(app_logger.handlers) == 1 and app_logger.level == logging.INFO and not app_logger.propagate
    assert logging.getLogger("app.background").isEnabledFor(logging.INFO)
    assert logging.getLogger("httpx").getEffectiveLevel() == httpx_level      # one line per request would fill the 20 MB journal
    assert configure_app_logging() is False                                   # once only: no second handler on a second start


def test_a_process_that_configured_logging_itself_is_left_alone(monkeypatch):
    root, app_logger = logging.getLogger(), logging.getLogger("app")
    monkeypatch.setattr(root, "handlers", [logging.NullHandler()])
    monkeypatch.setattr(app_logger, "handlers", [])
    assert configure_app_logging() is False and app_logger.handlers == []

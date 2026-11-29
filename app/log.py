"""Application logging.

One consistent format for all app loggers, controlled by LOG_LEVEL (default
INFO). Loggers are namespaced under "app.*" so they're easy to filter:

    2026-07-16 09:12:01 INFO  app.llm: tailor ok model=gpt-5.4-mini ...

Privacy: log identifiers, counts, durations, and outcomes — never resume text,
JD text, passwords, or generated content.
"""
import logging
import os
import sys

_CONFIGURED = False


def setup_logging() -> None:
    """Configure the app's log handler once (idempotent)."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    _CONFIGURED = True

    level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-5s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    ))
    app_logger = logging.getLogger("app")
    app_logger.setLevel(level)
    app_logger.addHandler(handler)
    app_logger.propagate = False  # don't duplicate through uvicorn's root handler


def get_logger(name: str) -> logging.Logger:
    """A namespaced app logger, e.g. get_logger("llm") -> app.llm."""
    setup_logging()
    return logging.getLogger(f"app.{name}")

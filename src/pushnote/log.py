"""Logging setup: rotating file log in ~/.local/state/pushnote/pushnote.log."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(state_dir: Path, level: str = "INFO") -> None:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("pushnote")
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        file_handler = RotatingFileHandler(
            state_dir / "pushnote.log",
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(formatter)
    logger.addHandler(console)

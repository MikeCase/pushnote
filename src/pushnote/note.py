"""Note model."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from .context import Context


@dataclass
class Note:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    text: str = ""
    context: Context = field(default_factory=Context)
    audio_path: str | None = None

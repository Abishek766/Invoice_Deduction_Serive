"""Prompt asset loading — prompt text lives in files, never in code."""

from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).resolve().parent

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Z0-9_]+)\s*\}\}")


class PromptLoader:
    """Caches prompt files and renders ``{{PLACEHOLDER}}`` slots on demand."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = Path(directory) if directory else PROMPT_DIR
        self._cache: dict[str, str] = {}

    def load(self, name: str) -> str:
        if name not in self._cache:
            path = self.directory / f"{name}.txt"
            if path.is_file():
                self._cache[name] = path.read_text(encoding="utf-8")
            else:
                logger.warning("prompt file not found — returning empty string: %s", path)
                self._cache[name] = ""
        return self._cache[name]

    def render(self, name: str, **slots: str) -> str:
        template = self.load(name)

        def substitute(match: re.Match[str]) -> str:
            return slots.get(match.group(1), match.group(0))

        return _PLACEHOLDER.sub(substitute, template)


_default_loader = PromptLoader()


def get_prompt_loader() -> PromptLoader:
    return _default_loader

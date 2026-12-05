"""Versioned prompt files: `worker/prompts/{agent}/v{N}.md`.

Prompts are kept out of Python code on purpose: a prompt change is then a reviewable
diff of its own, an old version stays available for comparison (evals can run v1 and
v2 on the same golden set), and every `llm_usage` record says which version produced
the output.

File format (Markdown, so it renders nicely on GitHub):

    # copy_tweet v1            <- title, ignored
    ## system
    You are ...                <- system message
    ## user
    Shop: $brand ...           <- user message; $name placeholders filled by render()

Placeholders use `string.Template` (`$name`) rather than `str.format` (`{name}`),
because prompts are full of literal JSON braces.

By default an agent uses its newest version. PROMPT_VERSIONS pins one instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from string import Template
from typing import Any

from common.settings import get_settings

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_VERSION_FILE = re.compile(r"^v(\d+)\.md$")
_SECTION = re.compile(r"^##\s+(system|user)\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    system: str
    user_template: str

    def render(self, **variables: Any) -> str:
        # substitute(), not safe_substitute(): a missing variable is a bug, fail loudly.
        return Template(self.user_template).substitute(variables)


def available_versions(name: str) -> list[str]:
    folder = PROMPTS_DIR / name
    found = [m for p in folder.glob("v*.md") if (m := _VERSION_FILE.match(p.name))]
    return [f"v{n}" for n in sorted(int(m.group(1)) for m in found)]


def load_prompt(name: str, version: str | None = None) -> Prompt:
    version = version or get_settings().prompt_versions.get(name)
    if version is None:
        versions = available_versions(name)
        if not versions:
            raise FileNotFoundError(f"No prompt files in {PROMPTS_DIR / name}")
        version = versions[-1]
    return _parse(name, version)


@lru_cache
def _parse(name: str, version: str) -> Prompt:
    path = PROMPTS_DIR / name / f"{version}.md"
    text = path.read_text(encoding="utf-8")
    parts = _SECTION.split(text)  # [preamble, "system", body, "user", body]
    sections = {parts[i].lower(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if set(sections) != {"system", "user"}:
        raise ValueError(f"{path} needs exactly one '## system' and one '## user' section")
    return Prompt(name, version, sections["system"], sections["user"])

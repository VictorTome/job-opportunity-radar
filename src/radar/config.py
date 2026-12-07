"""Load the candidate profile and the source list.

The real profile is private: it is read from profile.yaml (git-ignored) or
from the PROFILE_YAML environment variable (a GitHub Actions secret).
profile.example.yaml documents every field.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml


def load_env_file(path: str = ".env") -> None:
    """Minimal .env loader for local runs; real env vars always win."""
    file = Path(path)
    if not file.exists():
        return
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_profile(path: str = "profile.yaml") -> dict:
    if os.environ.get("PROFILE_YAML"):
        return yaml.safe_load(os.environ["PROFILE_YAML"])
    for candidate in (path, "profile.example.yaml"):
        if Path(candidate).exists():
            return yaml.safe_load(Path(candidate).read_text(encoding="utf-8"))
    raise FileNotFoundError("profile.yaml not found (copy profile.example.yaml)")


def load_sources(path: str = "sources.yaml") -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}

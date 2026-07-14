"""Fail a release when the v-tag and project version differ."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any


def main() -> None:
    tag = os.environ.get("GITHUB_REF_NAME", "").strip()
    with Path("pyproject.toml").open("rb") as stream:
        payload: dict[str, Any] = tomllib.load(stream)
    project = payload.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("version"), str):
        raise SystemExit("pyproject.toml has no project.version")
    expected = f"v{project['version']}"
    if tag != expected:
        raise SystemExit(f"release tag {tag!r} must equal {expected!r}")


if __name__ == "__main__":
    main()

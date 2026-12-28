"""Settings files shipped inside the package, so they load the same from any working directory."""

from functools import lru_cache
from importlib.resources import files
from typing import Any

import yaml


@lru_cache
def load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((files(__package__) / name).read_text("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"{name} is empty or malformed")
    return data

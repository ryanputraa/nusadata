"""Registry of available sources."""

from __future__ import annotations

from typing import Any

from .base import CollectResult, Source
from .bmkg_quakes import BmkgQuakes
from .bmkg_weather import BmkgWeather
from .ckan import CkanCatalog

REGISTRY: dict[str, type[Source]] = {
    cls.name: cls for cls in (BmkgQuakes, BmkgWeather, CkanCatalog)
}

#: Command-line spelling of options whose flag differs from the option name.
_FLAGS = {"feeds": "--feed"}


def _flag(option: str) -> str:
    return _FLAGS.get(option, "--" + option.replace("_", "-"))


def get_source(name: str, **options: Any) -> Source:
    """Build a source by name. Options left as ``None`` (or empty lists) are ignored;
    an option the source does not use is an error rather than silently dropped."""
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise ValueError(f"unknown source {name!r}; available: {', '.join(REGISTRY)}") from None
    given = {k: v for k, v in options.items() if v is not None and v != []}
    unused = sorted(set(given) - cls.accepts)
    if unused:
        flags = ", ".join(_flag(option) for option in unused)
        raise ValueError(f"{name} does not use {flags}")
    return cls(**given)


__all__ = ["REGISTRY", "CollectResult", "Source", "get_source"]

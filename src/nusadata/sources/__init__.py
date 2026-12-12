"""Registry of available sources."""

from __future__ import annotations

from .base import CollectResult, Source
from .bmkg_quakes import BmkgQuakes
from .bmkg_weather import BmkgWeather
from .ckan import CkanCatalog

REGISTRY: dict[str, type[Source]] = {
    cls.name: cls for cls in (BmkgQuakes, BmkgWeather, CkanCatalog)
}


def get_source(name: str, **options: object) -> Source:
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise ValueError(f"unknown source {name!r}; available: {', '.join(REGISTRY)}") from None
    return cls(**options)


__all__ = ["REGISTRY", "CollectResult", "Source", "get_source"]

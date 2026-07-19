# SPDX-License-Identifier: MIT
"""Platform registry — resolves platform name to connector class."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .base import PlatformConnector

_REGISTRY: dict[str, type["PlatformConnector"]] = {}


def register(name: str):
    """Decorator that registers a connector class under a platform name."""
    def decorator(cls: type["PlatformConnector"]) -> type["PlatformConnector"]:
        _REGISTRY[name.lower()] = cls
        cls.platform_name = name.lower()
        return cls
    return decorator


def get_connector(platform: str, config: dict[str, Any]) -> "PlatformConnector":
    """Instantiate a connector by platform name.

    Raises KeyError if platform is not registered.
    Raises ImportError if the platform's optional dependency is missing.
    """
    key = platform.lower()
    if key not in _REGISTRY:
        available = sorted(_REGISTRY)
        raise KeyError(
            f"Unknown platform '{platform}'. Registered: {available}. "
            f"Install the matching extra: pip install 'the-data-clinic[{key}]'"
        )
    return _REGISTRY[key](config)


def registered_platforms() -> list[str]:
    return sorted(_REGISTRY)

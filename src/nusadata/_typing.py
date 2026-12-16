"""Typing helpers shared across the package.

The record types are ``TypedDict``s so they document their fields and type-check. The
MCP server also turns them into JSON Schemas through pydantic, which on Python 3.11
only accepts ``typing_extensions.TypedDict``; 3.12 and later can use the standard one.
"""

import sys

if sys.version_info >= (3, 12):
    from typing import TypedDict
else:  # pragma: no cover - exercised by the 3.11 CI job
    from typing_extensions import TypedDict

__all__ = ["TypedDict"]

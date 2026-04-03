#!/usr/bin/env python3
"""Project version metadata."""

VERSION = "1.3.5"


def short_version() -> str:
    parts = VERSION.split(".")
    if len(parts) >= 2:
        return ".".join(parts[:2])
    return VERSION

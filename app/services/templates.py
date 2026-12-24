from __future__ import annotations

from typing import Any


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:  # noqa: D105
        return "{" + key + "}"


def render_template(template: str, values: dict[str, Any]) -> str:
    try:
        return template.format_map(_SafeDict(values))
    except (ValueError, IndexError):
        # Если в шаблоне сломан синтаксис фигурных скобок — возвращаем как есть.
        return template

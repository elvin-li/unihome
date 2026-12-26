"""Zero-overhead lazy package attribute export helpers.

Uses CPython's ``builtins.__import__`` directly instead of ``importlib`` so
package ``__getattr__`` stays fast and safe inside active event loops.
"""

from __future__ import annotations

import builtins
from collections.abc import Callable, Mapping, Sequence
from typing import Any

__all__ = ("expand_exports", "resolve_lazy_export")


def expand_exports(groups: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, str]]:
    """Expand ``{'.submod': ('SymA', ...)}`` into a ``{sym: (mod, sym)}`` lookup dict."""
    return {sym: (mod, sym) for mod, syms in groups.items() for sym in syms}


def resolve_lazy_export(
    pkg_name: str,
    pkg_globals: dict[str, Any],
    name: str,
    exports: Mapping[str, tuple[str, str] | str],
    platform_cls_getter: Callable[[], type[Any]] | None = None,
    import_sub: Callable[[str], Any] | None = None,
) -> Any:
    """Resolve and cache a package lazy export via relative ``__import__``."""
    if name == "platform" and platform_cls_getter is not None:
        val = platform_cls_getter()()
        pkg_globals["platform"] = val
        return val
    target = exports.get(name)
    if target is None:
        raise AttributeError(f"module {pkg_name!r} has no attribute {name!r}")
    if isinstance(target, str):
        sub, attr = target, name
    else:
        sub, attr = target
    if import_sub is not None:
        mod = import_sub(sub)
    else:
        sub_name = sub.lstrip(".")
        mod = getattr(builtins.__import__("", pkg_globals, None, (sub_name,), 1), sub_name)
    val = getattr(mod, attr)
    pkg_globals[name] = val
    return val

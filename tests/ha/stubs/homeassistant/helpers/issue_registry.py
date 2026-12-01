"""Stand-in for homeassistant.helpers.issue_registry: issues kept in hass.data."""
from __future__ import annotations

import enum
from typing import Any


class IssueSeverity(enum.StrEnum):
    CRITICAL = "critical"
    ERROR = "error"
    WARNING = "warning"


def issues(hass: Any) -> dict[tuple[str, str], dict[str, Any]]:
    return hass.data.setdefault("_issues", {})


def async_create_issue(hass: Any, domain: str, issue_id: str, *, is_fixable: bool,
                       severity: IssueSeverity, translation_key: str,
                       translation_placeholders: dict | None = None, is_persistent: bool = False,
                       **kw: Any) -> None:
    issues(hass)[(domain, issue_id)] = {
        "is_fixable": is_fixable, "severity": severity, "translation_key": translation_key,
        "translation_placeholders": translation_placeholders, "is_persistent": is_persistent, **kw}
    hass.data.setdefault("_issue_log", []).append(("create", issue_id))


def async_delete_issue(hass: Any, domain: str, issue_id: str) -> None:
    issues(hass).pop((domain, issue_id), None)
    hass.data.setdefault("_issue_log", []).append(("delete", issue_id))

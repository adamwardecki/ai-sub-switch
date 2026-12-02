"""Native helper facade and pure matching utilities retained for compatibility."""

import re

from .errors import DesktopUnavailable
from .native_helper import NativeDesktop as Desktop
from .native_helper import NativeHandoff as Handoff

__all__ = ["Desktop", "DesktopUnavailable", "Handoff"]


def _model_results(nodes, label, provider):
    pattern = re.compile(
        rf"^{re.escape(label)}\s+{re.escape(provider)}(?:\s|$)", re.IGNORECASE
    )
    return [
        node
        for node, role, name in nodes
        if role != "AXStaticText" and pattern.search(" ".join(name.split()))
    ]


def _quota_retry(nodes):
    error = ""
    candidate = None
    limit = re.compile(
        r"you(?:'|’)ve hit your (?:[0-9]+-hour|[0-9]+-day|weekly|daily) limit",
        re.IGNORECASE,
    )
    for node, role, name in nodes:
        if role == "AXStaticText" and name.startswith("Claude Code error:"):
            error = name
            candidate = None
        if role == "AXButton" and name == "Retry":
            candidate = node if limit.search(error) else None
            error = ""
    return candidate

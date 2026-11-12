"""Pre-flight safety scanner and guardrail engine for preventing destructive actions."""

from __future__ import annotations

import re


class SecurityViolationError(Exception):
    """Raised when an agent command or goal triggers a security guardrail violation."""



class PreFlightScanner:
    """Zero-latency static scanner to intercept destructive operations before dispatch."""

    # High-risk patterns for system destruction or dangerous execution
    DEFAULT_FORBIDDEN_PATTERNS: tuple[str, ...] = (
        # Linux destructive deletion
        r"\brm\s+-[rRfF]*\s+/(?:\s|$)",
        r"\brm\s+-[rRfF]*\s+~(?:\s|$)",
        # Windows destructive deletion
        r"\bdel\b.*[cC]:\\",
        r"\brmdir\b.*[cC]:\\",
        r"\brd\b\s+/s\b.*[cC]:\\",
        r"\bRemove-Item\b.*-[rR]ecurse.*[cC]:\\",
        # Disk formatting
        r"\bformat\s+[a-zA-Z]:",
        r"\bmkfs\b",
        # Registry destruction
        r"\breg\s+delete\b.*HKLM",
        # Dangerous pipe execution from remote
        r"\bcurl\b.*\|\s*(bash|sh|powershell|cmd)\b",
        r"\bwget\b.*\|\s*(bash|sh|powershell|cmd)\b",
        r"\bInvoke-Expression\b.*DownloadString",
    )

    def __init__(self, custom_patterns: list[str] | None = None) -> None:
        self.forbidden_patterns = list(self.DEFAULT_FORBIDDEN_PATTERNS)
        if custom_patterns:
            self.forbidden_patterns.extend(custom_patterns)

    def scan_command(self, command: str) -> None:
        """Scan a shell or CLI command string. Raises SecurityViolationError if unsafe."""
        for pattern in self.forbidden_patterns:
            if re.search(pattern, command, re.IGNORECASE):
                raise SecurityViolationError(
                    f"Command blocked by PreFlightGuardrail: matched high-risk pattern '{pattern}' in '{command}'"
                )

    def scan_text(self, text: str) -> None:
        """Scan general text or goal for obvious destructive payloads."""
        for pattern in self.forbidden_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                raise SecurityViolationError(
                    f"Payload blocked by PreFlightGuardrail: matched pattern '{pattern}'"
                )

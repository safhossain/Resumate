"""Shared LaTeX brace-balance helpers.

Used by the .tex render pre-flight check and by the webapp placeholder
endpoints that warn about unbalanced selections.

This is a fast character-level scan (comments stripped), not a full LaTeX
parser — reports are intentionally phrased with "Likely" so they are not
taken as absolute compiler diagnostics.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


def brace_balance(s: str) -> int:
    """Return the net brace depth of *s*.

    Positive = unclosed ``{`` group(s); negative = extra ``}``.
    """
    depth = 0
    for ch in s:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return depth


@dataclass(frozen=True)
class BraceIssue:
    """One brace imbalance site found by the fast scanner."""

    kind: str  # "extra_close" | "unclosed_open"
    lineno: int
    col: int
    message: str


def find_brace_issues(tex_source: str) -> list[BraceIssue]:
    """Locate brace imbalances, remembering where each open ``{`` began.

    Extra ``}`` is reported at the closing site. Unclosed ``{`` is reported at
    the *open* site (not a vague end-of-file note). Messages use "Likely"
    because escaped braces / verbatim / macro bodies can still fool this scan.
    """
    issues: list[BraceIssue] = []
    # Stack of (lineno, col) for each unmatched '{'
    open_stack: list[tuple[int, int]] = []

    for lineno, line in enumerate(tex_source.splitlines(), 1):
        # Strip LaTeX comments (% not preceded by \)
        stripped = re.sub(r"(?<!\\)%.*", "", line)
        for col, ch in enumerate(stripped, 1):
            if ch == "{":
                open_stack.append((lineno, col))
            elif ch == "}":
                if not open_stack:
                    issues.append(
                        BraceIssue(
                            kind="extra_close",
                            lineno=lineno,
                            col=col,
                            message=(
                                f"Likely line {lineno}, col {col}: "
                                f"extra '}}' (no matching '{{')"
                            ),
                        )
                    )
                else:
                    open_stack.pop()

    for lineno, col in open_stack:
        issues.append(
            BraceIssue(
                kind="unclosed_open",
                lineno=lineno,
                col=col,
                message=(
                    f"Likely line {lineno}, col {col}: "
                    f"unclosed '{{' (never closed)"
                ),
            )
        )
    return issues


def brace_balance_errors(tex_source: str) -> list[str]:
    """Return human-readable messages for every brace imbalance in *tex_source*."""
    return [issue.message for issue in find_brace_issues(tex_source)]


def line_excerpt(tex_source: str, lineno: int, max_len: int = 200) -> str:
    """Return a single source line (1-indexed), truncated for UI display."""
    lines = tex_source.splitlines()
    if lineno < 1 or lineno > len(lines):
        return ""
    text = lines[lineno - 1].rstrip()
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def placeholder_brace_mismatches(
    mod_fields: dict,
    original_fields: dict,
) -> list[str]:
    """Keys whose LLM value changed net brace depth vs the pre-LLM original.

    Phrased with "Likely" — depth equality is a strong signal for Resumate
    (only placeholders change) but not a formal TeX proof.
    """
    msgs: list[str] = []
    for key, new_val in mod_fields.items():
        if not isinstance(new_val, str):
            continue
        orig = original_fields.get(key, "")
        if not isinstance(orig, str):
            orig = ""
        new_bal = brace_balance(new_val)
        orig_bal = brace_balance(orig)
        if new_bal == orig_bal:
            continue
        msgs.append(
            f"Likely placeholder '{key}': brace depth {new_bal} "
            f"(was {orig_bal} before tailoring)"
        )
    return msgs


def format_brace_culprit_report(
    tex_source: Optional[str],
    mod_fields: Optional[dict] = None,
    original_fields: Optional[dict] = None,
    *,
    max_line_issues: int = 5,
    max_placeholder_issues: int = 5,
) -> str:
    """Build a multi-line "likely culprits" block for render-failure UI/logs.

    Returns ``""`` when nothing to report.
    """
    parts: list[str] = []

    if tex_source:
        issues = find_brace_issues(tex_source)
        if issues:
            parts.append("Likely brace site(s) in rendered .tex:")
            for issue in issues[:max_line_issues]:
                parts.append(f"  - {issue.message}")
                excerpt = line_excerpt(tex_source, issue.lineno)
                if excerpt:
                    parts.append(f"    {excerpt}")
            if len(issues) > max_line_issues:
                parts.append(
                    f"  - ...and {len(issues) - max_line_issues} more site(s)"
                )

    if mod_fields is not None and original_fields is not None:
        mismatches = placeholder_brace_mismatches(mod_fields, original_fields)
        if mismatches:
            parts.append("Likely placeholder value(s) that changed brace depth:")
            for msg in mismatches[:max_placeholder_issues]:
                parts.append(f"  - {msg}")
            if len(mismatches) > max_placeholder_issues:
                parts.append(
                    f"  - ...and {len(mismatches) - max_placeholder_issues} more"
                )

    return "\n".join(parts)

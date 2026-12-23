"""Kubernetes label selectors: `a=b`, `a!=b`, `a in (b, c)`, `a notin (b, c)`, `a`, `!a`, separated by commas."""

from __future__ import annotations

import re

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?"
_KEY = rf"(?:{_NAME}/)?{_NAME}"
_VALUE = rf"(?:{_NAME})?"
_TERM = re.compile(
    rf"\s*(?:(?P<absent>!)\s*(?P<missing>{_KEY})"
    rf"|(?P<key>{_KEY})(?:\s*(?P<op>==|=|!=)\s*(?P<value>{_VALUE})"
    rf"|\s+(?P<set>in|notin)\s*\((?P<values>[^()]+)\))?)\s*"
)

Term = tuple[str, str, frozenset[str]]  # key, one of in / notin / exists / absent, values


def _term(match: re.Match) -> Term | None:
    if match["absent"]:
        return match["missing"], "absent", frozenset()
    if match["op"]:
        return match["key"], "notin" if match["op"] == "!=" else "in", frozenset([match["value"]])
    if match["set"]:
        values = [v.strip() for v in match["values"].split(",")]
        return (match["key"], match["set"], frozenset(values)) if all(re.fullmatch(_NAME, v) for v in values) else None
    return match["key"], "exists", frozenset()


def parse(selector: str) -> list[Term]:
    """The terms of a selector; ValueError when it is not one."""
    terms: list[Term] = []
    if not selector.strip():
        return terms
    for text in re.split(r",(?![^()]*\))", selector):  # not the commas between parentheses
        match = _TERM.fullmatch(text)
        term = _term(match) if match else None
        if term is None:
            raise ValueError(f"{selector!r} is not a label selector (a=b, a!=b, a in (b, c), a notin (b, c), a, !a)")
        terms.append(term)
    return terms


def matches(labels: dict[str, str], selector: str) -> bool:
    """Every term holds. As in Kubernetes, `a!=b` and `a notin (b)` also hold without the label."""
    for key, operator, values in parse(selector):
        holds = {
            "in": labels.get(key) in values,
            "notin": labels.get(key) not in values,
            "exists": key in labels,
            "absent": key not in labels,
        }
        if not holds[operator]:
            return False
    return True

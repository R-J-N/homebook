"""Match a name she said against customers or products, by name and aliases."""
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

MatchResult = Tuple[str, Optional[List[Dict[str, Any]]]]
# ("one", [row]) | ("many", [rows]) | ("none", None)


def _normalize(s: str) -> str:
    return " ".join(s.strip().lower().split())


def _best_ratio(said_norm: str, candidates: List[str]) -> float:
    best = 0.0
    for cand in candidates:
        ratio = SequenceMatcher(None, said_norm, _normalize(cand)).ratio()
        if ratio > best:
            best = ratio
    return best


def match_entity(said: Optional[str], rows: List[Dict[str, Any]], threshold: float = 0.82) -> MatchResult:
    """rows: dicts with 'id', 'name', 'aliases' (list of str)."""
    if not said:
        return ("none", None)
    said_norm = _normalize(said)

    exact_ids = {}
    close_scored = []
    for row in rows:
        candidates = [row["name"]] + list(row.get("aliases") or [])
        if any(_normalize(c) == said_norm for c in candidates):
            exact_ids[row["id"]] = row
            continue
        ratio = _best_ratio(said_norm, candidates)
        if ratio >= threshold:
            close_scored.append((ratio, row))

    if exact_ids:
        matches = list(exact_ids.values())
        return ("one", matches) if len(matches) == 1 else ("many", matches)

    if close_scored:
        close_scored.sort(key=lambda pair: -pair[0])
        uniq = {row["id"]: row for _, row in close_scored}
        matches = list(uniq.values())
        return ("one", matches) if len(matches) == 1 else ("many", matches)

    return ("none", None)

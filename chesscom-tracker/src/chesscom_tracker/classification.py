from __future__ import annotations


# Project-defined centipawn-loss thresholds; these do not reproduce Chess.com Game Review.
def classify_cpl(cpl: int) -> str:
    if cpl <= 10:
        return "Best"
    if cpl <= 30:
        return "Excellent"
    if cpl <= 60:
        return "Good"
    if cpl <= 100:
        return "Inaccuracy"
    if cpl <= 200:
        return "Mistake"
    return "Blunder"

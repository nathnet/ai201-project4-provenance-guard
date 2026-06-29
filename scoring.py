"""Confidence scorer: combine the two signal scores into a single confidence.

This component does one thing — the weighted average from the "Confidence
Scoring & Uncertainty" section of planning.md. Mapping the resulting confidence
to an attribution band + label text is the label generator's job.
"""

# Weighted average — the LLM signal is weighted higher because it judges meaning
# holistically, while stylometry only captures surface statistics.
LLM_WEIGHT = 0.75
STYLOMETRIC_WEIGHT = 0.25


def combine_confidence(llm_score: float, stylometric_score: float) -> float:
    """Weighted average of the two signal scores; returns confidence = P(AI)."""
    return LLM_WEIGHT * llm_score + STYLOMETRIC_WEIGHT * stylometric_score

import json
import re
import statistics

from groq import Groq

from config import GROQ_API_KEY, LLM_MODEL

_client = Groq(api_key=GROQ_API_KEY)

# Stylometric calibration constants, tuned against representative inputs.
# SPREAD_MAX: sentence-length std dev at/above which the text reads as fully
# "bursty" (human). TTR_MAX: type-token ratio at/above which vocabulary reads
# as fully diverse (human).
SPREAD_MAX = 8.0
TTR_MAX = 0.95

SYSTEM_PROMPT = """
You are an AI text detection classifier. Analyze the given text for signs of AI generation vs. human authorship using these four criteria:

1. Coherence & idea flow — do ideas develop with genuine insight and unexpected turns, or progress in a smooth, predictable, formulaic way?
2. Vocabulary specificity — are word choices generic and interchangeable, or concrete and particular?
3. Rhetorical hedging — does the text use filler phrases like "it is important to note" or "on the other hand" in a patterned way?
4. Personal voice — are there idiosyncratic details, abrupt shifts, or specifics that only someone with lived experience would include?

Respond with a JSON object only, no other text:
{"verdict": "ai" | "human" | "uncertain", "confidence": <float 0.0-1.0>, "reason": "<one sentence>"}

verdict "ai": text exhibits AI generation patterns (predictable idea flow, generic vocabulary, patterned hedging, no personal voice)
verdict "human": text exhibits human authorship patterns (original idea flow, specific vocabulary, natural phrasing, personal voice present)
verdict "uncertain": evidence is mixed or insufficient

confidence: how concrete and unmistakable the evidence is for the verdict you gave, calibrated as:
- 0.90-1.00: two or more concrete tells point the same way — for AI: stock filler phrases, formulaic transitions, patterned hedging, generic interchangeable vocabulary, or no specifics at all; for human: vivid personal voice, idiosyncratic detail, lived-experience specifics, or casual/irregular phrasing
- 0.70-0.89: a single clear tell, or several weak ones
- 0.55-0.69: leans one way on thin evidence — e.g. formal, academic, or polished prose that has no concrete tells either way (careful and non-native human writers produce this too)
- 0.50: genuinely mixed, or too little text to judge

Formal, academic, or polished tone is NOT by itself evidence of AI. Reserve high confidence for concrete tells, never for mere formality.
"""


def llm_signal(text: str) -> dict:
    """Calls Groq LLM and returns {"score", "reason"}.

    `score` is llm_score = P(AI) in [0, 1]. The verdict and the model's own
    confidence are used only to compute the score; the `reason` is retained
    for the audit log so reviewers can see why the model decided as it did.
    """
    response = _client.chat.completions.create(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        temperature=0,
        response_format={"type": "json_object"},
    )
    result = json.loads(response.choices[0].message.content)
    verdict = result.get("verdict", "uncertain")
    confidence = max(0.0, min(1.0, float(result.get("confidence", 0.5))))
    reason = result.get("reason", "")

    if verdict == "ai":
        score = confidence
    elif verdict == "human":
        score = 1.0 - confidence
    else:
        score = 0.5

    return {"score": score, "reason": reason}


def _sentence_length_spread(text: str) -> float:
    """Standard deviation of per-sentence word counts (0.0 if < 2 sentences)."""
    sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    lengths = [len(s.split()) for s in sentences]
    if len(lengths) < 2:
        return 0.0
    return statistics.pstdev(lengths)


def _type_token_ratio(text: str) -> float:
    """Unique words / total words, lowercased (0.0 if no words)."""
    words = text.lower().split()
    if not words:
        return 0.0
    return len(set(words)) / len(words)


def stylometric_signal(text: str) -> float:
    """Pure-Python structural signal; returns stylometric_score = P(AI) in [0, 1].

    Low sentence-length spread and low vocabulary diversity both read as AI-like
    (uniform), so each normalizes to a higher P(AI). The two are averaged.
    """
    spread = _sentence_length_spread(text)
    ttr = _type_token_ratio(text)
    p_spread = max(0.0, 1 - spread / SPREAD_MAX)
    p_ttr = max(0.0, 1 - ttr / TTR_MAX)
    return (p_spread + p_ttr) / 2

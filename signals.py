import json

from groq import Groq

from config import GROQ_API_KEY, LLM_MODEL

_client = Groq(api_key=GROQ_API_KEY)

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
confidence: strength of the signal (0.0 = very weak, 1.0 = very strong)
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

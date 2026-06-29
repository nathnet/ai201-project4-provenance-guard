# Provenance Guard — Planning Document

---

## Architecture

### The path a submission takes (architecture narrative)

A creator submits `POST /submit` with their text and a `creator_id`. The rate limiter checks the caller first — over the limit returns a `429` and the text never reaches detection. If the request is within the limit, the route handler validates the body and mints a unique `content_id` for this piece of content.

The raw text then flows into both detection signals independently. Signal 1 sends it to the Groq LLM, which returns a structured judgment (verdict, confidence, and a short reason) mapped to an `llm_score` between 0 and 1. Signal 2 runs independently — pure Python, no external calls — computing sentence-length variance and type-token ratio on the same text, normalized into a `stylometric_score` on the same scale. Neither signal sees the other's output.

The confidence scorer combines both scores into a single `confidence` value. The label generator then maps that value to one of three attribution bands — `likely_human`, `uncertain`, or `likely_ai` — and produces the plain-language transparency label a reader would see. Both the current state and the full event (including individual signal scores) are written to SQLite before the response goes back to the client — the creator receives their `content_id`, which they'll need if they want to appeal.

### Submission flow

```
  Client
    │  POST /submit  {text, creator_id}
    ▼
┌──────────────────────────────┐
│  Rate limiter                ├── over limit ──► 429 Too Many Requests ──► Client
│  checks per-IP call rate     │
└───────────────┬──────────────┘
                │  {text, creator_id}
                ▼
┌──────────────────────────────┐
│  Route handler               │
│  validates body, mints UUID  │
└───────────────┬──────────────┘
                │  text
           ┌────┴──────────────────────┐
           ▼                           ▼
┌──────────────────────┐    ┌──────────────────────┐
│  Signal 1            │    │  Signal 2            │
│  calls Groq API,     │    │  computes sentence   │
│  maps response→score │    │  variance + TTR      │
└──────────┬───────────┘    └──────────┬───────────┘
           │ out: {verdict,            │ out: {variance, TTR}
           │  confidence, reason}      │ in:  stylometric_score (0..1)
           │ in:  llm_score (0..1)     │
           └────────────┬──────────────┘
                        ▼
           ┌──────────────────────────────┐
           │  Confidence scorer           │
           │  weighted average of scores  │
           └────────────┬─────────────────┘
                        │  confidence (0..1)
                        ▼
           ┌──────────────────────────────┐
           │  Label generator             │
           │  maps confidence to          │
           │  attribution band + label    │
           └────────────┬─────────────────┘
                        │  {attribution, label}
                        ▼
           ┌──────────────────────────────┐
           │  SQLite storage              │
           │  writes submissions row      │
           │  + audit_log event           │
           └────────────┬─────────────────┘
                        │  {content_id, attribution, confidence,
                        │   llm_score, stylometric_score, label}
                        │   
                        ▼
           ┌──────────────────────────────┐
           │  Response builder            │
           │  serializes to JSON          │
           └────────────┬─────────────────┘
                        │  {content_id, attribution, confidence, label}
                        │   
                        │   
                        ▼
                      Client
```

### Appeal flow

A creator who disputes a result calls `POST /appeal` with their `content_id` and reasoning. The handler looks up the submission (`404` if unknown), updates its `status` to `under_review`, and appends an appeal event to `audit_log` that sits alongside the original decision (so a human reviewer sees both). **No automated re-classification happens — a person decides.** 

```
  Client
    │  POST /appeal  {content_id, creator_reasoning}
    ▼
┌──────────────────────────────┐
│  Route handler               ├── unknown content_id ──► 404 Not Found ──► Client
│  validates, looks up UUID    │
└──────────────┬───────────────┘
               │  {content_id, creator_reasoning}
               ▼
┌──────────────────────────────┐
│  SQLite storage              │
│  updates status,             │
│  appends audit_log event     │
└──────────────┬───────────────┘
               │  {content_id, updated status}
               ▼
┌──────────────────────────────┐
│  Response builder            │
│  serializes to JSON          │
└──────────────┬───────────────┘
               │  {content_id, status: "under_review", message}
               ▼
            Client
               │
               └──► human reviewer: GET /log
                    (sees content_id, attribution, confidence, scores, appeal_reasoning)
```

### API surface

| Endpoint | Method | Accepts | Returns | Errors |
| --- | --- | --- | --- | --- |
| `/submit` | POST | `{text, creator_id}` | `{content_id, attribution, confidence, label}` | `400` missing or empty fields; `429` over rate limit |
| `/appeal` | POST | `{content_id, creator_reasoning}` | `{content_id, status: "under_review", message}` | `400` missing or empty fields; `404` content not found |
| `/log` | GET | — | `{entries: [ … ]}` (most-recent audit events) | — |

### Data model (SQLite)

- **`submissions`** — current state of each piece of content; supports the appeal `UPDATE`:
  `content_id (PK, uuid)`, `creator_id`, `text`, `attribution`, `confidence`, `llm_score`, `stylometric_score`, `status` (`classified` | `under_review`), `created_at`.
- **`audit_log`** — append-only event history; `GET /log` reads the most recent:
  `id (PK, integer)`, `content_id`, `event_type` (`submission` | `appeal`), `timestamp`, `attribution`, `confidence`, `llm_score`, `stylometric_score`, `appeal_reasoning` — `confidence`, `llm_score`, `stylometric_score` nullable for appeal events; `appeal_reasoning` nullable for submission events.

---

## Detection Signals

The pipeline uses two **distinct** signals — one semantic, one structural — so that the combination captures genuinely different properties of the text.

### Signal 1 — Groq LLM (semantic / holistic)

We send the text to `llama-3.3-70b-versatile` with a structured prompt at `temperature=0`, which makes the model's output deterministic — the same input always produces the same result. The prompt defines four specific criteria for the model to evaluate; we control what it measures, so it is not making arbitrary judgments.

**What the prompt asks the model to evaluate:**
1. **Structural predictability** — are sentences and paragraphs uniform in length and shape, or varied?
2. **Vocabulary specificity** — are word choices generic and interchangeable, or concrete and particular?
3. **Rhetorical hedging** — does the text use filler phrases like "it is important to note" or "on the other hand" in a patterned way?
4. **Personal voice** — are there idiosyncratic details, abrupt shifts, or specifics that only someone with lived experience would include?

The model returns a verdict ("ai", "human", or "uncertain"), a confidence between 0 and 1, and a short reason. These are internal to Signal 1 — the confidence scorer never sees them. Signal 1 converts them into a single number, `llm_score`, which represents the estimated probability that the text is AI-generated:

- Model says **"ai"** with 80% confidence → `llm_score = 0.80`
- Model says **"human"** with 80% confidence → `llm_score = 0.20` (flipped: 80% confident it's human means 20% chance it's AI)
- Model says **"uncertain"** → `llm_score = 0.50` (no directional information; the score sits at the midpoint)

The conservative bias toward human is applied later at the threshold level in the confidence scorer — not here. Applying it at both places would double-count it.

- **What it measures:** whether the writing exhibits the hallmarks of AI generation across those four criteria holistically.
- **Why it differs human ↔ AI:** AI prose scores high on predictability and hedging, low on specificity and personal voice. Human writing inverts that pattern.
- **Blind spot:** lightly edited AI text can pass all four criteria; formal or non-native-English human writing can fail them — **producing false positives exactly where they hurt most**; very short texts give the model too little to evaluate.

### Signal 2 — Stylometric heuristics (structural / statistical)

Two metrics computed in pure Python, each normalized to [0, 1] and averaged into `stylometric_score` = P(AI).

**Metric 1 — Sentence-length spread:**
1. Split the text into sentences (on `.`, `!`, `?`) and count the words in each.
2. Compute the standard deviation of those lengths — how much sentence length varies across the text.
3. High spread → burstier → more human-like. Low spread → uniform → more AI-like.
4. Normalize: `p_spread = max(0, 1 - spread / SPREAD_MAX)` where `SPREAD_MAX` (initial estimate `8.0`) is calibrated in M4.

**Metric 2 — Type-token ratio (TTR):**
1. Lowercase and split the text into words.
2. `TTR = unique words / total words` — the fraction of the vocabulary that is non-repeated.
3. High TTR → diverse vocabulary → more human-like. Low TTR → repetitive → more AI-like.
4. Normalize: `p_ttr = max(0, 1 - TTR / TTR_MAX)` where `TTR_MAX` (initial estimate `0.7`) is calibrated in M4.

**Combining:** `stylometric_score = (p_spread + p_ttr) / 2`

`SPREAD_MAX` and `TTR_MAX` start from initial estimates (`8.0` and `0.7`) and are set empirically in M4 by testing against the four calibration inputs (clearly AI, clearly human, two borderline) and adjusting until the scores feel well-separated.

- **What it measures:** statistical uniformity of the text's surface structure, independent of meaning.
- **Why it differs human ↔ AI:** AI text clusters at uniform sentence lengths and moderate vocabulary; human writing is burstier with higher variance and more idiosyncratic vocabulary use.
- **Blind spot:** unreliable on short texts (fewer than ~5 sentences); **deliberately repetitive poetry and formal academic prose both look uniform → false AI signal**; entirely content-blind; easy to game once the metrics are known.

### Why these two signals

The signals are deliberately **independent**: Signal 1 judges *meaning and feel*, Signal 2 judges *surface statistics*, and neither is derived from the other. That independence is what makes the pair more informative than either alone — when the two disagree, the disagreement is itself evidence, and the combined score should land in the `uncertain` band rather than confidently pick a side. The dangerous exception is when they *agree for the same wrong reason* — see the section below.

---

## The False-Positive Problem

A non-native English speaker writes a heartfelt blog post drawn from personal experience. It is genuinely human, but its formal, even, slightly stiff prose looks AI-like to both signals.

1. Signal 1 reads the formal uniformity as "AI-like" → `llm_score ≈ 0.72`.
2. Signal 2 sees low sentence-length spread and moderate TTR, because formal writing is statistically uniform → `stylometric_score ≈ 0.68`.
3. The signals agree, so the combined confidence lands at roughly 0.70 — right at the edge of a `likely_ai` verdict.

This is the worst case precisely because the signals agree: both share the same blind spot. Their agreement is falsely reinforcing, not genuine confirmation — the disagreement signal only fires when the two signals diverge, and there is no divergence here.

The creator reads a label implying their own work looks AI-generated. They submit an appeal with their reasoning — "I wrote this from personal experience; I am a non-native speaker and my style is formal." The system sets their status to `under_review` and logs the appeal alongside the original decision. A human reviewer then sees the original text, both signal scores, the confidence, and the label that was shown — enough context to make a fair call.

This scenario is why the `likely_ai` threshold is set conservatively high, the `uncertain` band is wide on the AI side, and every label is worded as an automated estimate rather than a verdict.


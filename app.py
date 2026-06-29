import uuid

from flask import Flask, jsonify, request
from flask_limiter import Limiter, RateLimitExceeded
from flask_limiter.util import get_remote_address

from db import (
    get_connection,
    get_recent_audit_events,
    get_submission,
    init_db,
    insert_audit_event,
    insert_submission,
    update_submission_status,
)
from labels import generate_label
from scoring import combine_confidence
from signals import llm_signal, stylometric_signal

app = Flask(__name__)

# Ensure the database file and tables exist before the app handles requests.
init_db()

# Rate limiter — per-IP, in-memory storage. Limits are applied per route below;
# no global default limits so /appeal and /log stay unthrottled.
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
    headers_enabled=True,  # emit X-RateLimit-* and Retry-After on responses
)


@app.errorhandler(RateLimitExceeded)
def ratelimit_handler(error):
    """Return a JSON 429 (consistent with the API's other error responses).

    The body stays generic — it does not echo the exact limit. Flask-Limiter
    still sets a `Retry-After` header, the conventional place for that detail.
    """
    return (
        jsonify({"error": "Rate limit exceeded. Please try again later."}),
        429,
    )


@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    """Classify a submitted piece of text and record the decision.

    Validates the JSON body (`text` and `creator_id`), mints a `content_id`,
    runs the detection pipeline, and persists the submission together with an
    audit-log event in a single transaction. Returns the attribution result,
    confidence score, and transparency label for the content.
    """
    body = request.get_json(silent=True) or {}
    text = body.get("text")
    creator_id = body.get("creator_id")

    if not text or not text.strip():
        return jsonify({"error": "Field 'text' is required and cannot be empty."}), 400
    if not creator_id or not creator_id.strip():
        return (
            jsonify({"error": "Field 'creator_id' is required and cannot be empty."}),
            400,
        )

    content_id = str(uuid.uuid4())
    result = llm_signal(text)
    llm_score = result["score"]
    llm_reason = result["reason"]
    stylometric_score = stylometric_signal(text)
    confidence = combine_confidence(llm_score, stylometric_score)
    result_label = generate_label(confidence)
    attribution = result_label["attribution"]
    label = result_label["label"]

    # The submissions row must exist before the audit event (FK), so write both
    # together in a single transaction.
    with get_connection() as conn:
        insert_submission(
            conn,
            content_id=content_id,
            creator_id=creator_id,
            text=text,
            attribution=attribution,
            confidence=confidence,
            llm_score=llm_score,
            stylometric_score=stylometric_score,
        )
        insert_audit_event(
            conn,
            content_id=content_id,
            event_type="submission",
            attribution=attribution,
            status="classified",
            confidence=confidence,
            llm_score=llm_score,
            stylometric_score=stylometric_score,
            llm_reason=llm_reason,
        )

    return jsonify(
        {
            "content_id": content_id,
            "attribution": attribution,
            "confidence": confidence,
            "label": label,
        }
    )


@app.route("/appeal", methods=["POST"])
def appeal():
    """Record a creator's appeal of a classification.

    Validates the JSON body (`content_id` and `creator_reasoning`), looks up the
    submission (404 if unknown), sets its status to `under_review`, and appends
    an appeal event to the audit log alongside the original decision. No
    automated re-classification happens — a human reviewer decides.
    """
    body = request.get_json(silent=True) or {}
    content_id = body.get("content_id")
    creator_reasoning = body.get("creator_reasoning")

    if not content_id or not content_id.strip():
        return (
            jsonify({"error": "Field 'content_id' is required and cannot be empty."}),
            400,
        )
    if not creator_reasoning or not creator_reasoning.strip():
        return (
            jsonify(
                {"error": "Field 'creator_reasoning' is required and cannot be empty."}
            ),
            400,
        )

    with get_connection() as conn:
        submission = get_submission(conn, content_id)
        if submission is None:
            return jsonify({"error": "No submission found for that content_id."}), 404

        update_submission_status(conn, content_id, "under_review")
        insert_audit_event(
            conn,
            content_id=content_id,
            event_type="appeal",
            attribution=submission["attribution"],
            status="under_review",
            appeal_reasoning=creator_reasoning,
        )

    return jsonify(
        {
            "content_id": content_id,
            "status": "under_review",
            "message": "Appeal received. The content is now under review.",
        }
    )


@app.route("/log", methods=["GET"])
def get_log():
    """Return the most recent audit_log events as JSON (grading visibility)."""
    with get_connection() as conn:
        entries = get_recent_audit_events(conn)
    return jsonify({"entries": entries})


if __name__ == "__main__":
    app.run(debug=True, port=5000)

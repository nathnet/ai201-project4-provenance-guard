import uuid

from flask import Flask, jsonify, request

from db import (
    get_connection,
    get_recent_audit_events,
    init_db,
    insert_audit_event,
    insert_submission,
)
from scoring import combine_confidence
from signals import llm_signal, stylometric_signal

app = Flask(__name__)

# Ensure the database file and tables exist before the app handles requests.
init_db()


@app.route("/submit", methods=["POST"])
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

    # The submissions row must exist before the audit event (FK), so write both
    # together in a single transaction.
    with get_connection() as conn:
        insert_submission(
            conn,
            content_id=content_id,
            creator_id=creator_id,
            text=text,
            attribution="PLACEHOLDER",
            confidence=confidence,
            llm_score=llm_score,
            stylometric_score=stylometric_score,
        )
        insert_audit_event(
            conn,
            content_id=content_id,
            event_type="submission",
            attribution="PLACEHOLDER",
            status="classified",
            confidence=confidence,
            llm_score=llm_score,
            stylometric_score=stylometric_score,
            llm_reason=llm_reason,
        )

    return jsonify(
        {
            "content_id": content_id,
            "attribution": "PLACEHOLDER",
            "confidence": confidence,
            "label": "PLACEHOLDER",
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

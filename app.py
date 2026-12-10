import os
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)
DATABASE_URL = os.environ["DATABASE_URL"]


def get_conn():
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


@app.route("/")
def index():
    audit_filter = request.args.get("audit", "ALL")
    outreach_filter = request.args.get("outreach", "ALL")

    query = """
        SELECT
            id, business_name, category, query_text, phone,
            website_url, rating, reviews_count, audit_status,
            audit_notes, generated_pitch, wa_link, outreach_status, created_at
        FROM map_leads
        WHERE 1=1
    """
    params = []

    if audit_filter != "ALL":
        query += " AND audit_status = %s"
        params.append(audit_filter)

    if outreach_filter != "ALL":
        query += " AND outreach_status = %s"
        params.append(outreach_filter)

    query += " ORDER BY id DESC LIMIT 100"

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            leads = cur.fetchall()

    return render_template(
        "index.html",
        leads=leads,
        audit_filter=audit_filter,
        outreach_filter=outreach_filter,
    )


@app.route("/api/leads/<int:lead_id>/status", methods=["POST"])
def update_status(lead_id: int):
    data = request.get_json(silent=True) or {}
    new_status = data.get("outreach_status", "SENT")
    allowed = {"NEW", "SENT", "REPLIED", "CLOSED", "IGNORED"}
    if new_status not in allowed:
        return jsonify({"ok": False, "error": "Invalid status"}), 400

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE map_leads SET outreach_status = %s WHERE id = %s",
                (new_status, lead_id),
            )
        conn.commit()

    return jsonify({"ok": True, "id": lead_id, "outreach_status": new_status})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)

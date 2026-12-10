import os
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, render_template, request, jsonify, redirect, url_for
from agent import init_db, run_search_and_save

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))


def get_conn():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL غير مضبوط في متغيرات البيئة.")
    return psycopg2.connect(db_url, cursor_factory=RealDictCursor)


@app.route("/")
def index():
    audit_filter = request.args.get("audit", "ALL")
    outreach_filter = request.args.get("outreach", "ALL")
    msg = request.args.get("msg", "")
    err = request.args.get("err", "")

    leads = []
    try:
        conn = get_conn()
        init_db(conn)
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

        query += " ORDER BY id DESC LIMIT 120"

        with conn.cursor() as cur:
            cur.execute(query, params)
            leads = cur.fetchall()
        conn.close()
    except Exception as e:
        err = f"خطأ في الاتصال بقاعدة البيانات: {e}"

    return render_template(
        "index.html",
        leads=leads,
        audit_filter=audit_filter,
        outreach_filter=outreach_filter,
        msg=msg,
        err=err,
    )


@app.route("/search", methods=["POST"])
def trigger_search():
    query_text = (request.form.get("query_text") or "").strip()
    try:
        limit = int(request.form.get("limit", 5))
    except ValueError:
        limit = 5
    limit = max(1, min(limit, 10))

    if not query_text:
        return redirect(url_for("index", err="يرجى إدخال عبارة البحث (مثال: عيادات أسنان جدة)."))

    try:
        result = run_search_and_save(query_text, max_results=limit)
        message = f"تم فحص {result['scanned']} نشاط لـ «{result['query']}» وإضافة {result['added']} فرصة جديدة."
        return redirect(url_for("index", msg=message))
    except Exception as e:
        return redirect(url_for("index", err=f"تعذر تنفيذ البحث: {e}"))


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

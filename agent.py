import os
import urllib.parse
import psycopg2
import requests
from google import genai


def get_db_conn():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL غير مضبوط في متغيرات البيئة.")
    return psycopg2.connect(db_url)


def init_db(conn=None):
    close_after = False
    if conn is None:
        conn = get_db_conn()
        close_after = True

    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS map_leads (
                id SERIAL PRIMARY KEY,
                place_id VARCHAR(255) UNIQUE NOT NULL,
                business_name VARCHAR(255) NOT NULL,
                category VARCHAR(150),
                query_text VARCHAR(200),
                phone VARCHAR(50),
                website_url TEXT,
                rating NUMERIC(2,1),
                reviews_count INT,
                audit_status VARCHAR(50),
                audit_notes TEXT,
                generated_pitch TEXT,
                wa_link TEXT,
                outreach_status VARCHAR(30) DEFAULT 'NEW',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
    conn.commit()

    if close_after:
        conn.close()


def search_places(query: str, max_results: int = 8) -> list[dict]:
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not api_key:
        raise RuntimeError("GOOGLE_MAPS_API_KEY غير مضبوط في متغيرات البيئة.")

    url = "https://places.googleapis.com/v1/places:searchText"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.nationalPhoneNumber,"
            "places.websiteUri,places.rating,places.userRatingCount,"
            "places.primaryTypeDisplayName"
        ),
    }
    res = requests.post(
        url,
        json={
            "textQuery": query,
            "languageCode": "ar",
            "maxResultCount": max(1, min(max_results, 20)),
        },
        headers=headers,
        timeout=20,
    )
    res.raise_for_status()
    return res.json().get("places", [])


def audit_site(url: str | None) -> tuple[str, str]:
    if not url:
        return "NO_WEBSITE", "لا يوجد موقع إلكتروني مسجل على خرائط قوقل."

    low = url.lower()
    social_domains = ["instagram.com", "tiktok.com", "wa.me", "linktr.ee", "snapchat.com", "x.com", "twitter.com"]
    if any(domain in low for domain in social_domains):
        return "SOCIAL_ONLY", f"يستخدم رابط تواصل اجتماعي ({url}) بدل موقع مستقل."

    try:
        r = requests.get(
            url,
            timeout=8,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SERVERNET-Audit/1.0)"},
        )
        if r.status_code >= 400:
            return "BROKEN_SITE", f"الرابط يعيد خطأ HTTP {r.status_code}."

        issues = []
        if not url.startswith("https://"):
            issues.append("بدون شهادة أمان HTTPS")
        if "viewport" not in r.text.lower():
            issues.append("غير مهيأ بشكل سليم للجوال")

        if issues:
            return "NEEDS_UPGRADE", "، ".join(issues)

        return "OK", "الموقع يعمل بشكل أساسي."
    except Exception as e:
        return "BROKEN_SITE", f"تعذر فتح الموقع أو بطيء جداً ({type(e).__name__})."


def build_pitch(name: str, category: str, status: str, notes: str) -> str:
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY غير مضبوط في متغيرات البيئة.")

    client = genai.Client(api_key=gemini_key)
    prompt = f"""
اكتب رسالة واتساب قصيرة واحترافية باللهجة السعودية البيضاء من (خدمات الإنترنت الشاملة - SERVERNET)
لصاحب النشاط التالي:
- اسم النشاط: {name}
- المجال: {category}
- نتيجة الفحص التقني: {status} ({notes})

المطلوب:
- تقدير تواجدهم على قوقل ماب وطرح الملاحظة التقنية بأسلوب استشاري لطيف بدون انتقاد جارح.
- عرض خدمة بناء أو تطوير موقع أو متجر إلكتروني سريع ومتجاوب مع ربط واتساب وأتمتة الردود.
- تضمين الرابط servernet.ct.ws والرقم 0508928219 بوضوح.
- 4 أسطر قصيرة كحد أقصى بدون مقدمات أو رموز زائدة.
"""
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
    )
    return resp.text.strip()


def make_wa_link(phone: str | None, msg: str) -> str | None:
    digits = "".join(c for c in (phone or "") if c.isdigit())
    if digits.startswith("05") and len(digits) == 10:
        digits = "966" + digits[1:]
    elif digits.startswith("5") and len(digits) == 9:
        digits = "966" + digits
    if not digits.startswith("9665"):
        return None
    return f"https://wa.me/{digits}?text={urllib.parse.quote(msg)}"


def save_lead(conn, row: dict) -> bool:
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO map_leads (
                place_id, business_name, category, query_text, phone,
                website_url, rating, reviews_count, audit_status,
                audit_notes, generated_pitch, wa_link
            ) VALUES (
                %(place_id)s, %(business_name)s, %(category)s, %(query_text)s, %(phone)s,
                %(website_url)s, %(rating)s, %(reviews_count)s, %(audit_status)s,
                %(audit_notes)s, %(generated_pitch)s, %(wa_link)s
            )
            ON CONFLICT (place_id) DO NOTHING
            RETURNING id;
        """, row)
        inserted = cur.fetchone() is not None
    conn.commit()
    return inserted


def run_search_and_save(query: str, max_results: int = 6) -> dict:
    conn = get_db_conn()
    init_db(conn)
    added = 0
    scanned = 0

    try:
        places = search_places(query, max_results=max_results)
        for p in places:
            scanned += 1
            place_id = p.get("id")
            if not place_id:
                continue

            name = p.get("displayName", {}).get("text", "نشاط تجاري")
            category = p.get("primaryTypeDisplayName", {}).get("text", "نشاط تجاري")
            phone = p.get("nationalPhoneNumber")
            website = p.get("websiteUri")
            rating = p.get("rating")
            reviews = p.get("userRatingCount", 0)

            status, notes = audit_site(website)
            if status == "OK":
                continue

            pitch = build_pitch(name, category, status, notes)
            wa_link = make_wa_link(phone, pitch)

            record = {
                "place_id": place_id,
                "business_name": name,
                "category": category,
                "query_text": query,
                "phone": phone,
                "website_url": website,
                "rating": rating,
                "reviews_count": reviews,
                "audit_status": status,
                "audit_notes": notes,
                "generated_pitch": pitch,
                "wa_link": wa_link,
            }
            if save_lead(conn, record):
                added += 1
    finally:
        conn.close()

    return {"scanned": scanned, "added": added, "query": query}


if __name__ == "__main__":
    default_queries = [
        "عيادات أسنان جدة",
        "مطاعم جدة",
        "مكاتب عقار جدة",
    ]
    for q in default_queries:
        summary = run_search_and_save(q, max_results=6)
        print(summary)

import os
import urllib.parse
import psycopg2
import requests
from google import genai

GOOGLE_MAPS_API_KEY = os.environ["GOOGLE_MAPS_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
DATABASE_URL = os.environ.get("DATABASE_URL")

client = genai.Client(api_key=GEMINI_API_KEY)


def get_db_conn():
    if not DATABASE_URL:
        return None
    return psycopg2.connect(DATABASE_URL)


def init_db(conn):
    if not conn:
        return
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


def search_places(query: str, max_results: int = 10):
    url = "https://places.googleapis.com/v1/places:searchText"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": GOOGLE_MAPS_API_KEY,
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.nationalPhoneNumber,"
            "places.websiteUri,places.rating,places.userRatingCount,"
            "places.primaryTypeDisplayName"
        ),
    }
    res = requests.post(
        url,
        json={"textQuery": query, "languageCode": "ar", "maxResultCount": max_results},
        headers=headers,
        timeout=20,
    )
    res.raise_for_status()
    return res.json().get("places", [])


def audit_site(url: str | None) -> tuple[str, str]:
    if not url:
        return "NO_WEBSITE", "لا يوجد موقع إلكتروني مسجل على خرائط قوقل."
    low = url.lower()
    if any(s in low for s in ["instagram.com", "tiktok.com", "wa.me", "linktr.ee", "snapchat.com"]):
        return "SOCIAL_ONLY", f"يستخدم رابط تواصل اجتماعي ({url}) بدل موقع مستقل."
    try:
        r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code >= 400:
            return "BROKEN_SITE", f"الرابط يعيد خطأ HTTP {r.status_code}."
        issues = []
        if not url.startswith("https://"):
            issues.append("بدون شهادة HTTPS")
        if "viewport" not in r.text.lower():
            issues.append("غير مهيأ جيداً للجوال")
        if issues:
            return "NEEDS_UPGRADE", "، ".join(issues)
        return "OK", "الموقع يعمل بشكل أساسي."
    except Exception as e:
        return "BROKEN_SITE", f"تعذر فتح الموقع ({type(e).__name__})."


def build_pitch(name: str, category: str, status: str, notes: str) -> str:
    prompt = f"""
اكتب رسالة واتساب قصيرة واحترافية باللهجة السعودية البيضاء من (خدمات الإنترنت الشاملة - SERVERNET)
لصاحب النشاط التالي:
- اسم النشاط: {name}
- النشاط: {category}
- الفحص: {status} ({notes})

المطلوب:
- تقدير حضورهم على قوقل ماب وطرح الملاحظة بلطف واحتراف.
- عرض خدمة بناء/تطوير موقع أو متجر إلكتروني سريع ومتجاوب مع ربط واتساب وأتمتة الردود.
- تضمين الرابط servernet.ct.ws والرقم 0508928219 بوضوح.
- 4 أسطر كحد أقصى بدون حشو.
"""
    resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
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


def save_lead(conn, row: dict):
    if not conn:
        return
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
            ON CONFLICT (place_id) DO NOTHING;
        """, row)
    conn.commit()


def run(queries: list[str], limit_per_query: int = 8):
    conn = get_db_conn()
    init_db(conn)
    for q in queries:
        for p in search_places(q, max_results=limit_per_query):
            place_id = p.get("id")
            name = p.get("displayName", {}).get("text", "")
            category = p.get("primaryTypeDisplayName", {}).get("text", "نشاط تجاري")
            phone = p.get("nationalPhoneNumber")
            website = p.get("websiteUri")
            rating = p.get("rating")
            reviews = p.get("userRatingCount", 0)

            status, notes = audit_site(website)
            if status == "OK" or not place_id:
                continue

            pitch = build_pitch(name, category, status, notes)
            wa_link = make_wa_link(phone, pitch)
            record = {
                "place_id": place_id,
                "business_name": name,
                "category": category,
                "query_text": q,
                "phone": phone,
                "website_url": website,
                "rating": rating,
                "reviews_count": reviews,
                "audit_status": status,
                "audit_notes": notes,
                "generated_pitch": pitch,
                "wa_link": wa_link,
            }
            save_lead(conn, record)
            print(f"[{status}] {name} | {phone or 'بدون رقم'}")
            if wa_link:
                print(f"WA: {wa_link}\n")
    if conn:
        conn.close()


if __name__ == "__main__":
    run(["عيادات أسنان جدة", "مطاعم جدة", "مكاتب عقار جدة"], limit_per_query=6)

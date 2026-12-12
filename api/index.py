import os, json, requests
from flask import Flask, request, jsonify
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
SUPPORT = "@hamedanany"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
VOD_NUMBER = "01001399284"
ETS_NUMBER = "01116335907"
MEM = {}
try:
    from upstash_redis import Redis
    redis = Redis(url=UPSTASH_URL, token=UPSTASH_TOKEN) if UPSTASH_URL and UPSTASH_TOKEN else None
except Exception:
    redis = None
def db_get(k, d=None):
    if redis:
        try:
            v = redis.get(k)
            if v is None:
                return d
            if isinstance(v, bytes):
                v = v.decode()
            if isinstance(v, str):
                try:
                    return json.loads(v)
                except Exception:
                    return v
            return v
        except Exception:
            return MEM.get(k, d)
    return MEM.get(k, d)
def db_set(k, v):
    MEM[k] = v
    if redis:
        try:
            redis.set(k, json.dumps(v, ensure_ascii=False))
        except Exception:
            pass
PRODUCTS = [
    {"id": "1", "name": "【entity-Canva¦canonical_name=Canva】 Pro - سنة", "cat": "【entity-Canva¦canonical_name=Canva】", "price": 120, "stock": 10, "desc": "دعوة معلم - ضمان 90 يوم", "emoji": "🎨", "seller": None},
    {"id": "2", "name": "【entity-Netflix¦canonical_name=Netflix】 - شهر", "cat": "【entity-Netflix¦canonical_name=Netflix】", "price": 150, "stock": 8, "desc": "بروفايل خاص 4K", "emoji": "🎬", "seller": None},
    {"id": "3", "name": "Shahid VIP - شهر", "cat": "Shahid VIP", "price": 90, "stock": 7, "desc": "حساب خاص", "emoji": "🎞", "seller": None},
    {"id": "4", "name": "YouTube Premium - شهر", "cat": "YouTube", "price": 80, "stock": 10, "desc": "بدون اعلانات", "emoji": "▶", "seller": None},
    {"id": "5", "name": "【entity-Spotify¦canonical_name=Spotify】 - شهر", "cat": "【entity-Spotify¦canonical_name=Spotify】", "price": 70, "stock": 9, "desc": "حساب خاص", "emoji": "🎵", "seller": None},
    {"id": "6", "name": "TikTok 10K متابع", "cat": "TikTok", "price": 500, "stock": 3, "desc": "حساب جاهز", "emoji": "🎶", "seller": None},
    {"id": "7", "name": "Instagram 2FA", "cat": "Instagram", "price": 38.5, "stock": 20, "desc": "تفعيل تحقق بخطوتين", "emoji": "📸", "seller": None},
    {"id": "8", "name": "Gmail قديم", "cat": "Gmail", "price": 50, "stock": 15, "desc": "جيميل قديم وموثوق", "emoji": "📧", "seller": None},
]
EMOJI = {"【entity-Canva¦canonical_name=Canva】": "🎨", "【entity-Netflix¦canonical_name=Netflix】": "🎬", "Shahid VIP": "🎞", "YouTube": "▶", "【entity-Spotify¦canonical_name=Spotify】": "🎵", "TikTok": "🎶", "Instagram": "📸", "Gmail": "📧", "Microsoft": "📦", "【entity-Notion¦canonical_name=Notion】": "📝", "【entity-Zoom¦canonical_name=Zoom】": "💼", "【entity-Udemy¦canonical_name=Udemy】": "🎓", "ChatGPT": "🤖", "Facebook": "👥"}
def get_products():
    p = db_get("hootpay:products", None)
    if p is None:
        db_set("hootpay:products", PRODUCTS)
        return list(PRODUCTS)
    return p
def save_products(p):
    db_set("hootpay:products", p)
def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not u:
        u = {"id": uid, "topup": 0, "earnings": 0, "orders": []}
        db_set(f"hootpay:user:{uid}", u)
    return u
def save_user(u):
    db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid):
    return db_get(f"hootpay:state:{uid}", {}) or {}
def save_state(uid, s):
    db_set(f"hootpay:state:{uid}", s)
def clear_state(uid):
    db_set(f"hootpay:state:{uid}", {})
def get_list(k):
    return db_get(k, []) or []
def save_list(k, v):
    db_set(k, v)
def tg(m, d):
    try:
        requests.post(f"{API}/{m}", json=d, timeout=10)
    except Exception:
        pass
BOTTOM = {"keyboard": [[{"text": "🏠 القائمة"}, {"text": "💰 الرصيد"}, {"text": "📋 طلباتي"}], [{"text": "👤 حسابي"}, {"text": "💸 بيع"}, {"text": "➕ شحن"}], [{"text": "🏧 سحب"}, {"text": "🆘 الدعم"}]], "resize_keyboard": True, "is_persistent": True}
def send(chat_id, text, kb=None, bottom=False):
    d = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if kb:
        d["reply_markup"] = {"inline_keyboard": kb}
    if bottom:
        d["reply_markup"] = BOTTOM
    tg("sendMessage", d)
def edit(chat_id, msg_id, text, kb=None):
    d = {"chat_id": chat_id, "message_id": msg_id, "text": text, "parse_mode": "HTML"}
    if kb:
        d["reply_markup"] = {"inline_keyboard": kb}
    tg("editMessageText", d)
def cats_kb():
    prods = get_products()
    cats = []
    for p in prods:
        if p["cat"] not in cats:
            cats.append(p["cat"])
    kb = []
    row = []
    for c in cats:
        cnt = len([x for x in prods if x["cat"] == c])
        row.append({"text": f"{EMOJI.get(c, '📦')} {c} ({cnt})", "callback_data": f"cat:{c}"})
        if len(row) == 3:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    return kb
def card(p, admin=False):
    st = "🟢 متوفر" if p["stock"] > 0 else "🔴 نفذ"
    extra = f"\n🆔 ID: {p['id']}\n👤 صاحبها: {p.get('seller') or 'ادمن'}" if admin else ""
    return f"{p['emoji']} <b>{p['name']}</b>\n\n💰 السعر: {p['price']} ج\n📦 المخزون: {p['stock']} | {st}\n📂 القسم: {p['cat']}{extra}\n\n📝 {p['desc']}\n\n⚠ الاستلام عن طريق الدعم {SUPPORT}"
@app.route("/", methods=["GET", "POST"])
@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    if request.method == "GET":
        return jsonify({"ok": True})
    upd = request.get_json(force=True, silent=True) or {}
    try:
        handle(upd)
    except Exception as e:
        print("HANDLE ERROR:", e)
    return jsonify({"ok": True})
def handle(upd):
    if "callback_query" in upd:
        q = upd["callback_query"]
        uid = str(q["from"]["id"])
        data = q.get("data", "")
        chat_id = q["message"]["chat"]["id"]
        msg_id = q["message"]["message_id"]
        tg("answerCallbackQuery", {"callback_query_id": q["id"]})
        handle_cb(uid, chat_id, msg_id, data)
        return
    if "message" in upd:
        m = upd["message"]
        uid = str(m["from"]["id"])
        chat_id = m["chat"]["id"]
        text = m.get("text", "")
        if text.startswith("/start"):
            send(chat_id, "👋 اهلا بيك في <b>Hoot Pay</b>", bottom=True)
            clear_state(uid)
        elif text.startswith("/admin"):
            if uid == str(ADMIN_ID):
                admin_panel(chat_id)
            else:
                send(chat_id, "❌ انت مش ادمن.")
        else:
            handle_text(uid, chat_id, text)
def admin_panel(chat_id):
    ps = get_list("hootpay:pending_sell")
    pt = get_list("hootpay:pending_topup")
    pw = get_list("hootpay:pending_withdraw")
    send(chat_id, f"🛠 <b>لوحة الادمن</b>\n\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 المنتجات: {len(get_products())}", [[{"text": "🛠 ادارة المنتجات", "callback_data": "admin_manage"}], [{"text": f"بيع معلق ({len(ps)})", "callback_data": "admin_sell"}, {"text": f"شحن معلق ({len(pt)})", "callback_data": "admin_topup"}], [{"text": f"سحب معلق ({len(pw)})", "callback_data": "admin_withdraw"}, {"text": "➕ اضافة خدمة", "callback_data": "admin_add"}], [{"text": "🔍 بحث ب ID", "callback_data": "admin_search"}]])
def handle_cb(uid, chat_id, msg_id, data):
    if data == "admin_manage":
        prods = get_products()
        cats = []
        for p in prods:
            if p["cat"] not in cats:
                cats

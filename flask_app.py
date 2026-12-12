from flask import Flask, request, jsonify
import os, requests

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
SUPPORT_USERNAME = "hamedanany"
VODAFONE_NUMBER = "01000000000"
ETISALAT_NUMBER = "01100000000"

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
app = Flask(__name__)
users = {}

PRODUCTS = {
    "【entity-canva¦canonical_name=canva】": {"title": "【entity-Canva¦canonical_name=canva】 Pro - 12 شهر", "price": 120, "stock": 999, "desc": "اشتراك 【entity-Canva Pro¦canonical_name=canva】 لمدة 12 شهر، دعوة معلم، ضمان 90 يوم.", "cat": "【entity-canva¦canonical_name=canva】"},
    "insta": {"title": "حساب Instagram - 2FA", "price": 38.50, "stock": 426, "desc": "يفضل تسجيل الدخول بملفات تعريف الارتباط. تم التحقق بشكل مباشر.", "cat": "【entity-instagram¦canonical_name=instagram】"},
    "tiktok": {"title": "حساب TikTok - 10K متابع", "price": 500, "stock": 120, "desc": "حساب تيك توك حقيقي، تسليم فوري مع الجيميل والباسورد.", "cat": "tiktok"},
    "gmail": {"title": "حساب Gmail - جاهز", "price": 25, "stock": 300, "desc": "حساب جيميل جاهز، مع الباسورد وملف تعريف الارتباط.", "cat": "gmail"},
    "facebook": {"title": "حساب Facebook - جاهز", "price": 45, "stock": 200, "desc": "حساب فيسبوك جاهز للتسليم الفوري.", "cat": "facebook"},
    "youtube": {"title": "YouTube Premium - شهر", "price": 60, "stock": 150, "desc": "يوتيوب بريميوم لمدة شهر، بدون اعلانات.", "cat": "youtube"},
}

CATEGORIES = {
    "【entity-canva¦canonical_name=canva】": {"emoji": "🎨", "name": "【entity-Canva¦canonical_name=canva】"},
    "instagram": {"emoji": "📸", "name": "Instagram"},
    "tiktok": {"emoji": "🎵", "name": "TikTok"},
    "gmail": {"emoji": "📧", "name": "Gmail"},
    "facebook": {"emoji": "👥", "name": "Facebook"},
    "youtube": {"emoji": "▶️", "name": "YouTube"},
}

def get_user(uid):
    if uid not in users:
        users[uid] = {"topup": 0, "earnings": 0, "orders": [], "state": None}
    return users[uid]

def send(chat_id, text, markup=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if markup:
        payload["reply_markup"] = markup
    try:
        requests.post(f"{API}/sendMessage", json=payload, timeout=10)
    except Exception:
        pass

def main_keyboard():
    return {"keyboard": [
        [{"text": "🏠 القائمة"}, {"text": "💰 الرصيد"}, {"text": "📋 طلباتي"}],
        [{"text": "👤 حسابي"}, {"text": "➕ شحن رصيد"}],
        [{"text": "💸 سحب أرباح"}, {"text": "📤 بيع حساب"}],
        [{"text": "🛒 تسوق"}, {"text": "🆘 الدعم"}]
    ], "resize_keyboard": True}

def categories_keyboard():
    rows = []
    cats = list(CATEGORIES.keys())
    for i in range(0, len(cats), 3):
        row = []
        for cat in cats[i:i+3]:
            count = 0
            for p in PRODUCTS.values():
                if p["cat"] == cat:
                    count += 1
            info = CATEGORIES[cat]
            row.append({"text": f"{info['emoji']} {info['name']} ({count})", "callback_data": f"cat_{cat}"})
        rows.append(row)
    return {"inline_keyboard": rows}

def products_keyboard(cat):
    rows = []
    for pid, p in PRODUCTS.items():
        if p["cat"] == cat:
            rows.append([{"text": f"{p['title']} - {p['price']} ج.م", "callback_data": f"view_{pid}"}])
    rows.append([{"text": "⬅️ رجوع للتصنيفات", "callback_data": "back_categories"}])
    return {"inline_keyboard": rows}

def product_card(p):
    lines = []
    lines.append(p["title"])
    lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("")
    lines.append(f"السعر: 💵 {p['price']} ج.م")
    lines.append("الحالة: 🟢 متاح الآن")
    lines.append(f"المتاح: 📦 {p['stock']}")
    lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("")
    lines.append("📝 الوصف")
    lines.append(p["desc"])
    lines.append("")
    lines.append("⚠️ مهم قبل الشراء: اقرأ وصف المنتج جيدا وتأكد أن المدة والضمان وطريقة التسليم مناسبة لك.")
    lines.append("")
    lines.append("⚡ عند تأكيد الشراء تتم خصم الرصيد من حسابك.")
    return "\n".join(lines)

@app.route("/")
def home():
    return "Hoot Pay Bot is running"

@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json(force=True, silent=True) or {}
    if "message" in data:
        msg = data["message"]
        chat_id = msg["chat"]["id"]
        text = msg.get("text", "")
        user = get_user(str(chat_id))
        if text == "/start":
            user["state"] = None
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n\nأهلا بيك، بيع واشتري حسابات واشتراكات بأمان.\n\n💰 رصيد الشحن: <b>{user['topup']} جنيه</b>\n💸 رصيد الأرباح: <b>{user['earnings']} جنيه</b>\n\nاستخدم القائمة بالأسفل للتنقل بسهولة. 💫", main_keyboard())
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif text in ["🏠 القائمة", "القائمة"]:
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n\n💰 شحن: <b>{user['topup']} جنيه</b> | 💸 أرباح: <b>{user['earnings']} جنيه</b>", main_keyboard())
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif text in ["💰 الرصيد", "الرصيد"]:
            send(chat_id, f"💰 <b>الرصيد</b>\n\n💰 شحن: <b>{user['topup']} جنيه</b>\n💸 أرباح: <b>{user['earnings']} جنيه</b>", main_keyboard())
        elif text in ["📋 طلباتي", "طلباتي"]:
            if not user["orders"]:
                send(chat_id, "📋 <b>طلباتي</b>\n\nلسه مفيش طلبات.", main_keyboard())
            else:
                send(chat_id, "📋 <b>طلباتي</b>\n\n" + "\n".join(user["orders"]), main_keyboard())
        elif text in ["👤 حسابي", "حسابي"]:
            send(chat_id, f"👤 <b>حسابي</b>\n\n🆔 الايدي: <b>{chat_id}</b>\n💰 شحن: <b>{user['topup']} جنيه</b>\n💸 أرباح: <b>{user['earnings']} جنيه</b>", main_keyboard())
        elif text in ["➕ شحن رصيد", "شحن رصيد"]:
            user["state"] = "wait_topup_amount"
            send(chat_id, f"➕ <b>شحن رصيد</b>\n\n📱 فودافون كاش: <b>{VODAFONE_NUMBER}</b>\n📱 اتصالات كاش: <b>{ETISALAT_NUMBER}</b>\n\nابعت المبلغ اللي عايز تشحنه (مثال: 120)", main_keyboard())
        elif text in ["💸 سحب أرباح", "سحب ارباح"]:
            user["state"] = "wait_withdraw"
            send(chat_id, f"💸 <b>سحب أرباح</b>\n\n💸 رصيدك: <b>{user['earnings']} جنيه</b>\n\nابعت: رقم الكاش + المبلغ", main_keyboard())
        elif text in ["📤 بيع حساب", "بيع حساب"]:
            user["state"] = "wait_sell"
            send(chat_id, "📤 <b>بيع حساب</b>\n\nابعت بيانات الحساب: نوع الحساب - اليوزر - السعر - وصف", main_keyboard())
        elif text in ["🛒 تسوق", "تسوق"]:
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif text in ["🆘 الدعم", "الدعم"]:
            send(chat_id, f"🆘 <b>الدعم</b>\n\nكلم الدعم هنا: @{SUPPORT_USERNAME}", main_keyboard())
        elif user.get("state") == "wait_topup_amount":
            user["state"] = None
            send(chat_id, f"✅ تمام، حول {text} جنيه وابعت سكرين التحويل هنا.", main_keyboard())
        elif user.get("state") == "wait_sell":
            user["state"] = None
            send(chat_id, "✅ تم استلام حسابك للمراجعة.", main_keyboard())
        elif user.get("state") == "wait_withdraw":
            user["state"] = None
            send(chat_id, "✅ تم استلام طلب السحب.", main_keyboard())
    if "callback_query" in data:
        cb = data["callback_query"]
        chat_id = cb["message"]["chat"]["id"]
        cq = cb["data"]
        user = get_user(str(chat_id))
        if cq.startswith("cat_"):
            cat = cq.replace("cat_", "")
            info = CATEGORIES.get(cat)
            if info:
                send(chat_id, f"{info['emoji']} <b>{info['name']}</b>\n\nاختار المنتج:", products_keyboard(cat))
        elif cq == "back_categories":
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif cq.startswith("view_"):
            pid = cq.replace("view_", "")
            p = PRODUCTS.get(pid)
            if p:
                send(chat_id, product_card(p), {"inline_keyboard": [
                    [{"text": "🛒 شراء الآن", "callback_data": f"buy_{pid}"}],
                    [{"text": "⬅️ رجوع", "callback_data": f"cat_{p['cat']}"}]
                ]})
        elif cq.startswith("buy_"):
            pid = cq.replace("buy_", "")
            p = PRODUCTS.get(pid)
            if not p:
                return jsonify({"ok": True})
            price = p["price"]
            total = user["topup"] + user["earnings"]
            if total < price:
                send(chat_id, f"❌ رصيدك مش كفاية. المطلوب: {price} جنيه - رصيدك: {total} جنيه", main_keyboard())
            else:
                need = price
                from_topup = min(user["topup"], need)
                user["topup"] -= from_topup
                need -= from_topup
                user["earnings"] -= need
                user["orders"].append(f"{p['title']} - {price} جنيه")
                send(chat_id, f"✅ <b>تم الشراء بنجاح!</b>\n\n{p['title']}\nالسعر: {price} جنيه\n\nباقي رصيدك - 💰 شحن: {user['topup']} | 💸 أرباح: {user['earnings']}\n\nالتسليم عن طريق الدعم: @{SUPPORT_USERNAME}", main_keyboard())
    return jsonify({"ok": True})

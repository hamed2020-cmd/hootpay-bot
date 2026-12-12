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
    "insta_2fa": {"title": "💎 حساب 【entity-Instagram¦canonical_name=Instagram】 - تشغيل المصادقة الثنائية (2FA)", "price": 38.50, "stock": 426, "desc": "يفضل تسجيل الدخول إلى ملفات تعريف الارتباط.\nتم التحقق بشكل مباشر - لا يوجد ضمان للوفاة أو المرور الخاطئ الناجم عن IP"},
    "tiktok_10k": {"title": "🎵 حساب TikTok - 10K متابع - جاهز", "price": 500, "stock": 120, "desc": "حساب تيك توك حقيقي، متابعين حقيقيين، تسليم فوري مع الجيميل والباسورد."},
    "【entity-canva¦canonical_name=Canva】": {"title": "🎨 Canva Pro - 12 شهر - دعوة معلم", "price": 120, "stock": 999, "desc": "اشتراك Canva Pro لمدة 12 شهر، دعوة معلم، ضمان 90 يوم."}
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
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n\nأهلا بيك، بيع واشتري حسابات واشتراكات بأمان.\n\n━━━━━━━━━━━━━━━━━━━━\n\n💰 رصيد الشحن: <b>{user['topup']} جنيه</b>\n💸 رصيد الأرباح: <b>{user['earnings']} جنيه</b>", main_keyboard())
        elif text in ["🏠 القائمة", "القائمة"]:
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n💰 شحن: <b>{user['topup']} جنيه</b> | 💸 أرباح: <b>{user['earnings']} جنيه</b>", main_keyboard())
        elif text in ["💰 الرصيد", "الرصيد"]:
            send(chat_id, f"💰 <b>الرصيد</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n💰 رصيد الشحن (للشراء بس): <b>{user['topup']} جنيه</b>\n💸 رصيد الأرباح (تقدر تسحبه أو تشتري بيه): <b>{user['earnings']} جنيه</b>\n\n⚠️ الشراء بيخصم من الشحن الأول وبعدين من الأرباح.", main_keyboard())
        elif text in ["📋 طلباتي", "طلباتي"]:
            if not user["orders"]:
                send(chat_id, "📋 <b>طلباتي</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\nلسه مفيش طلبات.", main_keyboard())
            else:
                send(chat_id, "📋 <b>طلباتي</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n" + "\n".join(user["orders"]), main_keyboard())
        elif text in ["👤 حسابي", "حسابي"]:
            send(chat_id, f"👤 <b>حسابي</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n🆔 الايدي: <b>{chat_id}</b>\n💰 شحن: <b>{user['topup']} جنيه</b>\n💸 أرباح: <b>{user['earnings']} جنيه</b>\n📋 طلبات: <b>{len(user['orders'])}</b>", main_keyboard())
        elif text in ["➕ شحن رصيد", "شحن رصيد"]:
            user["state"] = "wait_topup_amount"
            send(chat_id, f"➕ <b>شحن رصيد</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n📱 فودافون كاش: <b>{VODAFONE_NUMBER}</b>\n📱 اتصالات كاش: <b>{ETISALAT_NUMBER}</b>\n\nابعت المبلغ اللي عايز تشحنه (مثال: 120)", main_keyboard())
        elif text in ["💸 سحب أرباح", "سحب ارباح"]:
            user["state"] = "wait_withdraw"
            send(chat_id, f"💸 <b>سحب أرباح</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n💸 رصيد أرباحك: <b>{user['earnings']} جنيه</b>\n\nابعت: رقم الكاش + المبلغ\nمثال: 010xxxxxxxxx - 500", main_keyboard())
        elif text in ["📤 بيع حساب", "بيع حساب"]:
            user["state"] = "wait_sell"
            send(chat_id, "📤 <b>بيع حساب</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\nابعت بيانات الحساب كده:\nنوع الحساب - اليوزر - السعر - وصف\n\nمثال: تيك توك - @name - 500 جنيه - 10k متابع", main_keyboard())
        elif text in ["🛒 تسوق", "تسوق"]:
            send(chat_id, "🛒 <b>تسوق</b>\n\nاختار المنتج عشان تشوف التفاصيل:", {"inline_keyboard": [
                [{"text": "💎 حساب 【entity-Instagram¦canonical_name=Instagram】 - 38.50 ج.م", "callback_data": "view_insta_2fa"}],
                [{"text": "🎵 حساب TikTok - 500 ج.م", "callback_data": "view_tiktok_10k"}],
                [{"text": "🎨 Canva Pro - 120 ج.م", "callback_data": "view_canva"}]
            ]})
        elif text in ["🆘 الدعم", "الدعم"]:
            send(chat_id, f"🆘 <b>الدعم</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\nكلم الدعم هنا: @{SUPPORT_USERNAME}", main_keyboard())
        elif user.get("state") == "wait_topup_amount":
            user["state"] = None
            send(chat_id, f"✅ تمام، حول {text} جنيه وابعت سكرين التحويل هنا وهنراجعها.\n\n🆘 الدعم: @{SUPPORT_USERNAME}", main_keyboard())
        elif user.get("state") == "wait_sell":
            user["state"] = None
            send(chat_id, "✅ تم استلام حسابك للمراجعة. الادمن هيراجع الجيميل والباسورد وهيتواصل معاك.", main_keyboard())
        elif user.get("state") == "wait_withdraw":
            user["state"] = None
            send(chat_id, "✅ تم استلام طلب السحب، هنحولك بعد المراجعة.", main_keyboard())
    if "callback_query" in data:
        cb = data["callback_query"]
        chat_id = cb["message"]["chat"]["id"]
        cq = cb["data"]
        user = get_user(str(chat_id))
        if cq.startswith("view_"):
            pid = cq.replace("view_", "")
            p = PRODUCTS.get(pid)
            if p:
                send(chat_id, product_card(p), {"inline_keyboard": [
                    [{"text": "🛒 شراء الآن", "callback_data": f"buy_{pid}"}],
                    [{"text": "⬅️ رجوع", "callback_data": "back_shop"}]
                ]})
        elif cq == "back_shop":
            send(chat_id, "🛒 <b>تسوق</b>\n\nاختار المنتج:", {"inline_keyboard": [
                [{"text": "💎 حساب Instagram - 38.50 ج.م", "callback_data": "view_insta_2fa"}],
                [{"text": "🎵 حساب TikTok - 500 ج.م", "callback_data": "view_tiktok_10k"}],
                [{"text": "🎨 Canva Pro - 120 ج.م", "callback_data": "view_canva"}]
            ]})
        elif cq.startswith("buy_"):
            pid = cq.replace("buy_", "")
            p = PRODUCTS.get(pid)
            if not p:
                return jsonify({"ok": True})
            price = p["price"]
            total = user["topup"] + user["earnings"]
            if total < price:
                send(chat_id, f"❌ رصيدك مش كفاية.\n\n━━━━━━━━━━━━━━━━━━━━\n\nالمطلوب: <b>{price} جنيه</b>\nرصيدك: <b>{total} جنيه</b>\n\nاشحن الأول من زرار ➕ شحن رصيد.", main_keyboard())
            else:
                need = price
                from_topup = min(user["topup"], need)
                user["topup"] -= from_topup
                need -= from_topup
                user["earnings"] -= need
                user["orders"].append(f"{p['title']} - {price} جنيه")
                send(chat_id, f"✅ <b>تم الشراء بنجاح!</b>\n\n━━━━━━━━━━━━━━━━━━━━\n\n{p['title']}\nالسعر: <b>{price} جنيه</b>\nاتخصم من الشحن: {from_topup} جنيه\nاتخصم من الأرباح: {need} جنيه\n\nباقي رصيدك - 💰 شحن: {user['topup']} | 💸 أرباح: {user['earnings']}\n\nالتسليم عن طريق الدعم: @{SUPPORT_USERNAME}", main_keyboard())
    return jsonify({"ok": True})

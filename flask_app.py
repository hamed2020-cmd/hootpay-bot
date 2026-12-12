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
    "insta_2fa": {"title": "حساب 【entity-Instagram¦canonical_name=Instagram】 - 2FA", "price": 38.50, "stock": 426, "desc": "يفضل تسجيل الدخول بملفات تعريف الارتباط. تم التحقق بشكل مباشر."},
    "tiktok_10k": {"title": "حساب TikTok - 10K متابع", "price": 500, "stock": 120, "desc": "حساب تيك توك حقيقي، تسليم فوري مع الجيميل والباسورد."},
    "【entity-canva¦canonical_name=Canva】": {"title": "【entity-Canva Pro¦canonical_name=Canva】 - 12 شهر - دعوة معلم", "price": 120, "stock": 999, "desc": "اشتراك 【entity-Canva Pro¦canonical_name=Canva】 لمدة 12 شهر، ضمان 90 يوم."}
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
        [{"text": "القائمة"}, {"text": "الرصيد"}, {"text": "طلباتي"}],
        [{"text": "حسابي"}, {"text": "شحن رصيد"}],
        [{"text": "سحب ارباح"}, {"text": "بيع حساب"}],
        [{"text": "تسوق"}, {"text": "الدعم"}]
    ], "resize_keyboard": True}

def product_card(p):
    lines = []
    lines.append(p["title"])
    lines.append("____________________")
    lines.append(f"السعر: {p['price']} ج.م")
    lines.append("الحالة: متاح الان")
    lines.append(f"المتاح: {p['stock']}")
    lines.append("____________________")
    lines.append("الوصف")
    lines.append(p["desc"])
    lines.append("مهم قبل الشراء: اقرا وصف المنتج جيدا وتاكد ان المدة والضمان وطريقة التسليم مناسبة لك.")
    lines.append("عند تاكيد الشراء تتم خصم الرصيد من حسابك.")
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
            send(chat_id, f"اهلا بيك في Hoot Pay\nبيع واشتري حسابات بامان.\n\nرصيد الشحن: {user['topup']} جنيه\nرصيد الارباح: {user['earnings']} جنيه", main_keyboard())
        elif text == "القائمة":
            send(chat_id, f"Hoot Pay\n\nشحن: {user['topup']} جنيه | ارباح: {user['earnings']} جنيه", main_keyboard())
        elif text == "الرصيد":
            send(chat_id, f"الرصيد\n\nشحن: {user['topup']} جنيه\nارباح: {user['earnings']} جنيه\n\nالشراء بيخصم من الشحن الاول وبعدين من الارباح.", main_keyboard())
        elif text == "طلباتي":
            if not user["orders"]:
                send(chat_id, "طلباتي\n\nلسه مفيش طلبات.", main_keyboard())
            else:
                send(chat_id, "طلباتي\n\n" + "\n".join(user["orders"]), main_keyboard())
        elif text == "حسابي":
            send(chat_id, f"حسابي\n\nالايدي: {chat_id}\nشحن: {user['topup']} جنيه\nارباح: {user['earnings']} جنيه", main_keyboard())
        elif text == "شحن رصيد":
            user["state"] = "wait_topup_amount"
            send(chat_id, f"شحن رصيد\n\nفودافون كاش: {VODAFONE_NUMBER}\nاتصالات كاش: {ETISALAT_NUMBER}\n\nابعت المبلغ اللي عايز تشحنه (مثال: 120)", main_keyboard())
        elif text == "سحب ارباح":
            user["state"] = "wait_withdraw"
            send(chat_id, f"سحب ارباح\n\nرصيد ارباحك: {user['earnings']} جنيه\n\nابعت: رقم الكاش + المبلغ", main_keyboard())
        elif text == "بيع حساب":
            user["state"] = "wait_sell"
            send(chat_id, "بيع حساب\n\nابعت بيانات الحساب: نوع الحساب - اليوزر - السعر - وصف", main_keyboard())
        elif text == "تسوق":
            send(chat_id, "تسوق - اختار المنتج:", {"inline_keyboard": [
                [{"text": "【entity-Instagram¦canonical_name=Instagram】 - 38.50 ج.م", "callback_data": "view_insta_2fa"}],
                [{"text": "TikTok - 500 ج.م", "callback_data": "view_tiktok_10k"}],
                [{"text": "【entity-Canva Pro¦canonical_name=Canva】 - 120 ج.م", "callback_data": "view_canva"}]
            ]})
        elif text == "الدعم":
            send(chat_id, f"الدعم\n\nكلم الدعم هنا: @{SUPPORT_USERNAME}", main_keyboard())
        elif user.get("state") == "wait_topup_amount":
            user["state"] = None
            send(chat_id, f"تمام، حول {text} جنيه وابعت سكرين التحويل هنا.", main_keyboard())
        elif user.get("state") == "wait_sell":
            user["state"] = None
            send(chat_id, "تم استلام حسابك للمراجعة.", main_keyboard())
        elif user.get("state") == "wait_withdraw":
            user["state"] = None
            send(chat_id, "تم استلام طلب السحب.", main_keyboard())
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
                    [{"text": "شراء الان", "callback_data": f"buy_{pid}"}],
                    [{"text": "رجوع", "callback_data": "back_shop"}]
                ]})
        elif cq == "back_shop":
            send(chat_id, "تسوق - اختار المنتج:", {"inline_keyboard": [
                [{"text": "Instagram - 38.50 ج.م", "callback_data": "view_insta_2fa"}],
                [{"text": "TikTok - 500 ج.م", "callback_data": "view_tiktok_10k"}],
                [{"text": "Canva Pro - 120 ج.م", "callback_data": "view_canva"}]
            ]})
        elif cq.startswith("buy_"):
            pid = cq.replace("buy_", "")
            p = PRODUCTS.get(pid)
            if not p:
                return jsonify({"ok": True})
            price = p["price"]
            total = user["topup"] + user["earnings"]
            if total < price:
                send(chat_id, f"رصيدك مش كفاية. المطلوب: {price} جنيه - رصيدك: {total} جنيه", main_keyboard())
            else:
                need = price
                from_topup = min(user["topup"], need)
                user["topup"] -= from_topup
                need -= from_topup
                user["earnings"] -= need
                user["orders"].append(f"{p['title']} - {price} جنيه")
                send(chat_id, f"تم الشراء بنجاح!\n\n{p['title']}\nالسعر: {price} جنيه\n\nباقي رصيدك - شحن: {user['topup']} | ارباح: {user['earnings']}\n\nالتسليم عن طريق الدعم: @{SUPPORT_USERNAME}", main_keyboard())
    return jsonify({"ok": True})

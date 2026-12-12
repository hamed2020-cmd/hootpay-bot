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
    "tiktok_10k": {"name": "🎵 تيك توك - 10K متابع", "price": 500},
    "tiktok_50k": {"name": "🎵 تيك توك - 50K متابع", "price": 1200},
    "【entity-canva¦canonical_name=Canva】": {"name": "🎨 【entity-Canva¦canonical_name=Canva】 Pro - 12 شهر", "price": 120},
    "canva_teacher": {"name": "🎨 【entity-Canva¦canonical_name=Canva】 Pro - دعوة معلم", "price": 120},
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

def main_menu():
    return {"inline_keyboard": [
        [{"text": "🛒 تسوق - شراء حسابات", "callback_data": "shop"}],
        [{"text": "💰 رصيدي", "callback_data": "balance"}, {"text": "👤 حسابي", "callback_data": "account"}],
        [{"text": "➕ شحن رصيد", "callback_data": "topup"}, {"text": "💸 سحب أرباح", "callback_data": "withdraw"}],
        [{"text": "📤 بيع حساب", "callback_data": "sell"}, {"text": "🧾 طلباتي", "callback_data": "orders"}],
        [{"text": "🆘 الدعم", "callback_data": "support"}]
    ]}

def back_menu():
    return {"inline_keyboard": [[{"text": "🔙 رجوع للقايمة", "callback_data": "back"}]]}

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
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n━━━━━━━━━━━━\n👋 أهلا بيك يا بطل\nبيع واشتري حسابات واشتراكات بأمان\n\n💰 رصيد الشحن: {user['topup']} جنيه\n💸 رصيد الأرباح: {user['earnings']} جنيه\n🆔 الايدي: {chat_id}\n━━━━━━━━━━━━", main_menu())
        elif user.get("state") == "wait_topup_amount":
            user["state"] = None
            send(chat_id, f"تمام، حول {text} جنيه على فودافون كاش أو اتصالات كاش، وبعدين ابعت سكرين التحويل هنا.\n\nفودافون: {VODAFONE_NUMBER}\nاتصالات: {ETISALAT_NUMBER}\n\nالدعم: @{SUPPORT_USERNAME}", back_menu())
        elif user.get("state") == "wait_sell":
            user["state"] = None
            send(chat_id, "✅ تم استلام حسابك للمراجعة.\nالادمن هيراجع الجيميل والباسورد وهيتواصل معاك.\n\nالدعم: @hamedanany", back_menu())
        elif user.get("state") == "wait_withdraw":
            user["state"] = None
            send(chat_id, "✅ تم استلام طلب السحب، هنحولك بعد المراجعة.\n\nالدعم: @hamedanany", back_menu())
        else:
            send(chat_id, "اختار من القايمة:", main_menu())
    if "callback_query" in data:
        cb = data["callback_query"]
        chat_id = cb["message"]["chat"]["id"]
        cq = cb["data"]
        user = get_user(str(chat_id))
        if cq == "back":
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n\n💰 رصيد الشحن: {user['topup']} جنيه\n💸 رصيد الأرباح: {user['earnings']} جنيه", main_menu())
        elif cq == "balance":
            send(chat_id, f"💰 <b>رصيدي</b>\n\nرصيد الشحن (للشراء بس): {user['topup']} جنيه\nرصيد الأرباح (تقدر تسحبه أو تشتري بيه): {user['earnings']} جنيه\n\n⚠️ الشراء بيخصم من رصيد الشحن الأول، وبعدين من الأرباح.", main_menu())
        elif cq == "account":
            send(chat_id, f"👤 <b>حسابي</b>\n\n🆔 الايدي: {chat_id}\n💰 شحن: {user['topup']} جنيه\n💸 أرباح: {user['earnings']} جنيه\n🧾 طلبات: {len(user['orders'])}", main_menu())
        elif cq == "orders":
            if not user['orders']:
                send(chat_id, "🧾 <b>طلباتي</b>\n\nلسه مفيش طلبات.", main_menu())
            else:
                txt = "🧾 <b>طلباتي</b>\n\n" + "\n".join(user['orders'])
                send(chat_id, txt, main_menu())
        elif cq == "shop":
            send(chat_id, "🛒 <b>تسوق - اختار قسم</b>\n\nاختار المنتج اللي عايزه ودوس شراء، والخصم هيكون من رصيد الشحن الأول.", {"inline_keyboard": [
                [{"text": "🎵 حسابات تيك توك", "callback_data": "cat_tiktok"}],
                [{"text": "🎨 اشتراكات 【entity-Canva Pro¦canonical_name=Canva】", "callback_data": "cat_canva"}],
                [{"text": "🔙 رجوع", "callback_data": "back"}]
            ]})
        elif cq == "cat_tiktok":
            send(chat_id, "🎵 <b>حسابات تيك توك</b>", {"inline_keyboard": [
                [{"text": "🎵 تيك توك 10K - 500 جنيه", "callback_data": "buy_tiktok_10k"}],
                [{"text": "🎵 تيك توك 50K - 1200 جنيه", "callback_data": "buy_tiktok_50k"}],
                [{"text": "🔙 رجوع", "callback_data": "shop"}]
            ]})
        elif cq == "cat_canva":
            send(chat_id, "🎨 <b>【entity-Canva Pro¦canonical_name=Canva】</b>\n\nضمان 90 يوم - دعوة معلم", {"inline_keyboard": [
                [{"text": "🎨 【entity-Canva Pro¦canonical_name=Canva】 12 شهر - 120 جنيه", "callback_data": "buy_canva"}],
                [{"text": "🔙 رجوع", "callback_data": "shop"}]
            ]})
        elif cq.startswith("buy_"):
            pid = cq.replace("buy_", "")
            p = PRODUCTS.get(pid)
            if not p:
                return jsonify({"ok": True})
            price = p["price"]
            total = user["topup"] + user["earnings"]
            if total < price:
                send(chat_id, f"❌ رصيدك مش كفاية.\n\nالمطلوب: {price} جنيه\nرصيدك: {total} جنيه\n\nاشحن الأول ودوس شراء تاني.", main_menu())
            else:
                # خصم من الشحن الأول وبعدين الأرباح
                need = price
                from_topup = min(user["topup"], need)
                user["topup"] -= from_topup
                need -= from_topup
                user["earnings"] -= need
                user["orders"].append(f"{p['name']} - {price} جنيه")
                send(chat_id, f"✅ <b>تم الشراء بنجاح!</b>\n\n{p['name']}\nالسعر: {price} جنيه\nاتخصم من الشحن: {from_topup} جنيه\nاتخصم من الأرباح: {need} جنيه\n\nباقي رصيدك - شحن: {user['topup']} | أرباح: {user['earnings']}\n\nالتسليم عن طريق الدعم: @{SUPPORT_USERNAME}", main_menu())
        elif cq == "topup":
            user["state"] = "wait_topup_amount"
            send(chat_id, f"➕ <b>شحن رصيد</b>\n\nفودافون كاش: {VODAFONE_NUMBER}\nاتصالات كاش: {ETISALAT_NUMBER}\n\nابعت المبلغ اللي عايز تشحنه (مثال: 120)", back_menu())
        elif cq == "withdraw":
            user["state"] = "wait_withdraw"
            send(chat_id, f"💸 <b>سحب أرباح</b>\n\nرصيد أرباحك: {user['earnings']} جنيه\n\nابعت كده:\nرقم الكاش + المبلغ\nمثال: 010xxxxxxxxx - 500\n\nالدعم: @{SUPPORT_USERNAME}", back_menu())
        elif cq == "sell":
            user["state"] = "wait_sell"
            send(chat_id, "📤 <b>بيع حساب</b>\n\nابعت بيانات الحساب كده:\nنوع الحساب - اليوزر - السعر - وصف\n\nمثال: تيك توك - @name - 500 جنيه - 10k متابع\n\nالادمن هيراجع الجيميل والباسورد للتأمين.", back_menu())
        elif cq == "support":
            send(chat_id, f"🆘 <b>الدعم</b>\n\nكلم الدعم هنا: @{SUPPORT_USERNAME}\nبيرد بسرعة.", main_menu())
    return jsonify({"ok": True})

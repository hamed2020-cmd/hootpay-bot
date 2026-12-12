from flask import Flask, request, jsonify
import os, requests

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
SUPPORT_USERNAME = "hamedanany"
VODAFONE_NUMBER = "01000000000"
ETISALAT_NUMBER = "01100000000"

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
app = Flask(__name__)
users = {}

def get_user(uid):
    if uid not in users:
        users[uid] = {"topup": 0, "earnings": 0, "state": None}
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
        [{"text": "💰 رصيدي", "callback_data": "balance"}],
        [{"text": "🧾 طلباتي", "callback_data": "orders"}, {"text": "👤 حسابي", "callback_data": "account"}],
        [{"text": "➕ شحن رصيد", "callback_data": "topup"}, {"text": "💸 سحب أرباح", "callback_data": "withdraw"}],
        [{"text": "📤 بيع حساب", "callback_data": "sell"}],
        [{"text": "🆘 الدعم", "callback_data": "support"}]
    ]}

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
            send(chat_id, "👋 أهلا بيك في <b>Hoot Pay</b>\nبيع واشتري حسابات بأمان.", main_menu())
        elif user.get("state") == "wait_topup_amount":
            user["state"] = None
            send(chat_id, f"تمام، حول {text} جنيه على الرقم اللي اخترته، وبعدين ابعت سكرين التحويل هنا وهنراجعها.\n\nللدعم: @{SUPPORT_USERNAME}", main_menu())
        elif user.get("state") == "wait_sell":
            user["state"] = None
            send(chat_id, "✅ تم استلام بيانات حسابك للمراجعة. الادمن هيتواصل معاك قريب.\n\nللدعم: @hamedanany", main_menu())
        else:
            send(chat_id, "اختار من القايمة:", main_menu())
    if "callback_query" in data:
        cb = data["callback_query"]
        chat_id = cb["message"]["chat"]["id"]
        cq = cb["data"]
        user = get_user(str(chat_id))
        if cq == "balance":
            send(chat_id, f"💰 <b>رصيدي</b>\n\nرصيد الشحن: {user['topup']} جنيه\nرصيد الأرباح: {user['earnings']} جنيه\n\nالشراء بيخصم من رصيد الشحن الأول وبعدين من الأرباح.", main_menu())
        elif cq == "orders":
            send(chat_id, "🧾 <b>طلباتي</b>\n\nلسه مفيش طلبات.", main_menu())
        elif cq == "account":
            send(chat_id, f"👤 <b>حسابي</b>\n\nالايدي: {chat_id}\nرصيد الشحن: {user['topup']} جنيه\nرصيد الأرباح: {user['earnings']} جنيه", main_menu())
        elif cq == "topup":
            user["state"] = "wait_topup_amount"
            send(chat_id, f"➕ <b>شحن رصيد</b>\n\nاختار طريقة الدفع:\n\nفودافون كاش: {VODAFONE_NUMBER}\nاتصالات كاش: {ETISALAT_NUMBER}\n\nابعت المبلغ اللي عايز تشحنه (مثال: 120)", main_menu())
        elif cq == "withdraw":
            send(chat_id, f"💸 <b>سحب أرباح</b>\n\nرصيد أرباحك: {user['earnings']} جنيه\n\nابعت رقم فودافون كاش أو اتصالات كاش + المبلغ، وهنحولهولك بعد المراجعة.\n\nللدعم: @{SUPPORT_USERNAME}", main_menu())
        elif cq == "sell":
            user["state"] = "wait_sell"
            send(chat_id, "📤 <b>بيع حساب</b>\n\nابعت بيانات الحساب كده:\nنوع الحساب - اليوزر - السعر - وصف\n\nمثال: تيك توك - @name - 500 جنيه - 10k متابع\n\nالادمن هيراجع وهياخد الجيميل والباسورد للتأمين.", main_menu())
        elif cq == "support":
            send(chat_id, f"🆘 <b>الدعم</b>\n\nكلم الدعم هنا: @{SUPPORT_USERNAME}", main_menu())
    return jsonify({"ok": True})

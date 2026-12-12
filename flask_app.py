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
        [{"text": "💰 Balance", "callback_data": "balance"}],
        [{"text": "🧾 My Orders", "callback_data": "orders"}, {"text": "👤 My Account", "callback_data": "account"}],
        [{"text": "➕ Top-up Balance", "callback_data": "topup"}, {"text": "💸 Withdraw Earnings", "callback_data": "withdraw"}],
        [{"text": "📤 Sell Account", "callback_data": "sell"}],
        [{"text": "🆘 Support", "callback_data": "support"}]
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
            send(chat_id, "👋 Welcome to <b>Hoot Pay</b>\nBuy & Sell accounts safely.", main_menu())
        elif user.get("state") == "wait_topup_amount":
            user["state"] = "wait_topup_proof"
            send(chat_id, f"تمام، حول {text} جنيه على الرقم اللي اخترته، وبعدين ابعت سكرين التحويل هنا وهنراجعها.\n\nللدعم: @{SUPPORT_USERNAME}", main_menu())
            user["state"] = None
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
            send(chat_id, f"💰 <b>Balance</b>\n\nTop-up: {user['topup']} EGP\nEarnings: {user['earnings']} EGP\n\nالشراء بيخصم من Top-up الأول وبعدين من Earnings.", main_menu())
        elif cq == "orders":
            send(chat_id, "🧾 <b>My Orders</b>\n\nلسه مفيش طلبات.", main_menu())
        elif cq == "account":
            send(chat_id, f"👤 <b>My Account</b>\n\nID: {chat_id}\nTop-up: {user['topup']} EGP\nEarnings: {user['earnings']} EGP", main_menu())
        elif cq == "topup":
            user["state"] = "wait_topup_amount"
            send(chat_id, f"➕ <b>Top-up Balance</b>\n\nاختار طريقة الدفع:\n\nVodafone Cash: {VODAFONE_NUMBER}\nEtisalat Cash: {ETISALAT_NUMBER}\n\nابعت المبلغ اللي عايز تشحنه (مثال: 120)", main_menu())
        elif cq == "withdraw":
            send(chat_id, f"💸 <b>Withdraw Earnings</b>\n\nرصيد أرباحك: {user['earnings']} EGP\n\nابعت رقم Vodafone Cash أو Etisalat Cash + المبلغ، وهنحولهولك بعد المراجعة.\n\nللدعم: @{SUPPORT_USERNAME}", main_menu())
        elif cq == "sell":
            user["state"] = "wait_sell"
            send(chat_id, "📤 <b>Sell Account</b>\n\nابعت بيانات الحساب كده:\nنوع الحساب - اليوزر - السعر - وصف\n\nمثال: TikTok - @name - 500 EGP - 10k followers\n\nالادمن هيراجع وهياخد الـ Gmail والباسورد للتأمين.", main_menu())
        elif cq == "support":
            send(chat_id, f"🆘 <b>Support</b>\n\nكلم الدعم هنا: @{SUPPORT_USERNAME}", main_menu())
    return jsonify({"ok": True})

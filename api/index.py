from flask import Flask, request, jsonify
import os, requests
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
API = f"https://api.telegram.org/bot{BOT_TOKEN}"

@app.route("/", methods=["GET"])
def home():
    return jsonify({"ok": True, "test": "شغال"})

@app.route("/api/index", methods=["POST","GET"])
def webhook():
    if request.method == "GET":
        return jsonify({"ok": True})
    upd = request.get_json(force=True, silent=True) or {}
    try:
        if "message" in upd:
            m = upd["message"]
            chat_id = m["chat"]["id"]
            text = m.get("text","")
            if text.startswith("/start"):
                requests.post(f"{API}/sendMessage", json={"chat_id": chat_id, "text": "✅ الكود شغال - دي رسالة تجريبية"})
    except Exception as e:
        print(e)
    return jsonify({"ok": True})

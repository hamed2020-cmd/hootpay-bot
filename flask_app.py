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

# المنتجات اللي في المتجر
PRODUCTS = {
    " 【entity-canva¦canonical_name=Canva】": {"title": " 【entity-Canva¦canonical_name=Canva】 Pro - 12 شهر", "price": 120, "stock": 10, "desc": "【entity-Canva¦canonical_name=Canva】 Pro 12 شهر، دعوة معلم، ضمان 90 يوم.", "cat": " 【entity-canva¦canonical_name=Canva】"},
    "insta": {"title": "حساب 【entity-Instagram¦canonical_name=Instagram】 - 2FA", "price": 38.50, "stock": 10, "desc": "حساب انستجرام مع 2FA جاهز.", "cat": "【entity-instagram¦canonical_name=Instagram】"},
    "tiktok": {"title": "حساب TikTok - 10K متابع", "price": 500, "stock": 5, "desc": "حساب تيك توك حقيقي 10K متابع.", "cat": "tiktok"},
}

CATEGORIES = {
    " 【entity-canva¦canonical_name=Canva】": {"emoji": "🎨", "name": " 【entity-Canva¦canonical_name=Canva】"},
    "【entity-instagram¦canonical_name=Instagram】": {"emoji": "📸", "name": "【entity-Instagram¦canonical_name=Instagram】"},
    "tiktok": {"emoji": "🎵", "name": "TikTok"},
    "gmail": {"emoji": "📧", "name": "Gmail"},
    "【entity-facebook¦canonical_name=facebook】": {"emoji": "👥", "name": "【entity-Facebook¦canonical_name=facebook】"},
    "youtube": {"emoji": "▶️", "name": "YouTube"},
}

# طلبات معلقة
pending_sell = {}
pending_topup = {}
pending_withdraw = {}
next_id = [1]

def get_user(uid):
    if uid not in users:
        users[uid] = {"topup": 0, "earnings": 0, "orders": [], "state": None, "temp": {}}
    return users[uid]

def send(chat_id, text, markup=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if markup:
        payload["reply_markup"] = markup
    try:
        requests.post(f"{API}/sendMessage", json=payload, timeout=10)
    except Exception:
        pass

def is_admin(chat_id):
    return str(chat_id) == str(ADMIN_ID)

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
    rows.append([{"text": "⬅️ رجوع", "callback_data": "back_categories"}])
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
    lines.append("⚠️ مهم قبل الشراء: اقرأ وصف المنتج جيدا.")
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

        # أوامر الأدمن
        if text == "/admin" and is_admin(chat_id):
            send(chat_id, "🛠 <b>لوحة الأدمن</b>\n\nاختار:", {"inline_keyboard": [
                [{"text": f"📤 بيع معلق ({len(pending_sell)})", "callback_data": "admin_sell"}],
                [{"text": f"➕ شحن معلق ({len(pending_topup)})", "callback_data": "admin_topup"}],
                [{"text": f"💸 سحب معلق ({len(pending_withdraw)})", "callback_data": "admin_withdraw"}],
                [{"text": "➕ إضافة خدمة", "callback_data": "admin_add"}],
                [{"text": "🗑 حذف خدمة", "callback_data": "admin_del"}]
            ]})
            return jsonify({"ok": True})

        if text == "/start":
            user["state"] = None
            send(chat_id, f"🦉 <b>Hoot Pay</b>\n\n💰 شحن: <b>{user['topup']} جنيه</b> | 💸 أرباح: <b>{user['earnings']} جنيه</b>\n\nاستخدم القائمة بالأسفل للتنقل بسهولة. 💫", main_keyboard())
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif text in ["🏠 القائمة", "القائمة"]:
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif text in ["💰 الرصيد", "الرصيد"]:
            send(chat_id, f"💰 <b>الرصيد</b>\n\n💰 شحن: <b>{user['topup']} جنيه</b>\n💸 أرباح: <b>{user['earnings']} جنيه</b>", main_keyboard())
        elif text in ["📋 طلباتي", "طلباتي"]:
            if not user["orders"]:
                send(chat_id, "📋 لسه مفيش طلبات.", main_keyboard())
            else:
                send(chat_id, "📋 <b>طلباتي</b>\n\n" + "\n".join(user["orders"]), main_keyboard())
        elif text in ["👤 حسابي", "حسابي"]:
            send(chat_id, f"👤 <b>حسابي</b>\n\n🆔 {chat_id}\n💰 شحن: {user['topup']} جنيه\n💸 أرباح: {user['earnings']} جنيه", main_keyboard())
        elif text in ["➕ شحن رصيد", "شحن رصيد"]:
            user["state"] = "wait_topup_amount"
            send(chat_id, f"➕ <b>شحن رصيد</b>\n\n📱 فودافون: <b>{VODAFONE_NUMBER}</b>\n📱 اتصالات: <b>{ETISALAT_NUMBER}</b>\n\nابعت المبلغ (مثال: 120)", main_keyboard())
        elif text in ["💸 سحب أرباح", "سحب ارباح"]:
            user["state"] = "wait_withdraw"
            send(chat_id, f"💸 <b>سحب أرباح</b>\n\nرصيدك: <b>{user['earnings']} جنيه</b>\n\nابعت: رقم الكاش + المبلغ\nمثال: 010xxxxxxxxx - 500", main_keyboard())
        elif text in ["📤 بيع حساب", "بيع حساب"]:
            user["state"] = "wait_sell"
            send(chat_id, "📤 <b>بيع حساب</b>\n\nابعت بيانات الحساب:\nنوع الحساب - اليوزر - السعر المطلوب - وصف\n\nمثال: تيك توك - @name - 500 - 10k متابع", main_keyboard())
        elif text in ["🛒 تسوق", "تسوق"]:
            send(chat_id, "🛒 <b>اختار التصنيف:</b>", categories_keyboard())
        elif text in ["🆘 الدعم", "الدعم"]:
            send(chat_id, f"🆘 الدعم: @{SUPPORT_USERNAME}", main_keyboard())
        # حالات الأدمن - إضافة خدمة
        elif user.get("state") == "admin_add_cat":
            user["temp"]["cat"] = text.strip().lower()
            user["state"] = "admin_add_title"
            send(chat_id, "ابعت اسم الخدمة:\nمثال: 【entity-Canva¦canonical_name=Canva】 Pro - 12 شهر")
        elif user.get("state") == "admin_add_title":
            user["temp"]["title"] = text
            user["state"] = "admin_add_price"
            send(chat_id, "ابعت السعر (رقم بس):\nمثال: 120")
        elif user.get("state") == "admin_add_price":
            try:
                user["temp"]["price"] = float(text)
            except:
                user["temp"]["price"] = 0
            user["state"] = "admin_add_stock"
            send(chat_id, "ابعت المخزون (رقم):\nمثال: 10")
        elif user.get("state") == "admin_add_stock":
            try:
                user["temp"]["stock"] = int(text)
            except:
                user["temp"]["stock"] = 10
            user["state"] = "admin_add_desc"
            send(chat_id, "ابعت الوصف:")
        elif user.get("state") == "admin_add_desc":
            t = user["temp"]
            pid = f"p{next_id[0]}"
            next_id[0] += 1
            PRODUCTS[pid] = {"title": t["title"], "price": t["price"], "stock": t["stock"], "desc": text, "cat": t["cat"]}
            user["state"] = None
            user["temp"] = {}
            send(chat_id, f"✅ تم إضافة الخدمة بنجاح!\n\n{t['title']} - {t['price']} جنيه\nالتصنيف: {t['cat']}")
        elif user.get("state") == "admin_del_pid":
            pid = text.strip()
            if pid in PRODUCTS:
                del PRODUCTS[pid]
                send(chat_id, f"✅ تم حذف {pid}")
            else:
                send(chat_id, "❌ مش لاقي الخدمة دي. ابعت الـ ID صح.")
            user["state"] = None
        elif user.get("state") == "admin_sell_price":
            try:
                price = float(text)
            except:
                price = 0
            pid_data = user["temp"].get("pending_sell")
            if pid_data and pid_data in pending_sell:
                info = pending_sell.pop(pid_data)
                pid = f"p{next_id[0]}"
                next_id[0] += 1
                PRODUCTS[pid] = {"title": info["details"], "price": price, "stock": 1, "desc": info["details"], "cat": info.get("cat", "tiktok")}
                send(chat_id, f"✅ تم قبول الحساب ونزل في المتجر بسعر {price} جنيه")
                send(info["user_id"], f"✅ تم قبول حسابك ونزل في المتجر بسعر {price} جنيه!")
            user["state"] = None
            user["temp"] = {}
        elif user.get("state") == "wait_topup_amount":
            user["temp"]["topup_amount"] = text
            user["state"] = "wait_topup_proof"
            send(chat_id, "تمام، ابعت سكرين التحويل أو رقم العملية هنا.")
        elif user.get("state") == "wait_topup_proof":
            pid = next_id[0]
            next_id[0] += 1
            pending_topup[pid] = {"user_id": chat_id, "amount": user["temp"].get("topup_amount", text), "proof": text}
            user["state"] = None
            user["temp"] = {}
            send(chat_id, "✅ تم استلام طلب الشحن، في انتظار مراجعة الأدمن.", main_keyboard())
            if ADMIN_ID:
                send(int(ADMIN_ID), f"➕ <b>طلب شحن جديد</b>\n\nالمستخدم: {chat_id}\nالمبلغ: {pending_topup[pid]['amount']}\nالدليل: {text}", {"inline_keyboard": [[{"text": "✅ قبول", "callback_data": f"approve_topup_{pid}"}, {"text": "❌ رفض", "callback_data": f"reject_topup_{pid}"}]]})
        elif user.get("state") == "wait_sell":
            pid = next_id[0]
            next_id[0] += 1
            pending_sell[pid] = {"user_id": chat_id, "details": text, "cat": "tiktok"}
            user["state"] = None
            send(chat_id, "✅ تم استلام حسابك، في انتظار مراجعة الأدمن.", main_keyboard())
            if ADMIN_ID:
                send(int(ADMIN_ID), f"📤 <b>حساب جديد للبيع</b>\n\nمن: {chat_id}\nالبيانات: {text}", {"inline_keyboard": [[{"text": "✅ قبول", "callback_data": f"approve_sell_{pid}"}, {"text": "❌ رفض", "callback_data": f"reject_sell_{pid}"}]]})
        elif user.get("state") == "wait_withdraw":
            pid = next_id[0]
            next_id[0] += 1
            pending_withdraw[pid] = {"user_id": chat_id, "details": text}
            user["state"] = None
            send(chat_id, "✅ تم استلام طلب السحب، في انتظار مراجعة الأدمن.", main_keyboard())
            if ADMIN_ID:
                send(int(ADMIN_ID), f"💸 <b>طلب سحب جديد</b>\n\nمن: {chat_id}\nالبيانات: {text}", {"inline_keyboard": [[{"text": "✅ تم التحويل", "callback_data": f"approve_with_{pid}"}, {"text": "❌ رفض", "callback_data": f"reject_with_{pid}"}]]})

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
                send(chat_id, product_card(p), {"inline_keyboard": [[{"text": "🛒 شراء الآن", "callback_data": f"buy_{pid}"}], [{"text": "⬅️ رجوع", "callback_data": f"cat_{p['cat']}"}]]})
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
                if p["stock"] > 0:
                    p["stock"] -= 1
                user["orders"].append(f"{p['title']} - {price} جنيه")
                send(chat_id, f"✅ <b>تم الشراء!</b>\n\n{p['title']}\nالسعر: {price} جنيه\n\nالتسليم عن طريق الدعم: @{SUPPORT_USERNAME}", main_keyboard())
                if ADMIN_ID:
                    send(int(ADMIN_ID), f"🛒 <b>طلب شراء جديد</b>\n\nالمشتري: {chat_id}\nالمنتج: {p['title']}\nالسعر: {price} جنيه")
        elif cq == "admin_sell":
            if not pending_sell:
                send(chat_id, "مفيش طلبات بيع معلقة.")
            else:
                for pid, info in pending_sell.items():
                    send(chat_id, f"📤 طلب #{pid}\nمن: {info['user_id']}\nبيانات: {info['details']}", {"inline_keyboard": [[{"text": "✅ قبول", "callback_data": f"approve_sell_{pid}"}, {"text": "❌ رفض", "callback_data": f"reject_sell_{pid}"}]]})
        elif cq == "admin_topup":
            if not pending_topup:
                send(chat_id, "مفيش طلبات شحن معلقة.")
            else:
                for pid, info in pending_topup.items():
                    send(chat_id, f"➕ شحن #{pid}\nمن: {info['user_id']}\nالمبلغ: {info['amount']}\nالدليل: {info['proof']}", {"inline_keyboard": [[{"text": "✅ قبول", "callback_data": f"approve_topup_{pid}"}, {"text": "❌ رفض", "callback_data": f"reject_topup_{pid}"}]]})
        elif cq == "admin_withdraw":
            if not pending_withdraw:
                send(chat_id, "مفيش طلبات سحب معلقة.")
            else:
                for pid, info in pending_withdraw.items():
                    send(chat_id, f"💸 سحب #{pid}\nمن: {info['user_id']}\nبيانات: {info['details']}", {"inline_keyboard": [[{"text": "✅ تم التحويل", "callback_data": f"approve_with_{pid}"}, {"text": "❌ رفض", "callback_data": f"reject_with_{pid}"}]]})
        elif cq == "admin_add":
            user["state"] = "admin_add_cat"
            send(chat_id, "➕ <b>إضافة خدمة</b>\n\nابعت التصنيف (اكتب اسم واحد من دول):\n canva - instagram - tiktok - gmail - facebook - youtube")
        elif cq == "admin_del":
            user["state"] = "admin_del_pid"
            txt = "🗑 <b>حذف خدمة</b>\n\nالخدمات الحالية:\n"
            for pid, p in PRODUCTS.items():
                txt += f"{pid} - {p['title']} - {p['price']} جنيه\n"
            txt += "\nابعت الـ ID اللي عايز تحذفه (مثال: canva)"
            send(chat_id, txt)
        elif cq.startswith("approve_sell_"):
            pid = int(cq.replace("approve_sell_", ""))
            if pid in pending_sell:
                user["state"] = "admin_sell_price"
                user["temp"]["pending_sell"] = pid
                send(chat_id, f"تم قبول الطلب #{pid}.\n\nابعت السعر اللي هينزل بيه في المتجر (رقم بس):")
        elif cq.startswith("reject_sell_"):
            pid = int(cq.replace("reject_sell_", ""))
            if pid in pending_sell:
                info = pending_sell.pop(pid)
                send(chat_id, f"❌ تم رفض الطلب #{pid}")
                send(info["user_id"], "❌ للأسف تم رفض حسابك من الأدمن.")
        elif cq.startswith("approve_topup_"):
            pid = int(cq.replace("approve_topup_", ""))
            if pid in pending_topup:
                info = pending_topup.pop(pid)
                u = get_user(str(info["user_id"]))
                try:
                    amt = float(info["amount"])
                except:
                    amt = 0
                u["topup"] += amt
                send(chat_id, f"✅ تم شحن {amt} جنيه للمستخدم {info['user_id']}")
                send(info["user_id"], f"✅ تم شحن رصيدك بـ {amt} جنيه!\nرصيدك دلوقتي: {u['topup']} جنيه", main_keyboard())
        elif cq.startswith("reject_topup_"):
            pid = int(cq.replace("reject_topup_", ""))
            if pid in pending_topup:
                info = pending_topup.pop(pid)
                send(chat_id, "❌ تم رفض الشحن")
                send(info["user_id"], "❌ تم رفض طلب الشحن.")
        elif cq.startswith("approve_with_"):
            pid = int(cq.replace("approve_with_", ""))
            if pid in pending_withdraw:
                info = pending_withdraw.pop(pid)
                send(chat_id, f"✅ تم تأكيد التحويل للمستخدم {info['user_id']}")
                send(info["user_id"], "✅ تم تحويل أرباحك! شكرا لاستخدامك Hoot Pay.")
        elif cq.startswith("reject_with_"):
            pid = int(cq.replace("reject_with_", ""))
            if pid in pending_withdraw:
                info = pending_withdraw.pop(pid)
                send(chat_id, "❌ تم رفض السحب")
                send(info["user_id"], "❌ تم رفض طلب السحب.")
    return jsonify({"ok": True})

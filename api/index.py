import os, json, requests, re
from flask import Flask, request, jsonify
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
SUPPORT = "@hamedanany"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"

try:
    from upstash_redis import Redis
    redis = Redis(url=UPSTASH_URL, token=UPSTASH_TOKEN) if UPSTASH_URL else None
except: redis = None

def db_get(k, d=None):
    if not redis: return d
    try:
        v = redis.get(k)
        if not v: return d
        if isinstance(v, str):
            try: return json.loads(v)
            except: return v
        return v
    except: return d
def db_set(k, v):
    if not redis: return
    try: redis.set(k, json.dumps(v, ensure_ascii=False))
    except: pass

# البراندات زي Boom Pay بالظبط - كل براند قسم لوحده
DEFAULT_PRODUCTS = [
    {"id":"1","name":"Canva Pro - سنة","cat":"Canva","price":120,"stock":10,"desc":"دعوة معلم - ضمان 90 يوم","emoji":"🎨","seller":None},
    {"id":"2","name":"Canva Pro - شهر","cat":"Canva","price":25,"stock":15,"desc":"دعوة معلم","emoji":"🎨","seller":None},
    {"id":"3","name":"Netflix - شهر","cat":"Netflix","price":150,"stock":8,"desc":"بروفايل خاص 4K","emoji":"🎬","seller":None},
    {"id":"4","name":"Shahid VIP - شهر","cat":"Shahid VIP","price":90,"stock":7,"desc":"حساب خاص","emoji":"🎞️","seller":None},
    {"id":"5","name":"YouTube Premium - شهر","cat":"YouTube","price":80,"stock":10,"desc":"بدون اعلانات","emoji":"▶️","seller":None},
    {"id":"6","name":"【entity-Spotify¦canonical_name=Spotify】 - شهر","cat":"【entity-Spotify¦canonical_name=Spotify】","price":70,"stock":9,"desc":"حساب خاص","emoji":"🎵","seller":None},
    {"id":"7","name":"TikTok 10K متابع","cat":"TikTok","price":500,"stock":3,"desc":"حساب جاهز","emoji":"🎶","seller":None},
    {"id":"8","name":"TikTok 1K متابع","cat":"TikTok","price":80,"stock":5,"desc":"حساب جاهز","emoji":"🎶","seller":None},
    {"id":"9","name":"【entity-Instagram¦canonical_name=Instagram】 2FA","cat":"【entity-Instagram¦canonical_name=Instagram】","price":38.5,"stock":20,"desc":"تفعيل تحقق بخطوتين","emoji":"📸","seller":None},
    {"id":"10","name":"Facebook - حساب","cat":"Facebook","price":60,"stock":6,"desc":"حساب جاهز","emoji":"👥","seller":None},
    {"id":"11","name":"Gmail قديم","cat":"Gmail","price":50,"stock":15,"desc":"جيميل قديم وموثوق","emoji":"📧","seller":None},
    {"id":"12","name":"【entity-Microsoft¦canonical_name=Microsoft】 365 - سنة","cat":"【entity-Microsoft¦canonical_name=Microsoft】","price":200,"stock":4,"desc":"أوفيس أصلي","emoji":"📦","seller":None},
    {"id":"13","name":"【entity-Notion¦canonical_name=Notion】 Plus - شهر","cat":"【entity-Notion¦canonical_name=Notion】","price":60,"stock":8,"desc":"حساب خاص","emoji":"📝","seller":None},
    {"id":"14","name":"【entity-Zoom¦canonical_name=Zoom】 Pro - شهر","cat":"【entity-Zoom¦canonical_name=Zoom】","price":120,"stock":5,"desc":"حساب برو","emoji":"💼","seller":None},
    {"id":"15","name":"【entity-Udemy¦canonical_name=Udemy】 - كورس","cat":"【entity-Udemy¦canonical_name=Udemy】","price":100,"stock":10,"desc":"أي كورس تختاره","emoji":"🎓","seller":None},
    {"id":"16","name":"ChatGPT Plus - شهر","cat":"ChatGPT","price":350,"stock":5,"desc":"حساب خاص","emoji":"🤖","seller":None},
]
CAT_EMOJI = {"【entity-Canva¦canonical_name=Canva】":"🎨","【entity-Netflix¦canonical_name=Netflix】":"🎬","Shahid VIP":"🎞️","YouTube":"▶️","【entity-Spotify¦canonical_name=Spotify】":"🎵","TikTok":"🎶","【entity-Instagram¦canonical_name=Instagram】":"📸","Facebook":"👥","Gmail":"📧","【entity-Microsoft¦canonical_name=Microsoft】":"📦","【entity-Notion¦canonical_name=Notion】":"📝","【entity-Zoom¦canonical_name=Zoom】":"💼","【entity-Udemy¦canonical_name=Udemy】":"🎓","ChatGPT":"🤖"}

def get_products():
    p = db_get("hootpay:products", None)
    if p is None: db_set("hootpay:products", DEFAULT_PRODUCTS); return DEFAULT_PRODUCTS
    return p
def save_products(p): db_set("hootpay:products", p)
def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not u: u={"id":uid,"topup":0,"earnings":0,"orders":[]}; db_set(f"hootpay:user:{uid}", u)
    return u
def save_user(u): db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid): return db_get(f"hootpay:state:{uid}", {}) or {}
def save_state(uid,s): db_set(f"hootpay:state:{uid}", s)
def clear_state(uid): db_set(f"hootpay:state:{uid}", {})
def get_list(k): return db_get(k, []) or []
def save_list(k,v): db_set(k, v)

def tg(m,d):
    try: requests.post(f"{API}/{m}", json=d, timeout=10)
    except: pass

# القايمة الثابتة تحت زي Boom Pay - دي بس اللي هتظهر تحت
BOTTOM_KB = {"keyboard":[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"},{"text":"📋 طلباتي"}],[{"text":"👤 حسابي"},{"text":"💸 بيع"},{"text":"➕ شحن"}],[{"text":"🏧 سحب"},{"text":"🆘 الدعم"}]],"resize_keyboard":True,"is_persistent":True}

def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    if bottom: d["reply_markup"]=BOTTOM_KB
    tg("sendMessage", d)
def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("editMessageText", d)

def cats_kb():
    prods=get_products(); cats=[]
    for p in prods:
        if p["cat"] not in cats: cats.append(p["cat"])
    kb=[]; row=[]
    for c in cats:
        cnt=len([x for x in prods if x["cat"]==c])
        emoji=CAT_EMOJI.get(c,"📦")
        row.append({"text":f"{emoji} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    kb.append([{"text":"⬅️ القائمة الرئيسية","callback_data":"menu_main"}])
    return kb

def product_card(p):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    return f"""━━━━━━━━━━━━━━
{p['emoji']} <b>{p['name']}</b>
━━━━━━━━━━━━━━

💰 <b>السعر:</b> {p['price']} ج
📦 <b>المخزون:</b> {p['stock']}  |  {status}
📂 <b>القسم:</b> {p['cat']}

📝 <b>الوصف:</b>
{p['desc']}

⚠️ <b>تنبيه:</b>
تأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}
"""

@app.route("/", methods=["GET"])
def home(): return jsonify({"ok":True})
@app.route("/api/index", methods=["POST","GET"])
@app.route("/webhook", methods=["POST","GET"])
def webhook():
    if request.method=="GET": return jsonify({"ok":True})
    upd=request.get_json(force=True, silent=True) or {}
    try: handle(upd)
    except Exception as e: print(e)
    return jsonify({"ok":True})

def handle(upd):
    if "callback_query" in upd:
        q=upd["callback_query"]; uid=str(q["from"]["id"]); data=q.get("data",""); chat_id=q["message"]["chat"]["id"]; msg_id=q["message"]["message_id"]
        tg("answerCallbackQuery", {"callback_query_id":q["id"]})
        handle_cb(uid, chat_id, msg_id, data); return
    if "message" in upd:
        m=upd["message"]; uid=str(m["from"]["id"]); chat_id=m["chat"]["id"]; text=m.get("text","")
        if text.startswith("/start"):
            # رسالة واحدة بس زي Boom Pay
            send(chat_id, "👋 أهلاً بيك في <b>Hoot Pay</b>\n\nاستخدم القائمة بالأسفل للتنقل بسهولة. 💫", bottom=True)
            clear_state(uid)
        elif text.startswith("/admin"):
            if uid==str(ADMIN_ID): admin_panel(chat_id)
            else: send(chat_id, "❌ انت مش أدمن.")
        else: handle_text(uid, chat_id, text)

def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw")
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}", [
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":"🗑 حذف خدمة","callback_data":"admin_del"},{"text":"⬅️ القائمة","callback_data":"menu_main"}],
    ])

def handle_cb(uid, chat_id, msg_id, data):
    if data=="menu_main": edit(chat_id, msg_id, "🏠 <b>القائمة الرئيسية</b>\nاستخدم القائمة بالأسفل للتنقل بسهولة. 💫")
    elif data=="menu_shop": edit(chat_id, msg_id, "🛒 <b>المتجر - اختر قسم:</b>", cats_kb())
    elif data.startswith("cat:"):
        cat=data[4:]; prods=[p for p in get_products() if p["cat"]==cat]; kb=[]
        for p in prods:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {p['name']} - {p['price']} ج","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅️ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {cat}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅️ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        pid=data[4:]; prods=get_products(); p=next((x for x in prods if x["id"]==pid), None)
        if not p or p["stock"]<=0: edit(chat_id, msg_id, "🔴 المنتج خلص."); return
        u=get_user(uid); total=u["topup"]+u["earnings"]
        if total < p["price"]:
            edit(chat_id, msg_id, f"❌ رصيدك مش كافي.\nرصيدك: {total} ج\nالمطلوب: {p['price']} ج\nاشحن الأول من القائمة بالأسفل."); return
        need=p["price"]; use_top=min(u["topup"], need); u["topup"]-=use_top; need-=use_top; u["earnings"]-=need
        p["stock"]-=1; save_products(prods); u["orders"].append({"name":p["name"],"price":p["price"]}); save_user(u)
        if p.get("seller"):
            s=get_user(str(p["seller"])); s["earnings"]+=p["price"]; save_user(s); send(str(p["seller"]), f"💰 تم بيع منتجك: {p['name']} - {p['price']} ج")
        edit(chat_id, msg_id, f"✅ تم الشراء بنجاح!\n\n{p['emoji']} {p['name']}\n💰 {p['price']} ج\n\nللاستلام: {SUPPORT}")
        if str(uid)!=str(ADMIN_ID): send(ADMIN_ID, f"🛒 طلب جديد\nمن: {uid}\nمنتج: {p['name']} - {p['price']} ج")
    elif data=="menu_balance":
        u=get_user(uid); edit(chat_id, msg_id, f"💰 <b>رصيدك</b>\n\n🟣 شحن (للشراء فقط): {u['topup']} ج\n🟢 أرباح (سحب أو شراء): {u['earnings']} ج\n\nإجمالي: {u['topup']+u['earnings']} ج")
    elif data=="menu_orders":
        u=get_user(uid); txt="📦 مفيش طلبات لسه." if not u["orders"] else "📦 <b>طلباتك:</b>\n"+"\n".join([f"- {o['name']} - {o['price']} ج" for o in u["orders"]]); edit(chat_id, msg_id, txt)
    elif data=="menu_account":
        u=get_user(uid); edit(chat_id, msg_id, f"👤 <b>حسابك</b>\n\n🆔 ID: {uid}\n🟣 شحن: {u['topup']} ج\n🟢 أرباح: {u['earnings']} ج")
    elif data=="menu_topup": edit(chat_id, msg_id, "➕ <b>شحن رصيد</b>\n\nاختار طريقة الدفع:", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"اكتب المبلغ اللي عايز تشحنه بـ {method}:\nمثال: 120", None)
    elif data=="menu_sell": save_state(uid, {"step":"sell_desc"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\nابعت تفاصيل الحساب + السعر.\nمثال: حساب تيك توك 10K - 500 ج", None)
    elif data=="menu_withdraw": save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 <b>سحب أرباح</b>\n\nاكتب المبلغ اللي عايز تسحبه:", None)
    elif data=="admin_sell":
        lst=get_list("hootpay:pending_sell")
        if not lst: edit(chat_id, msg_id, "مفيش بيع معلق."); return
        kb=[]
        for i,x in enumerate(lst): kb.append([{"text":f"✅ قبول {x['desc'][:20]}","callback_data":f"as_ok:{i}"},{"text":"❌ رفض","callback_data":f"as_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
    elif data.startswith("as_ok:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_sell"); x=lst.pop(i); save_list("hootpay:pending_sell", lst)
        prods=get_products(); nid=str(len(prods)+100); prods.append({"id":nid,"name":x["desc"][:30],"cat":"حسابات","price":x.get("price",100),"stock":1,"desc":x["desc"],"emoji":"📦","seller":x["uid"]}); save_products(prods)
        send(x["uid"], "✅ تم قبول حسابك ونزوله في المتجر."); edit(chat_id, msg_id, "✅ تم القبول ونزل في المتجر.")
    elif data.startswith("as_no:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_sell"); x=lst.pop(i); save_list("hootpay:pending_sell", lst); send(x["uid"], "❌ تم رفض حسابك."); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_topup":
        lst=get_list("hootpay:pending_topup")
        if not lst: edit(chat_id, msg_id, "مفيش شحن معلق."); return
        kb=[]
        for i,x in enumerate(lst): kb.append([{"text":f"✅ {x['amount']} ج - {x['uid']}","callback_data":f"at_ok:{i}"},{"text":"❌","callback_data":f"at_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>شحن معلق:</b>", kb)
    elif data.startswith("at_ok:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_topup"); x=lst.pop(i); save_list("hootpay:pending_topup", lst); u=get_user(str(x["uid"])); u["topup"]+=x["amount"]; save_user(u); send(str(x["uid"]), f"✅ تم شحن {x['amount']} ج"); edit(chat_id, msg_id, "✅ تم الشحن.")
    elif data.startswith("at_no:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_topup"); lst.pop(i); save_list("hootpay:pending_topup", lst); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_withdraw":
        lst=get_list("hootpay:pending_withdraw")
        if not lst: edit(chat_id, msg_id, "مفيش سحب معلق."); return
        kb=[]
        for i,x in enumerate(lst): kb.append([{"text":f"✅ {x['amount']} ج - {x['uid']}","callback_data":f"aw_ok:{i}"},{"text":"❌","callback_data":f"aw_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>سحب معلق:</b>", kb)
    elif data.startswith("aw_ok:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_withdraw"); x=lst.pop(i); save_list("hootpay:pending_withdraw", lst); send(str(x["uid"]), f"✅ تم قبول سحب {x['amount']} ج على {x['method']} - {x['number']}"); edit(chat_id, msg_id, "✅ تم القبول - حول الفلوس.")
    elif data.startswith("aw_no:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_withdraw"); x=lst.pop(i); save_list("hootpay:pending_withdraw", lst); u=get_user(str(x["uid"])); u["earnings"]+=x["amount"]; save_user(u); send(str(x["uid"]), "❌ تم رفض السحب ورجعنا الفلوس."); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_add": save_state(uid, {"step":"add_name"}); edit(chat_id, msg_id, "➕ <b>إضافة خدمة</b>\n\nابعت اسم الخدمة:", None)
    elif data=="admin_del":
        prods=get_products(); kb=[]
        for p in prods: kb.append([{"text":f"🗑 {p['name']}","callback_data":f"del:{p['id']}"}])
        edit(chat_id, msg_id, "اختر خدمة للحذف:", kb)
    elif data.startswith("del:"):
        pid=data[4:]; prods=[x for x in get_products() if x["id"]!=pid]; save_products(prods); edit(chat_id, msg_id, "✅ اتحذفت.")
    elif data

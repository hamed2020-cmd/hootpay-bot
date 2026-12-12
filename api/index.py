import os, json, requests, re
from flask import Flask, request, jsonify
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
SUPPORT = "@hamedanany"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"

PRODUCTS = [
    {"id":"1","name":" 【entity-Canva¦canonical_name=Canva】 Pro - سنة","cat":" 【entity-Canva¦canonical_name=Canva】","price":120,"stock":10,"desc":"دعوة معلم - ضمان 90 يوم","emoji":"🎨","seller":None},
    {"id":"2","name":" 【entity-Netflix¦canonical_name=Netflix】 - شهر","cat":" 【entity-Netflix¦canonical_name=Netflix】","price":150,"stock":8,"desc":"بروفايل خاص 4K","emoji":"🎬","seller":None},
    {"id":"3","name":"Shahid VIP - شهر","cat":"Shahid VIP","price":90,"stock":7,"desc":"حساب خاص","emoji":"🎞️","seller":None},
    {"id":"4","name":"YouTube Premium - شهر","cat":"YouTube","price":80,"stock":10,"desc":"بدون اعلانات","emoji":"▶️","seller":None},
    {"id":"5","name":" 【entity-Spotify¦canonical_name=Spotify】 - شهر","cat":" 【entity-Spotify¦canonical_name=Spotify】","price":70,"stock":9,"desc":"حساب خاص","emoji":"🎵","seller":None},
    {"id":"6","name":"TikTok 10K متابع","cat":"TikTok","price":500,"stock":3,"desc":"حساب جاهز","emoji":"🎶","seller":None},
    {"id":"7","name":" 【entity-Instagram¦canonical_name=Instagram】 2FA","cat":" 【entity-Instagram¦canonical_name=Instagram】","price":38.5,"stock":20,"desc":"تفعيل تحقق بخطوتين","emoji":"📸","seller":None},
    {"id":"8","name":"Gmail قديم","cat":"Gmail","price":50,"stock":15,"desc":"جيميل قديم وموثوق","emoji":"📧","seller":None},
    {"id":"9","name":" 【entity-Microsoft¦canonical_name=Microsoft】 365 - سنة","cat":" 【entity-Microsoft¦canonical_name=Microsoft】","price":200,"stock":4,"desc":"أوفيس أصلي","emoji":"📦","seller":None},
    {"id":"10","name":" 【entity-Notion¦canonical_name=Notion】 Plus - شهر","cat":" 【entity-Notion¦canonical_name=Notion】","price":60,"stock":8,"desc":"حساب خاص","emoji":"📝","seller":None},
    {"id":"11","name":" 【entity-Zoom¦canonical_name=Zoom】 Pro - شهر","cat":" 【entity-Zoom¦canonical_name=Zoom】","price":120,"stock":5,"desc":"حساب برو","emoji":"💼","seller":None},
    {"id":"12","name":" 【entity-Udemy¦canonical_name=Udemy】 - كورس","cat":" 【entity-Udemy¦canonical_name=Udemy】","price":100,"stock":10,"desc":"أي كورس تختاره","emoji":"🎓","seller":None},
]
CAT_EMOJI = {" 【entity-Canva¦canonical_name=Canva】":"🎨"," 【entity-Netflix¦canonical_name=Netflix】":"🎬","Shahid VIP":"🎞️","YouTube":"▶️"," 【entity-Spotify¦canonical_name=Spotify】":"🎵","TikTok":"🎶"," 【entity-Instagram¦canonical_name=Instagram】":"📸","Gmail":"📧"," 【entity-Microsoft¦canonical_name=Microsoft】":"📦"," 【entity-Notion¦canonical_name=Notion】":"📝"," 【entity-Zoom¦canonical_name=Zoom】":"💼"," 【entity-Udemy¦canonical_name=Udemy】":"🎓"}
USERS = {}
STATES = {}
PENDING_SELL = []
PENDING_TOPUP = []
PENDING_WITHDRAW = []

def get_user(uid):
    if uid not in USERS:
        USERS[uid] = {"id":uid,"topup":0,"earnings":0,"orders":[]}
    return USERS[uid]

def tg(m,d):
    try: requests.post(f"{API}/{m}", json=d, timeout=10)
    except: pass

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
    cats=[]
    for p in PRODUCTS:
        if p["cat"] not in cats: cats.append(p["cat"])
    kb=[]; row=[]
    for c in cats:
        cnt=len([x for x in PRODUCTS if x["cat"]==c])
        row.append({"text":f"{CAT_EMOJI.get(c,'📦')} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb

def product_card(p):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    return f"━━━━━━━━━━━━━━\n{p['emoji']} <b>{p['name']}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {p['price']} ج\n📦 <b>المخزون:</b> {p['stock']}  |  {status}\n📂 <b>القسم:</b> {p['cat']}\n\n📝 <b>الوصف:</b>\n{p['desc']}\n\n⚠️ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"

@app.route("/", methods=["GET","POST"])
@app.route("/webhook", methods=["GET","POST"])
@app.route("/api/index", methods=["GET","POST"])
def webhook():
    if request.method=="GET":
        return jsonify({"ok":True})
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
            send(chat_id, "👋 أهلاً بيك في <b>Hoot Pay</b>", bottom=True)
            STATES.pop(uid, None)
        elif text.startswith("/admin"):
            if uid==str(ADMIN_ID): admin_panel(chat_id)
            else: send(chat_id, "❌ انت مش أدمن.")
        else: handle_text(uid, chat_id, text)

def admin_panel(chat_id):
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n⏳ بيع معلق: {len(PENDING_SELL)}\n⏳ شحن معلق: {len(PENDING_TOPUP)}\n⏳ سحب معلق: {len(PENDING_WITHDRAW)}", [
        [{"text":f"بيع معلق ({len(PENDING_SELL)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(PENDING_TOPUP)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(PENDING_WITHDRAW)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":"🗑 حذف خدمة","callback_data":"admin_del"}],
    ])

def handle_cb(uid, chat_id, msg_id, data):
    if data=="menu_shop": edit(chat_id, msg_id, "🛒 <b>المتجر - اختر قسم:</b>", cats_kb())
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in PRODUCTS if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {p['name']} - {p['price']} ج","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅️ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {cat}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in PRODUCTS if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅️ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        pid=data[4:]; p=next((x for x in PRODUCTS if x["id"]==pid), None)
        if not p or p["stock"]<=0: edit(chat_id, msg_id, "🔴 المنتج خلص."); return
        u=get_user(uid); total=u["topup"]+u["earnings"]
        if total < p["price"]:
            edit(chat_id, msg_id, f"❌ رصيدك مش كافي.\nرصيدك: {total} ج\nالمطلوب: {p['price']} ج"); return
        need=p["price"]; use_top=min(u["topup"], need); u["topup"]-=use_top; need-=use_top; u["earnings"]-=need
        p["stock"]-=1; u["orders"].append({"name":p["name"],"price":p["price"]})
        edit(chat_id, msg_id, f"✅ تم الشراء بنجاح!\n\n{p['emoji']} {p['name']}\n💰 {p['price']} ج\n\nللاستلام: {SUPPORT}")
    elif data=="menu_topup": edit(chat_id, msg_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; STATES[uid]={"step":"topup_amount","method":method}; edit(chat_id, msg_id, f"اكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell": STATES[uid]={"step":"sell_desc"}; edit(chat_id, msg_id, "💸 ابعت تفاصيل الحساب + السعر.")
    elif data=="menu_withdraw": STATES[uid]={"step":"withdraw_amount"}; edit(chat_id, msg_id, "🏧 اكتب المبلغ اللي عايز تسحبه:")
    elif data=="admin_sell":
        if not PENDING_SELL: edit(chat_id, msg_id, "مفيش بيع معلق."); return
        kb=[]
        for i,x in enumerate(PENDING_SELL): kb.append([{"text":f"✅ قبول {x['desc'][:20]}","callback_data":f"as_ok:{i}"},{"text":"❌ رفض","callback_data":f"as_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
    elif data.startswith("as_ok:"):
        i=int(data[6:]); x=PENDING_SELL.pop(i); PRODUCTS.append({"id":str(len(PRODUCTS)+100),"name":x["desc"][:30],"cat":"TikTok","price":x.get("price",100),"stock":1,"desc":x["desc"],"emoji":"📦","seller":x["uid"]}); send(x["uid"], "✅ تم قبول حسابك."); edit(chat_id, msg_id, "✅ تم القبول.")
    elif data.startswith("as_no:"):
        i=int(data[6:]); x=PENDING_SELL.pop(i); send(x["uid"], "❌ تم رفض حسابك."); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_topup":
        if not PENDING_TOPUP: edit(chat_id, msg_id, "مفيش شحن معلق."); return
        kb=[]
        for i,x in enumerate(PENDING_TOPUP): kb.append([{"text":f"✅ {x['amount']} ج - {x['uid']}","callback_data":f"at_ok:{i}"},{"text":"❌","callback_data":f"at_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>شحن معلق:</b>", kb)
    elif data.startswith("at_ok:"):
        i=int(data[6:]); x=PENDING_TOPUP.pop(i); u=get_user(str(x["uid"])); u["topup"]+=x["amount"]; send(str(x["uid"]), f"✅ تم شحن {x['amount']} ج"); edit(chat_id, msg_id, "✅ تم الشحن.")
    elif data.startswith("at_no:"):
        i=int(data[6:]); PENDING_TOPUP.pop(i); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_withdraw":
        if not PENDING_WITHDRAW: edit(chat_id, msg_id, "مفيش سحب معلق."); return
        kb=[]
        for i,x in enumerate(PENDING_WITHDRAW): kb.append([{"text":f"✅ {x['amount']} ج - {x['uid']}","callback_data":f"aw_ok:{i}"},{"text":"❌","callback_data":f"aw_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>سحب معلق:</b>", kb)
    elif data.startswith("aw_ok:"):
        i=int(data[6:]); x=PENDING_WITHDRAW.pop(i); send(str(x["uid"]), f"✅ تم قبول سحب {x['amount']} ج"); edit(chat_id, msg_id, "✅ تم القبول.")
    elif data.startswith("aw_no:"):
        i=int(data[6:]); x=PENDING_WITHDRAW.pop(i); u=get_user(str(x["uid"])); u["earnings"]+=x["amount"]; send(str(x["uid"]), "❌ تم رفض السحب."); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_add": STATES[uid]={"step":"add_name"}; edit(chat_id, msg_id, "➕ ابعت اسم الخدمة:")
    elif data=="admin_del":
        kb=[]
        for p in PRODUCTS: kb.append([{"text":f"🗑 {p['name']}","callback_data":f"del:{p['id']}"}])
        edit(chat_id, msg_id, "اختر خدمة للحذف:", kb)
    elif data.startswith("del:"):
        pid=data[4:]; PRODUCTS[:] = [x for x in PRODUCTS if x["id"]!=pid]; edit(chat_id, msg_id, "✅ اتحذفت.")

def handle_text(uid, chat_id, text):
    if text in ("🏠 القائمة","القائمة"):
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", cats_kb()); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); send(chat_id, f"💰 <b>رصيدك</b>\n\n🟣 شحن: {u['topup']} ج\n🟢 أرباح: {u['earnings']} ج"); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid); txt="📦 مفيش طلبات." if not u["orders"] else "📦 <b>طلباتك:</b>\n"+"\n".join([f"- {o['name']} - {o['price']} ج" for o in u["orders"]]); send(chat_id, txt); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); send(chat_id, f"👤 <b>حسابك</b>\n🆔 {uid}\n🟣 {u['topup']} ج\n🟢 {u['earnings']} ج"); return
    if text in ("💸 بيع","بيع"): STATES[uid]={"step":"sell_desc"}; send(chat_id, "💸 ابعت تفاصيل الحساب + السعر:"); return
    if text in ("➕ شحن","شحن"): send(chat_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"): STATES[uid]={"step":"withdraw_amount"}; send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=STATES.get(uid, {}); step=st.get("step")
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="topup_amount":
        try: amt=float(text)
        except: send(chat_id, "اكتب رقم صحيح"); return
        st["amount"]=amt; st["step"]="topup_proof"; send(chat_id, f"حول {amt} ج على {st['method']}، وبعدين ابعت رقم العملية:")
    elif step=="topup_proof":
        PENDING_TOPUP.append({"uid":uid,"amount":st["amount"],"method":st["method"],"proof":text}); STATES.pop(uid, None); send(chat_id, "⏳ اتبعت للأدمن."); send(ADMIN_ID, f"💰 شحن جديد\nمن: {uid}\nالمبلغ: {st['amount']} ج\nالطريقة: {st['method']}\nإثبات: {text}")
    elif step=="sell_desc":
        m=re.findall(r"\d+", text); price=int(m[-1]) if m else 100
        PENDING_SELL.append({"uid":uid,"desc":text,"price":price}); STATES.pop(uid, None); send(chat_id, "⏳ اتبعت للمراجعة."); send(ADMIN_ID, f"💸 بيع جديد\nمن: {uid}\n{text}\nالسعر: {price} ج")
    elif step=="withdraw_amount":
        try: amt=float(text)
        except: send(chat_id, "اكتب رقم"); return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك {u['earnings']} ج بس."); return
        u["earnings"]-=amt; st["amount"]=amt; st["step"]="withdraw_method"; send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method": st["method"]=text; st["step"]="withdraw_number"; send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        PENDING_WITHDRAW.append({"uid":uid,"amount":st["amount"],"method":st["method"],"number":text}); STATES.pop(uid, None); send(chat_id, "⏳ اتبعت للأدمن."); send(ADMIN_ID, f"🏧 سحب\nمن: {uid}\nالمبلغ: {st['amount']} ج\nالطريقة: {st['method']}\nالرقم: {text}")
    elif step=="add_name": st["name"]=text; st["step"]="add_price"; send(chat_id, "ابعت السعر:")
    elif step=="add_price":
        try: st["price"]=float(text)
        except: send(chat_id, "اكتب رقم"); return
        st["step"]="add_stock"; send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        try: st["stock"]=int(text)
        except: send(chat_id, "اكتب رقم"); return
        st["step"]="add_desc"; send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        PRODUCTS.append({"id":str(len(PRODUCTS)+1000),"name":st["name"],"cat":"Canva","price":st["price"],"stock":st["stock"],"desc":text,"emoji":"📦","seller":None}); STATES.pop(uid, None); send(chat_id, f"✅ اتحفظت: {st['name']} - {st['price']} ج")

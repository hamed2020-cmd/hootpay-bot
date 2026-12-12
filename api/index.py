import os, json, requests, re
from flask import Flask, request, jsonify
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
SUPPORT = "@hamedanany"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"

MEM = {}
try:
    from upstash_redis import Redis
    redis = Redis(url=UPSTASH_URL, token=UPSTASH_TOKEN) if UPSTASH_URL and UPSTASH_TOKEN else None
except:
    redis = None

def db_get(k, d=None):
    if redis:
        try:
            v = redis.get(k)
            if v is None: return d
            if isinstance(v, bytes): v = v.decode()
            if isinstance(v, str):
                try: return json.loads(v)
                except: return v
            return v
        except: return MEM.get(k, d)
    return MEM.get(k, d)
def db_set(k, v):
    MEM[k] = v
    if redis:
        try: redis.set(k, json.dumps(v, ensure_ascii=False))
        except: pass

DEFAULT_PRODUCTS = [
    {"id":"1","name":" 【entity-Canva¦canonical_name=Canva】 Pro - سنة","cat":" 【entity-Canva¦canonical_name=Canva】","price":120,"stock":10,"desc":"دعوة معلم - ضمان 90 يوم","emoji":"🎨","seller":None},
    {"id":"2","name":" 【entity-Netflix¦canonical_name=Netflix】 - شهر","cat":" 【entity-Netflix¦canonical_name=Netflix】","price":150,"stock":8,"desc":"بروفايل خاص 4K","emoji":"🎬","seller":None},
    {"id":"3","name":"Shahid VIP - شهر","cat":"Shahid VIP","price":90,"stock":7,"desc":"حساب خاص","emoji":"🎞️","seller":None},
    {"id":"4","name":"YouTube Premium - شهر","cat":"YouTube","price":80,"stock":10,"desc":"بدون اعلانات","emoji":"▶️","seller":None},
    {"id":"5","name":" 【entity-Spotify¦canonical_name=Spotify】 - شهر","cat":" 【entity-Spotify¦canonical_name=Spotify】","price":70,"stock":9,"desc":"حساب خاص","emoji":"🎵","seller":None},
    {"id":"6","name":"TikTok 10K متابع","cat":"TikTok","price":500,"stock":3,"desc":"حساب جاهز","emoji":"🎶","seller":None},
    {"id":"7","name":" Instagram 2FA","cat":" Instagram","price":38.5,"stock":20,"desc":"تفعيل تحقق بخطوتين","emoji":"📸","seller":None},
    {"id":"8","name":"Gmail قديم","cat":"Gmail","price":50,"stock":15,"desc":"جيميل قديم وموثوق","emoji":"📧","seller":None},
    {"id":"9","name":" 【entity-Microsoft¦canonical_name=Microsoft】 365 - سنة","cat":" 【entity-Microsoft¦canonical_name=Microsoft】","price":200,"stock":4,"desc":"أوفيس أصلي","emoji":"📦","seller":None},
    {"id":"10","name":" 【entity-Notion¦canonical_name=Notion】 Plus - شهر","cat":" 【entity-Notion¦canonical_name=Notion】","price":60,"stock":8,"desc":"حساب خاص","emoji":"📝","seller":None},
    {"id":"11","name":" 【entity-Zoom¦canonical_name=Zoom】 Pro - شهر","cat":" 【entity-Zoom¦canonical_name=Zoom】","price":120,"stock":5,"desc":"حساب برو","emoji":"💼","seller":None},
    {"id":"12","name":" 【entity-Udemy¦canonical_name=Udemy】 - كورس","cat":" 【entity-Udemy¦canonical_name=Udemy】","price":100,"stock":10,"desc":"أي كورس تختاره","emoji":"🎓","seller":None},
]
CAT_EMOJI = {" 【entity-Canva¦canonical_name=Canva】":"🎨"," 【entity-Netflix¦canonical_name=Netflix】":"🎬","Shahid VIP":"🎞️","YouTube":"▶️"," 【entity-Spotify¦canonical_name=Spotify】":"🎵","TikTok":"🎶"," Instagram":"📸","Gmail":"📧"," 【entity-Microsoft¦canonical_name=Microsoft】":"📦"," 【entity-Notion¦canonical_name=Notion】":"📝"," 【entity-Zoom¦canonical_name=Zoom】":"💼"," 【entity-Udemy¦canonical_name=Udemy】":"🎓","ChatGPT":"🤖","Facebook":"👥"}

# ===== صور الأقسام - صورة فوق واسم تحتها =====
CAT_PHOTO = {
    "Canva": "https://logo.clearbit.com/canva.com",
    "Netflix": "https://logo.clearbit.com/netflix.com",
    "Shahid VIP": "https://logo.clearbit.com/shahid.mbc.net",
    "YouTube": "https://logo.clearbit.com/youtube.com",
    "Spotify": "https://logo.clearbit.com/spotify.com",
    "TikTok": "https://logo.clearbit.com/tiktok.com",
    "Instagram": "https://logo.clearbit.com/instagram.com",
    "Gmail": "https://logo.clearbit.com/gmail.com",
    "Microsoft": "https://logo.clearbit.com/microsoft.com",
    "【entity-Notion¦canonical_name=Notion】": "https://logo.clearbit.com/notion.so",
    "【entity-Zoom¦canonical_name=Zoom】": "https://logo.clearbit.com/zoom.us",
    "【entity-Udemy¦canonical_name=Udemy】": "https://logo.clearbit.com/udemy.com",
    "ChatGPT": "https://logo.clearbit.com/openai.com",
    "Facebook": "https://logo.clearbit.com/facebook.com",
}

def get_products():
    p = db_get("hootpay:products", None)
    if p is None:
        db_set("hootpay:products", DEFAULT_PRODUCTS)
        return DEFAULT_PRODUCTS
    for x in p:
        if isinstance(x.get("cat"), str): x["cat"] = x["cat"].strip()
        if isinstance(x.get("name"), str): x["name"] = x["name"].strip()
    return p
def save_products(p): db_set("hootpay:products", p)
def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not u:
        u = {"id":uid,"topup":0,"earnings":0,"orders":[]}
        db_set(f"hootpay:user:{uid}", u)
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

BOTTOM_KB = {"keyboard":[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"},{"text":"📋 طلباتي"}],[{"text":"👤 حسابي"},{"text":"💸 بيع"},{"text":"➕ شحن"}],[{"text":"🏧 سحب"},{"text":"🆘 الدعم"}]],"resize_keyboard":True,"is_persistent":True}

def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    if bottom: d["reply_markup"]=BOTTOM_KB
    tg("sendMessage", d)

def send_photo(chat_id, photo_url, caption, kb=None):
    d={"chat_id":chat_id,"photo":photo_url,"caption":caption,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("sendPhoto", d)

def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("editMessageText", d)

def seller_label(p):
    if not p.get("seller"): return "👑 أدمن"
    return f"👤 مستخدم: {p.get('seller')}"

def cats_kb():
    prods=get_products(); cats=[]
    for p in prods:
        if p["cat"] not in cats: cats.append(p["cat"])
    kb=[]; row=[]
    for c in cats:
        cnt=len([x for x in prods if x["cat"]==c])
        row.append({"text":f"{CAT_EMOJI.get(c,'📦')} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb

# ===== الشبكة الجديدة: صورة + اسم تحتها =====
def send_categories_grid(chat_id):
    prods=get_products(); cats=[]
    for p in prods:
        if p["cat"] not in cats: cats.append(p["cat"])
    send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>\n\nدوس على أي صورة عشان تفتح القسم بتاعها 👇")
    for c in cats:
        cnt=len([x for x in prods if x["cat"]==c])
        photo=CAT_PHOTO.get(c, "")
        caption=f"<b>{CAT_EMOJI.get(c,'📦')} {c}</b>\n📦 {cnt} منتج\n\nدوس تحت عشان تفتح القسم 👇"
        kb=[[{"text":f"فتح {c} ({cnt}) 👈","callback_data":f"cat:{c}"}]]
        if photo:
            send_photo(chat_id, photo, caption, kb)
        else:
            send(chat_id, caption, kb)

def send_products_in_cat(chat_id, cat):
    prods=[x for x in get_products() if x["cat"]==cat]
    if not prods:
        send(chat_id, "مفيش منتجات في القسم ده."); return
    send(chat_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {cat}</b> - {len(prods)} حساب 👇")
    photo=CAT_PHOTO.get(cat, "")
    for p in prods:
        st="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
        caption=f"{p['emoji']} <b>{p['name']}</b>\n\n💰 السعر: {p['price']} ج\n📦 المخزون: {p['stock']} | {st}\n📝 {p['desc']}"
        kb=[[{"text":"🛒 شراء الآن","callback_data":f"buy:{p['id']}"}],[{"text":"⬅️ رجوع للأقسام","callback_data":"menu_shop"}]]
        if photo:
            send_photo(chat_id, photo, caption, kb)
        else:
            send(chat_id, caption, kb)

def product_card(p, show_admin=False):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID:</b> {p['id']}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    return f"━━━━━━━━━━━━━━\n{p['emoji']} <b>{p['name']}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {p['price']} ج\n📦 <b>المخزون:</b> {p['stock']}  |  {status}\n📂 <b>القسم:</b> {p['cat']}{admin_info}\n\n📝 <b>الوصف:</b>\n{p['desc']}"

@app.route("/", methods=["GET","POST"])
@app.route("/webhook", methods=["GET","POST"])
@app.route("/api/index", methods=["GET","POST"])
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
            send(chat_id, "👋 أهلاً بيك في <b>Hoot Pay</b>", bottom=True); clear_state(uid)
        elif text.startswith("/admin"):
            if uid==str(ADMIN_ID): admin_panel(chat_id)
            else: send(chat_id, "❌ انت مش أدمن.")
        else: handle_text(uid, chat_id, text)

def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw")
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}", [
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
    ])

def handle_cb(uid, chat_id, msg_id, data):
    if data=="admin_manage":
        prods=get_products(); cats=[]
        for p in prods:
            if p["cat"] not in cats: cats.append(p["cat"])
        kb=[]; row=[]
        for c in cats:
            cnt=len([x for x in prods if x["cat"]==c])
            row.append({"text":f"{CAT_EMOJI.get(c,'📦')} {c} ({cnt})","callback_data":f"mcat:{c}"})
            if len(row)==2: kb.append(row); row=[]
        if row: kb.append(row)
        kb.append([{"text":"⬅️ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id, msg_id, "🛠 <b>إدارة المنتجات - اختر القسم:</b>", kb)
    elif data.startswith("mcat:"):
        cat=data[5:]; prods=[x for x in get_products() if x["cat"]==cat]; kb=[]
        for p in prods:
            kb.append([{"text":f"{p['emoji']} {p['name']} - {p['price']} ج | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
        kb.append([{"text":"⬅️ الأقسام","callback_data":"admin_manage"}])
        edit(chat_id, msg_id, f"📂 <b>{cat}</b> - {len(prods)} منتج", kb)
    elif data.startswith("mprod:"):
        pid=data[6:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: edit(chat_id, msg_id, "المنتج مش موجود."); return
        edit(chat_id, msg_id, product_card(p, show_admin=True), [
            [{"text":"🗑 حذف","callback_data":f"mdel:{pid}"}],
            [{"text":"💰 تعديل السعر","callback_data":f"medit_price:{pid}"},{"text":"📦 تعديل المخزون","callback_data":f"medit_stock:{pid}"}],
            [{"text":"✏️ تعديل الاسم","callback_data":f"medit_name:{pid}"},{"text":"📝 تعديل الوصف","callback_data":f"medit_desc:{pid}"}],
            [{"text":"⬅️ رجوع","callback_data":f"mcat:{p['cat']}"}],
        ])
    elif data.startswith("mdel:"):
        pid=data[5:]; prods=[x for x in get_products() if x["id"]!=pid]; save_products(prods); edit(chat_id, msg_id, "✅ اتحذف واتحفظ.")
    elif data.startswith("medit_price:"):
        pid=data[12:]; save_state(uid, {"step":"edit_price","pid":pid}); edit(chat_id, msg_id, "ابعت السعر الجديد:")
    elif data.startswith("medit_stock:"):
        pid=data[12:]; save_state(uid, {"step":"edit_stock","pid":pid}); edit(chat_id, msg_id, "ابعت المخزون الجديد:")
    elif data.startswith("medit_name:"):
        pid=data[11:]; save_state(uid, {"step":"edit_name","pid":pid}); edit(chat_id, msg_id, "ابعت الاسم الجديد:")
    elif data.startswith("medit_desc:"):
        pid=data[11:]; save_state(uid, {"step":"edit_desc","pid":pid}); edit(chat_id, msg_id, "ابعت الوصف الجديد:")
    elif data=="admin_search":
        save_state(uid, {"step":"search_user"}); edit(chat_id, msg_id, "🔍 ابعت ID المستخدم:")
    elif data=="admin_back": admin_panel(chat_id)
    elif data=="menu_shop":
        # القائمة الجديدة بالصور
        send_categories_grid(chat_id)
    elif data.startswith("cat:"):
        cat=data[4:]
        send_products_in_cat(chat_id, cat)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅️ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        pid=data[4:]; prods=get_products(); p=next((x for x in prods if x["id"]==pid), None)
        if not p or p["stock"]<=0: edit(chat_id, msg_id, "🔴 المنتج خلص."); return
        u=get_user(uid); total=u["topup"]+u["earnings"]
        if total < p["price"]:
            edit(chat_id, msg_id, f"❌ رصيدك مش كافي.\nرصيدك: {total} ج\nالمطلوب: {p['price']} ج"); return
        need=p["price"]; use_top=min(u["topup"], need); u["topup"]-=use_top; need-=use_top; u["earnings"]-=need
        p["stock"]-=1; save_products(prods); u["orders"].append({"name":p["name"],"price":p["price"]}); save_user(u)
        if p.get("seller"):
            s=get_user(str(p["seller"])); s["earnings"]+=p["price"]; save_user(s); send(str(p["seller"]), f"💰 تم بيع منتجك: {p['name']} - {p['price']} ج")
        edit(chat_id, msg_id, f"✅ تم الشراء بنجاح!\n\n{p['emoji']} {p['name']}\n💰 {p['price']} ج\n\nللاستلام: {SUPPORT}")
        if str(uid)!=str(ADMIN_ID): send(ADMIN_ID, f"🛒 طلب جديد\nمن: {uid}\nمنتج: {p['name']} - {p['price']} ج")
    elif data=="menu_topup": edit(chat_id, msg_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"اكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - المنصة؟</b>")
    elif data=="menu_withdraw": save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 اكتب المبلغ اللي عايز تسحبه:")
    elif data=="admin_sell":
        lst=get_list("hootpay:pending_sell")
        if not lst: edit(chat_id, msg_id, "مفيش بيع معلق."); return
        kb=[]
        for i,x in enumerate(lst): kb.append([{"text":f"✅ قبول {x.get('platform','')} - {x.get('price','')} ج","callback_data":f"as_ok:{i}"},{"text":"❌ رفض","callback_data":f"as_no:{i}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
        for i,x in enumerate(lst):
            send(ADMIN_ID, f"📦 <b>طلب بيع #{i}</b>\n\n🖥 <b>المنصة:</b> {x.get('platform','')}\n👤 <b>اليوزر:</b> {x.get('username','')}\n🔑 <b>الباسورد:</b> {x.get('password','')}\n📧 <b>الريكفري:</b> {x.get('recovery','')}\n💰 <b>السعر:</b> {x.get('price','')} ج\n📝 <b>الوصف:</b> {x.get('desc','')}\n🆔 <b>من:</b> {x.get('uid','')}")
    elif data.startswith("as_ok:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_sell")
        if i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst.pop(i); save_list("hootpay:pending_sell", lst)
        prods=get_products(); nid=str(len(prods)+1000); cat=x.get("platform","TikTok").strip()
        prods.append({"id":nid,"name":f"{cat} - {x.get('desc','حساب')[:25]}","cat":cat,"price":float(x.get("price",100)),"stock":1,"desc":x.get("desc",""),"emoji":CAT_EMOJI.get(cat,"📦"),"seller":x["uid"]}); save_products(prods)
        send(x["uid"], "✅ تم قبول حسابك ونزوله في المتجر."); edit(chat_id, msg_id, "✅ تم القبول.")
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
        i=int(data[6:]); lst=get_list("hootpay:pending_withdraw"); x=lst.pop(i); save_list("hootpay:pending_withdraw", lst); send(str(x["uid"]), f"✅ تم قبول سحب {x['amount']} ج على {x['method']} - {x['number']}"); edit(chat_id, msg_id, "✅ تم القبول.")
    elif data.startswith("aw_no:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_withdraw"); x=lst.pop(i); save_list("hootpay:pending_withdraw", lst); u=get_user(str(x["uid"])); u["earnings"]+=x["amount"]; save_user(u); send(str(x["uid"]), "❌ تم رفض السحب."); edit(chat_id, msg_id, "❌ تم الرفض.")
    elif data=="admin_add": save_state(uid, {"step":"add_name"}); edit(chat_id, msg_id, "➕ ابعت اسم الخدمة:")
    elif data=="admin_del":
        prods=get_products(); kb=[]
        for p in prods: kb.append([{"text":f"🗑 {p['name']}","callback_data":f"del:{p['id']}"}])
        edit(chat_id, msg_id, "اختر خدمة للحذف:", kb)
    elif data.startswith("del:"):
        pid=data[4:]; prods=[x for x in get_products() if x["id"]!=pid]; save_products(prods); edit(chat_id, msg_id, "✅ اتحذفت.")

def handle_text(uid, chat_id, text):
    if text in ("🏠 القائمة","القائمة"):
        send_categories_grid(chat_id); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); send(chat_id, f"💰 <b>رصيدك</b>\n\n🟣 شحن: {u['topup']} ج\n🟢 أرباح: {u['earnings']} ج"); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid); txt="📦 مفيش طلبات." if not u["orders"] else "📦 <b>طلباتك:</b>\n"+"\n".join([f"- {o['name']} - {o['price']} ج" for o in u["orders"]]); send(chat_id, txt); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); send(chat_id, f"👤 <b>حسابك</b>\n🆔 {uid}\n🟣 {u['topup']} ج\n🟢 {u['earnings']} ج"); return
    if text in ("💸 بيع","بيع"):
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - المنصة؟</b>"); return
    if text in ("➕ شحن","شحن"): send(chat_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"): save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step in ("edit_price","edit_stock","edit_name","edit_desc"):
        pid=st.get("pid"); prods=get_products(); p=next((x for x in prods if x["id"]==pid), None)
        if not p: send(chat_id, "المنتج مش موجود."); clear_state(uid); return
        if step=="edit_price":
            try: p["price"]=float(text)
            except: send(chat_id, "اكتب رقم"); return
        elif step=="edit_stock":
            try: p["stock"]=int(text)
            except: send(chat_id, "اكتب رقم"); return
        elif step=="edit_name": p["name"]=text.strip()
        elif step=="edit_desc": p["desc"]=text.strip()
        save_products(prods); clear_state(uid); send(chat_id, f"✅ اتعدل: {p['name']}"); return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]; clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {target}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏️ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="topup_amount":
        try: amt=float(text)
        except: send(chat_id, "اكتب رقم"); return
        st["amount"]=amt; st["step"]="topup_proof"; save_state(uid, st); send(chat_id, f"حول {amt} ج على {st['method']}، وبعدين ابعت رقم العملية:")
    elif step=="topup_proof":
        lst=get_list("hootpay:pending_topup"); lst.append({"uid":uid,"amount":st["amount"],"method":st["method"],"proof":text}); save_list("hootpay:pending_topup", lst); clear_state(uid); send(chat_id, "⏳ اتبعت للأدمن."); send(ADMIN_ID, f"💰 شحن جديد\nمن: {uid}\nالمبلغ: {st['amount']} ج\nالطريقة: {st['method']}\nإثبات: {text}")
    elif step=="sell_platform":
        st["platform"]=text.strip(); st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
    elif step=="sell_username":
        st["username"]=text.strip(); st["step"]="sell_password"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>3/6 - الباسورد؟</b>")
    elif step=="sell_password":
        st["password"]=text.strip(); st["step"]="sell_recovery"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>4/6 - إيميل الريكفري أو 2FA؟</b>\nلو مفيش اكتب: مفيش")
    elif step=="sell_recovery":
        st["recovery"]=text.strip(); st["step"]="sell_price"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>5/6 - السعر؟</b>")
    elif step=="sell_price":
        try: price=float(text.strip())
        except: send(chat_id, "اكتب رقم"); return
        st["price"]=price; st["step"]="sell_desc"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>6/6 - وصف الحساب؟</b>")
    elif step=="sell_desc":
        st["desc"]=text.strip(); lst=get_list("hootpay:pending_sell"); lst.append({"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"desc":st.get("desc","")}); save_list("hootpay:pending_sell", lst); clear_state(uid); send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>"); send(ADMIN_ID, f"💸 <b>بيع جديد</b>\n\n🖥 <b>المنصة:</b> {st.get('platform','')}\n👤 <b>اليوزر:</b> {st.get('username','')}\n🔑 <b>الباسورد:</b> {st.get('password','')}\n📧 <b>الريكفري:</b> {st.get('recovery','')}\n💰 <b>السعر:</b> {st.get('price','')} ج\n📝 <b>الوصف:</b> {st.get('desc','')}\n🆔 <b>من:</b> {uid}")
    elif step=="withdraw_amount":
        try: amt=float(text)
        except: send(chat_id, "اكتب رقم"); return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك {u['earnings']} ج بس."); return
        u["earnings"]-=amt; save_user(u); st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method": st["method"]=text; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        lst=get_list("hootpay:pending_withdraw"); lst.append({"uid":uid,"amount":st["amount"],"method":st["method"],"number":text}); save_list("hootpay:pending_withdraw", lst); clear_state(uid); send(chat_id, "⏳ اتبعت للأدمن."); send(ADMIN_ID, f"🏧 سحب\nمن: {uid}\nالمبلغ: {st['amount']} ج\nالطريقة: {st['method']}\nالرقم: {text}")
    elif step=="add_name": st["name"]=text.strip(); st["step"]="add_cat"; save_state(uid, st); send(chat_id, "ابعت القسم:\nCanva / Netflix / TikTok / Instagram / Gmail / ...")
    elif step=="add_cat":
        st["cat"]=text.strip(); st["step"]="add_price"; save_state(uid, st); send(chat_id, "ابعت السعر:")
    elif step=="add_price":
        try: st["price"]=float(text)
        except: send(chat_id, "اكتب رقم"); return
        st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        try: st["stock"]=int(text)
        except: send(chat_id, "اكتب رقم"); return
        st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        prods=get_products(); nid=str(len(prods)+1000); cat=st.get("cat","【entity-Canva¦canonical_name=Canva】")
        prods.append({"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"stock":st["stock"],"desc":text,"emoji":CAT_EMOJI.get(cat,"📦"),"seller":None}); save_products(prods); clear_state(uid); send(chat_id, f"✅ اتحفظت: {st['name']} - {st['price']} ج في قسم {cat}")

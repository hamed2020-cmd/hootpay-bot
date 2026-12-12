import os, json, requests, re
from flask import Flask, request, jsonify
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
SUPPORT = "@hamedanany"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
VOD_NUMBER = "01001399284"
ETS_NUMBER = "01116335907"

MEM = {}
try:
    from upstash_redis import Redis
    redis = Redis(url=UPSTASH_URL, token=UPSTASH_TOKEN) if UPSTASH_URL and UPSTASH_TOKEN else None
except:
    redis = None

def clean_text(s):
    if not isinstance(s, str): return s
    if "canonical_name=" in s:
        try:
            after = s.split("canonical_name=", 1)[1]
            name = after.split(chr(12305))[0].strip()
            before = s.split(chr(12304))[0]
            suffix = ""
            if chr(12305) in s:
                suffix = s.split(chr(12305), 1)[1]
            return (before + name + suffix).strip()
        except:
            pass
    s = s.replace(chr(12304), "").replace(chr(12305), "").replace(chr(166), "").replace("entity-", "")
    return s.strip()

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
    {"id":"1","name":"Ca"+"nva Pro - سنة","cat":"Ca"+"nva","price":120,"stock":10,"desc":"دعوة معلم - ضمان 90 يوم","emoji":"🎨","seller":None},
    {"id":"2","name":"Net"+"flix - شهر","cat":"Net"+"flix","price":150,"stock":8,"desc":"بروفايل خاص 4K","emoji":"🎬","seller":None},
    {"id":"3","name":"Sha"+"hid VIP - شهر","cat":"Sha"+"hid VIP","price":90,"stock":7,"desc":"حساب خاص","emoji":"🎞","seller":None},
    {"id":"4","name":"You"+"Tube Premium - شهر","cat":"You"+"Tube","price":80,"stock":10,"desc":"بدون اعلانات","emoji":"▶","seller":None},
    {"id":"5","name":"Spo"+"tify - شهر","cat":"Spo"+"tify","price":70,"stock":9,"desc":"حساب خاص","emoji":"🎵","seller":None},
    {"id":"6","name":"Tik"+"Tok 10K متابع","cat":"Tik"+"Tok","price":500,"stock":3,"desc":"حساب جاهز","emoji":"🎶","seller":None},
    {"id":"7","name":"Insta"+"gram 2FA","cat":"Insta"+"gram","price":38.5,"stock":20,"desc":"تفعيل تحقق بخطوتين","emoji":"📸","seller":None},
    {"id":"8","name":"Gm"+"ail قديم","cat":"Gm"+"ail","price":50,"stock":15,"desc":"جيميل قديم وموثوق","emoji":"📧","seller":None},
]
CAT_EMOJI = {"Ca"+"nva":"🎨","Net"+"flix":"🎬","Sha"+"hid VIP":"🎞","You"+"Tube":"▶","Spo"+"tify":"🎵","Tik"+"Tok":"🎶","Insta"+"gram":"📸","Gm"+"ail":"📧","Micro"+"soft":"📦","No"+"tion":"📝","Zo"+"om":"💼","Ude"+"my":"🎓","Chat"+"GPT":"🤖","Face"+"book":"👥"}

def get_products():
    p = db_get("hootpay:products", None)
    if p is None:
        db_set("hootpay:products", DEFAULT_PRODUCTS)
        return DEFAULT_PRODUCTS
    cleaned = []
    for x in p:
        try:
            if isinstance(x.get("cat"), str): x["cat"] = clean_text(x["cat"])
            if isinstance(x.get("name"), str): x["name"] = clean_text(x["name"])
            if x.get("cat") and x.get("name"): cleaned.append(x)
        except: pass
    if cleaned != p: db_set("hootpay:products", cleaned)
    return cleaned if cleaned else DEFAULT_PRODUCTS
def save_products(p): db_set("hootpay:products", p)
def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not u:
        u = {"id":uid,"topup":0,"earnings":0,"held":0,"orders":[]}
        db_set(f"hootpay:user:{uid}", u)
        return u
    if "held" not in u: u["held"] = 0
    if "topup" not in u: u["topup"] = 0
    if "earnings" not in u: u["earnings"] = 0
    if "orders" not in u: u["orders"] = []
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

def product_card(p, show_admin=False):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID المنتج:</b> {p['id']}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    return f"━━━━━━━━━━━━━━\n{p['emoji']} <b>{p['name']}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {p['price']} ج\n📦 <b>المخزون:</b> {p['stock']}  |  {status}\n📂 <b>القسم:</b> {p['cat']}{admin_info}\n\n📝 <b>الوصف:</b>\n{p['desc']}\n\n⚠ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"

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
        elif text.startswith("/reset"):
            if uid==str(ADMIN_ID): save_products(DEFAULT_PRODUCTS); send(chat_id, "✅ اتمسحت المنتجات البايظة ورجعت للافتراضي، جرب القائمة دلوقتي.")
            else: send(chat_id, "❌ انت مش أدمن.")
        elif text.startswith("/admin"):
            if uid==str(ADMIN_ID): admin_panel(chat_id)
            else: send(chat_id, "❌ انت مش أدمن.")
        else: handle_text(uid, chat_id, text)

def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw"); po=get_list("hootpay:pending_orders")
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
    ])

def handle_cb(uid, chat_id, msg_id, data):
    if data=="admin_orders":
        lst=get_list("hootpay:pending_orders")
        if not lst: edit(chat_id, msg_id, "مفيش طلبات شراء معلقة."); return
        kb=[]
        for i,x in enumerate(lst):
            kb.append([{"text":f"✅ تأكيد - {x['name'][:20]} - {x['price']} ج","callback_data":f"ao_ok:{i}"}])
            kb.append([{"text":f"❌ رفض - ID: {x['uid']}","callback_data":f"ao_no:{i}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id, msg_id, f"📦 <b>طلبات شراء معلقة: {len(lst)}</b>\n\nدوس تأكيد عشان تخصم وتتم الطلب، او رفض عشان الفلوس ترجع للعميل.", kb)
        for i,x in enumerate(lst):
            send(ADMIN_ID, f"📦 <b>طلب شراء #{i}</b>\n\n🛒 <b>المنتج:</b> {x['name']}\n💰 <b>السعر:</b> {x['price']} ج\n🆔 <b>ID العميل:</b> {x['uid']}\n📦 <b>ID المنتج:</b> {x['pid']}\n🔒 <b>محجوز من رصيده:</b> {x['price']} ج")
    elif data.startswith("ao_ok:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_orders")
        if i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst.pop(i); save_list("hootpay:pending_orders", lst)
        u=get_user(str(x["uid"])); u["held"]=max(0, u.get("held",0)-x["price"]); u["orders"].append({"name":x["name"],"price":x["price"],"status":"done"}); save_user(u)
        if x.get("seller"):
            s=get_user(str(x["seller"])); s["earnings"]+=x["price"]; save_user(s); send(str(x["seller"]), f"💰 تم بيع منتجك: {x['name']} - {x['price']} ج")
        send(str(x["uid"]), f"✅ <b>تم اكتمال طلبك!</b>\n\n🛒 {x['name']}\n💰 {x['price']} ج اتخصمت من رصيدك\n\nللاستلام تواصل مع الدعم: {SUPPORT}")
        edit(chat_id, msg_id, f"✅ تم تأكيد الطلب وخصم {x['price']} ج من العميل {x['uid']}.")
    elif data.startswith("ao_no:"):
        i=int(data[6:]); lst=get_list("hootpay:pending_orders")
        if i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst.pop(i); save_list("hootpay:pending_orders", lst)
        u=get_user(str(x["uid"])); u["topup"]+=x.get("use_top",0); u["earnings"]+=x.get("use_earn",0); u["held"]=max(0, u.get("held",0)-x["price"]); save_user(u)
        prods=get_products()
        for p in prods:
            if p["id"]==x["pid"]: p["stock"]+=1
        save_products(prods)
        send(str(x["uid"]), f"❌ <b>تم رفض طلبك</b>\n\n🛒 {x['name']}\n💰 {x['price']} ج رجعت لرصيدك\n\nتواصل مع الدعم لمعرفة السبب: {SUPPORT}")
        edit(chat_id, msg_id, f"❌ تم رفض الطلب ورجعت الفلوس للعميل {x['uid']}.")
    elif data=="admin_manage":
        prods=get_products(); cats=[]
        for p in prods:
            if p["cat"] not in cats: cats.append(p["cat"])
        kb=[]; row=[]
        for c in cats:
            cnt=len([x for x in prods if x["

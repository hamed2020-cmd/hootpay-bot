import os, json, requests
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
    {"id":"1","name":"【entity-Canva¦canonical_name=Canva】 Pro - سنة","cat":"【entity-Canva¦canonical_name=Canva】","price":120,"stock":10,"desc":"دعوة معلم - ضمان 90 يوم","emoji":"🎨","seller":None},
    {"id":"2","name":"【entity-Netflix¦canonical_name=Netflix】 - شهر","cat":"【entity-Netflix¦canonical_name=Netflix】","price":150,"stock":8,"desc":"بروفايل خاص 4K","emoji":"🎬","seller":None},
    {"id":"3","name":"Shahid VIP - شهر","cat":"Shahid VIP","price":90,"stock":7,"desc":"حساب خاص","emoji":"🎞️","seller":None},
    {"id":"4","name":"YouTube Premium - شهر","cat":"YouTube","price":80,"stock":10,"desc":"بدون اعلانات","emoji":"▶️","seller":None},
    {"id":"5","name":"【entity-Spotify¦canonical_name=Spotify】 - شهر","cat":"【entity-Spotify¦canonical_name=Spotify】","price":70,"stock":9,"desc":"حساب خاص","emoji":"🎵","seller":None},
    {"id":"6","name":"TikTok 10K متابع","cat":"TikTok","price":500,"stock":3,"desc":"حساب جاهز","emoji":"🎶","seller":None},
    {"id":"7","name":"【entity-Instagram¦canonical_name=Instagram】 2FA","cat":"【entity-Instagram¦canonical_name=Instagram】","price":38.5,"stock":20,"desc":"تفعيل تحقق بخطوتين","emoji":"📸","seller":None},
    {"id":"8","name":"Gmail قديم","cat":"Gmail","price":50,"stock":15,"desc":"جيميل قديم وموثوق","emoji":"📧","seller":None},
]
CAT_EMOJI = {"【entity-Canva¦canonical_name=Canva】":"🎨","【entity-Netflix¦canonical_name=Netflix】":"🎬","Shahid VIP":"🎞️","YouTube":"▶️","【entity-Spotify¦canonical_name=Spotify】":"🎵","TikTok":"🎶","【entity-Instagram¦canonical_name=Instagram】":"📸","Gmail":"📧","【entity-Microsoft¦canonical_name=Microsoft】":"📦","【entity-Notion¦canonical_name=Notion】":"📝","【entity-Zoom¦canonical_name=Zoom】":"💼","【entity-Udemy¦canonical_name=Udemy】":"🎓"}

def get_products():
    p = db_get("hootpay:products", None)
    if p is None:
        db_set("hootpay:products", DEFAULT_PRODUCTS)
        return DEFAULT_PRODUCTS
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
        row.append({"text":f"{CAT_EMOJI.get(c,'📦')} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb

def product_card(p):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    return f"{p['emoji']} <b>{p['name']}</b>\n\n💰 السعر: {p['price']} ج\n📦 المخزون: {p['stock']} | {status}\n📂 القسم: {p['cat']}\n\n📝 {p['desc']}"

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
            if uid==str(ADMIN_ID): send(chat_id, "🛠 لوحة الأدمن", [[{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],[{"text":"➕ إضافة خدمة","callback_data":"admin_add"}]])
            else: send(chat_id, "❌ انت مش أدمن.")
        else: handle_text(uid, chat_id, text)

def handle_cb(uid, chat_id, msg_id, data):
    if data=="admin_manage":
        prods=get_products(); cats=[]
        for p in prods:
            if p["cat"] not in cats: cats.append(p["cat"])
        kb=[]; row=[]
        for c in cats:
            cnt=len([x for x in prods if x["cat"]==c])
            row.append({"text":f"{CAT_EMOJI.get(c,'📦')} {c} ({cnt})","callback_data":f"mcat:{c}"})
            if len(row)==3: kb.append(row); row=[]
        if row: kb.append(row)
        edit(chat_id, msg_id, "🛠 إدارة المنتجات - اختر القسم:", kb)
    elif data.startswith("mcat:"):
        cat=data[5:]; prods=[x for x in get_products() if x["cat"]==cat]; kb=[]
        for p in prods:
            kb.append([{"text":f"{p['emoji']} {p['name']} - {p['price']} ج","callback_data":f"mprod:{p['id']}"}])
        kb.append([{"text":"⬅️ الأقسام","callback_data":"admin_manage"}])
        edit(chat_id, msg_id, f"📂 {cat} - {len(prods)} منتج", kb)
    elif data.startswith("mprod:"):
        pid=data[6:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🗑 حذف","callback_data":f"mdel:{pid}"}],[{"text":"⬅️ رجوع","callback_data":f"mcat:{p['cat']}"}]])
    elif data.startswith("mdel:"):
        pid=data[5:]; prods=[x for x in get_products() if x["id"]!=pid]; save_products(prods); edit(chat_id, msg_id, "✅ اتحذف.")
    elif data=="menu_shop": edit(chat_id, msg_id, "🛒 المتجر - اختر قسم:", cats_kb())
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            kb.append([{"text":f"{p['emoji']} {p['name']} - {p['price']} ج","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅️ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 {CAT_EMOJI.get(cat,'📦')} {cat}", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅️ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        pid=data[4:]; prods=get_products(); p=next((x for x in prods if x["id"]==pid), None)
        if not p or p["stock"]<=0: edit(chat_id, msg_id, "🔴 خلص."); return
        u=get_user(uid); total=u["topup"]+u["earnings"]
        if total < p["price"]: edit(chat_id, msg_id, f"❌ رصيدك مش كافي. رصيدك {total} ج"); return
        need=p["price"]; use_top=min(u["topup"], need); u["topup"]-=use_top; need-=use_top; u["earnings"]-=need
        p["stock"]-=1; save_products(prods); u["orders"].append({"name":p["name"],"price":p["price"]}); save_user(u)
        edit(chat_id, msg_id, f"✅ تم الشراء!\n\n{p['emoji']} {p['name']}\n💰 {p['price']} ج\n\nللاستلام: {SUPPORT}")
    elif data=="admin_add": save_state(uid, {"step":"add_name"}); edit

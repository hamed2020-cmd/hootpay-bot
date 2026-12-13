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
REDIS_DOWN = False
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
    global REDIS_DOWN
    if REDIS_DOWN or not redis:
        return MEM.get(k, d)
    try:
        v = redis.get(k)
        if v is None: return d
        if isinstance(v, bytes): v = v.decode()
        if isinstance(v, str):
            try: return json.loads(v)
            except: return v
        return v
    except Exception as e:
        print("REDIS GET FAIL", k, e)
        REDIS_DOWN = True
        return MEM.get(k, d)
def db_set(k, v):
    global REDIS_DOWN
    MEM[k] = v
    if REDIS_DOWN or not redis: return
    try: redis.set(k, json.dumps(v, ensure_ascii=False))
    except Exception as e:
        print("REDIS SET FAIL", k, e)
        REDIS_DOWN = True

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
    if not isinstance(p, list) or not p:
        return list(DEFAULT_PRODUCTS)
    cleaned = []
    for x in p:
        try:
            if not isinstance(x, dict): continue
            if isinstance(x.get("cat"), str): x["cat"] = clean_text(x["cat"])
            if isinstance(x.get("name"), str): x["name"] = clean_text(x["name"])
            if x.get("cat") and x.get("name"): cleaned.append(x)
        except: pass
    return cleaned if cleaned else list(DEFAULT_PRODUCTS)
def save_products(p): db_set("hootpay:products", p)

def get_categories():
    try:
        cats = db_get("hootpay:categories", None)
        if isinstance(cats, dict):
            cats = list(cats.values()) if cats else None
        if not isinstance(cats, list) or not cats:
            prods = get_products()
            seen = {}
            for p in prods:
                if p["cat"] not in seen:
                    seen[p["cat"]] = {"name": p["cat"], "emoji": CAT_EMOJI.get(p["cat"], "📦"), "visible": True}
            cats = list(seen.values())
            try: db_set("hootpay:categories", cats)
            except: pass
            return cats
        cleaned = []
        for c in cats:
            if isinstance(c, dict) and c.get("name"):
                cleaned.append({"name": str(c["name"]), "emoji": str(c.get("emoji") or CAT_EMOJI.get(str(c["name"]), "📦")), "visible": bool(c.get("visible", True))})
        if cleaned:
            return cleaned
        prods = get_products()
        seen = {}
        for p in prods:
            if p["cat"] not in seen:
                seen[p["cat"]] = {"name": p["cat"], "emoji": CAT_EMOJI.get(p["cat"], "📦"), "visible": True}
        return list(seen.values())
    except Exception as e:
        print("get_categories fallback", e)
        try:
            prods = get_products()
            seen = {}
            for p in prods:
                if p["cat"] not in seen:
                    seen[p["cat"]] = {"name": p["cat"], "emoji": CAT_EMOJI.get(p["cat"], "📦"), "visible": True}
            return list(seen.values())
        except:
            return [{"name": "Ca"+"nva", "emoji": "🎨", "visible": True}]
def save_categories(cats): db_set("hootpay:categories", cats)
def get_visible_categories():
    try:
        return [c for c in get_categories() if c.get("visible", True)]
    except:
        return get_categories()

def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not isinstance(u, dict):
        u = {"id":str(uid),"topup":0,"earnings":0,"held":0,"orders":[]}
        db_set(f"hootpay:user:{uid}", u)
        return u
    if "held" not in u or not isinstance(u.get("held"), (int,float)): u["held"] = 0
    if "topup" not in u or not isinstance(u.get("topup"), (int,float)): u["topup"] = 0
    if "earnings" not in u or not isinstance(u.get("earnings"), (int,float)): u["earnings"] = 0
    if "orders" not in u or not isinstance(u.get("orders"), list): u["orders"] = []
    return u
def save_user(u): db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid):
    s = db_get(f"hootpay:state:{uid}", {})
    return s if isinstance(s, dict) else {}
def save_state(uid,s): db_set(f"hootpay:state:{uid}", s)
def clear_state(uid): db_set(f"hootpay:state:{uid}", {})
def get_list(k):
    v = db_get(k, [])
    return v if isinstance(v, list) else []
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
    try:
        cats = get_visible_categories()
        prods = get_products()
        kb=[]; row=[]
        for i,c in enumerate(cats):
            cnt = len([x for x in prods if x["cat"]==c["name"]])
            row.append({"text":f"{c.get('emoji','📦')} {c['name']} ({cnt})","callback_data":f"cat_idx:{i}"})
            if len(row)==3: kb.append(row); row=[]
        if row: kb.append(row)
        if kb: return kb
    except Exception as e:
        print("cats_kb fallback", e)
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
    except Exception as e:
        print("HANDLE ERROR", e)
        try:
            if "message" in upd: send(upd["message"]["chat"]["id"], "حصلت مشكلة، جرب تاني")
            if "callback_query" in upd: send(upd["callback_query"]["message"]["chat"]["id"], "حصلت مشكلة، جرب تاني")
        except: pass
    return jsonify({"ok":True})

def handle(upd):
    if "callback_query" in upd:
        q=upd["callback_query"]; uid=str(q["from"]["id"]); data=q.get("data",""); chat_id=q["message"]["chat"]["id"]; msg_id=q["message"]["message_id"]
        tg("answerCallbackQuery", {"callback_query_id":q["id"]})
        handle_cb(uid, chat_id, msg_id, data); return
    if "message" in upd:
        m=upd["message"]; uid=str(m["from"]["id"]); chat_id=m["chat"]["id"]; text=m.get("text","") or ""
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
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}\n📂 إجمالي الأقسام: {len(get_categories())}", [
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":"📂 إدارة الأقسام","callback_data

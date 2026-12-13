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
def get_hidden_cats():
    v=db_get("hootpay:hidden_cats", [])
    return v if isinstance(v, list) else []
def save_hidden_cats(v): db_set("hootpay:hidden_cats", v)
def get_custom_cats():
    v=db_get("hootpay:custom_cats", {})
    return v if isinstance(v, dict) else {}
def save_custom_cats(v): db_set("hootpay:custom_cats", v)
def get_deleted_cats():
    v=db_get("hootpay:deleted_cats", [])
    return v if isinstance(v, list) else []
def save_deleted_cats(v): db_set("hootpay:deleted_cats", v)
def cat_emoji(c):
    cc=get_custom_cats()
    if c in cc: return cc[c]
    return CAT_EMOJI.get(c,'📦')
def get_all_cats():
    cats=[]
    for c in CAT_EMOJI.keys():
        if c not in cats: cats.append(c)
    for p in get_products():
        if p["cat"] not in cats: cats.append(p["cat"])
    for c in get_custom_cats():
        if c not in cats: cats.append(c)
    deleted=get_deleted_cats()
    cats=[c for c in cats if c not in deleted]
    return cats
def find_cat(raw, include_hidden=False):
    if not raw: return None
    t=str(raw).strip()
    low=t.lower()
    mapping={
        "tiktok":"TikTok","tik tok":"TikTok","تيك توك":"TikTok","تك توك":"TikTok",
        "canva":"Canva","كانفا":"Canva",
        "netflix":"Netflix","نتفليكس":"Netflix",
        "shahid":"Shahid VIP","shahid vip":"Shahid VIP","شاهد":"Shahid VIP",
        "youtube":"YouTube","يوتيوب":"YouTube",
        "【entity-spotify¦canonical_name=Spotify】":"【entity-Spotify¦canonical_name=Spotify】","【entity-سبوتيفاي¦canonical_name=سبوتيفاي】":"【entity-Spotify¦canonical_name=Spotify】",
        "instagram":"Instagram","انستا":"Instagram","انستجرام":"Instagram","insta":"Instagram",
        "gmail":"Gmail","جيميل":"Gmail",
        "【entity-microsoft¦canonical_name=Microsoft】":"【entity-Microsoft¦canonical_name=Microsoft】","【entity-مايكروسوفت¦canonical_name=مايكروسوفت】":"【entity-Microsoft¦canonical_name=Microsoft】",
        "【entity-notion¦canonical_name=Notion】":"【entity-Notion¦canonical_name=Notion】","نوشن":"【entity-Notion¦canonical_name=Notion】",
        "【entity-zoom¦canonical_name=Zoom】":"【entity-Zoom¦canonical_name=Zoom】","زوم":"【entity-Zoom¦canonical_name=Zoom】",
        "【entity-udemy¦canonical_name=Udemy】":"【entity-Udemy¦canonical_name=Udemy】","يودمي":"【entity-Udemy¦canonical_name=Udemy】",
        "chatgpt":"ChatGPT","chat gpt":"ChatGPT",
        "facebook":"【entity-Facebook¦canonical_name=Facebook】","فيسبوك":"【entity-Facebook¦canonical_name=Facebook】",
    }
    canonical=mapping.get(low, t)
    hidden=get_hidden_cats() if not include_hidden else []
    for c in get_all_cats():
        if c in hidden: continue
        if c.lower()==low: return c
        if c.lower()==canonical.lower(): return c
    return None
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
    prods=get_products(); cats=[]
    hidden=get_hidden_cats()
    for p in prods:
        if p["cat"] not in cats and p["cat"] not in hidden: cats.append(p["cat"])
    for c in get_custom_cats():
        if c not in cats and c not in hidden: cats.append(c)
    kb=[]; row=[]
    for c in cats:
        cnt=len([x for x in prods if x["cat"]==c])
        row.append({"text":f"{cat_emoji(c)} {c} ({cnt})","callback_data":f"cat:{c}"})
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
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":"📂 إدارة الأقسام","callback_data":"admin_cats"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
    ])

def handle_cb(uid, chat_id, msg_id, data):
    if data=="admin_cats":
        cats=get_all_cats()
        hidden=get_hidden_cats()
        kb=[]
        for c in cats:
            kb.append([{"text":f"{cat_emoji(c)} {c} {'🙈 مخفي' if c in hidden else '👁 ظاهر'}","callback_data":f"cat_view:{c}"}])
        kb.append([{"text":"➕ إضافة قسم جديد","callback_data":"cat_add_new"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id, msg_id, "📂 <b>إدارة الأقسام</b>\n\nدوس على أي قسم عشان تعدله:", kb)
    elif data.startswith("cat_view:"):
        cname=data[9:]
        hidden=get_hidden_cats()
        is_hidden=cname in hidden
        edit(chat_id, msg_id, f"📂 <b>{cat_emoji(cname)} {cname}</b>\n\nالحالة: {'مخفي 🙈' if is_hidden else 'ظاهر 👁'}", [
            [{"text":"✏ تعديل الاسم","callback_data":f"cat_rename:{cname}"}],
            [{"text":"🎨 تعديل الايموجي","callback_data":f"cat_emoji:{cname}"}],
            [{"text":"🙈 إخفاء" if not is_hidden else "👁 إظهار","callback_data":f"cat_toggle:{cname}"}],
            [{"text":"🗑 حذف القسم","callback_data":f"cat_del:{cname}"}],
            [{"text":"⬅ الأقسام","callback_data":"admin_cats"}],
        ])
    elif data.startswith("cat_toggle:"):
        cname=data[11:]
        hid=get_hidden_cats()
        if cname in hid: hid.remove(cname)
        else: hid.append(cname)
        save_hidden_cats(hid)
        edit(chat_id, msg_id, f"✅ تم {'إخفاء' if cname in hid else 'إظهار'} القسم {cname}", [[{"text":"⬅ الأقسام","callback_data":"admin_cats"}]])
    elif data.startswith("cat_del:"):
        cname=data[8:]
        prods=[x for x in get_products() if x["cat"]!=cname]; save_products(prods)
        cc=get_custom_cats()
        if cname in cc: del cc[cname]; save_custom_cats(cc)
        hid=get_hidden_cats()
        if cname in hid: hid.remove(cname); save_hidden_cats(hid)
        dele=get_deleted_cats()
        if cname not in dele: dele.append(cname); save_deleted_cats(dele)
        edit(chat_id, msg_id, f"✅ اتحذف القسم {cname} والمنتجات اللي فيه.", [[{"text":"⬅ الأقسام","callback_data":"admin_cats"}]])
    elif data.startswith("cat_rename:"):
        cname=data[11:]; save_state(uid, {"step":"cat_rename","old_cat":cname}); edit(chat_id, msg_id, "✏ ابعت الاسم الجديد للقسم:")
    elif data.startswith("cat_emoji:"):
        cname=data[10:]; save_state(uid, {"step":"cat_emoji_edit","cat":cname}); edit(chat_id, msg_id, f"🎨 ابعت الايموجي الجديد لقسم {cname}:")
    elif data=="cat_add_new":
        save_state(uid, {"step":"cat_add_name"}); edit(chat_id, msg_id, "➕ ابعت اسم القسم الجديد بالانجليزي؟ مثال: TikTok")
    elif data=="admin_orders":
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
            cnt=len([x for x in prods if x["cat"]==c])
            row.append({"text":f"{CAT_EMOJI.get(c,'📦')} {c} ({cnt})","callback_data":f"mcat:{c}"})
            if len(row)==2: kb.append(row); row=[]
        if row: kb.append(row)
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id, msg_id, "🛠 <b>إدارة المنتجات - اختر القسم:</b>\n\nهتشوف كل حساب لوحده ومين صاحبه.", kb)
    elif data.startswith("mcat:"):
        cat=data[5:]; prods=[x for x in get_products() if x["cat"]==cat]; kb=[]
        for p in prods:
            kb.append([{"text":f"{p['emoji']} {p['name']} - {p['price']} ج | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"admin_manage"}])
        edit(chat_id, msg_id, f"📂 <b>{cat}</b> - {len(prods)} منتج\n\nدوس على أي منتج عشان تحذفه أو تعدله:", kb)
    elif data.startswith("mprod:"):
        pid=data[6:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: edit(chat_id, msg_id, "المنتج مش موجود."); return
        edit(chat_id, msg_id, product_card(p, show_admin=True), [
            [{"text":"🗑 حذف","callback_data":f"mdel:{pid}"}],
            [{"text":"💰 تعديل السعر","callback_data":f"medit_price:{pid}"},{"text":"📦 تعديل المخزون","callback_data":f"medit_stock:{pid}"}],
            [{"text":"✏ تعديل الاسم","callback_data":f"medit_name:{pid}"},{"text":"📝 تعديل الوصف","callback_data":f"medit_desc:{pid}"}],
            [{"text":"⬅ رجوع","callback_data":f"mcat:{p['cat']}"}],
        ])
    elif data.startswith("mdel:"):
        pid=data[5:]; prods=[x for x in get_products() if x["id"]!=pid]; save_products(prods); edit(chat_id, msg_id, "✅ اتحذف واتحفظ في Upstash.")
    elif data.startswith("medit_price:"):
        pid=data[12:]; save_state(uid, {"step":"edit_price","pid":pid}); edit(chat_id, msg_id, "ابعت السعر الجديد:")
    elif data.startswith("medit_stock:"):
        pid=data[12:]; save_state(uid, {"step":"edit_stock","pid":pid}); edit(chat_id, msg_id, "ابعت المخزون الجديد:")
    elif data.startswith("medit_name:"):
        pid=data[11:]; save_state(uid, {"step":"edit_name","pid":pid}); edit(chat_id, msg_id, "ابعت الاسم الجديد:")
    elif data.startswith("medit_desc:"):
        pid=data[11:]; save_state(uid, {"step":"edit_desc","pid":pid}); edit(chat_id, msg_id, "ابعت الوصف الجديد:")
    elif data=="admin_search":
        save_state(uid, {"step":"search_user"}); edit(chat_id, msg_id, "🔍 ابعت ID المستخدم اللي عايز تشوف منتجاته:\n\nالمستخدم بيلاقي الـ ID بتاعه في 👤 حسابي")
    elif data=="admin_back": admin_panel(chat_id)
    elif data=="menu_shop": edit(chat_id, msg_id, "🛒 <b>المتجر - اختر قسم:</b>", cats_kb())
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {p['name']} - {p['price']} ج","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {cat}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        pid=data[4:]; prods=get_products(); p=next((x for x in prods if x["id"]==pid), None)
        if not p or p["stock"]<=0: edit(chat_id, msg_id, "🔴 المنتج خلص."); return
        u=get_user(uid); total=u["topup"]+u["earnings"]
        if total < p["price"]:
            edit(chat_id, msg_id, f"❌ رصيدك مش كافي.\nرصيدك المتاح: {total} ج\nالمطلوب: {p['price']} ج\nمحجوز: {u.get('held',0)} ج"); return
        need=p["price"]; use_top=min(u["topup"], need); use_earn=need-use_top
        u["topup"]-=use_top; u["earnings"]-=use_earn; u["held"]=u.get("held",0)+p["price"]; save_user(u)
        p["stock"]-=1; save_products(prods)
        lst=get_list("hootpay:pending_orders"); oid=str(len(lst)+1000)+str(uid)[-3:]
        lst.append({"oid":oid,"uid":uid,"pid":pid,"name":p["name"],"price":p["price"],"use_top":use_top,"use_earn":use_earn,"seller":p.get("seller")}); save_list("hootpay:pending_orders", lst)
        edit(chat_id, msg_id, f"⏳ <b>تم استلام طلبك وهو في انتظار تأكيد الأدمن</b>\n\n🛒 {p['name']}\n💰 {p['price']} ج\n🔒 اتحجزت من رصيدك ومش هتقدر تستخدمها لحد ما يتأكد الطلب او يترفض\n\nلو اتأكد: هتتخصم من رصيدك\nلو اترفض: هترجعلك تاني")
        send(ADMIN_ID, f"📦 <b>طلب شراء جديد</b>\n\n🛒 {p['name']}\n💰 {p['price']} ج\n🆔 ID العميل: {uid}\n📦 ID المنتج: {pid}\n🔒 محجوز: {p['price']} ج\n\nادخل لوحة الأدمن عشان تأكد او ترفض.")
    elif data=="menu_topup": edit(chat_id, msg_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; num=VOD_NUMBER if data=="topup_vod" else ETS_NUMBER; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"حول على الرقم ده:\n{num}\n\nاكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix")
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
        prods=get_products(); nid=str(len(prods)+1000); cat=find_cat(x.get("platform",""), include_hidden=True) or x.get("platform","TikTok")
        prods.append({"id":nid,"name":f"{cat} - {x.get('desc','حساب')[:25]}","cat":cat,"price":float(x.get("price",100)),"stock":1,"desc":x.get("desc",""),"emoji":cat_emoji(cat),"seller":x["uid"]}); save_products(prods)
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
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", cats_kb()); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); send(chat_id, f"💰 <b>رصيدك</b>\n\n🟣 شحن متاح: {u['topup']} ج\n🟢 أرباح متاحة: {u['earnings']} ج\n🔒 محجوز لطلبات معلقة: {u.get('held',0)} ج\n\n🛒 المتاح تقدر تشتري بيه = شحن + أرباح\n🏧 المتاح اللي تقدر تسحبه = {u['earnings']} ج (أرباح فقط)"); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid); po=[x for x in get_list("hootpay:pending_orders") if str(x["uid"])==str(uid)]
        txt=""
        if po: txt+="⏳ <b>طلبات معلقة:</b>\n"+"\n".join([f"- {x['name']} - {x['price']} ج (محجوز - في انتظار التأكيد)" for x in po])+"\n\n"
        if not u["orders"] and not po: txt="📦 مفيش طلبات."
        elif u["orders"]: txt+="✅ <b>طلبات مكتملة:</b>\n"+"\n".join([f"- {o['name']} - {o['price']} ج" for o in u["orders"]])
        send(chat_id, txt); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); send(chat_id, f"👤 <b>حسابك</b>\n🆔 {uid}\n🟣 {u['topup']} ج\n🟢 {u['earnings']} ج\n🔒 محجوز: {u.get('held',0)} ج"); return
    if text in ("💸 بيع","بيع"):
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
    if text in ("➕ شحن","شحن"): send(chat_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"): save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="cat_add_name":
        new_name=text.strip()
        if find_cat(new_name, include_hidden=True):
            send(chat_id, "❌ القسم ده موجود اصلا. اكتب اسم تاني:"); return
        dele=get_deleted_cats()
        if new_name in dele: dele.remove(new_name); save_deleted_cats(dele)
        st["cat_name"]=new_name; st["step"]="cat_add_emoji"; save_state(uid, st); send(chat_id, "ابعت ايموجي القسم:"); return
    if step=="cat_add_emoji":
        cc=get_custom_cats(); cc[st.get("cat_name","قسم")]=text.strip(); save_custom_cats(cc); clear_state(uid); send(chat_id, f"✅ اتضاف قسم: {text.strip()} {st.get('cat_name')}"); return
    if step=="cat_rename":
        old=st.get("old_cat"); new=text.strip()
        if new.lower()!=old.lower() and find_cat(new, include_hidden=True):
            send(chat_id, "❌ القسم ده موجود اصلا. اكتب اسم تاني:"); return
        prods=get_products()
        for p in prods:
            if p["cat"]==old: p["cat"]=new
        save_products(prods)
        cc=get_custom_cats()
        if old in cc: cc[new]=cc.pop(old); save_custom_cats(cc)
        hid=get_hidden_cats()
        if old in hid: hid.remove(old); hid.append(new); save_hidden_cats(hid)
        dele=get_deleted_cats()
        if old not in dele: dele.append(old); save_deleted_cats(dele)
        if new in dele: dele.remove(new); save_deleted_cats(dele)
        clear_state(uid); send(chat_id, f"✅ اتعدل القسم من {old} لـ {new}"); return
    if step=="cat_emoji_edit":
        cname=st.get("cat")
        cc=get_custom_cats(); cc[cname]=text.strip(); save_custom_cats(cc)
        prods=get_products()
        for p in prods:
            if p["cat"]==cname: p["emoji"]=text.strip()
        save_products(prods)
        clear_state(uid); send(chat_id, f"✅ اتعدل الايموجي بتاع قسم {cname} لـ {text.strip()}"); return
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
        save_products(prods); clear_state(uid); send(chat_id, f"✅ اتعدل واتحفظ: {p['name']}")
        return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]
        clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {target}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج للمستخدم {target}:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="topup_amount":
        try: amt=float(text)
        except: send(chat_id, "اكتب رقم"); return
        st["amount"]=amt; st["step"]="topup_proof"; save_state(uid, st); num=VOD_NUMBER if st['method']=="فودافون كاش" else ETS_NUMBER; send(chat_id, f"حول {amt} ج على الرقم ده:\n{num}\n\nبعد ما تحول، هتجيلك رسالة فيها رقم العملية، انسخه وابعته هنا:")
    elif step=="topup_proof":
        lst=get_list("hootpay:pending_topup"); lst.append({"uid":uid,"amount":st["amount"],"method":st["method"],"proof":text}); save_list("hootpay:pending_topup", lst); clear_state(uid); send(chat_id, f"⏳ اتبعت للأدمن وفي انتظار التأكيد.\n\nلو مستعجل تواصل مع الدعم: {SUPPORT}"); send(ADMIN_ID, f"💰 شحن جديد\nمن: {uid}\nالمبلغ: {st['amount']} ج\nالطريقة: {st['method']}\nإثبات: {text}")
    elif step=="sell_platform":
        found=find_cat(text, include_hidden=False)
        if not found:
            cats=get_all_cats()
            send(chat_id, f"❌ مفيش قسم اسمه كدا.\n\nاكتب اسم قسم موجود بالظبط.\nالأقسام المتاحة: {', '.join(cats)}\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
        st["platform"]=found; st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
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
        st["desc"]=text.strip(); lst=get_list("hootpay:pending_sell"); lst.append({"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"desc":st.get("desc","")}); save_list("hootpay:pending_sell", lst); clear_state(uid); send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>"); send(ADMIN_ID, f"💸 <b>بيع جديد - في انتظار المراجعة</b>\n\n🖥 <b>المنصة:</b> {st.get('platform','')}\n👤 <b>اليوزر:</b> {st.get('username','')}\n🔑 <b>الباسورد:</b> {st.get('password','')}\n📧 <b>الريكفري:</b> {st.get('recovery','')}\n💰 <b>السعر:</b> {st.get('price','')} ج\n📝 <b>الوصف:</b> {st.get('desc','')}\n🆔 <b>من:</b> {uid}")
    elif step=="withdraw_amount":
        try: amt=float(text)
        except: send(chat_id, "اكتب رقم"); return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك المتاحة {u['earnings']} ج بس."); return
        u["earnings"]-=amt; save_user(u); st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method": st["method"]=text; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        lst=get_list("hootpay:pending_withdraw"); lst.append({"uid":uid,"amount":st["amount"],"method":st["method"],"number":text}); save_list("hootpay:pending_withdraw", lst); clear_state(uid); send(chat_id, "⏳ اتبعت للأدمن."); send(ADMIN_ID, f"🏧 سحب\nمن: {uid}\nالمبلغ: {st['amount']} ج\nالطريقة: {st['method']}\nالرقم: {text}")
    elif step=="add_name": st["name"]=text.strip(); st["step"]="add_cat"; save_state(uid, st); send(chat_id, "ابعت اسم القسم بالانجليزي؟ مثال: TikTok"); return
    elif step=="add_cat":
        found=find_cat(text, include_hidden=True)
        if not found:
            send(chat_id, "❌ مفيش قسم اسمه كدا. اعمل القسم الاول من إدارة الأقسام في لوحة الأدمن، بعدين ارجع ضيف المنتج."); return
        st["cat"]=found; st["step"]="add_price"; save_state(uid, st); send(chat_id, "ابعت السعر:")
    elif step=="add_price":
        try: st["price"]=float(text)
        except: send(chat_id, "اكتب رقم"); return
        st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        try: st["stock"]=int(text)
        except: send(chat_id, "اكتب رقم"); return
        st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        prods=get_products(); nid=str(len(prods)+1000); cat=find_cat(st.get("cat",""), include_hidden=True) or st.get("cat","【entity-Canva¦canonical_name=Canva】")
        prods.append({"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"stock":st["stock"],"desc":text,"emoji":cat_emoji(cat),"seller":None}); save_products(prods); clear_state(uid); send(chat_id, f"✅ اتحفظت: {st['name']} - {st['price']} ج في قسم {cat}")

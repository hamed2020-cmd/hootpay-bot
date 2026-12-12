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
        except: pass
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
    if kb: d["reply_markup"]={"inline_keyboard":

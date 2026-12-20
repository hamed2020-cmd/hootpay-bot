import os, json, requests, re, html, time, hmac, uuid, hashlib, base64, unicodedata
from urllib.parse import urlsplit, quote, parse_qsl
import ipaddress
from flask import Flask, request, jsonify, make_response
from cryptography.fernet import Fernet, InvalidToken
from boompay_client import BoomPayClient, BoomPayError, BoomPayNotConfigured, BoomPayUncertainResult, BoomPayConflict, extract_product_list, normalize_product, extract_balance_usd, provider_idempotency_key, customer_input_fields, extract_order, classify_order_status, build_order_payload
app = Flask(__name__)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = os.environ.get("ADMIN_ID", "")
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
BOOMPAY_ENCRYPTION_SECRET = os.environ.get("BOOMPAY_ENCRYPTION_SECRET", "")
CRON_SECRET = os.environ.get("CRON_SECRET", "")
QSTASH_TOKEN = os.environ.get("QSTASH_TOKEN", "")
QSTASH_CURRENT_SIGNING_KEY = os.environ.get("QSTASH_CURRENT_SIGNING_KEY", "")
QSTASH_NEXT_SIGNING_KEY = os.environ.get("QSTASH_NEXT_SIGNING_KEY", "")
QSTASH_WORKER_URL = os.environ.get("QSTASH_WORKER_URL", "").strip()
try:
    BOOMPAY_QSTASH_DELAY_SECONDS = max(5, min(300, int(os.getenv("BOOMPAY_QSTASH_DELAY_SECONDS", "10"))))
except (TypeError, ValueError):
    BOOMPAY_QSTASH_DELAY_SECONDS = 10
SUPPORT = "@hamedanany"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
VOD_NUMBER = "01001399284"
ETS_NUMBER = "01116335907"
MEM = {}
RATE = {}
REDIS_DOWN = False
try:
    from upstash_redis import Redis
    redis = Redis(url=UPSTASH_URL, token=UPSTASH_TOKEN) if UPSTASH_URL and UPSTASH_TOKEN else None
except:
    redis = None

def is_admin(uid):
    return str(ADMIN_ID) != "" and str(uid) == str(ADMIN_ID)

def boompay_fernet():
    # BoomPay encryption is deliberately isolated from Telegram webhook auth.
    # Never store the provider key in plaintext or process-local fallback memory.
    if not BOOMPAY_ENCRYPTION_SECRET or len(BOOMPAY_ENCRYPTION_SECRET) < 32:
        return None
    derived = base64.urlsafe_b64encode(hashlib.sha256(
        ("hootpay-boompay-settings:" + BOOMPAY_ENCRYPTION_SECRET).encode("utf-8")
    ).digest())
    return Fernet(derived)

def save_boompay_api_key(api_key):
    if not redis or REDIS_DOWN:
        return False
    cipher = boompay_fernet()
    if cipher is None:
        return False
    try:
        encrypted = cipher.encrypt(api_key.encode("utf-8")).decode("ascii")
        redis.set("hootpay:settings:boompay_api_key_enc", encrypted)
        return True
    except Exception:
        return False

def load_boompay_api_key():
    if not redis or REDIS_DOWN:
        return None
    cipher = boompay_fernet()
    if cipher is None:
        return None
    try:
        encrypted = redis.get("hootpay:settings:boompay_api_key_enc")
        if not encrypted:
            return None
        if isinstance(encrypted, bytes):
            encrypted = encrypted.decode("ascii")
        return cipher.decrypt(encrypted.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError, ValueError):
        return None
    except Exception:
        return None

def delete_boompay_api_key():
    if not redis or REDIS_DOWN:
        return False
    try:
        redis.delete("hootpay:settings:boompay_api_key_enc")
        return True
    except Exception:
        return False

def get_boompay_auth_scheme():
    default = os.getenv("BOOMPAY_AUTH_SCHEME", "Bearer")
    if default not in ("Bearer", "X-API-Key"):
        default = "Bearer"
    if not redis or REDIS_DOWN:
        return default
    try:
        value = redis.get("hootpay:settings:boompay_auth_scheme")
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        return value if value in ("Bearer", "X-API-Key") else default
    except Exception:
        return default


def save_boompay_auth_scheme(value):
    if value not in ("Bearer", "X-API-Key") or not redis or REDIS_DOWN:
        return False
    try:
        redis.set("hootpay:settings:boompay_auth_scheme", value)
        return True
    except Exception:
        return False


def get_boompay_base_url():
    default = os.getenv("BOOMPAY_API_BASE_URL", "https://api.boompay.shop").rstrip("/")
    if not redis or REDIS_DOWN:
        return default
    try:
        value = redis.get("hootpay:settings:boompay_base_url")
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        return value.rstrip("/") if isinstance(value, str) and value else default
    except Exception:
        return default


def save_boompay_base_url(value):
    if not redis or REDIS_DOWN or not isinstance(value, str) or len(value) > 250:
        return False
    try:
        normalized = value.strip()
        parsed = urlsplit(normalized)
        if (parsed.scheme != "https" or not parsed.hostname or "." not in parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            return False
        try:
            ipaddress.ip_address(parsed.hostname)
            return False
        except ValueError:
            pass
        if parsed.hostname.lower().endswith((".localhost", ".local")):
            return False
        # The client appends /v1/... to this value. Accept a commonly pasted
        # trailing /v1, but normalize it away to prevent /v1/v1/... requests.
        path = parsed.path.rstrip("/")
        if path not in ("", "/v1"):
            return False
        normalized = f"{parsed.scheme}://{parsed.netloc}"
        redis.set("hootpay:settings:boompay_base_url", normalized)
        return True
    except Exception:
        return False


def build_boompay_client():
    key = load_boompay_api_key()
    if not key:
        raise BoomPayNotConfigured("BoomPay credentials are not configured.")
    return BoomPayClient(
        api_key=key,
        base_url=get_boompay_base_url(),
        auth_scheme=get_boompay_auth_scheme(),
    )


def telegram_delete_message(chat_id, message_id):
    try:
        tg("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
    except Exception:
        pass

def esc(s):
    return html.escape(str(s), quote=False) if s is not None else ""
def check_rate(uid):
    now = time.time()
    last = RATE.get(str(uid), 0)
    if now - last < 0.7:
        return False
    RATE[str(uid)] = now
    return True
def valid_amount(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except:
        return None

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
        print("REDIS GET FAIL")
        REDIS_DOWN = True
        return MEM.get(k, d)
def db_set(k, v):
    global REDIS_DOWN
    MEM[k] = v
    if REDIS_DOWN or not redis: return
    try: redis.set(k, json.dumps(v, ensure_ascii=False))
    except Exception as e:
        print("REDIS SET FAIL")
        REDIS_DOWN = True

WIPE_CATALOG_LUA = """
local pending_raw = redis.call('GET', KEYS[2])
local pending = pending_raw and cjson.decode(pending_raw) or {}
if #pending > 0 then return 0 end
redis.call('SET', KEYS[1], '[]')
redis.call('SET', KEYS[3], '{}')
redis.call('SET', KEYS[4], '[]')
redis.call('SET', KEYS[5], '[]')
return 1
"""

def wipe_all():
    # Fail closed: never clear products while a purchase is awaiting settlement.
    if not redis or REDIS_DOWN:
        return False
    try:
        result = redis.eval(
            WIPE_CATALOG_LUA,
            keys=["hootpay:products", "hootpay:pending_orders",
                  "hootpay:custom_cats", "hootpay:hidden_cats",
                  "hootpay:deleted_cats"],
            args=[]
        )
        return int(result) == 1
    except Exception:
        print("CATALOG WIPE FAILED")
        return False

DEFAULT_PRODUCTS = []
PREVIEW_IDS = {"1","2","3","4","5","6","7","8"}
CAT_EMOJI = {" 【entity-Canva¦canonical_name=Canva】":"🎨"," 【entity-Netflix¦canonical_name=Netflix】":"🎬","Shahid VIP":"🎞","YouTube":"▶"," Spotify":"🎵","TikTok":"🎶"," Instagram":"📸","Gmail":"📧"," Microsoft":"📦"," Notion":"📝"," Zoom":"💼"," Udemy":"🎓","ChatGPT":"🤖"," Facebook":"👥"}

def get_products():
    p = db_get("hootpay:products", None)
    if not isinstance(p, list) or not p:
        return []
    filtered = [x for x in p if str(x.get("id")) not in PREVIEW_IDS]
    if len(filtered) != len(p):
        save_products(filtered)
        p = filtered
        if not p:
            return []
    cleaned = []
    for x in p:
        try:
            if not isinstance(x, dict): continue
            if isinstance(x.get("cat"), str): x["cat"] = clean_text(x["cat"])
            if isinstance(x.get("name"), str): x["name"] = clean_text(x["name"])
            if x.get("cat") and x.get("name"): cleaned.append(x)
        except: pass
    return cleaned
def save_products(p): db_set("hootpay:products", p)
PRODUCT_DELETE_LUA = """
local products_raw = redis.call('GET', KEYS[1])
local pending_raw = redis.call('GET', KEYS[2])
local products = products_raw and cjson.decode(products_raw) or {}
local pending = pending_raw and cjson.decode(pending_raw) or {}
local mode = ARGV[1]
local target = ARGV[2]
local blocked = {}
for _, order in ipairs(pending) do
    if order.pid ~= nil then blocked[tostring(order.pid)] = true end
end
local kept = {}
local removed = 0
for _, product in ipairs(products) do
    local matches = (mode == 'id' and tostring(product.id) == target)
        or (mode == 'category' and tostring(product.cat) == target)
    if matches then
        if blocked[tostring(product.id)] then return -1 end
        removed = removed + 1
    else
        table.insert(kept, product)
    end
end
redis.call('SET', KEYS[1], cjson.encode(kept))
return removed
"""

def delete_products_atomic(mode, target):
    if not redis or REDIS_DOWN or mode not in ("id", "category"):
        return None
    try:
        result = redis.eval(
            PRODUCT_DELETE_LUA,
            keys=["hootpay:products", "hootpay:pending_orders"],
            args=[mode, str(target)]
        )
        return int(result)
    except Exception:
        print("PRODUCT DELETE FAILED")
        return None

PRODUCT_FIELD_UPDATE_LUA = """
local raw = redis.call('GET', KEYS[1])
if not raw then return -1 end
local products = cjson.decode(raw)
local field = ARGV[2]
if field ~= 'price' and field ~= 'stock' and field ~= 'name' and field ~= 'desc' then return -2 end
if field == 'stock' then
    local pending_raw = redis.call('GET', KEYS[2])
    local pending = pending_raw and cjson.decode(pending_raw) or {}
    for _, order in ipairs(pending) do
        if tostring(order.pid or '') == ARGV[1] then return -3 end
    end
end
local value = cjson.decode(ARGV[3])
for _, product in ipairs(products) do
    if tostring(product.id) == ARGV[1] then
        product[field] = value
        redis.call('SET', KEYS[1], cjson.encode(products))
        return 1
    end
end
return -1
"""

def update_product_field_atomic(pid, field, value):
    if not redis or REDIS_DOWN:
        return None
    try:
        result = redis.eval(
            PRODUCT_FIELD_UPDATE_LUA,
            keys=["hootpay:products", "hootpay:pending_orders"],
            args=[str(pid), field, json.dumps(value, ensure_ascii=False)]
        )
        return int(result)
    except Exception:
        print("PRODUCT UPDATE FAILED")
        return None

PRODUCT_ADD_LUA = """
local raw = redis.call('GET', KEYS[1])
local products = raw and cjson.decode(raw) or {}
local product = cjson.decode(ARGV[1])
for _, existing in ipairs(products) do
    if tostring(existing.id) == tostring(product.id) then return 0 end
end
table.insert(products, product)
redis.call('SET', KEYS[1], cjson.encode(products))
return 1
"""

def add_product_atomic(product):
    if not redis or REDIS_DOWN:
        return False
    try:
        result = redis.eval(
            PRODUCT_ADD_LUA,
            keys=["hootpay:products"],
            args=[json.dumps(product, ensure_ascii=False)]
        )
        return int(result) == 1
    except Exception:
        print("PRODUCT ADD FAILED")
        return False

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
        " 【entity-canva¦canonical_name=Canva】":" 【entity-Canva¦canonical_name=Canva】","كانفا":" 【entity-Canva¦canonical_name=Canva】",
        " 【entity-netflix¦canonical_name=Netflix】":" 【entity-Netflix¦canonical_name=Netflix】","نتفليكس":" 【entity-Netflix¦canonical_name=Netflix】",
        "shahid":"Shahid VIP","shahid vip":"Shahid VIP","شاهد":"Shahid VIP",
        "youtube":"YouTube","يوتيوب":"YouTube",
        " spotify":" Spotify","سبوتيفاي":" Spotify",
        " instagram":" Instagram","انستا":" Instagram","انستجرام":" Instagram","insta":" Instagram",
        "gmail":"Gmail","جيميل":"Gmail",
        " microsoft":" Microsoft","مايكروسوفت":" Microsoft",
        " notion":" Notion","نوشن":" Notion",
        " zoom":" Zoom","زوم":" Zoom",
        " udemy":" Udemy","يودمي":" Udemy",
        "chatgpt":"ChatGPT","chat gpt":"ChatGPT",
        " facebook":" Facebook","فيسبوك":" Facebook",
    }
    canonical=mapping.get(low, t)
    hidden=get_hidden_cats() if not include_hidden else []
    for c in get_all_cats():
        if c in hidden: continue
        if c.lower()==low: return c
        if c.lower()==canonical.lower(): return c
    return None
def verify_telegram_webapp_init_data(init_data, expected_uid):
    if not BOT_TOKEN or not isinstance(init_data, str) or not init_data or len(init_data) > 8192: return False
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        supplied_hash = fields.pop('hash', '')
        auth_date = int(fields.get('auth_date', '0')); now = int(time.time())
        if not supplied_hash or now - auth_date > 86400 or auth_date > now + 60: return False
        check_string = '\n'.join(f'{key}={value}' for key, value in sorted(fields.items()))
        secret_key = hmac.new(b'WebAppData', BOT_TOKEN.encode('utf-8'), hashlib.sha256).digest()
        expected_hash = hmac.new(secret_key, check_string.encode('utf-8'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hash, supplied_hash): return False
        user_data = json.loads(fields.get('user', '{}'))
        return isinstance(user_data, dict) and str(user_data.get('id', '')) == str(expected_uid)
    except Exception: return False

def save_confirmed_country(uid, country):
    if not redis or REDIS_DOWN or not isinstance(country, dict): return False
    code = str(country.get('country_code', '')).upper(); currency = str(country.get('currency', '')).upper(); name = str(country.get('country_name', '')).strip()
    if not re.fullmatch(r'[A-Z]{2}', code) or not re.fullmatch(r'[A-Z]{3}', currency) or not name or len(name) > 80: return False
    try:
        user = get_user(uid); user['country_code'] = code; user['country_name'] = name; user['currency'] = currency
        user['country_confirmed'] = True; user['country_confirmed_at'] = int(time.time())
        key = f'hootpay:user:{uid}'
        redis.set(key, json.dumps(user, ensure_ascii=False))
        stored = redis.get(key)
        if isinstance(stored, bytes): stored = stored.decode('utf-8')
        verified = json.loads(stored) if isinstance(stored, str) else stored
        return isinstance(verified, dict) and verified.get('country_confirmed') is True and verified.get('country_code') == code
    except Exception:
        print('COUNTRY CONFIRMATION SAVE FAILED'); return False

def is_country_confirmed(uid):
    try: return get_user(uid).get('country_confirmed') is True
    except Exception: return False

def country_confirmation_page():
    return '''<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="dark"><title>تأكيد دولة حسابك</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>*{box-sizing:border-box}html,body{margin:0;min-height:100%;background:#030914;color:#f8fafc;font-family:Arial,Tahoma,sans-serif}body{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px 16px}.card{width:min(100%,730px);min-height:min(920px,calc(100vh - 48px));display:flex;flex-direction:column;justify-content:center;padding:clamp(28px,7vw,64px);border:1px solid #536174;border-radius:54px;background:#202c3c;text-align:center;box-shadow:0 20px 70px #0005}.globe{font-size:104px;line-height:1.2;margin-bottom:28px}.title{font-size:clamp(30px,5vw,48px);font-weight:700;margin:0 0 48px}.desc{font-size:clamp(20px,3.2vw,30px);line-height:1.9;color:#c5ced9;margin:0 0 34px}.country{font-size:22px;font-weight:700;margin:0 0 34px;color:#fff}button{border:0;border-radius:28px;background:#ffbf20;color:#101827;font-size:clamp(22px,3.5vw,30px);font-weight:700;padding:25px 16px;width:100%;min-height:112px;cursor:pointer}button:disabled{opacity:.55;cursor:wait}.status{min-height:30px;color:#f6d47b;margin:20px 0 0;font-size:16px}@media(max-height:720px){.card{min-height:0;padding:24px;border-radius:32px}.globe{font-size:68px;margin-bottom:10px}.title{margin-bottom:18px}.desc{margin-bottom:16px;line-height:1.55}button{min-height:76px;padding:16px}}</style></head>
<body><main class="card"><div class="globe">🌍</div><h1 class="title">تأكيد دولة حسابك</h1><p class="desc">اضغط على الزر لتأكيد الدولة تلقائيًا وتحديد عملة محفظتك الصحيحة قبل عرض الخدمات ووسائل الدفع.</p><div class="country" id="country">جارٍ تحديد الدولة تلقائيًا...</div><button id="confirm" disabled>تأكيد ومتابعة</button><div class="status" id="status">يرجى الانتظار لحظات.</div></main>
<script>(function(){const tg=window.Telegram&&window.Telegram.WebApp;if(tg){tg.ready();tg.expand()}const button=document.getElementById('confirm'),label=document.getElementById('country'),status=document.getElementById('status');let detected=null;const names=new Intl.DisplayNames(['ar'],{type:'region'});async function detect(){try{let data=null;try{const response=await fetch('https://ipapi.co/json/',{cache:'no-store'});if(response.ok)data=await response.json()}catch(e){}if(!data||!data.country_code){const response=await fetch('https://ipwho.is/',{cache:'no-store'});if(!response.ok)throw Error('geo');const fallback=await response.json();if(!fallback.success)throw Error('geo');data={country_code:fallback.country_code,currency:fallback.currency&&fallback.currency.code,country_name:fallback.country}}const code=String(data.country_code||'').toUpperCase(),currency=String(data.currency||'').toUpperCase();if(!/^[A-Z]{2}$/.test(code)||!/^[A-Z]{3}$/.test(currency))throw Error('invalid');detected={country_code:code,country_name:names.of(code)||data.country_name||code,currency};label.textContent='الدولة المحددة: '+detected.country_name+' ('+currency+')';status.textContent='راجع الدولة ثم اضغط على تأكيد ومتابعة.';button.disabled=false}catch(e){label.textContent='تعذر تحديد الدولة تلقائيًا';status.textContent='تعذر تحديد الدولة من خدمات الموقع. أعد تحميل الصفحة وحاول مرة أخرى.'}}button.addEventListener('click',async function(){if(!detected){status.textContent='لم نتمكن من تحديد الدولة. أعد تحميل الصفحة وحاول مرة أخرى.';return}if(!tg||!tg.initData){status.textContent='افتح الصفحة من داخل بوت Hoot Pay في تيليجرام.';return}button.disabled=true;status.textContent='جارٍ حفظ الدولة...';try{const response=await fetch('/country-confirmation',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data:tg.initData,country_code:detected.country_code,country_name:detected.country_name,currency:detected.currency})});const result=await response.json();if(!response.ok||!result.ok)throw new Error(result.message||'save_failed');document.querySelector('.title').textContent='تم تأكيد دولتك بنجاح';status.textContent='تم حفظ الدولة وعملة حسابك. يمكنك العودة إلى البوت والمتابعة.';button.textContent='تم التأكيد ✓';if(tg.HapticFeedback)tg.HapticFeedback.notificationOccurred('success');setTimeout(()=>{try{tg.close()}catch(e){}},1800)}catch(e){button.disabled=false;status.textContent=e.message==='save_failed'?'تعذر حفظ بيانات الدولة. حاول مرة أخرى.':'حدث خطأ أثناء التأكيد. حاول مرة أخرى.'}});detect()})();</script></body></html>'''

def send_country_prompt(chat_id):
    url = os.getenv('COUNTRY_WEBAPP_URL', '').strip() or ((request.host_url or '').rstrip('/') + '/country-confirmation')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        send(chat_id, '🌍 <b>تأكيد الدولة مطلوب</b>\n\nرابط صفحة التأكيد غير مضبوط. يرجى التواصل مع الدعم.')
        return
    send(chat_id, '🌍 <b>تأكيد الدولة مطلوب</b>\n\nتأكيد الدولة مطلوب مرة واحدة فقط. اضغط الزر لفتح صفحة التأكيد، وبعد نجاح الحفظ ستتمكن من استخدام البوت بشكل طبيعي.', [[{'text':'🌍 تأكيد الدولة والمتابعة','web_app':{'url':url}}]])

def process_country_webapp_message(uid, chat_id, message):
    if message.get('chat', {}).get('type') != 'private': send(chat_id, '⚠️ تأكيد الدولة متاح من المحادثة الخاصة مع البوت فقط.'); return
    try: payload = json.loads(message.get('web_app_data', {}).get('data', ''))
    except Exception: send(chat_id, '❌ بيانات التأكيد غير صالحة. افتح صفحة التأكيد وحاول مرة أخرى.'); return
    if not isinstance(payload, dict) or payload.get('action') != 'confirm_country': send(chat_id, '❌ طلب التأكيد غير صالح.'); return
    if not verify_telegram_webapp_init_data(payload.get('init_data', ''), uid): send(chat_id, '🔒 تعذر التحقق من جلسة تيليجرام. افتح صفحة التأكيد من زر البوت وحاول مرة أخرى.'); return
    country = {key: payload.get(key) for key in ('country_code', 'country_name', 'currency')}
    if not save_confirmed_country(uid, country): send(chat_id, '⚠️ لم نتمكن من حفظ الدولة بشكل دائم. لم يتم تفعيل الحساب؛ حاول مرة أخرى بعد التأكد من اتصال قاعدة البيانات.'); return
    send(chat_id, '✅ <b>تم تأكيد دولتك وحفظها بنجاح!</b>\n\nالدولة: ' + esc(country['country_name']) + '\nعملة الحساب: ' + esc(country['currency']) + '\n\nتقدر تستخدم Hoot Pay دلوقتي، ومش هنطلب منك تأكيد الدولة مرة تانية.', bottom=True)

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

def get_marketplace_commission_rate():
    value = db_get("hootpay:marketplace:commission_rate", 10)
    try:
        rate = float(value)
        return rate if 0 <= rate <= 100 else 10
    except:
        return 10

def get_marketplace_commission_total():
    value = db_get("hootpay:marketplace:commission_total", 0)
    try:
        return round(max(0, float(value)), 2)
    except:
        return 0


MARKETPLACE_SETTLEMENT_LUA = """
local marker = redis.call('GET', KEYS[1])
local action = ARGV[2]
if marker then
    if marker == action then return 2 else return 0 end
end

-- Locate the exact pending order before changing any balance or stock.
local pending_raw = redis.call('GET', KEYS[7])
local pending = pending_raw and cjson.decode(pending_raw) or {}
local pending_index = nil
for i, candidate in ipairs(pending) do
    local same_id = tostring(candidate.oid or '') == ARGV[1]
    local legacy_match = (candidate.oid == nil or candidate.oid == '')
        and tostring(candidate.uid or '') == ARGV[14]
        and tostring(candidate.pid or '') == ARGV[11]
        and tonumber(candidate.price) == tonumber(ARGV[10])
    if same_id or legacy_match then pending_index = i break end
end
if not pending_index then return -5 end

-- Decode and validate every record before writing anything.
local buyer_raw = redis.call('GET', KEYS[2])
if not buyer_raw then return -1 end
local buyer = cjson.decode(buyer_raw)
local seller, total, ledger, products
if action == 'done' then
    local seller_raw = redis.call('GET', KEYS[3])
    if not seller_raw then return -2 end
    seller = cjson.decode(seller_raw)
    local total_raw = redis.call('GET', KEYS[4])
    total = total_raw and tonumber(cjson.decode(total_raw)) or 0
    local ledger_raw = redis.call('GET', KEYS[5])
    ledger = ledger_raw and cjson.decode(ledger_raw) or {}
else
    local products_raw = redis.call('GET', KEYS[6])
    if not products_raw then return -3 end
    products = cjson.decode(products_raw)
end

local price = tonumber(ARGV[10]) or 0
buyer.held = math.max(0, (tonumber(buyer.held) or 0) - price)
if action == 'done' then
    local orders = buyer.orders or {}
    table.insert(orders, cjson.decode(ARGV[7]))
    buyer.orders = orders
    seller.earnings = math.floor(((tonumber(seller.earnings) or 0) + (tonumber(ARGV[6]) or 0)) * 100 + 0.5) / 100
    total = math.floor((total + (tonumber(ARGV[5]) or 0)) * 100 + 0.5) / 100
    table.insert(ledger, {order=ARGV[1], seller=ARGV[12], gross=tonumber(ARGV[3]), rate=tonumber(ARGV[4]), commission=tonumber(ARGV[5]), seller_net=tonumber(ARGV[6]), time=tonumber(ARGV[13])})
else
    buyer.topup = (tonumber(buyer.topup) or 0) + (tonumber(ARGV[8]) or 0)
    buyer.earnings = (tonumber(buyer.earnings) or 0) + (tonumber(ARGV[9]) or 0)
    local found = false
    for _, product in ipairs(products) do
        if tostring(product.id) == ARGV[11] then
            product.stock = (tonumber(product.stock) or 0) + 1
            found = true
            break
        end
    end
    if not found then return -4 end
end

if action == 'done' then
    redis.call('SET', KEYS[3], cjson.encode(seller))
    redis.call('SET', KEYS[4], cjson.encode(total))
    redis.call('SET', KEYS[5], cjson.encode(ledger))
else
    redis.call('SET', KEYS[6], cjson.encode(products))
end
table.remove(pending, pending_index)
redis.call('SET', KEYS[7], cjson.encode(pending))
redis.call('SET', KEYS[2], cjson.encode(buyer))
redis.call('SET', KEYS[1], action)
return 1
"""

def settle_marketplace_order_atomic(order, action):
    if not redis or REDIS_DOWN or not order.get("seller"):
        return 0
    try:
        order_id = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        gross = round(float(order.get("price", 0)), 2)
        rate = float(order.get("commission_rate", 10))
        if not 0 <= rate <= 100 or gross <= 0:
            return 0
        fee = round(gross * rate / 100, 2)
        seller_net = round(gross - fee, 2)
        buyer_order = {"name": order.get("name", ""), "price": gross, "status": "done"}
        result = redis.eval(
            MARKETPLACE_SETTLEMENT_LUA,
            keys=[
                f"hootpay:marketplace:settlement:{order_id}",
                f"hootpay:user:{order['uid']}",
                f"hootpay:user:{order['seller']}",
                "hootpay:marketplace:commission_total",
                "hootpay:marketplace:commission_ledger",
                "hootpay:products",
                "hootpay:pending_orders"
            ],
            args=[
                order_id, action, str(gross), str(rate), str(fee),
                str(seller_net), json.dumps(buyer_order, ensure_ascii=False),
                str(order.get("use_top", 0)), str(order.get("use_earn", 0)),
                str(gross), str(order.get("pid", "")), str(order["seller"]),
                str(int(time.time())), str(order.get("uid", ""))
            ]
        )
        return int(result)
    except Exception:
        print("MARKETPLACE ATOMIC SETTLEMENT FAILED")
        return 0


MARKETPLACE_PURCHASE_LUA = """
local user_raw = redis.call('GET', KEYS[1])
if not user_raw then return -3 end
local user = cjson.decode(user_raw)
local products_raw = redis.call('GET', KEYS[2])
if not products_raw then return -4 end
local products = cjson.decode(products_raw)
local orders_raw = redis.call('GET', KEYS[3])
local orders = orders_raw and cjson.decode(orders_raw) or {}
local product = nil
for _, candidate in ipairs(products) do
    if tostring(candidate.id) == ARGV[2] then
        product = candidate
        break
    end
end
if not product then return -4 end
if (tonumber(product.stock) or 0) <= 0 then return -2 end
local seller = product.seller
if seller ~= nil and seller ~= cjson.null and tostring(seller) == ARGV[1] then return -5 end
local price = math.floor((tonumber(product.price) or 0) * 100 + 0.5) / 100
if price <= 0 then return -6 end
local topup = tonumber(user.topup) or 0
local earnings = tonumber(user.earnings) or 0
if topup + earnings < price then return -1 end
local use_top = math.min(topup, price)
local use_earn = price - use_top
user.topup = math.floor((topup - use_top) * 100 + 0.5) / 100
user.earnings = math.floor((earnings - use_earn) * 100 + 0.5) / 100
user.held = math.floor(((tonumber(user.held) or 0) + price) * 100 + 0.5) / 100
product.stock = (tonumber(product.stock) or 0) - 1
local order = {
    oid=ARGV[3], uid=ARGV[1], pid=ARGV[2], name=tostring(product.name or ''),
    price=price, use_top=use_top, use_earn=use_earn
}
if seller ~= nil and seller ~= cjson.null and tostring(seller) ~= '' then
    order.seller = tostring(seller)
    order.commission_rate = tonumber(ARGV[4]) or 10
end
table.insert(orders, order)
redis.call('SET', KEYS[1], cjson.encode(user))
redis.call('SET', KEYS[2], cjson.encode(products))
redis.call('SET', KEYS[3], cjson.encode(orders))
return cjson.encode(order)
"""

def purchase_product_atomic(uid, pid, oid):
    if not redis or REDIS_DOWN:
        return None, "database"
    try:
        get_user(str(uid))
        rate=get_marketplace_commission_rate()
        result=redis.eval(
            MARKETPLACE_PURCHASE_LUA,
            keys=[f"hootpay:user:{uid}", "hootpay:products", "hootpay:pending_orders"],
            args=[str(uid), str(pid), str(oid), str(rate)]
        )
        if isinstance(result, bytes): result=result.decode()
        if isinstance(result, str):
            try:
                parsed=json.loads(result)
                if isinstance(parsed, dict):
                    return parsed, None
                code=int(parsed)
            except Exception:
                try: code=int(result)
                except Exception: return None, "failed"
        else:
            try: code=int(result)
            except Exception: return None, "failed"
        return None, {-1:"balance", -2:"stock", -3:"user", -4:"product", -5:"self", -6:"price"}.get(code, "failed")
    except Exception:
        print("MARKETPLACE PURCHASE FAILED")
        return None, "database"

REGULAR_ORDER_SETTLEMENT_LUA = """
local marker = redis.call('GET', KEYS[1])
local action = ARGV[2]
if marker then
    if marker == action then return 2 else return 0 end
end
local pending_raw = redis.call('GET', KEYS[2])
local pending = pending_raw and cjson.decode(pending_raw) or {}
local found, order = nil, nil
for i, candidate in ipairs(pending) do
    local same_id = tostring(candidate.oid or '') == ARGV[1]
    local legacy_match = (candidate.oid == nil or candidate.oid == '')
        and tostring(candidate.uid or '') == ARGV[5]
        and tostring(candidate.pid or '') == ARGV[6]
        and tonumber(candidate.price) == tonumber(ARGV[7])
    if same_id or legacy_match then found, order = i, candidate break end
end
if not found then return 0 end
local buyer_raw = redis.call('GET', KEYS[3])
if not buyer_raw then return -1 end
local buyer = cjson.decode(buyer_raw)
local products_raw = redis.call('GET', KEYS[4])
if not products_raw then return -2 end
local products = cjson.decode(products_raw)
local price = tonumber(order.price) or 0
buyer.held = math.floor(math.max(0, (tonumber(buyer.held) or 0) - price) * 100 + 0.5) / 100
if action == 'done' then
    local orders = buyer.orders or {}
    table.insert(orders, {name=tostring(order.name or ''), price=price, status='done'})
    buyer.orders = orders
elseif action == 'rejected' then
    buyer.topup = math.floor(((tonumber(buyer.topup) or 0) + (tonumber(order.use_top) or 0)) * 100 + 0.5) / 100
    buyer.earnings = math.floor(((tonumber(buyer.earnings) or 0) + (tonumber(order.use_earn) or 0)) * 100 + 0.5) / 100
    local restored = false
    for _, product in ipairs(products) do
        if tostring(product.id) == tostring(order.pid) then
            product.stock = (tonumber(product.stock) or 0) + 1
            restored = true
            break
        end
    end
    if not restored then return -3 end
else
    return -4
end
table.remove(pending, found)
redis.call('SET', KEYS[2], cjson.encode(pending))
redis.call('SET', KEYS[3], cjson.encode(buyer))
if action == 'rejected' then redis.call('SET', KEYS[4], cjson.encode(products)) end
redis.call('SET', KEYS[1], action)
return 1
"""

def settle_regular_order_atomic(order, action):
    if not redis or REDIS_DOWN or action not in ("done", "rejected"):
        return 0
    try:
        oid = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        result = redis.eval(
            REGULAR_ORDER_SETTLEMENT_LUA,
            keys=[
                f"hootpay:orders:settlement:{oid}",
                "hootpay:pending_orders",
                f"hootpay:user:{order['uid']}",
                "hootpay:products"
            ],
            args=[
                oid, action, "", "", str(order.get("uid", "")),
                str(order.get("pid", "")), str(order.get("price", 0))
            ]
        )
        return int(result)
    except Exception:
        print("REGULAR ORDER SETTLEMENT FAILED")
        return 0

TOPUP_SUBMIT_LUA = """
local raw=redis.call('GET',KEYS[1])
local list=raw and cjson.decode(raw) or {}
local item=cjson.decode(ARGV[1])
for _,existing in ipairs(list) do
    if tostring(existing.uid or '')==tostring(item.uid or '')
        and tostring(existing.method or '')==tostring(item.method or '')
        and tostring(existing.proof or '')==tostring(item.proof or '')
        and tonumber(existing.amount)==tonumber(item.amount) then return 2 end
end
table.insert(list,item)
redis.call('SET',KEYS[1],cjson.encode(list))
return 1
"""

WITHDRAW_SUBMIT_LUA = """
local user_raw=redis.call('GET',KEYS[1])
if not user_raw then return -1 end
local user=cjson.decode(user_raw)
local amount=tonumber(ARGV[2]) or 0
local earnings=tonumber(user.earnings) or 0
if amount<=0 then return -2 end
local raw=redis.call('GET',KEYS[2])
local list=raw and cjson.decode(raw) or {}
local item=cjson.decode(ARGV[1])
for _,existing in ipairs(list) do
    if tostring(existing.uid or '')==tostring(item.uid or '')
        and tostring(existing.method or '')==tostring(item.method or '')
        and tostring(existing.number or '')==tostring(item.number or '')
        and tonumber(existing.amount)==amount then return 2 end
end
if earnings<amount then return -2 end
table.insert(list,item)
user.earnings=math.floor((earnings-amount)*100+0.5)/100
redis.call('SET',KEYS[1],cjson.encode(user))
redis.call('SET',KEYS[2],cjson.encode(list))
return 1
"""

FINANCIAL_REVIEW_LUA = """
local marker=redis.call('GET',KEYS[1])
local action=ARGV[2]
if marker then
    if marker==action then return 2 else return 0 end
end
local raw=redis.call('GET',KEYS[2])
local list=raw and cjson.decode(raw) or {}
local idx,item=nil,nil
for i,v in ipairs(list) do
    if tostring(v.oid or '')==ARGV[1] then idx,item=i,v break end
end
if not idx then return 0 end
if ARGV[3]=='topup' and action=='approve' then
    local ur=redis.call('GET',KEYS[3])
    local u=ur and cjson.decode(ur) or {id=tostring(item.uid),topup=0,earnings=0,held=0,orders={}}
    u.topup=(tonumber(u.topup) or 0)+(tonumber(item.amount) or 0)
    redis.call('SET',KEYS[3],cjson.encode(u))
elseif ARGV[3]=='withdraw' and action=='reject' then
    local ur=redis.call('GET',KEYS[3])
    if not ur then return -1 end
    local u=cjson.decode(ur)
    u.earnings=(tonumber(u.earnings) or 0)+(tonumber(item.amount) or 0)
    redis.call('SET',KEYS[3],cjson.encode(u))
end
table.remove(list,idx)
redis.call('SET',KEYS[2],cjson.encode(list))
redis.call('SET',KEYS[1],action)
return 1
"""

def submit_topup_atomic(item):
    if not redis or REDIS_DOWN: return False
    try:
        r=redis.eval(TOPUP_SUBMIT_LUA,keys=["hootpay:pending_topup"],args=[json.dumps(item,ensure_ascii=False)])
        return int(r) == 1
    except Exception:
        print("TOPUP SUBMIT FAILED")
        return False

def submit_withdraw_atomic(item):
    if not redis or REDIS_DOWN: return False, "database"
    try:
        r=redis.eval(WITHDRAW_SUBMIT_LUA,keys=[f"hootpay:user:{item['uid']}","hootpay:pending_withdraw"],args=[json.dumps(item,ensure_ascii=False),str(item["amount"])])
        code=int(r)
        return (True,None) if code==1 else (False,"duplicate" if code==2 else ("balance" if code==-2 else "database"))
    except Exception:
        print("WITHDRAW SUBMIT FAILED")
        return False, "database"

def review_financial_atomic(kind,oid,action,uid):
    if not redis or REDIS_DOWN or kind not in ("topup","withdraw") or action not in ("approve","reject"): return 0
    keylist="hootpay:pending_topup" if kind=="topup" else "hootpay:pending_withdraw"
    try:
        r=redis.eval(
            FINANCIAL_REVIEW_LUA,
            keys=[f"hootpay:financial-review:{kind}:{oid}",keylist,f"hootpay:user:{uid}"],
            args=[str(oid),action,kind]
        )
        return int(r)
    except Exception:
        print("FINANCIAL REVIEW FAILED")
        return 0

MARKETPLACE_SELL_SUBMIT_LUA = """
local item = cjson.decode(ARGV[1])
local pending_raw = redis.call('GET', KEYS[1])
local pending = pending_raw and cjson.decode(pending_raw) or {}
local products_raw = redis.call('GET', KEYS[2])
local products = products_raw and cjson.decode(products_raw) or {}
local platform = string.lower(tostring(item.platform or ''))
local username = string.lower(tostring(item.username or ''))
if platform == '' or username == '' then return -2 end
for _, candidate in ipairs(pending) do
    if string.lower(tostring(candidate.platform or '')) == platform
        and string.lower(tostring(candidate.username or '')) == username then return -1 end
end
for _, product in ipairs(products) do
    if string.lower(tostring(product.seller_platform or '')) == platform
        and string.lower(tostring(product.seller_username or '')) == username then return -1 end
end
table.insert(pending, item)
redis.call('SET', KEYS[1], cjson.encode(pending))
return 1
"""

MARKETPLACE_SELL_REVIEW_LUA = """
local marker = redis.call('GET', KEYS[1])
local action = ARGV[2]
if marker then
    if marker == action then return 2 else return 0 end
end
local pending_raw = redis.call('GET', KEYS[2])
local pending = pending_raw and cjson.decode(pending_raw) or {}
local found = nil
for i, candidate in ipairs(pending) do
    if tostring(candidate.oid or '') == ARGV[1] then
        found = i
        break
    end
end
if not found then return 0 end
if action == 'accept' then
    local product = cjson.decode(ARGV[3])
    local platform = string.lower(tostring(product.seller_platform or ''))
    local username = string.lower(tostring(product.seller_username or ''))
    for i, candidate in ipairs(pending) do
        if i ~= found and string.lower(tostring(candidate.platform or '')) == platform
            and string.lower(tostring(candidate.username or '')) == username then return -2 end
    end
    local products_raw = redis.call('GET', KEYS[3])
    local products = products_raw and cjson.decode(products_raw) or {}
    for _, candidate in ipairs(products) do
        if string.lower(tostring(candidate.seller_platform or '')) == platform
            and string.lower(tostring(candidate.seller_username or '')) == username then return -2 end
    end
    table.insert(products, product)
    redis.call('SET', KEYS[3], cjson.encode(products))
end
table.remove(pending, found)
redis.call('SET', KEYS[2], cjson.encode(pending))
redis.call('SET', KEYS[1], action)
return 1
"""

def submit_pending_sell_atomic(item):
    if not redis or REDIS_DOWN: return 0
    try:
        result=redis.eval(
            MARKETPLACE_SELL_SUBMIT_LUA,
            keys=["hootpay:pending_sell", "hootpay:products"],
            args=[json.dumps(item, ensure_ascii=False)]
        )
        return int(result)
    except Exception:
        print("MARKETPLACE SELL SUBMIT FAILED")
        return 0

def review_pending_sell_atomic(oid, action, product=None):
    if not redis or REDIS_DOWN or action not in ("accept", "reject"): return 0
    try:
        result=redis.eval(
            MARKETPLACE_SELL_REVIEW_LUA,
            keys=[f"hootpay:marketplace:sell-review:{oid}", "hootpay:pending_sell", "hootpay:products"],
            args=[str(oid), action, json.dumps(product or {}, ensure_ascii=False)]
        )
        return int(result)
    except Exception:
        print("MARKETPLACE SELL REVIEW FAILED")
        return 0

def claim_marketplace_settlement(oid):
    if not redis or REDIS_DOWN:
        return False
    try:
        result = redis.set(f"hootpay:marketplace:settlement:{oid}", "processing", nx=True)
        return result in (True, "OK", b"OK")
    except Exception:
        return False

def finish_marketplace_settlement(oid):
    if not redis or REDIS_DOWN:
        return False
    try:
        redis.set(f"hootpay:marketplace:settlement:{oid}", "done")
        return True
    except Exception:
        return False


# BoomPay customer storefront: cached provider catalog + Manual-only order flow.
BOOMPAY_CATALOG_KEY = "hootpay:boompay:catalog"
BOOMPAY_PENDING_KEY = "hootpay:boompay:pending_orders"
BOOMPAY_HISTORY_KEY = "hootpay:boompay:orders"

def boompay_catalog_metadata_diagnostic(payload):
    """Build an admin-only, read-only report of provider-supplied product metadata."""
    products = extract_product_list(payload)
    fields = ("duration", "warranty", "stock", "description")
    counts = {field: sum(1 for item in products if item.get(field) is not None and item.get(field) != "")
              for field in fields}
    lines = [
        "📋 <b>فحص بيانات الكتالوج القادمة من API</b>",
        f"إجمالي المنتجات المستلمة: <b>{len(products)}</b>",
        "الحقول الموجودة على مستوى الكتالوج: " + " | ".join(
            f"{field}: {counts[field]}" for field in fields
        ),
    ]
    matches = [
        item for item in products
        if "elevenlabs" in str(item.get("name") or item.get("title") or "").lower()
    ]
    if not matches:
        lines.extend(["", "⚠️ لم يتم العثور على منتج ElevenLabs في رد API الحالي."])
        return "\n".join(lines)
    for item in matches[:3]:
        name = str(item.get("name") or item.get("title") or "بدون اسم")[:120]
        product_id = str(item.get("id") or item.get("product_id") or "غير موجود")[:80]
        lines.extend(["", f"💎 <b>{esc(name)}</b>", f"ID: <code>{esc(product_id)}</code>"])
        for field in ("duration", "warranty", "stock"):
            value = item.get(field)
            shown = "غير موجود في رد API" if value is None or value == "" else str(value)[:180]
            lines.append(f"{field}: {esc(shown)}")
        description = item.get("description")
        if isinstance(description, str) and description.strip():
            lines.append(f"description: موجود ({len(description)} حرف)")
            lines.append("<code>" + esc(description[:350]) + ("…" if len(description) > 350 else "") + "</code>")
        else:
            lines.append("description: غير موجود أو ليس نصًا")
        lines.append("مفاتيح المنتج الخام: " + esc(", ".join(sorted(str(key)[:50] for key in item.keys())[:30])))
        bonus_keys = [
            key for key in item
            if any(term in str(key).lower() for term in ("bonus", "point", "reward", "coupon", "promo"))
        ]
        if bonus_keys:
            lines.append("حقول محتملة للبونص/الكوبون: " + esc(", ".join(
                f"{key}={str(item.get(key))[:100]}" for key in bonus_keys[:8]
            )))
        else:
            lines.append("حقول واضحة للبونص/النقاط/الكوبون: غير موجودة")
    return "\n".join(lines)


def refresh_boompay_catalog():
    if not redis or REDIS_DOWN:
        raise BoomPayError("Durable storage is unavailable.")
    from boompay_client import fetch_usd_egp_rate, calculate_customer_price, margin_for_channel
    payload = build_boompay_client().get_products()
    raw_products = [normalize_product(item) for item in extract_product_list(payload)]
    rate, rate_date = fetch_usd_egp_rate()
    items = []
    for product in raw_products:
        if product["available"] is not True:
            continue
        stock = product.get("stock")
        if stock is not None:
            try:
                if int(stock) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
        if product["currency"].upper() != "USD":
            continue
        price = calculate_customer_price(product["price_usd"], rate, margin_for_channel("telegram"))
        product["customer_price_egp"] = str(price)
        product["fx_rate"] = str(rate)
        product["fx_date"] = rate_date
        items.append(product)
    snapshot = {"updated_at": int(time.time()), "version": uuid.uuid4().hex[:8], "fx_rate": str(rate),
                "fx_date": rate_date, "products": items}
    redis.set(BOOMPAY_CATALOG_KEY, json.dumps(snapshot, ensure_ascii=False))
    return snapshot

def get_boompay_catalog():
    if not redis or REDIS_DOWN:
        return None
    try:
        value = redis.get(BOOMPAY_CATALOG_KEY)
        if isinstance(value, bytes): value = value.decode("utf-8")
        return json.loads(value) if value else None
    except Exception:
        return None

def get_boompay_pending():
    return get_list(BOOMPAY_PENDING_KEY)

def claim_boompay_provider_submission_atomic(oid, now=None):
    """Atomically claim one provider POST attempt; disabled while Manual is effective."""
    if get_boompay_fulfillment_mode() != "automatic" or not redis or REDIS_DOWN:
        return None
    try:
        timestamp = int(time.time() if now is None else now)
        result = redis.eval(
            BOOMPAY_SUBMISSION_LUA,
            keys=[BOOMPAY_PENDING_KEY, "hootpay:settings:boompay_fulfillment_mode"],
            args=[str(oid), "claim", str(timestamp), "", ""]
        )
        if isinstance(result, bytes):
            result = result.decode("utf-8")
        if isinstance(result, str) and result.startswith("{"):
            value = json.loads(result)
            if not isinstance(value, dict):
                return None
            # Lua also returns the existing order when it is already accepted;
            # that is a result to inspect, never permission to send another POST.
            if value.get("provider_submission_state") != "submitting":
                return None
            if int(value.get("last_submission_attempt_at") or 0) != timestamp:
                return None
            return value
        return None
    except Exception:
        print("BOOMPAY SUBMISSION CLAIM FAILED")
        return None



def mark_boompay_submission_blocked_atomic(oid, reason, now=None):
    allowed = {"CUSTOMER_DATA_DECRYPTION_FAILED", "INPUT_VALIDATION_FAILED",
               "PROVIDER_NOT_CONFIGURED"}
    if reason not in allowed:
        return False
    return _update_boompay_submission_atomic(
        oid, "blocked", provider_code=reason, now=now
    )


def mark_boompay_submission_uncertain_atomic(oid, now=None):
    """Persist an ambiguous POST outcome without changing its idempotency key."""
    return _update_boompay_submission_atomic(oid, "uncertain", now=now)


def mark_boompay_submission_accepted_atomic(oid, provider_order, now=None):
    """Persist the provider code/status after a documented accepted response."""
    if not isinstance(provider_order, dict):
        return False
    code = str(provider_order.get("code") or "").strip()
    status = str(provider_order.get("status") or "").strip().upper()
    if not code or not status or len(code) > 160 or len(status) > 80:
        return False
    return _update_boompay_submission_atomic(
        oid, "accepted", provider_code=code, provider_status=status, now=now
    )



def submit_boompay_provider_order(oid):
    """Submit one reserved order only when the global Automatic gate is truly open."""
    if get_boompay_fulfillment_mode() != "automatic":
        return {"status": "locked_manual"}
    order = claim_boompay_provider_submission_atomic(oid)
    if not order:
        return {"status": "not_claimed"}
    customer_data = decrypt_boompay_customer_data(order)
    if customer_data is None:
        mark_boompay_submission_blocked_atomic(oid, "CUSTOMER_DATA_DECRYPTION_FAILED")
        return {"status": "blocked", "reason": "customer_data_unavailable"}
    try:
        required_fields = json.loads(order.get("required_fields_json") or "[]")
    except (TypeError, ValueError):
        mark_boompay_submission_blocked_atomic(oid, "INPUT_VALIDATION_FAILED")
        return {"status": "blocked", "reason": "product_metadata_invalid"}
    if not isinstance(required_fields, list):
        mark_boompay_submission_blocked_atomic(oid, "INPUT_VALIDATION_FAILED")
        return {"status": "blocked", "reason": "product_metadata_invalid"}
    product = {
        "provider_id": order.get("provider_id"),
        "delivery_type": order.get("delivery_type", ""),
        "input_key": order.get("input_key", ""),
        "required_fields": required_fields,
    }
    supplier_product = (str(product["delivery_type"]).strip().lower() == "supplier"
                        or bool(str(product["input_key"]).strip()))
    try:
        if supplier_product:
            if isinstance(customer_data, dict):
                customer_input = customer_data.get(product["input_key"])
            else:
                customer_input = customer_data if isinstance(customer_data, str) else None
            payload = build_order_payload(product, quantity=1, customer_input=customer_input)
        else:
            required = product["required_fields"]
            payload = build_order_payload(
                product, quantity=1,
                customer_data=customer_data if required else None
            )
    except (TypeError, ValueError):
        mark_boompay_submission_blocked_atomic(oid, "INPUT_VALIDATION_FAILED")
        return {"status": "blocked", "reason": "customer_input_invalid"}
    try:
        client = build_boompay_client()
    except BoomPayNotConfigured:
        mark_boompay_submission_blocked_atomic(oid, "PROVIDER_NOT_CONFIGURED")
        return {"status": "blocked", "reason": "provider_not_configured"}
    try:
        response = client.create_order(payload, order["provider_idempotency_key"])
        provider_order = extract_order(response)
        if not mark_boompay_submission_accepted_atomic(oid, provider_order):
            mark_boompay_submission_uncertain_atomic(oid)
            return {"status": "uncertain"}
        return {"status": "accepted", "provider_status": provider_order["status"]}
    except (BoomPayUncertainResult, BoomPayConflict):
        mark_boompay_submission_uncertain_atomic(oid)
        return {"status": "uncertain"}
    except BoomPayError:
        # Until the provider exposes a documented reconciliation operation,
        # fail closed and retain the same idempotency key for safe recovery.
        mark_boompay_submission_uncertain_atomic(oid)
        return {"status": "uncertain"}
    except Exception:
        mark_boompay_submission_uncertain_atomic(oid)
        return {"status": "uncertain"}


def _update_boompay_submission_atomic(oid, action, provider_code="", provider_status="", now=None):
    if not redis or REDIS_DOWN or action not in ("uncertain", "accepted", "blocked"):
        return False
    try:
        timestamp = int(time.time() if now is None else now)
        result = redis.eval(
            BOOMPAY_SUBMISSION_LUA,
            keys=[BOOMPAY_PENDING_KEY, "hootpay:settings:boompay_fulfillment_mode"],
            args=[str(oid), action, str(timestamp), str(provider_code), str(provider_status)]
        )
        if isinstance(result, bytes):
            result = result.decode("utf-8")
        return str(result) in ("1", "2")
    except Exception:
        print("BOOMPAY SUBMISSION UPDATE FAILED")
        return False


BOOMPAY_SUBMISSION_LUA = """
local pending_raw=redis.call('GET',KEYS[1])
if not pending_raw then return 0 end
local pending=cjson.decode(pending_raw)
local idx,order=nil,nil
for i,v in ipairs(pending) do
  if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
local action=ARGV[2]
local state=tostring(order.provider_submission_state or 'not_submitted')
local now=tonumber(ARGV[3]) or 0
if action=='claim' then
  local mode=redis.call('GET',KEYS[2])
  if mode~='automatic' then return -4 end
  if not order.provider_idempotency_key or tostring(order.provider_idempotency_key)=='' then return -3 end
  if state=='accepted' then return cjson.encode(order) end
  if state=='submitting' and now-(tonumber(order.submission_started_at) or now)<90 then return -2 end
  if state=='uncertain' and now-(tonumber(order.submission_uncertain_at) or now)<30 then return -2 end
  if state~='not_submitted' and state~='uncertain' and state~='submitting' then return -3 end
  order.provider_submission_state='submitting'
  order.submission_started_at=now
  order.last_submission_attempt_at=now
  order.provider_submission_attempts=(tonumber(order.provider_submission_attempts) or 0)+1
elseif action=='uncertain' then
  if state=='accepted' then return 2 end
  if state~='submitting' then return 0 end
  order.provider_submission_state='uncertain'
  order.submission_uncertain_at=now
elseif action=='accepted' then
  if state=='accepted' then
    if tostring(order.provider_order_code or '')==ARGV[4] then return 2 end
    return -5
  end
  if state~='submitting' and state~='uncertain' then return 0 end
  order.provider_submission_state='accepted'
  order.provider_order_code=ARGV[4]
  order.provider_order_status=ARGV[5]
  order.provider_accepted_at=now
elseif action=='blocked' then
  if state~='submitting' then return 0 end
  order.provider_submission_state='blocked'
  order.provider_submission_error=ARGV[4]
  order.provider_submission_blocked_at=now
else
  return -6
end
pending[idx]=order
redis.call('SET',KEYS[1],cjson.encode(pending))
if action=='claim' then return cjson.encode(order) end
return 1
"""

def get_boompay_fulfillment_mode():
    """Return the effective global mode; fail closed to Manual."""
    if not redis or REDIS_DOWN:
        return "manual"
    try:
        value = redis.get("hootpay:settings:boompay_fulfillment_mode")
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        # Automatic is intentionally locked until submission, recovery,
        # polling, delivery, and refund paths have all been implemented.
        return "manual" if value != "automatic" else "manual"
    except Exception:
        return "manual"


def get_boompay_automatic_readiness():
    """Return non-secret operational checks; this report never unlocks Automatic."""
    storage_ready = False
    if redis and not REDIS_DOWN:
        try:
            ping = getattr(redis, "ping", None)
            storage_ready = bool(ping and ping())
        except Exception:
            storage_ready = False
    encryption_ready = boompay_fernet() is not None
    cron_secret_ready = bool(CRON_SECRET) and len(CRON_SECRET) >= 32
    provider_key_ready = load_boompay_api_key() is not None if storage_ready and encryption_ready else False
    return {
        "storage": storage_ready,
        "encryption": encryption_ready,
        "cron_secret": cron_secret_ready,
        "provider_key": provider_key_ready,
        # These require external platform/provider verification and cannot be
        # inferred from environment variables or a successful build.
        "scheduler": _qstash_configuration_ready(),
        "provider_wallet": None,
        "live_lifecycle": False,
        "activation_info_schema": False,
        "effective_mode": get_boompay_fulfillment_mode(),
    }


def format_boompay_readiness():
    checks = get_boompay_automatic_readiness()
    def label(value):
        if value is True:
            return "✅ مهيأ"
        if value is False:
            return "❌ غير مكتمل"
        return "⚪ يحتاج تحقق خارجي"
    rows = [
        ("اتصال Redis الدائم (Ping ناجح)", checks["storage"]),
        ("مفتاح التشفير BOOMPAY_ENCRYPTION_SECRET", checks["encryption"]),
        ("CRON_SECRET للواجهة القديمة فقط (غير مطلوب مع QStash)", checks["cron_secret"]),
        ("مفتاح BoomPay محفوظ ومشفّر", checks["provider_key"]),
        ("إعدادات Upstash QStash وتوقيع الطلبات", checks["scheduler"]),
        ("تمويل محفظة المزود", checks["provider_wallet"]),
        ("اختبار دورة الطلب والتسليم والاسترجاع", checks["live_lifecycle"]),
        ("توثيق متابعة AWAITING_ACTIVATION_INFO", checks["activation_info_schema"]),
    ]
    body = "\n".join(f"{label(value)} {name}" for name, value in rows)
    return (
        "🧪 <b>فحص جاهزية BoomPay</b>\n\n"
        + body
        + "\n\n🔒 <b>وضع التنفيذ الفعلي: يدوي فقط</b>"
        + "\nهذه الشاشة للفحص فقط ولا تفعّل التنفيذ التلقائي. "
          "يلزم التحقق من الـ Scheduler والمحفظة والاختبارات مع المزود خارج البوت."
    )


def save_boompay_fulfillment_mode(mode):
    """Persist Manual only; Automatic cannot be enabled by a setting flip."""
    if mode != "manual" or not redis or REDIS_DOWN:
        return False
    try:
        redis.set("hootpay:settings:boompay_fulfillment_mode", "manual")
        return True
    except Exception:
        return False



def find_boompay_reservation_by_oid(uid, oid):
    """Reconcile an ambiguous Redis response without trusting process-local cache."""
    if not redis:
        return None, False
    try:
        raw = redis.get(BOOMPAY_PENDING_KEY)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        pending = json.loads(raw) if raw else []
        if not isinstance(pending, list):
            return None, False
        for order in pending:
            if (isinstance(order, dict) and str(order.get("oid")) == str(oid)
                    and str(order.get("uid")) == str(uid)):
                return order, True
        return None, True
    except Exception:
        return None, False


def boompay_telegram_order_id(callback_id):
    """Stable order id for Telegram redelivery of the same purchase callback."""
    if not callback_id:
        return uuid.uuid4().hex[:16]
    return hashlib.sha256(("hootpay-bp-buy:" + str(callback_id)).encode("utf-8")).hexdigest()[:16]


BOOMPAY_RESERVE_RECOVER_LUA = """
local journal_raw=redis.call('GET',KEYS[3])
if not journal_raw then return -2 end
local journal=cjson.decode(journal_raw)
local missing='__HOOTPAY_REDIS_KEY_MISSING__'
local function current(key)
 local value=redis.call('GET',key)
 if not value then return missing end
 return value
end
local user_now=current(KEYS[1])
local pending_now=current(KEYS[2])
local user_before=journal.user_before or missing
local pending_before=journal.pending_before or missing
local user_after=journal.user_after
local pending_after=journal.pending_after
if user_now==user_after and pending_now==pending_after then
 redis.call('DEL',KEYS[3])
 return cjson.encode(journal.order)
end
local user_safe=(user_now==user_before or user_now==user_after)
local pending_safe=(pending_now==pending_before or pending_now==pending_after)
if not user_safe or not pending_safe then return -1 end
if user_before==missing then redis.call('DEL',KEYS[1])
else redis.call('SET',KEYS[1],user_before) end
if pending_before==missing then redis.call('DEL',KEYS[2])
else redis.call('SET',KEYS[2],pending_before) end
redis.call('DEL',KEYS[3])
return 0
"""

def recover_boompay_reservation_journal(uid, oid):
    if not redis or REDIS_DOWN:
        return None, "uncertain"
    try:
        result = redis.eval(
            BOOMPAY_RESERVE_RECOVER_LUA,
            keys=[f"hootpay:user:{uid}", BOOMPAY_PENDING_KEY,
                  f"hootpay:boompay:reserve:journal:{oid}"],
            args=[],
        )
        if isinstance(result, bytes):
            result = result.decode("utf-8")
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    return parsed, None
            except (TypeError, ValueError):
                pass
            try:
                result = int(result)
            except (TypeError, ValueError):
                return None, "uncertain"
        if int(result) == 0:
            return None, "rolled_back"
        return None, "uncertain"
    except Exception:
        return None, "uncertain"


def reserve_boompay_order_atomic(uid, product, oid, catalog_version, customer_data_enc=""):
    if not redis or REDIS_DOWN:
        return None, "database"
    try:
        get_user(str(uid))
        if REDIS_DOWN:
            return None, "database"
        # Resolve any interrupted attempt for this exact Telegram callback before
        # starting another reservation. Recovery never overwrites unrelated data.
        recovered, recovery_state = recover_boompay_reservation_journal(uid, oid)
        if recovered:
            return recovered, None
        if recovery_state == "uncertain":
            # A missing journal is normal for a new attempt; distinguish it from
            # a real conflict by checking the journal key directly.
            try:
                journal_exists = redis.get(f"hootpay:boompay:reserve:journal:{oid}")
                if journal_exists:
                    return None, "uncertain"
            except Exception:
                return None, "uncertain"
        result = redis.eval(
            BOOMPAY_RESERVE_LUA,
            keys=[f"hootpay:user:{uid}", BOOMPAY_PENDING_KEY, BOOMPAY_CATALOG_KEY,
                  BOOMPAY_HISTORY_KEY, f"hootpay:boompay:reserve:journal:{oid}"],
            args=[str(uid), json.dumps(product, ensure_ascii=False), str(oid),
                  str(int(time.time())), str(catalog_version),
                  provider_idempotency_key(oid), str(customer_data_enc)]
        )
        if isinstance(result, bytes):
            result = result.decode("utf-8")
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                return parsed, None
            try:
                code = int(parsed if parsed is not None else result)
            except (TypeError, ValueError):
                return None, "uncertain"
        else:
            try:
                code = int(result)
            except (TypeError, ValueError):
                return None, "uncertain"
        return None, {-1:"balance", -2:"duplicate", -3:"database",
                      -4:"duplicate_update", -5:"unavailable", -6:"uncertain"}.get(code, "failed")
    except Exception:
        print("BOOMPAY RESERVATION RESPONSE UNCERTAIN")
        recovered, recovery_state = recover_boompay_reservation_journal(uid, oid)
        if recovered:
            return recovered, None
        if recovery_state == "rolled_back":
            return None, "database"
        # Legacy/ambiguous result reconciliation remains read-only. Never infer
        # rollback from an absent pending entry when a journal is unresolved.
        recovered, read_confirmed = find_boompay_reservation_by_oid(uid, oid)
        if recovered:
            return recovered, None
        return None, "database" if read_confirmed and recovery_state != "uncertain" else "uncertain"


BOOMPAY_RESERVE_LUA = """
local user_raw=redis.call('GET',KEYS[1])
if not user_raw then return -3 end
local user=cjson.decode(user_raw)
local catalog_raw=redis.call('GET',KEYS[3])
if not catalog_raw then return -3 end
local catalog=cjson.decode(catalog_raw)
if tostring(catalog.version or '')~=ARGV[5] then return -3 end
local pending_raw=redis.call('GET',KEYS[2])
local pending=pending_raw and cjson.decode(pending_raw) or {}
local requested_product=cjson.decode(ARGV[2])
local product=nil
for _,candidate in ipairs(catalog.products or {}) do
  if tostring(candidate.provider_id or '')==tostring(requested_product.provider_id or '') then
    product=candidate
    break
  end
end
if not product or product.available ~= true then return -5 end
for _,v in ipairs(pending) do
  if tostring(v.oid)==ARGV[3] and tostring(v.uid)==ARGV[1] then return -4 end
end
local history_raw=redis.call('GET',KEYS[4])
local history=history_raw and cjson.decode(history_raw) or {}
for _,v in ipairs(history) do
  if tostring(v.oid)==ARGV[3] and tostring(v.uid)==ARGV[1] then return -4 end
end
for _,v in ipairs(pending) do
  if tostring(v.uid)==ARGV[1] and tostring(v.provider_id)==tostring(product.provider_id) then return -2 end
end
local price=tonumber(product.customer_price_egp)
local topup=tonumber(user.topup) or 0
local earnings=tonumber(user.earnings) or 0
local held=tonumber(user.held) or 0
if not price or price<=0 or topup<0 or earnings<0 or held<0 then return -3 end
if topup+earnings<price then return -1 end
local use_top=math.min(topup,price)
local use_earn=price-use_top
if use_top<0 or use_earn<0 or math.abs((use_top+use_earn)-price)>0.001 then return -3 end
user.topup=math.floor((topup-use_top)*100+0.5)/100
user.earnings=math.floor((earnings-use_earn)*100+0.5)/100
user.held=math.floor((held+price)*100+0.5)/100
local order={oid=ARGV[3],uid=ARGV[1],provider='boompay',
 provider_id=tostring(product.provider_id),name=tostring(product.name or product.provider_id),
 provider_usd=tostring(product.price_usd),fx_rate=tostring(product.fx_rate),
 fx_date=tostring(product.fx_date),margin_percent=5,price=price,
 delivery_type=tostring(product.delivery_type or ''),input_key=tostring(product.input_key or ''),
 required_fields_json=cjson.encode(product.required_fields or {}),
 use_top=use_top,use_earn=use_earn,status='awaiting_manual_fulfillment',
 fulfillment_mode='manual',provider_idempotency_key=ARGV[6],provider_submission_state='not_submitted',
 customer_data_enc=ARGV[7],created_at=tonumber(ARGV[4])}
table.insert(pending,order)
local user_after=cjson.encode(user)
local pending_after=cjson.encode(pending)
local missing='__HOOTPAY_REDIS_KEY_MISSING__'
local journal={uid=ARGV[1],oid=ARGV[3],
 user_before=user_raw,pending_before=pending_raw or missing,
 user_after=user_after,pending_after=pending_after,order=order}
-- The recovery record is the first write. If any subsequent Redis command
-- errors, the next retry can safely finish or roll back this exact reservation.
if redis.call('EXISTS',KEYS[5])==1 then return -6 end
redis.call('SET',KEYS[5],cjson.encode(journal))
redis.call('SET',KEYS[1],user_after)
redis.call('SET',KEYS[2],pending_after)
redis.call('DEL',KEYS[5])
return cjson.encode(order)
"""
BOOMPAY_SETTLE_LUA = """
-- Recovery only overwrites keys that still match either the exact pre-write
-- value or this journal's target. This prevents a stale snapshot from erasing
-- a later balance/history/pending update made after an interrupted settlement.
local missing='__HOOTPAY_REDIS_KEY_MISSING__'
local function current_value(key)
 local value=redis.call('GET',key)
 if not value then return missing end
 return value
end
local function can_replay(key,before_value,target_value)
 local current=current_value(key)
 return current==before_value or current==target_value
end

local journal_raw=redis.call('GET',KEYS[5])
if journal_raw then
 local journal=cjson.decode(journal_raw)
 if tostring(journal.uid or '')~=ARGV[6] then return -1 end
 if tostring(journal.action or '')~=ARGV[2]
    or tostring(journal.reference or '')~=ARGV[3]
    or tostring(journal.input_hash or '')~=ARGV[7] then return -3 end
 if not can_replay(KEYS[2],journal.pending_before,journal.pending)
    or not can_replay(KEYS[3],journal.user_before,journal.user)
    or not can_replay(KEYS[4],journal.history_before,journal.history) then
  return -4
 end
 redis.call('SET',KEYS[2],journal.pending)
 redis.call('SET',KEYS[3],journal.user)
 redis.call('SET',KEYS[4],journal.history)
 redis.call('SET',KEYS[1],journal.action)
 redis.call('DEL',KEYS[5])
 return 1
end

local marker=redis.call('GET',KEYS[1])
if marker then return 2 end

local pending_raw=redis.call('GET',KEYS[2])
local pending=pending_raw and cjson.decode(pending_raw) or {}
local idx,order=nil,nil
for i,v in ipairs(pending) do
 if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
if tostring(order.uid or '')~=ARGV[6] then return -1 end
-- Settlement is allowed only for an untouched manual reservation, or for an
-- accepted provider order whose stored terminal status matches this action.
-- In particular, activation-info/pending/uncertain/blocked orders stay held.
local submission_state=tostring(order.provider_submission_state or 'not_submitted')
local provider_status=tostring(order.provider_order_status or ''):upper()
if submission_state=='accepted' then
 if (ARGV[2]=='completed' and provider_status~='COMPLETED')
    or (ARGV[2]=='rejected' and provider_status~='FAILED'
        and provider_status~='CANCELLED') then
  return -5
 end
elseif submission_state=='not_submitted' then
 if tostring(order.status or '')~='awaiting_manual_fulfillment' then return -5 end
else
 return -5
end
local user_raw=redis.call('GET',KEYS[3])
if not user_raw then return -1 end
local user=cjson.decode(user_raw)
local history_raw=redis.call('GET',KEYS[4])
local history=history_raw and cjson.decode(history_raw) or {}
local action=ARGV[2]
local price=tonumber(order.price) or 0
local held=tonumber(user.held) or 0
local use_top=tonumber(order.use_top) or 0
local use_earn=tonumber(order.use_earn) or 0
if price<=0 or held<price or use_top<0 or use_earn<0
   or math.abs((use_top+use_earn)-price)>0.001 then return -1 end
user.held=math.floor((held-price)*100+0.5)/100
if action=='completed' then
 local orders=user.orders or {}
 table.insert(orders,{name=order.name,price=price,status='done',provider='boompay',oid=order.oid})
 user.orders=orders
 order.status='completed'
 order.provider_reference=ARGV[3]
 order.delivery=ARGV[4]
 order.completed_at=tonumber(ARGV[5])
elseif action=='rejected' then
 user.topup=math.floor(((tonumber(user.topup) or 0)+(tonumber(order.use_top) or 0))*100+0.5)/100
 user.earnings=math.floor(((tonumber(user.earnings) or 0)+(tonumber(order.use_earn) or 0))*100+0.5)/100
 order.status='rejected'
 order.reason=ARGV[3]
 order.completed_at=tonumber(ARGV[5])
else
 return -2
end
table.insert(history,order)
table.remove(pending,idx)

local pending_json=cjson.encode(pending)
local user_json=cjson.encode(user)
local history_json=cjson.encode(history)
local journal_json=cjson.encode({
 uid=ARGV[6], action=action, reference=ARGV[3],
 input_hash=ARGV[7], pending=pending_json,
 user=user_json, history=history_json,
 pending_before=pending_raw or missing,
 user_before=user_raw,
 history_before=history_raw or missing
})
redis.call('SET',KEYS[5],journal_json)
redis.call('SET',KEYS[2],pending_json)
redis.call('SET',KEYS[3],user_json)
redis.call('SET',KEYS[4],history_json)
redis.call('SET',KEYS[1],action)
redis.call('DEL',KEYS[5])
return 1
"""

def encrypt_boompay_customer_data(value):
    if not value: return ""
    cipher = boompay_fernet()
    if cipher is None: return None
    try:
        raw=json.dumps(value,ensure_ascii=False,separators=(",",":"))
        return cipher.encrypt(raw.encode("utf-8")).decode("ascii")
    except Exception: return None

def decrypt_boompay_customer_value(encrypted):
    if not encrypted: return {}
    cipher=boompay_fernet()
    if cipher is None: return None
    try:
        value=json.loads(cipher.decrypt(str(encrypted).encode("ascii")).decode("utf-8"))
        return value if isinstance(value,(dict,str)) else None
    except Exception: return None

def decrypt_boompay_customer_data(order):
    return decrypt_boompay_customer_value(order.get("customer_data_enc"))

def decrypt_boompay_delivery(order):
    """Return delivery text, empty when absent, or None when decryption fails."""
    encrypted = order.get("delivery")
    if not encrypted:
        return ""
    cipher = boompay_fernet()
    if cipher is None:
        return None
    try:
        return cipher.decrypt(str(encrypted).encode("ascii")).decode("utf-8")
    except Exception:
        return None


def claim_boompay_poll_atomic(oid, now=None, min_interval=5):
    """Claim one due status lookup for an accepted provider order."""
    if not redis or REDIS_DOWN:
        return None
    try:
        timestamp = int(time.time() if now is None else now)
        interval = max(5, min(int(min_interval), 300))
        result = redis.eval(
            BOOMPAY_POLL_LUA,
            keys=[BOOMPAY_PENDING_KEY],
            args=[str(oid), "claim", str(timestamp), str(interval), ""]
        )
        if isinstance(result, bytes):
            result = result.decode("utf-8")
        if isinstance(result, str) and result.startswith("{"):
            value = json.loads(result)
            return value if isinstance(value, dict) else None
        return None
    except Exception:
        print("BOOMPAY POLL CLAIM FAILED")
        return None


def update_boompay_provider_status_atomic(oid, status, now=None):
    allowed = {
        "QUEUED", "PAID_PENDING_DELIVERY", "MANUAL_PENDING",
        "AWAITING_ACTIVATION_INFO", "COMPLETED", "FAILED",
        "CANCELLED", "SUPPORT_REQUIRED",
    }
    normalized = str(status or "").strip().upper()
    if normalized not in allowed or not redis or REDIS_DOWN:
        return False
    try:
        timestamp = int(time.time() if now is None else now)
        result = redis.eval(
            BOOMPAY_POLL_LUA,
            keys=[BOOMPAY_PENDING_KEY],
            args=[str(oid), "status", str(timestamp), "0", normalized]
        )
        if isinstance(result, bytes):
            result = result.decode("utf-8")
        return str(result) == "1"
    except Exception:
        print("BOOMPAY POLL STATUS UPDATE FAILED")
        return False


BOOMPAY_POLL_LUA = """
local pending_raw=redis.call('GET',KEYS[1])
if not pending_raw then return 0 end
local pending=cjson.decode(pending_raw)
local idx,order=nil,nil
for i,v in ipairs(pending) do
  if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
local action=ARGV[2]
local now=tonumber(ARGV[3]) or 0
if action=='claim' then
  if tostring(order.provider_submission_state or '')~='accepted' then return 0 end
  if not order.provider_order_code or tostring(order.provider_order_code)=='' then return 0 end
  local last=tonumber(order.last_polled_at) or 0
  local interval=tonumber(ARGV[4]) or 5
  if now-last<interval then return 0 end
  order.last_polled_at=now
elseif action=='status' then
  order.provider_order_status=ARGV[5]
  order.provider_status_checked_at=now
else
  return -1
end
pending[idx]=order
redis.call('SET',KEYS[1],cjson.encode(pending))
if action=='claim' then return cjson.encode(order) end
return 1
"""


def poll_boompay_provider_orders(limit=50):
    """Poll only accepted orders with provider codes; settle terminal states once."""
    if not redis or REDIS_DOWN:
        return {"ok": False, "error": "storage_unavailable"}
    try:
        now = int(time.time())
        def poll_is_due(item):
            try:
                last_polled = float(item.get("last_polled_at") or 0)
            except (TypeError, ValueError):
                last_polled = 0
            return now - last_polled >= 5

        # Filter due orders before applying the batch limit. Otherwise the
        # same first page of recently-polled orders can starve later orders.
        candidates = [
            item for item in get_boompay_pending()
            if isinstance(item, dict)
            and item.get("provider_submission_state") == "accepted"
            and item.get("provider_order_code")
            and poll_is_due(item)
        ][:max(1, min(int(limit), 100))]
        if not candidates:
            return {"ok": True, "checked": 0, "pending": 0, "completed": 0,
                    "refunded": 0, "unknown": 0, "errors": 0, "delivery_missing": 0}
        client = build_boompay_client()
        result = {"ok": True, "checked": 0, "pending": 0, "completed": 0,
                  "refunded": 0, "unknown": 0, "errors": 0, "delivery_missing": 0}
        for candidate in candidates:
            order = claim_boompay_poll_atomic(candidate.get("oid"))
            if not order:
                continue
            result["checked"] += 1
            oid = str(order.get("oid"))
            try:
                provider_order = extract_order(client.get_order(str(order.get("provider_order_code"))))
                status = provider_order["status"]
                update_boompay_provider_status_atomic(oid, status)
                classification = classify_order_status(status)
                if classification == "pending":
                    result["pending"] += 1
                elif classification == "completed":
                    delivery = provider_order.get("delivery")
                    if delivery is None or delivery == "" or delivery == {} or delivery == []:
                        result["delivery_missing"] += 1
                        continue
                    if not isinstance(delivery, str):
                        delivery = json.dumps(delivery, ensure_ascii=False, separators=(",", ":"))
                    if settle_boompay_order_atomic(oid, "completed",
                                                   reference=provider_order["code"],
                                                   delivery=delivery) == 1:
                        result["completed"] += 1
                elif classification == "failed":
                    if settle_boompay_order_atomic(oid, "rejected",
                                                   reference=status) == 1:
                        result["refunded"] += 1
                else:
                    result["unknown"] += 1
            except BoomPayError:
                result["errors"] += 1
            except Exception:
                result["errors"] += 1
        return result
    except Exception:
        print("BOOMPAY POLLING FAILED")
        return {"ok": False, "error": "poll_failed"}


def settle_boompay_order_atomic(oid, action, reference="", delivery=""):
    if not redis or REDIS_DOWN or action not in ("completed", "rejected"):
        return 0
    # Never silently truncate provider references or customer delivery data.
    reference = str(reference or "")
    delivery = str(delivery or "")
    if (action == "completed" and (len(reference) > 160 or not delivery or len(delivery) > 2000)) or (action == "rejected" and len(reference) > 300):
        return 0
    try:
        oid = str(oid)
        journal_key = f"hootpay:boompay:settlement_journal:{oid}"
        # Check the write-ahead journal first. It is authoritative for a
        # recovery attempt and does not require the pending record or encryption
        # key to remain available.
        raw_journal = redis.get(journal_key)
        if isinstance(raw_journal, bytes):
            raw_journal = raw_journal.decode("utf-8")
        journal = json.loads(raw_journal) if raw_journal else None
        if isinstance(journal, dict) and str(journal.get("uid", "")):
            owner_uid = str(journal["uid"])
            order = None
        else:
            order = next((x for x in get_boompay_pending()
                          if isinstance(x, dict) and str(x.get("oid")) == oid), None)
            # get_boompay_pending may switch to process-local fallback if its
            # Redis read fails. Never continue a financial write after fallback.
            if REDIS_DOWN or not isinstance(order, dict) or not str(order.get("uid", "")):
                return 0
            owner_uid = str(order["uid"])

        stored_delivery = ""
        if action == "completed" and isinstance(order, dict):
            cipher = boompay_fernet()
            if cipher is None:
                return 0
            stored_delivery = cipher.encrypt(delivery.encode("utf-8")).decode("ascii")
        input_hash = hashlib.sha256(
            (action + "\\0" + reference + "\\0" + delivery).encode("utf-8")
        ).hexdigest()
        return int(redis.eval(
            BOOMPAY_SETTLE_LUA,
            keys=[f"hootpay:boompay:settlement:{oid}", BOOMPAY_PENDING_KEY,
                  f"hootpay:user:{owner_uid}", BOOMPAY_HISTORY_KEY, journal_key],
            args=[oid, action, reference, stored_delivery, str(int(time.time())),
                  owner_uid, input_hash]
        ))
    except Exception:
        print("BOOMPAY SETTLEMENT FAILED")
        return 0

BOOMPAY_STORE_PAGE_SIZE = 20
BOOMPAY_CATEGORY_KEY = "hootpay:boompay:product_categories"
BOOMPAY_CATEGORIES = {
    "ai": "🤖 الذكاء الاصطناعي", "design": "🎨 التصميم",
    "productivity": "📚 الإنتاجية والتعليم", "development": "💻 البرمجة والتطوير",
    "video_audio": "🎬 الفيديو والصوت", "security": "🔐 VPN والأمان",
    "other": "📦 خدمات أخرى",
}

def normalize_provider_service_text(value):
    # BoomPay product names may use Unicode small-cap glyphs. NFKC does not
    # convert several of these (for example ᴄʀᴜɴᴄʜʏʀᴏʟʟ), so map them explicitly.
    small_caps = str.maketrans({
        "ᴄ": "c", "ʀ": "r", "ᴜ": "u", "ɴ": "n", "ʜ": "h",
        "ʏ": "y", "ᴏ": "o", "ʟ": "l", "ᴛ": "t", "ᴍ": "m",
        "ᴅ": "d", "ᴇ": "e", "ɢ": "g", "ᴘ": "p", "ʙ": "b",
        "ᴋ": "k", "ᴠ": "v", "ꜱ": "s", "ɪ": "i", "ᴡ": "w",
    })
    return unicodedata.normalize("NFKC", str(value)).translate(small_caps)


def provider_category_name(item):
    # A numeric ID in one field must not prevent checking another field
    # that may contain the real provider category name.
    for value in (item.get("category_name"), item.get("category")):
        if isinstance(value, dict):
            value = value.get("name") or value.get("title") or value.get("label")
        if isinstance(value, str) and value.strip() and len(value.strip()) <= 80:
            value = value.strip()
            if not value.isdigit():
                return value
    return None

def provider_category_key(name):
    normalized = unicodedata.normalize("NFKC", str(name)).strip()
    slug = re.sub(r"[^a-z0-9]+", "_", normalized.lower()).strip("_")[:36]
    if not slug:
        slug = hashlib.sha1(str(name).encode("utf-8")).hexdigest()[:12]
    return "provider_" + slug

def boompay_category_labels(snapshot):
    labels = {}
    products = snapshot.get("products", []) if snapshot else []
    display_names = {
        "provider_chatgpt": "ChatGPT", "provider_gemini": "Gemini",
        "provider_claude": "Claude", "provider_grok": "Grok",
        "provider_manus": "Manus", "provider_gamma": "Gamma",
        "provider_grammarly": "Grammarly", "provider_turnitin": "Turnitin",
        "provider_muse_ai": "Muse AI", "provider_kling_ai": "Kling AI",
        "provider_elevenlabs": "ElevenLabs", "provider_suno": "Suno",
        "provider_cursor": "Cursor", "provider_lovable": "Lovable",
        "provider_replit": "Replit", "provider_warp": "Warp",
        "provider_jetbrains": "JetBrains", "provider_api_token": "API Token",
        "provider_n8n": "N8N", "provider_miro": "Miro",
        "provider_railway": "Railway", "provider_linkedin": "LinkedIn",
        "provider_hotmail": "Hotmail", "provider_udemy": "Udemy",
        "provider_coursera": "Coursera", "provider_picsart": "Picsart",
    }
    overrides = get_boompay_category_overrides()
    for item in products:
        key = boompay_product_category(item, overrides)
        provider_name = provider_category_name(item)
        labels[key] = provider_name or display_names.get(key) or key.removeprefix("provider_").replace("_", " ").title()
    return labels

def get_boompay_category_overrides():
    if not redis or REDIS_DOWN:
        return {}
    try:
        raw = redis.get(BOOMPAY_CATEGORY_KEY)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        value = json.loads(raw) if raw else {}
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}

def save_boompay_category_overrides(value):
    if not redis or REDIS_DOWN or not isinstance(value, dict):
        return False
    try:
        redis.set(BOOMPAY_CATEGORY_KEY, json.dumps(value, ensure_ascii=False))
        return True
    except Exception:
        return False

def classify_boompay_product(item):
    """Group each catalog item under its storefront service/brand, not a broad industry."""
    raw = str(item.get("name") or "").strip()
    # Normalize decorative Unicode small-cap letters such as ᴄʀᴜɴᴄʜʏʀᴏʟʟ.
    raw = normalize_provider_service_text(raw)
    name = re.sub(r"\s+", " ", raw)
    low = name.casefold()

    # These aliases mirror the service names used as category buttons in the provider bot.
    # More specific aliases must be checked before their shorter parent names.
    aliases = [
        ("ElevenLabs", ("elevenlabs", "eleven labs")),
        ("Microsoft", ("microsoft 365", "office 365", "microsoft")),
        ("Google", ("google workspace", "google one", "google")),
        ("ChatGPT", ("chatgpt", "chat gpt", "codex")),
        ("Gemini", ("gemini",)),
        ("Claude", ("claude",)),
        ("Grok", ("grok",)),
        ("Manus", ("manus",)),
        ("Gamma", ("gamma",)),
        ("Grammarly", ("grammarly",)),
        ("Turnitin", ("turnitin",)),
        ("Muse AI", ("muse ai", "muse")),
        ("Kling AI", ("kling ai", "kling")),
        ("Suno", ("suno",)),
        ("Cursor", ("cursor",)),
        ("Lovable", ("lovable",)),
        ("Replit", ("replit",)),
        ("Warp", ("warp",)),
        ("JetBrains", ("jetbrains", "jet brains")),
        ("API Token", ("api token", "api key")),
        ("N8N", ("n8n",)),
        ("Miro", ("miro",)),
        ("Railway", ("railway",)),
        ("LinkedIn", ("linkedin", "linked in")),
        ("Hotmail", ("hotmail", "outlook")),
        ("Udemy", ("udemy",)),
        ("جامعي", ("جامعي", "university")),
        ("Coursera", ("coursera",)),
        ("Picsart", ("picsart",)),
        ("Canva", ("canva",)),
        ("Figma", ("figma",)),
        ("Adobe", ("adobe", "photoshop", "illustrator")),
        ("Freepik", ("freepik",)),
        ("Envato", ("envato",)),
        ("Midjourney", ("midjourney",)),
        ("Perplexity", ("perplexity",)),
        ("Copilot", ("copilot",)),
        ("GitHub", ("github",)),
        ("Notion", ("notion",)),
        ("Zoom", ("zoom",)),
        ("CapCut", ("capcut",)),
        ("Runway", ("runway",)),
        ("Veo", ("veo",)),
        ("InVideo", ("invideo",)),
        ("Spotify", ("spotify",)),
        ("Prime Video", ("prime video",)),
        ("Crunchyroll", ("crunchyroll",)),
        ("VPN", ("vpn", "surfshark", "nordvpn", "expressvpn", "cyberghost")),
        ("N8N", ("n8n",)),
    ]
    for label, terms in aliases:
        if any(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", low) for term in terms):
            return provider_category_key(label)

    # For services not in the known alias list, use the leading service name in
    # the provider's product title. Do not collapse unrelated services into "other".
    cleaned = re.sub(r"^(?:حساب|اشتراك|كود|بطاقة|تفعيل)\s+", "", name, flags=re.I).strip()
    first = re.split(r"\s*(?:[-|:：•()]|\|)\s*", cleaned, maxsplit=1)[0].strip()
    words = first.split()
    label = " ".join(words[:2]) if words else (name or "خدمات أخرى")
    return provider_category_key(label[:60])

def boompay_product_category(item, overrides=None):
    overrides = overrides if isinstance(overrides, dict) else get_boompay_category_overrides()
    selected = overrides.get(str(item.get("provider_id") or ""))
    if isinstance(selected, str) and (selected.startswith("provider_") or selected in BOOMPAY_CATEGORIES):
        return selected
    provider_name = provider_category_name(item)
    if provider_name:
        return provider_category_key(provider_name)
    return classify_boompay_product(item)

def boompay_categories_for_snapshot(snapshot):
    products = snapshot.get("products", []) if snapshot else []
    overrides = get_boompay_category_overrides()
    counts = {}
    for item in products:
        key = boompay_product_category(item, overrides)
        counts[key] = counts.get(key, 0) + 1
    return counts

def boompay_store_keyboard(snapshot=None, page=0, category=None):
    snapshot = snapshot or get_boompay_catalog()
    products = snapshot.get("products", []) if snapshot else []
    if not isinstance(products, list):
        products = []
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 0
    page_count = max(1, (len(products) + BOOMPAY_STORE_PAGE_SIZE - 1) // BOOMPAY_STORE_PAGE_SIZE)
    page = max(0, min(page, page_count - 1))
    version = snapshot.get("version", "") if snapshot else ""
    if category and category != "all":
        overrides = get_boompay_category_overrides()
        indexed_products = [(i, item) for i, item in enumerate(products)
                            if boompay_product_category(item, overrides) == category]
    else:
        indexed_products = list(enumerate(products))
    page_count = max(1, (len(indexed_products) + BOOMPAY_STORE_PAGE_SIZE - 1) // BOOMPAY_STORE_PAGE_SIZE)
    page = max(0, min(page, page_count - 1))
    start = page * BOOMPAY_STORE_PAGE_SIZE
    end = min(start + BOOMPAY_STORE_PAGE_SIZE, len(indexed_products))
    kb = []
    for index, item in indexed_products[start:end]:
        status = "🟢" if item.get("available") is True else "🔴"
        stock = item.get("stock")
        stock_label = f" ({stock})" if stock is not None else ""
        kb.append([{"text":f"{status} 📦 {item.get('name') or item.get('provider_id')} — {item.get('customer_price_egp')} ج{stock_label}",
                    "callback_data":f"bp_item:{index}:{version}:{page}:{category or 'all'}"}])
    navigation = []
    if page > 0:
        navigation.append({"text":"⬅️ السابقة","callback_data":f"bp_cat_page:{page - 1}:{version}:{category or 'all'}"})
    if page + 1 < page_count:
        navigation.append({"text":"التالي ➡️","callback_data":f"bp_cat_page:{page + 1}:{version}:{category or 'all'}"})
    if category and category != "all":
        navigation.append({"text":"📂 الأقسام","callback_data":"menu_shop"})
    if navigation:
        kb.append(navigation)
    return kb

def tg(m,d):
    try:
        response = requests.post(f"{API}/{m}", json=d, timeout=10)
        if not getattr(response, "ok", False):
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("ok") is True
    except Exception:
        return False

BOTTOM_KB = {"keyboard":[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"}],[{"text":"📋 طلباتي"},{"text":"👤 حسابي"},{"text":"💸 بيع"}],[{"text":"➕ شحن"},{"text":"🏧 سحب"},{"text":"🆘 الدعم"}]],"resize_keyboard":True,"is_persistent":True}
def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    if bottom: d["reply_markup"]=BOTTOM_KB
    return tg("sendMessage", d)

def send_long_plain(chat_id, text, max_length=3500):
    """Send long order history as plain-text chunks below Telegram's message limit."""
    remaining = str(text or "")
    if max_length < 1 or max_length > 4000:
        max_length = 3500
    while remaining:
        if len(remaining) <= max_length:
            chunk, remaining = remaining, ""
        else:
            split_at = remaining.rfind("\n", 0, max_length)
            if split_at <= 0:
                split_at = max_length
                chunk, remaining = remaining[:split_at], remaining[split_at:]
            else:
                chunk, remaining = remaining[:split_at + 1], remaining[split_at + 1:]
        if not tg("sendMessage", {"chat_id": chat_id, "text": chunk}):
            return False
    return True

def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    return tg("editMessageText", d)

def seller_label(p):
    if not p.get("seller"): return "👑 أدمن"
    return f"👤 مستخدم: {esc(p.get('seller'))}"
def cats_kb():
    prods=get_products(); cats=[]
    hidden=get_hidden_cats()
    for p in prods:
        if p["cat"] not in cats and p["cat"] not in hidden: cats.append(p["cat"])
    for c in get_custom_cats():
        if c not in cats and c not in hidden and len([x for x in prods if x["cat"]==c])>0: cats.append(c)
    boompay_snapshot = get_boompay_catalog()
    if boompay_snapshot and time.time() - int(boompay_snapshot.get("updated_at", 0)) <= 21600:
        labels = boompay_category_labels(boompay_snapshot)
        for category, count in boompay_categories_for_snapshot(boompay_snapshot).items():
            if count:
                cats.append(("boompay", category, count, labels.get(category, category)))
    kb=[]; row=[]
    for c in cats:
        if isinstance(c, tuple) and c[0] == "boompay":
            _, category, cnt, label = c
            row.append({"text":f"{label} ({cnt})","callback_data":f"bp_cat:{category}"})
        else:
            cnt=len([x for x in prods if x["cat"]==c])
            row.append({"text":f"{cat_emoji(c)} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb
def product_card(p, show_admin=False):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID المنتج:</b> {esc(p['id'])}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    return f"━━━━━━━━━━━━━━\n{esc(p['emoji'])} <b>{esc(p['name'])}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {esc(p['price'])} ج\n📦 <b>المخزون:</b> {esc(p['stock'])}  |  {status}\n📂 <b>القسم:</b> {esc(p['cat'])}{admin_info}\n\n📝 <b>الوصف:</b>\n{esc(p['desc'])}\n\n⚠ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"


def _qstash_configuration_ready():
    if not all((QSTASH_TOKEN, QSTASH_CURRENT_SIGNING_KEY,
                QSTASH_NEXT_SIGNING_KEY, QSTASH_WORKER_URL)):
        return False
    try:
        parsed = urlsplit(QSTASH_WORKER_URL)
        return (parsed.scheme == "https" and bool(parsed.hostname)
                and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment
                and parsed.path.rstrip("/") == "/internal/boompay/qstash-worker")
    except Exception:
        return False


def verify_qstash_request(raw_body, signature, expected_url=None, now=None):
    """Verify QStash HS256 JWT, destination, time window, and raw body digest."""
    if not isinstance(raw_body, bytes) or not isinstance(signature, str):
        return False
    if not QSTASH_CURRENT_SIGNING_KEY or not QSTASH_NEXT_SIGNING_KEY:
        return False
    try:
        parts = signature.split(".")
        if len(parts) != 3:
            return False
        def decode_part(value):
            return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        header = json.loads(decode_part(parts[0]).decode("utf-8"))
        claims = json.loads(decode_part(parts[1]).decode("utf-8"))
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return False
        if not isinstance(claims, dict) or claims.get("iss") != "Upstash":
            return False
        signing_input = (parts[0] + "." + parts[1]).encode("ascii")
        supplied_sig = decode_part(parts[2])
        valid_signature = False
        for key in (QSTASH_CURRENT_SIGNING_KEY, QSTASH_NEXT_SIGNING_KEY):
            expected_sig = hmac.new(key.encode("utf-8"), signing_input, hashlib.sha256).digest()
            if hmac.compare_digest(expected_sig, supplied_sig):
                valid_signature = True
        if not valid_signature:
            return False
        destination = expected_url or QSTASH_WORKER_URL
        if not destination or claims.get("sub") != destination:
            return False
        timestamp = int(time.time() if now is None else now)
        # QStash signatures include issued-at and a unique message id. Requiring
        # both prevents accepting incomplete JWTs and gives retries a stable id.
        exp = claims.get("exp")
        nbf = claims.get("nbf")
        issued_at = claims.get("iat")
        message_id = claims.get("jti")
        if any(isinstance(value, bool) or not isinstance(value, int)
               for value in (exp, nbf, issued_at)):
            return False
        if not isinstance(message_id, str) or not message_id.strip() or len(message_id) > 256:
            return False
        if exp <= timestamp or nbf > timestamp or issued_at > timestamp + 60:
            return False
        if issued_at > exp or nbf > exp:
            return False
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
        if not isinstance(claims.get("body"), str) or not hmac.compare_digest(claims["body"], digest):
            return False
        return True
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        return False


def publish_boompay_qstash_tick(deduplication_id, delay="1s"):
    """Publish a signed, delayed serverless invocation through QStash."""
    if not _qstash_configuration_ready():
        return False
    if not isinstance(deduplication_id, str) or not deduplication_id:
        return False
    destination = quote(QSTASH_WORKER_URL, safe=":/")
    try:
        response = requests.post(
            "https://qstash.upstash.io/v2/publish/" + destination,
            data=b"{}",
            headers={
                "Authorization": "Bearer " + QSTASH_TOKEN,
                "Content-Type": "application/json",
                "Upstash-Delay": delay,
                "Upstash-Retries": "3",
                "Upstash-Deduplication-Id": deduplication_id[:120],
            },
            timeout=8,
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            return False
        response.raise_for_status()
        payload = response.json()
        return isinstance(payload, dict) and bool(payload.get("messageId"))
    except Exception:
        print("BOOMPAY QSTASH PUBLISH FAILED")
        return False


def start_boompay_qstash_for_order(order):
    """Start the delayed worker chain after a reservation, only in Automatic mode."""
    if get_boompay_fulfillment_mode() != "automatic":
        return True
    if not isinstance(order, dict) or not order.get("oid"):
        return False
    return publish_boompay_qstash_tick(
        "boompay-order-" + str(order["oid"]) + "-initial",
        delay="1s",
    )


def _boompay_submission_is_due(item, now=None):
    """Mirror the atomic claim's retry windows before applying a worker batch limit."""
    if not isinstance(item, dict):
        return False
    timestamp = int(time.time() if now is None else now)
    state = item.get("provider_submission_state", "not_submitted")
    if state == "not_submitted":
        return True
    if state == "uncertain":
        try:
            started = int(item.get("submission_uncertain_at"))
        except (TypeError, ValueError):
            return False
        return timestamp - started >= 30
    if state == "submitting":
        try:
            started = int(item.get("submission_started_at"))
        except (TypeError, ValueError):
            return False
        return timestamp - started >= 90
    return False


def _boompay_has_automatic_work():
    if get_boompay_fulfillment_mode() != "automatic" or not redis or REDIS_DOWN:
        return False
    try:
        # Keep the delayed chain alive through active submission/retry leases;
        # run_boompay_worker filters due items before its batch limit.
        return any(
            isinstance(item, dict)
            and (
                item.get("provider_submission_state") in (
                    "not_submitted", "uncertain", "submitting"
                )
                or (
                    item.get("provider_submission_state") == "accepted"
                    and item.get("provider_order_code")
                )
            )
            for item in get_boompay_pending()
        )
    except Exception:
        return False


def run_boompay_worker(limit=20):
    """Process automatic submissions and status checks; no-op while Manual is effective."""
    if get_boompay_fulfillment_mode() != "automatic":
        return {"ok": True, "mode": "manual", "submitted": 0,
                "uncertain": 0, "blocked": 0, "poll": None}
    now = int(time.time())
    candidates = [
        item for item in get_boompay_pending()
        if _boompay_submission_is_due(item, now)
    ][:max(1, min(int(limit), 50))]
    counts = {"ok": True, "mode": "automatic", "submitted": 0,
              "uncertain": 0, "blocked": 0, "not_claimed": 0}
    for item in candidates:
        result = submit_boompay_provider_order(item.get("oid"))
        state = result.get("status")
        if state == "accepted":
            counts["submitted"] += 1
        elif state == "uncertain":
            counts["uncertain"] += 1
        elif state == "blocked":
            counts["blocked"] += 1
        else:
            counts["not_claimed"] += 1
    counts["poll"] = poll_boompay_provider_orders(limit=limit)
    return counts


@app.route("/internal/boompay/diagnostics", methods=["POST"])
def boompay_diagnostics_endpoint():
    """Authenticated, read-only provider connectivity check for Preview deployments."""
    if not CRON_SECRET or len(CRON_SECRET) < 32:
        return jsonify({"ok": False, "error": "diagnostics_not_configured"}), 503
    expected = "Bearer " + CRON_SECRET
    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied, expected):
        return jsonify({"ok": False}), 403
    # Preview diagnostics use a dedicated environment credential and never
    # read or write Redis. Configure BOOMPAY_DIAGNOSTICS_API_KEY on Preview only.
    diagnostics_key = os.getenv("BOOMPAY_DIAGNOSTICS_API_KEY", "").strip()
    if not diagnostics_key:
        return jsonify({"ok": False, "error": "diagnostics_provider_key_not_configured"}), 503
    try:
        client = BoomPayClient(
            api_key=diagnostics_key,
            base_url=os.getenv("BOOMPAY_API_BASE_URL") or None,
            auth_scheme=os.getenv("BOOMPAY_AUTH_SCHEME", "Bearer"),
        )
    except (BoomPayNotConfigured, ValueError):
        return jsonify({"ok": False, "error": "diagnostics_provider_config_invalid"}), 503
    checks = {}
    for name, operation in (("balance", client.get_balance), ("products", client.get_products)):
        try:
            operation()
            checks[name] = {"ok": True}
        except BoomPayError as exc:
            # Provider adapter diagnostics are sanitized; never return response bodies or credentials.
            checks[name] = {"ok": False, "error": str(exc)[:120]}
        except Exception:
            checks[name] = {"ok": False, "error": "INTERNAL_ERROR"}
    return jsonify({
        "ok": all(item["ok"] for item in checks.values()),
        "read_only": True,
        "checks": checks,
    }), 200


@app.route("/internal/boompay/worker", methods=["POST"])
def boompay_worker_endpoint():
    if not CRON_SECRET or len(CRON_SECRET) < 32:
        return jsonify({"ok": False, "error": "worker_not_configured"}), 503
    expected = "Bearer " + CRON_SECRET
    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied, expected):
        return jsonify({"ok": False}), 403
    result = run_boompay_worker()
    return jsonify(result), (200 if result.get("ok") else 503)


@app.route("/internal/boompay/qstash-worker", methods=["POST"])
def boompay_qstash_worker_endpoint():
    if not _qstash_configuration_ready():
        return jsonify({"ok": False, "error": "qstash_not_configured"}), 503
    raw_body = request.get_data(cache=True, as_text=False)
    signature = request.headers.get("Upstash-Signature", "")
    if not verify_qstash_request(raw_body, signature, QSTASH_WORKER_URL):
        return jsonify({"ok": False}), 403
    result = run_boompay_worker(limit=5)
    if not result.get("ok"):
        return jsonify(result), 503
    # A recurring QStash watchdog tick is a one-shot recovery scan. It must
    # not start another delayed chain; the per-order trigger and normal chain
    # already provide the faster processing cadence.
    is_recovery_tick = raw_body == b'{"task":"recovery"}'
    if not is_recovery_tick and _boompay_has_automatic_work():
        message_id = request.headers.get("Upstash-Message-Id", "")
        if not message_id:
            try:
                token_payload = signature.split(".")[1]
                token_payload += "=" * (-len(token_payload) % 4)
                message_id = json.loads(base64.urlsafe_b64decode(token_payload).decode("utf-8")).get("jti", "")
            except Exception:
                message_id = ""
        if not message_id:
            return jsonify({"ok": False, "error": "qstash_message_id_missing"}), 503
        dedupe = "hootpay-boomp-" + hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:40]
        if not publish_boompay_qstash_tick(dedupe, delay=str(BOOMPAY_QSTASH_DELAY_SECONDS) + "s"):
            return jsonify({"ok": False, "error": "qstash_reschedule_failed"}), 503
    return jsonify(result), 200


@app.route("/internal/boompay/poll", methods=["POST"])
def boompay_poll_endpoint():
    if not CRON_SECRET or len(CRON_SECRET) < 32:
        return jsonify({"ok": False, "error": "polling_not_configured"}), 503
    expected = "Bearer " + CRON_SECRET
    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied, expected):
        return jsonify({"ok": False}), 403
    result = poll_boompay_provider_orders()
    return jsonify(result), (200 if result.get("ok") else 503)


@app.route('/country-confirmation', methods=['GET','POST'])
def country_confirmation_route():
    if request.method == 'GET':
        return make_response(country_confirmation_page(), 200, {'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store'})
    payload = request.get_json(silent=True) or {}
    init_data = payload.get('init_data', '')
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        user_data = json.loads(fields.get('user', '{}'))
        uid = str(user_data.get('id', '')) if isinstance(user_data, dict) else ''
    except Exception:
        uid = ''
    if not uid or not verify_telegram_webapp_init_data(init_data, uid):
        return jsonify({'ok':False,'message':'invalid_session'}), 403
    country = {key: payload.get(key) for key in ('country_code','country_name','currency')}
    if not save_confirmed_country(uid, country):
        return jsonify({'ok':False,'message':'save_failed'}), 503
    send(int(uid), '✅ <b>تم تأكيد دولتك وحفظها بنجاح!</b>\\n\\nالدولة: ' + esc(str(country['country_name'])) + '\\nعملة الحساب: ' + esc(str(country['currency'])) + '\\n\\nتقدر تستخدم Hoot Pay دلوقتي، ومش هنطلب منك تأكيد الدولة مرة تانية.', bottom=True)
    return jsonify({'ok':True})


@app.route("/", methods=["GET","POST"])
@app.route("/webhook", methods=["GET","POST"])
@app.route("/api/index", methods=["GET","POST"])
def webhook():
    if request.method=="GET": return jsonify({"ok":True})
    if TELEGRAM_WEBHOOK_SECRET:
        got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(got, TELEGRAM_WEBHOOK_SECRET):
            return jsonify({"ok":False}), 403
    upd=request.get_json(force=True, silent=True) or {}
    try: handle(upd)
    except Exception as e:
        print("HANDLE ERROR")
        try:
            if "message" in upd: send(upd["message"]["chat"]["id"], "حصلت مشكلة، جرب تاني")
            if "callback_query" in upd: send(upd["callback_query"]["message"]["chat"]["id"], "حصلت مشكلة، جرب تاني")
        except: pass
    return jsonify({"ok":True})

def handle(upd):
    if "message" in upd and isinstance(upd["message"].get("web_app_data"), dict):
        m=upd["message"]; uid=str(m.get("from",{}).get("id","")); chat_id=m.get("chat",{}).get("id")
        if uid and chat_id is not None and check_rate(uid): process_country_webapp_message(uid,chat_id,m)
        return
    if "callback_query" in upd:
        q=upd["callback_query"]; uid=str(q["from"]["id"]); data=q.get("data",""); chat_id=q["message"]["chat"]["id"]; msg_id=q["message"]["message_id"]
        if not check_rate(uid): return
        tg("answerCallbackQuery", {"callback_query_id":q["id"]})
        if not is_country_confirmed(uid): send_country_prompt(chat_id); return
        handle_cb(uid, chat_id, msg_id, data, q.get("message", {}).get("chat", {}).get("type", ""), q.get("id")); return
    if "message" in upd:
        m=upd["message"]; uid=str(m["from"]["id"]); chat_id=m["chat"]["id"]; text=m.get("text","") or ""
        if not check_rate(uid): return
        if text.startswith("/start"):
            send(chat_id, "👋 أهلاً بيك في <b>Hoot Pay</b>", bottom=True); clear_state(uid)
        elif not is_country_confirmed(uid):
            send_country_prompt(chat_id)
        elif text.startswith("/wipe"):
            if is_admin(uid):
                if wipe_all(): send(chat_id, "✅ اتمسحت منتجات المتجر وأقسامه.")
                else: send(chat_id, "⚠️ لا يمكن مسح المتجر الآن: قاعدة البيانات غير متاحة أو توجد طلبات شراء معلقة. عالج الطلبات أولاً.")
            else: send(chat_id, "❌ انت مش أدمن.")
        elif text.startswith("/reset"):
            if is_admin(uid):
                if wipe_all(): send(chat_id, "✅ اتمسحت منتجات المتجر وأقسامه.")
                else: send(chat_id, "⚠️ لا يمكن مسح المتجر الآن: قاعدة البيانات غير متاحة أو توجد طلبات شراء معلقة. عالج الطلبات أولاً.")
            else: send(chat_id, "❌ انت مش أدمن.")
        elif text.startswith("/admin"):
            if is_admin(uid): admin_panel(chat_id)
            else: send(chat_id, "❌ انت مش أدمن.")
        else: handle_text(uid, chat_id, text, m.get("chat", {}).get("type", ""), m.get("message_id"))

def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw"); po=get_list("hootpay:pending_orders"); bp=get_boompay_pending()
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n🛍 طلبات BoomPay معلقة: {len(bp)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":"📂 إدارة الأقسام","callback_data":"admin_cats"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":f"💸 عمولة السوق: {get_marketplace_commission_rate():g}%","callback_data":"admin_commission"}],
        [{"text":"🗂 تصنيف منتجات المتجر","callback_data":"admin_boompay_categories"}],
        [{"text":"🔐 إعدادات مزود BoomPay","callback_data":"admin_boompay"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
        [{"text":"🗑 مسح كل المنتجات","callback_data":"admin_wipe"}],
    ])

def handle_cb(uid, chat_id, msg_id, data, chat_type="", callback_id=None):
    admin_prefixes = ("admin_","bp_admin_","bp_admin_done:","bp_admin_no:","cat_view:","cat_toggle:","cat_del:","cat_rename:","cat_emoji:","cat_add_new","ao_ok:","ao_no:","mcat:","mprod:","mdel:","medit_","as_ok:","as_no:","at_ok:","at_no:","aw_ok:","aw_no:","del:")
    if data.startswith(admin_prefixes) and not is_admin(uid):
        edit(chat_id, msg_id, "❌ انت مش أدمن.")
        return
    if data=="admin_wipe":
        if wipe_all(): edit(chat_id, msg_id, "✅ اتمسحت منتجات المتجر وأقسامه.")
        else: edit(chat_id, msg_id, "⚠️ لا يمكن مسح المتجر الآن: قاعدة البيانات غير متاحة أو توجد طلبات شراء معلقة. عالج الطلبات أولاً.")
    elif data=="admin_boompay":
        configured = load_boompay_api_key() is not None
        status = "🔐 مفتاح محفوظ ومشفّر" if configured else "⚪ لم يتم ضبط المفتاح"
        mode = get_boompay_fulfillment_mode()
        mode_label = "يدوي — نشط" if mode == "manual" else "تلقائي"
        edit(chat_id, msg_id, f"🔐 <b>إعدادات BoomPay</b>\\n\\nالحالة: {status}\\nوضع التنفيذ العام: <b>{mode_label}</b>\\nالتلقائي مقفول لحين اكتمال الإرسال الآمن والمتابعة والاسترجاع.\\nالمصادقة: {esc(get_boompay_auth_scheme())}\\nرابط API: {esc(get_boompay_base_url())}\\nالمفتاح لا يظهر بعد الحفظ.\\n\\nاختر الإجراء:", [
            [{"text":"⚙️ وضع التنفيذ: يدوي (التلقائي مقفول)","callback_data":"admin_boompay_mode_auto"}],
            [{"text":"➕ إضافة / تغيير مفتاح API","callback_data":"admin_boompay_set"}],
            [{"text":"🔎 اختبار الاتصال","callback_data":"admin_boompay_test"}],
            [{"text":"📚 معاينة كتالوج BoomPay","callback_data":"admin_boompay_catalog"}],
            [{"text":"🧪 فحص جاهزية التشغيل","callback_data":"admin_boompay_readiness"}],
            [{"text":"🔄 مزامنة كتالوج المتجر","callback_data":"admin_boompay_sync"}],
            [{"text":"📦 طلبات BoomPay اليدوية","callback_data":"admin_boompay_orders"}],
            [{"text":"🔑 طريقة المصادقة: " + get_boompay_auth_scheme(),"callback_data":"admin_boompay_auth"}],
            [{"text":"🌐 تغيير رابط API","callback_data":"admin_boompay_url"}],
            [{"text":"🗑 حذف المفتاح","callback_data":"admin_boompay_clear"}],
            [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}],
        ])
    elif data=="admin_boompay_readiness":
        edit(chat_id, msg_id, format_boompay_readiness(), [
            [{"text":"🔄 إعادة الفحص","callback_data":"admin_boompay_readiness"}],
            [{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}],
        ])
    elif data=="admin_boompay_mode_auto":
        # Never allow a UI/configuration toggle to activate a partially
        # implemented provider submission path.
        edit(chat_id, msg_id, "🔒 <b>التنفيذ التلقائي غير متاح حاليًا</b>\\n\\nالوضع الحالي: يدوي. لم يتم تغيير أي إعداد.\\nلن يتم فتح التلقائي إلا بعد اكتمال واختبار إرسال الطلب بمفتاح ثابت، واستعادة حالات timeout، ومتابعة حالة المزود، وتسليم البيانات، والاسترجاع مرة واحدة.")
    elif data=="admin_boompay_set":
        if chat_type != "private":
            edit(chat_id, msg_id, "⚠️ لأمان المفتاح، افتح البوت في محادثة خاصة مع الأدمن لإضافته."); return
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم طلب المفتاح أو حفظه."); return
        if boompay_fernet() is None:
            edit(chat_id, msg_id, "⚠️ إعداد BOOMPAY_ENCRYPTION_SECRET غير مكتمل. يلزم سر عشوائي قوي (32 حرفًا على الأقل) لتشفير المفتاح قبل حفظه."); return
        save_state(uid, {"step":"boompay_api_key"})
        edit(chat_id, msg_id, "🔑 ابعت مفتاح BoomPay API في الرسالة التالية.\\n\\nسيتم تشفيره وحفظه في Redis، ومحاولة حذف رسالتك فور استلامها. لن أعرض المفتاح مرة أخرى.")

    elif data=="admin_boompay_sync":
        try:
            snapshot=refresh_boompay_catalog()
            edit(chat_id,msg_id,f"✅ تمت مزامنة كتالوج BoomPay.\n\nالمنتجات المتاحة: {len(snapshot['products'])}\nسعر الصرف المرجعي: {esc(snapshot['fx_rate'])} ج لكل دولار\nتاريخ السعر: {esc(snapshot['fx_date'])}\n\nتم استبعاد المنتجات غير المتاحة أو غير المؤكدة، ولم يتم إنشاء أي طلب لدى المزود.",[[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]])
        except BoomPayNotConfigured:
            edit(chat_id,msg_id,"⚠️ أضف مفتاح BoomPay أولاً.")
        except BoomPayError as exc:
            # BoomPayError messages are sanitized by the provider adapter.
            diagnostic = str(exc)[:300]
            print("BOOMPAY CATALOG SYNC FAILED: " + diagnostic)
            edit(chat_id,msg_id,"❌ تعذرت المزامنة. لم يتم تغيير الكتالوج الحالي.\\n\\nالسبب: " + esc(diagnostic))
        except Exception as exc:
            # Do not log arbitrary exception text: it may contain sensitive config.
            print("BOOMPAY CATALOG SYNC INTERNAL ERROR: " + type(exc).__name__)
            edit(chat_id,msg_id,"❌ تعذرت المزامنة أو حفظ الكتالوج بأمان. لم يتم تغيير الكتالوج الحالي.\\n\\nكود التشخيص: " + esc(type(exc).__name__))
    elif data=="admin_boompay_orders":
        if chat_type != "private" or str(chat_id) != str(uid):
            edit(chat_id,msg_id,"⚠️ عرض طلبات BoomPay متاح للأدمن في المحادثة الخاصة فقط لحماية بيانات العملاء."); return
        if not redis or REDIS_DOWN:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة."); return
        orders=get_boompay_pending()
        if not orders:
            edit(chat_id,msg_id,"📦 لا توجد طلبات BoomPay معلقة.",[[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]]); return
        kb=[]
        for order in orders[:20]:
            label=f"{order.get('name','منتج')} — {order.get('price',0)} ج — {order.get('uid','')}"
            kb.append([{"text":"✅ تسجيل التسليم: "+label[:35],"callback_data":"bp_admin_done:"+str(order.get('oid',''))}])
            kb.append([{"text":"❌ رفض واسترجاع: "+str(order.get('oid','')),"callback_data":"bp_admin_no:"+str(order.get('oid',''))}])
        kb.append([{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}])
        edit(chat_id,msg_id,"📦 <b>طلبات BoomPay — تنفيذ يدوي</b>\\n\\nنفّذ الطلب من لوحة المزود خارج Hoot Pay أولًا. عند النجاح سجّل المرجع وبيانات التسليم. لا يوجد إرسال تلقائي للمزود.",kb)
    elif data.startswith("bp_admin_done:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة بيانات التسليم متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        customer_data=decrypt_boompay_customer_data(order)
        if order.get("customer_data_enc") and customer_data is None:
            clear_state(uid)
            edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات العميل. لا تكمل تنفيذ الطلب؛ راجع BOOMPAY_ENCRYPTION_SECRET وإعدادات التشفير أولًا.")
            return
        save_state(uid,{"step":"boompay_fulfill","oid":oid})
        if isinstance(customer_data,dict):
            customer_lines="\\n".join("• "+esc(k)+": "+esc(v) for k,v in customer_data.items())
        elif isinstance(customer_data,str):
            customer_lines=esc(customer_data)
        else:
            customer_lines=""
        edit(chat_id,msg_id,"📋 <b>بيانات العميل للطلب</b>\\n"+(customer_lines or "لا توجد بيانات إضافية.")+"\\n\\nابعت: مرجع الطلب عند المزود ثم | ثم بيانات التسليم للعميل.\\nمثال: BP-123 | كود التفعيل")
    elif data.startswith("bp_admin_no:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة طلبات BoomPay متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        save_state(uid,{"step":"boompay_reject_reason","oid":oid})
        edit(chat_id,msg_id,"ابعت سبب رفض الطلب. سيتم إرجاع المبلغ المحجوز للعميل بعد تسجيل السبب.")
    elif data.startswith("bp_cat_page:"):
        snapshot = get_boompay_catalog()
        parts = data.split(":")
        try:
            page = int(parts[1])
        except (IndexError, TypeError, ValueError):
            page = -1
        version = parts[2] if len(parts) > 2 else ""
        category = parts[3] if len(parts) > 3 else "all"
        valid_categories = boompay_categories_for_snapshot(snapshot) if snapshot else {}
        if (not snapshot or version != str(snapshot.get("version", "")) or category not in valid_categories
                or page < 0 or time.time() - int(snapshot.get("updated_at", 0)) > 21600):
            edit(chat_id, msg_id, "⚠️ قائمة المنتجات غير متاحة أو انتهت صلاحيتها.")
            return
        count = boompay_categories_for_snapshot(snapshot).get(category, 0)
        page_count = max(1, (count + BOOMPAY_STORE_PAGE_SIZE - 1) // BOOMPAY_STORE_PAGE_SIZE)
        if page >= page_count:
            edit(chat_id, msg_id, "⚠️ الصفحة المطلوبة لم تعد متاحة.")
            return
        edit(chat_id, msg_id,
             f"{esc(boompay_category_labels(snapshot).get(category, category))}\\nالمنتجات المتاحة: {count}\\nالصفحة: {page + 1} من {page_count}",
             boompay_store_keyboard(snapshot, page, category))
    elif data.startswith("bp_cat:"):
        snapshot = get_boompay_catalog()
        category = data.split(":", 1)[1]
        valid_categories = boompay_categories_for_snapshot(snapshot) if snapshot else {}
        if (not snapshot or category not in valid_categories
                or time.time() - int(snapshot.get("updated_at", 0)) > 21600):
            edit(chat_id, msg_id, "⚠️ القسم غير متاح حاليًا.")
            return
        count = boompay_categories_for_snapshot(snapshot).get(category, 0)
        if not count:
            edit(chat_id, msg_id, "لا توجد منتجات متاحة في هذا القسم.", [[{"text":"📂 الأقسام","callback_data":"menu_shop"}]])
            return
        page_count = max(1, (count + BOOMPAY_STORE_PAGE_SIZE - 1) // BOOMPAY_STORE_PAGE_SIZE)
        edit(chat_id, msg_id,
             f"{esc(boompay_category_labels(snapshot).get(category, category))}\\nالمنتجات المتاحة: {count}\\nالصفحة: 1 من {page_count}",
             boompay_store_keyboard(snapshot, 0, category))
    elif data.startswith("bp_page:"):
        snapshot = get_boompay_catalog()
        products = snapshot.get("products", []) if snapshot else []
        parts = data.split(":")
        try:
            page = int(parts[1])
        except (IndexError, TypeError, ValueError):
            page = -1
        version = parts[2] if len(parts) > 2 else ""
        page_count = max(1, (len(products) + BOOMPAY_STORE_PAGE_SIZE - 1) // BOOMPAY_STORE_PAGE_SIZE)
        if (not snapshot or version != str(snapshot.get("version", "")) or page < 0
                or page >= page_count or time.time() - int(snapshot.get("updated_at", 0)) > 21600):
            edit(chat_id, msg_id, "⚠️ الكتالوج غير متاح أو انتهت صلاحيته. اطلب من الأدمن تحديثه.")
            return
        edit(chat_id, msg_id,
             f"🛍 <b>المتجر</b>\nعدد المنتجات المتاحة: {len(products)}\nالصفحة: {page + 1} من {page_count}",
             boompay_store_keyboard(snapshot, page))
    elif data.startswith("bp_item:"):
        snapshot=get_boompay_catalog()
        products=snapshot.get("products",[]) if snapshot else []
        parts=data.split(":")
        try: index=int(parts[1])
        except: index=-1
        version=parts[2] if len(parts)>2 else ""
        try:
            page = int(parts[3]) if len(parts) > 3 else 0
        except (TypeError, ValueError):
            page = 0
        category = parts[4] if len(parts) > 4 else "all"
        if version!=str(snapshot.get("version","") if snapshot else "") or index<0 or index>=len(products) or time.time()-int(snapshot.get("updated_at",0))>21600:
            edit(chat_id,msg_id,"⚠️ الكتالوج غير متاح أو انتهت صلاحيته. اطلب من الأدمن تحديثه."); return
        item=products[index]
        stock = item.get("stock")
        stock_text = "غير محدد" if stock is None else str(stock)
        status_text = "متاح الآن" if item.get("available") is True else "غير متاح حاليًا"
        detail_lines = [
            f"💎 <b>{esc(item.get('name') or item.get('provider_id'))}</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"💵 السعر: <b>{esc(item.get('customer_price_egp'))} ج.م</b>",
        ]
        if item.get("duration") is not None:
            detail_lines.append(f"⏳ مدة الاشتراك: {esc(item.get('duration'))}")
        if item.get("warranty") is not None:
            detail_lines.append(f"🛡️ الضمان: {esc(item.get('warranty'))}")
        detail_lines.extend([
            f"🟢 الحالة: <b>{status_text}</b>" if item.get("available") is True else f"🔴 الحالة: <b>{status_text}</b>",
            f"📦 المتاح: {esc(stock_text)}",
            "━━━━━━━━━━━━━━━━━━",
        ])

        # Provider-supplied text is displayed verbatim (HTML-escaped only).
        # Keep the provider's original description/instructions/notes intact.
        description = item.get("description")
        if isinstance(description, str) and description.strip():
            detail_lines.extend(["📝 <b>الوصف</b>", esc(description)])
        detail_sections = [
            ("instructions", "📌 تعليمات المنتج"),
            ("delivery_instructions", "📦 تعليمات التسليم"),
            ("usage_instructions", "ℹ️ طريقة الاستخدام"),
            ("how_to_use", "ℹ️ طريقة الاستخدام"),
            ("notes", "⚠️ ملاحظات المنتج"),
            ("terms", "⚠️ الشروط والأحكام"),
        ]
        shown_text = {description} if isinstance(description, str) else set()
        for field, heading in detail_sections:
            value = item.get(field)
            if isinstance(value, str) and value.strip() and value not in shown_text:
                detail_lines.extend(["", f"<b>{heading}</b>", esc(value)])
                shown_text.add(value)

        detail_lines.extend([
            "",
            "━━━━━━━━━━━━━━━━",
            "⚠️ <b>مهم قبل الشراء:</b> اقرأ وصف المنتج جيدًا وتأكد أن المدة والضمان وطريقة التسليم مناسبة لك.",
            "",
            "⚡ عند تأكيد الشراء يتم حجز المبلغ من رصيدك، ثم يُرسل الطلب للإدارة للمراجعة والتنفيذ اليدوي.",
        ])
        edit(chat_id, msg_id, "\n".join(detail_lines), [
            [{"text":"🛒 شراء الآن","callback_data":f"bp_buy:{index}:{version}"}],
            [{"text":"⬅️ رجوع للقسم","callback_data":f"bp_cat_page:{page}:{version}:{category}" if category != "all" else "menu_shop"}],
        ])
    elif data.startswith("bp_buy:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ إتمام الطلب وإدخال البيانات متاحان في المحادثة الخاصة مع البوت فقط لحماية بياناتك."); return
        if not redis or REDIS_DOWN:
            edit(chat_id,msg_id,"⚠️ الشراء متوقف لحماية رصيدك؛ قاعدة البيانات غير متاحة."); return
        snapshot=get_boompay_catalog()
        products=snapshot.get("products",[]) if snapshot else []
        parts=data.split(":")
        try: index=int(parts[1])
        except: index=-1
        version=parts[2] if len(parts)>2 else ""
        if version!=str(snapshot.get("version","") if snapshot else "") or index<0 or index>=len(products) or time.time()-int(snapshot.get("updated_at",0))>21600:
            edit(chat_id,msg_id,"⚠️ سعر المنتج أو الكتالوج قديم. لم يتم حجز أي مبلغ؛ اطلب تحديث الكتالوج."); return
        item=products[index]
        if item.get("available") is not True:
            edit(chat_id,msg_id,"🔴 المنتج غير متاح حاليًا. لم يتم حجز أي مبلغ.")
            return
        try:
            required_fields=customer_input_fields(item)
        except ValueError:
            edit(chat_id,msg_id,"⚠️ بيانات المنتج غير مكتملة أو غير متوافقة. لم يتم حجز أي مبلغ."); return
        if required_fields:
            save_state(uid,{"step":"boompay_customer_data","product_index":index,"catalog_version":version,"fields":required_fields,"values":{},"field_index":0,"oid":boompay_telegram_order_id(callback_id)})
            edit(chat_id,msg_id,f"📝 المنتج يحتاج بيانات قبل تأكيد الحجز.\\nاكتب قيمة: <b>{esc(required_fields[0])}</b>\\nلن يتم حجز أي مبلغ إلا بعد استكمال البيانات.")
            return
        order,error=reserve_boompay_order_atomic(uid,item,boompay_telegram_order_id(callback_id),version)
        if error:
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر تأكيد الحجز بسبب مشكلة في قاعدة البيانات. راجع طلباتك قبل إعادة المحاولة.","uncertain":"⚠️ لم نتمكن من تأكيد نتيجة العملية بسبب انقطاع الاتصال. لا تعاود الشراء الآن؛ راجع (طلباتي) أو تواصل مع الدعم للتأكد من حالة الرصيد.","duplicate_update":"ℹ️ تم استلام ضغطة الشراء دي قبل كده، ومفيش حجز جديد اتعمل.","unavailable":"🔴 المنتج غير متاح حاليًا. لم يتم حجز أي مبلغ."}
            edit(chat_id,msg_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        start_boompay_qstash_for_order(order)
        edit(chat_id,msg_id,f"✅ تم استلام طلبك وحجز {esc(order['price'])} ج.\n\n🛍 {esc(order['name'])}\n🆔 رقم الطلب: <code>{esc(order['oid'])}</code>\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.\nالطلب في انتظار مراجعة الإدارة وتنفيذه.")
        send(ADMIN_ID,f"📦 <b>طلب BoomPay يدوي جديد</b>\nالمنتج: {esc(order['name'])}\nالسعر: {esc(order['price'])} ج\nالعميل: {esc(uid)}\nرقم الطلب: <code>{esc(order['oid'])}</code>\nتكلفة المزود: ${esc(order['provider_usd'])}\nمرجع سعر الصرف: {esc(order['fx_rate'])} بتاريخ {esc(order['fx_date'])}")
    elif data=="bp_store":
        snapshot=get_boompay_catalog()
        products=snapshot.get("products",[]) if snapshot else []
        if not products or time.time()-int(snapshot.get("updated_at",0))>21600:
            edit(chat_id,msg_id,"المتجر غير متاح حاليًا. حاول مرة أخرى لاحقًا.")
            return
        page_count = max(1, (len(products) + BOOMPAY_STORE_PAGE_SIZE - 1) // BOOMPAY_STORE_PAGE_SIZE)
        edit(chat_id,msg_id,"افتح 🏠 القائمة لاختيار القسم والمنتج.", [[{"text":"📂 عرض الأقسام","callback_data":"menu_shop"}]])

    elif data=="admin_boompay_categories":
        snapshot = get_boompay_catalog()
        products = snapshot.get("products", []) if snapshot else []
        if not products:
            edit(chat_id, msg_id, "لا يوجد كتالوج متاح. حدّث الكتالوج أولًا.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        version = str(snapshot.get("version", ""))
        overrides = get_boompay_category_overrides()
        kb = []
        for index, item in enumerate(products):
            category = boompay_product_category(item, overrides)
            label = boompay_category_labels(snapshot).get(category, category)
            name = str(item.get("name") or item.get("provider_id") or "منتج")[:34]
            kb.append([{"text":f"{name} — {label}", "callback_data":f"bp_admin_product:{index}:{version}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id, msg_id, "🗂 <b>تصنيف منتجات المتجر</b>\\nالتصنيف تلقائي حسب اسم المنتج، ويمكنك تغييره يدويًا لكل منتج:", kb)
    elif data.startswith("bp_admin_product:"):
        snapshot = get_boompay_catalog()
        parts = data.split(":")
        try:
            index = int(parts[1])
        except (IndexError, TypeError, ValueError):
            index = -1
        version = parts[2] if len(parts) > 2 else ""
        products = snapshot.get("products", []) if snapshot else []
        if not snapshot or version != str(snapshot.get("version", "")) or index < 0 or index >= len(products):
            edit(chat_id, msg_id, "الكتالوج تغير. افتح قائمة التصنيفات مرة أخرى.")
            return
        item = products[index]
        current = boompay_product_category(item)
        kb = [[{"text":label, "callback_data":f"bp_admin_set:{index}:{version}:{category}"}]
              for category, label in boompay_category_labels(snapshot).items()]
        kb.append([{"text":"🔄 رجوع للتصنيف التلقائي","callback_data":f"bp_admin_set:{index}:{version}:auto"}])
        kb.append([{"text":"⬅ قائمة المنتجات","callback_data":"admin_boompay_categories"}])
        current_label = boompay_category_labels(snapshot).get(current, current)
        edit(chat_id, msg_id, f"🛍 <b>{esc(item.get('name') or item.get('provider_id'))}</b>\\nالقسم الحالي: {esc(current_label)}\\nاختر القسم الجديد:", kb)
    elif data.startswith("bp_admin_set:"):
        snapshot = get_boompay_catalog()
        parts = data.split(":")
        try:
            index = int(parts[1])
        except (IndexError, TypeError, ValueError):
            index = -1
        version = parts[2] if len(parts) > 2 else ""
        category = parts[3] if len(parts) > 3 else ""
        products = snapshot.get("products", []) if snapshot else []
        valid_category_keys = set(boompay_category_labels(snapshot)) if snapshot else set()
        if not snapshot or version != str(snapshot.get("version", "")) or index < 0 or index >= len(products) or (category != "auto" and category not in valid_category_keys):
            edit(chat_id, msg_id, "الكتالوج تغير أو القسم غير صالح. لم يتم حفظ أي تعديل.")
            return
        overrides = get_boompay_category_overrides()
        provider_id = str(products[index].get("provider_id") or "")
        if category == "auto":
            overrides.pop(provider_id, None)
        else:
            overrides[provider_id] = category
        if not save_boompay_category_overrides(overrides):
            edit(chat_id, msg_id, "تعذر حفظ التصنيف. لم يتم تغيير أي شيء.")
            return
        edit(chat_id, msg_id, "✅ تم تحديث تصنيف المنتج.", [[{"text":"⬅ قائمة المنتجات","callback_data":"admin_boompay_categories"}]])
    elif data=="admin_boompay_catalog":
        try:
            payload = build_boompay_client().get_products()
            report = boompay_catalog_metadata_diagnostic(payload)
            edit(chat_id, msg_id, report, [[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]])
        except BoomPayNotConfigured:
            edit(chat_id, msg_id, "⚠️ أضف مفتاح BoomPay أولاً.")
        except BoomPayError as exc:
            edit(chat_id, msg_id, "❌ تعذر قراءة الكتالوج أو أن شكل الرد غير متوافق: " + esc(exc))
        except Exception:
            edit(chat_id, msg_id, "❌ تعذر معاينة الكتالوج حاليًا.")
    elif data=="admin_boompay_auth":
        current = get_boompay_auth_scheme()
        updated = "X-API-Key" if current == "Bearer" else "Bearer"
        if save_boompay_auth_scheme(updated):
            edit(chat_id, msg_id, f"✅ تم تغيير طريقة المصادقة إلى {updated}.", [[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]])
        else:
            edit(chat_id, msg_id, "⚠️ تعذر حفظ طريقة المصادقة. لم يتم تغيير الإعداد.")
    elif data=="admin_boompay_url":
        save_state(uid, {"step":"boompay_base_url"})
        edit(chat_id, msg_id, "🌐 ابعت رابط API الأساسي باستخدام HTTPS فقط. الافتراضي: https://api.boompay.shop")
    elif data=="admin_boompay_test":
        client = build_boompay_client()
        if not client.configured:
            edit(chat_id, msg_id, "⚠️ إعداد المفتاح غير مكتمل.")
        else:
            # Both calls are read-only. Comparing two documented GET routes
            # helps distinguish a route-specific issue from host-level WAF blocking.
            checks = []
            balance_usd = None
            try:
                balance_payload = client.get_balance()
                balance_usd = extract_balance_usd(balance_payload)
                checks.append("✅ GET /v1/balance: نجح")
            except BoomPayError as e:
                checks.append("❌ GET /v1/balance: " + esc(str(e)))
            except Exception:
                checks.append("❌ GET /v1/balance: تعذر تنفيذ الفحص")
            try:
                client.get_products()
                checks.append("✅ GET /v1/products: نجح")
            except BoomPayError as e:
                checks.append("❌ GET /v1/products: " + esc(str(e)))
            except Exception:
                checks.append("❌ GET /v1/products: تعذر تنفيذ الفحص")
            if balance_usd is not None:
                checks.append("💵 رصيد محفظة المزوّد: <b>$" + esc(format(balance_usd, '.2f')) + " USD</b>")
            checks.append("هذا فحص قراءة فقط؛ لم يتم إنشاء أي طلب أو خصم رصيد.")
            edit(chat_id, msg_id, "🔎 <b>نتيجة فحص BoomPay:</b>\\n\\n" + "\\n".join(checks))
    elif data=="admin_boompay_clear":
        if delete_boompay_api_key():
            edit(chat_id, msg_id, "✅ تم حذف مفتاح BoomPay المحفوظ.")
        else:
            edit(chat_id, msg_id, "⚠️ تعذر حذف المفتاح لأن قاعدة البيانات غير متاحة.")
    elif data=="admin_commission":
        rate=get_marketplace_commission_rate()
        total=get_marketplace_commission_total()
        save_state(uid, {"step":"market_commission"})
        edit(chat_id, msg_id, f"💸 <b>إعداد عمولة سوق المستخدمين</b>\n\nالنسبة الحالية: <b>{rate:g}%</b>\nإجمالي عمولات المنصة المسجلة: <b>{total:.2f} ج</b>\n\nابعت النسبة الجديدة من 0 إلى 100.\nمثال: 10 أو 7.5", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_cats":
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
        edit(chat_id, msg_id, f"📂 <b>{cat_emoji(cname)} {esc(cname)}</b>\n\nالحالة: {'مخفي 🙈' if is_hidden else 'ظاهر 👁'}", [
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
        edit(chat_id, msg_id, f"✅ تم {'إخفاء' if cname in hid else 'إظهار'} القسم {esc(cname)}", [[{"text":"⬅ الأقسام","callback_data":"admin_cats"}]])
    elif data.startswith("cat_del:"):
        cname=data[8:]
        removed=delete_products_atomic("category", cname)
        if removed is None:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم حذف القسم أو منتجاته."); return
        if removed < 0:
            edit(chat_id, msg_id, "⚠️ لا يمكن حذف القسم الآن لوجود طلب شراء معلق لمنتج بداخله. عالج الطلب أولاً."); return
        cc=get_custom_cats()
        if cname in cc: del cc[cname]; save_custom_cats(cc)
        hid=get_hidden_cats()
        if cname in hid: hid.remove(cname); save_hidden_cats(hid)
        dele=get_deleted_cats()
        if cname not in dele: dele.append(cname); save_deleted_cats(dele)
        edit(chat_id, msg_id, f"✅ اتحذف القسم {esc(cname)} و{removed} منتج.", [[{"text":"⬅ الأقسام","callback_data":"admin_cats"}]])
    elif data.startswith("cat_rename:"):
        cname=data[11:]; save_state(uid, {"step":"cat_rename","old_cat":cname}); edit(chat_id, msg_id, "✏ ابعت الاسم الجديد للقسم:")
    elif data.startswith("cat_emoji:"):
        cname=data[10:]; save_state(uid, {"step":"cat_emoji_edit","cat":cname}); edit(chat_id, msg_id, f"🎨 ابعت الايموجي الجديد لقسم {esc(cname)}:")
    elif data=="cat_add_new":
        save_state(uid, {"step":"cat_add_name"}); edit(chat_id, msg_id, "➕ ابعت اسم القسم الجديد بالانجليزي؟ مثال: TikTok")
    elif data=="admin_orders":
        lst=get_list("hootpay:pending_orders")
        if not lst: edit(chat_id, msg_id, "مفيش طلبات شراء معلقة."); return
        kb=[]
        for i,x in enumerate(lst):
            kb.append([{"text":f"✅ تأكيد - {esc(x['name'])[:20]} - {esc(x['price'])} ج","callback_data":f"ao_ok:{x.get('oid', i)}"}])
            kb.append([{"text":f"❌ رفض - ID: {esc(x['uid'])}","callback_data":f"ao_no:{x.get('oid', i)}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id, msg_id, f"📦 <b>طلبات شراء معلقة: {len(lst)}</b>\n\nدوس تأكيد عشان تخصم وتتم الطلب، او رفض عشان الفلوس ترجع للعميل.", kb)
        for i,x in enumerate(lst):
            send(ADMIN_ID, f"📦 <b>طلب شراء #{i}</b>\n\n🛒 <b>المنتج:</b> {esc(x['name'])}\n💰 <b>السعر:</b> {esc(x['price'])} ج\n🆔 <b>ID العميل:</b> {esc(x['uid'])}\n📦 <b>ID المنتج:</b> {esc(x['pid'])}")
    elif data.startswith("ao_ok:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("seller"):
            settled=settle_marketplace_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم تتم التسوية المالية. تأكد من اتصال Upstash Redis، ولم يتم اعتماد البيع. راجع حالة الطلب قبل المحاولة مرة أخرى."); return
            gross=round(float(x["price"]),2)
            rate=float(x.get("commission_rate", 10))
            fee=round(gross*rate/100,2)
            seller_net=round(gross-fee,2)
            send(str(x["seller"]), f"💰 تم بيع حسابك: {esc(x['name'])}\nسعر البيع: {gross:.2f} ج\nالعمولة ({rate:g}%): {fee:.2f} ج\nصافي أرباحك المتاح للسحب: {seller_net:.2f} ج")
        else:
            settled=settle_regular_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم يتم تأكيد الطلب. تعذر تحديث الرصيد والطلب بأمان؛ لم يتم اعتماد أي تغيير."); return
        send(str(x["uid"]), f"✅ <b>تم اكتمال طلبك!</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(x['price'])} ج اتخصمت من رصيدك\n\nللاستلام تواصل مع الدعم: {SUPPORT}")
        edit(chat_id, msg_id, f"✅ تم تأكيد الطلب وخصم {esc(x['price'])} ج من العميل {esc(x['uid'])}.")
    elif data.startswith("ao_no:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("seller"):
            settled=settle_marketplace_order_atomic(x, "rejected")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ تعذر تنفيذ الاسترجاع بأمان. تأكد من اتصال Upstash Redis، ولم يتم تغيير الأرصدة أو المخزون."); return
        else:
            settled=settle_regular_order_atomic(x, "rejected")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ تعذر رفض الطلب واسترجاع المبلغ بأمان. لم يتم اعتماد أي تغيير؛ راجع اتصال Upstash وحالة الطلب."); return
        send(str(x["uid"]), f"❌ <b>تم رفض طلبك</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(x['price'])} ج رجعت لرصيدك\n\nتواصل مع الدعم لمعرفة السبب: {SUPPORT}")
        edit(chat_id, msg_id, f"❌ تم رفض الطلب ورجعت الفلوس للعميل {esc(x['uid'])}.")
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
        if not prods:
            edit(chat_id, msg_id, "🛠 <b>مفيش منتجات خالص - المتجر فاضي</b>", kb); return
        edit(chat_id, msg_id, "🛠 <b>إدارة المنتجات - اختر القسم:</b>\n\nهتشوف كل حساب لوحده ومين صاحبه.", kb)
    elif data.startswith("mcat:"):
        cat=data[5:]; prods=[x for x in get_products() if x["cat"]==cat]; kb=[]
        for p in prods:
            kb.append([{"text":f"{p['emoji']} {esc(p['name'])} - {esc(p['price'])} ج | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"admin_manage"}])
        edit(chat_id, msg_id, f"📂 <b>{esc(cat)}</b> - {len(prods)} منتج\n\nدوس على أي منتج عشان تحذفه أو تعدله:", kb)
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
        pid=data[5:]
        removed=delete_products_atomic("id", pid)
        if removed is None: edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم حذف المنتج."); return
        if removed < 0: edit(chat_id, msg_id, "⚠️ لا يمكن حذف المنتج لوجود طلب شراء معلق عليه. عالج الطلب أولاً."); return
        if removed == 0: edit(chat_id, msg_id, "المنتج مش موجود أو اتحذف بالفعل."); return
        edit(chat_id, msg_id, "✅ اتحذف واتحفظ في Upstash.")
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
    elif data=="menu_shop":
        kb=cats_kb()
        if not kb: edit(chat_id, msg_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        edit(chat_id, msg_id, "🛍 <b>دليل المتجر</b>\nاختر القسم المناسب لك:", kb)
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {esc(p['name'])} - {esc(p['price'])} ج","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {esc(cat)}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ الشراء متوقف مؤقتًا لحماية الأرصدة. قاعدة البيانات غير متاحة، حاول لاحقًا."); return
        pid=data[4:]
        order, error=purchase_product_atomic(uid, pid, uuid.uuid4().hex[:16])
        if error:
            messages={
                "balance":"❌ رصيدك مش كافي لإتمام الشراء.",
                "stock":"🔴 المنتج خلص.",
                "product":"المنتج مش موجود.",
                "self":"❌ مينفعش تشتري الحساب اللي انت عارضه للبيع.",
                "price":"⚠️ سعر المنتج غير صالح. تواصل مع الدعم.",
                "database":"⚠️ تعذر إتمام الشراء بأمان بسبب مشكلة في قاعدة البيانات. لم يتم تنفيذ العملية."
            }
            edit(chat_id, msg_id, messages.get(error, "⚠️ تعذر إتمام الشراء. حاول مرة أخرى."))
            return
        edit(chat_id, msg_id, f"⏳ <b>تم استلام طلبك وهو في انتظار تأكيد الأدمن</b>\n\n🛒 {esc(order['name'])}\n💰 {esc(order['price'])} ج\n🔒 اتحجزت من رصيدك ومش هتقدر تستخدمها لحد ما يتأكد الطلب او يترفض")
        send(ADMIN_ID, f"📦 <b>طلب شراء جديد</b>\n\n🛒 {esc(order['name'])}\n💰 {esc(order['price'])} ج\n🆔 ID العميل: {esc(uid)}\n📦 ID المنتج: {esc(pid)}")
    elif data=="menu_topup": edit(chat_id, msg_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; num=VOD_NUMBER if data=="topup_vod" else ETS_NUMBER; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"حول على الرقم ده:\n{num}\n\nاكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix")
    elif data=="menu_withdraw": save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 اكتب المبلغ اللي عايز تسحبه:")
    elif data=="admin_sell":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة، لا يمكن مراجعة طلبات البيع بأمان."); return
        lst=get_list("hootpay:pending_sell")
        if not lst: edit(chat_id, msg_id, "مفيش بيع معلق."); return
        changed=False
        for item in lst:
            if not item.get("oid"):
                item["oid"]=uuid.uuid4().hex[:16]
                changed=True
        if changed: save_list("hootpay:pending_sell", lst)
        kb=[]
        for item in lst:
            oid=str(item["oid"])
            kb.append([{"text":f"✅ قبول {esc(item.get('platform',''))} - {esc(item.get('price',''))} ج","callback_data":f"as_ok:{oid}"},{"text":"❌ رفض","callback_data":f"as_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
        for item in lst:
            send(ADMIN_ID, f"📦 <b>طلب بيع {esc(item.get('oid',''))}</b>\n\n🖥 <b>المنصة:</b> {esc(item.get('platform',''))}\n👤 <b>اليوزر:</b> {esc(item.get('username',''))}\n🔑 <b>الباسورد:</b> {esc(item.get('password',''))}\n📧 <b>الريكفري:</b> {esc(item.get('recovery',''))}\n💰 <b>السعر:</b> {esc(item.get('price',''))} ج\n📝 <b>الوصف:</b> {esc(item.get('desc',''))}\n🆔 <b>من:</b> {esc(item.get('uid',''))}")
    elif data.startswith("as_ok:") or data.startswith("as_no:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير طلب البيع."); return
        action="accept" if data.startswith("as_ok:") else "reject"
        oid=data.split(":",1)[1]
        pending=next((item for item in get_list("hootpay:pending_sell") if str(item.get("oid",""))==oid), None)
        if not pending:
            edit(chat_id, msg_id, "الطلب اتعالج بالفعل أو لم يعد موجودًا."); return
        product=None
        if action=="accept":
            cat=find_cat(pending.get("platform",""), include_hidden=True) or pending.get("platform","TikTok")
            product={"id":"u"+uuid.uuid4().hex[:12],"name":f"{cat} - {pending.get('desc','حساب')[:25]}","cat":cat,"price":float(pending.get("price",100)),"stock":1,"desc":pending.get("desc",""),"emoji":cat_emoji(cat),"seller":str(pending["uid"]),"seller_platform":pending.get("platform",""),"seller_username":pending.get("username","")}
        result=review_pending_sell_atomic(oid, action, product)
        if result==1:
            send(str(pending["uid"]), "✅ تم قبول حسابك ونزوله في المتجر." if action=="accept" else "❌ تم رفض حسابك.")
            edit(chat_id, msg_id, "✅ تم قبول طلب البيع وإضافة الحساب للمتجر." if action=="accept" else "❌ تم رفض طلب البيع.")
        elif result==2:
            edit(chat_id, msg_id, "الطلب اتعالج بالفعل.")
        elif result==-2:
            edit(chat_id, msg_id, "⚠️ الحساب ده موجود بالفعل في طلب بيع آخر أو في المتجر. لم تتم إضافته مرة ثانية.")
        else:
            edit(chat_id, msg_id, "⚠️ تعذر معالجة الطلب. لم يتم اعتماد أي تغيير؛ حدّث قائمة طلبات البيع وحاول مرة أخرى.")
    elif data=="admin_topup":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة، لا يمكن مراجعة طلبات الشحن بأمان."); return
        lst=get_list("hootpay:pending_topup")
        changed=False
        for item in lst:
            if not item.get("oid"): item["oid"]=uuid.uuid4().hex[:16]; changed=True
        if changed: save_list("hootpay:pending_topup",lst)
        if not lst: edit(chat_id, msg_id, "مفيش شحن معلق."); return
        kb=[]
        for item in lst:
            oid=str(item["oid"])
            kb.append([{"text":f"✅ {esc(item['amount'])} ج - {esc(item['uid'])}","callback_data":f"at_ok:{oid}"},{"text":"❌","callback_data":f"at_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>شحن معلق:</b>", kb)
    elif data.startswith("at_ok:") or data.startswith("at_no:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير طلب الشحن."); return
        action="approve" if data.startswith("at_ok:") else "reject"
        oid=data.split(":",1)[1]
        item=next((v for v in get_list("hootpay:pending_topup") if str(v.get("oid",""))==oid),None)
        if not item: edit(chat_id,msg_id,"الطلب اتعالج بالفعل أو لم يعد موجودًا."); return
        result=review_financial_atomic("topup",oid,action,str(item["uid"]))
        if result==1:
            if action=="approve": send(str(item["uid"]),f"✅ تم شحن {esc(item['amount'])} ج")
            edit(chat_id,msg_id,"✅ تم اعتماد الشحن." if action=="approve" else "❌ تم رفض الشحن.")
        elif result==2: edit(chat_id,msg_id,"الطلب اتعالج بالفعل.")
        else: edit(chat_id,msg_id,"⚠️ تعذر معالجة طلب الشحن. لم يتم اعتماد أي تغيير.")
    elif data=="admin_withdraw":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة، لا يمكن مراجعة طلبات السحب بأمان."); return
        lst=get_list("hootpay:pending_withdraw")
        changed=False
        for item in lst:
            if not item.get("oid"): item["oid"]=uuid.uuid4().hex[:16]; changed=True
        if changed: save_list("hootpay:pending_withdraw",lst)
        if not lst: edit(chat_id, msg_id, "مفيش سحب معلق."); return
        kb=[]
        for item in lst:
            oid=str(item["oid"])
            kb.append([{"text":f"✅ {esc(item['amount'])} ج - {esc(item['uid'])}","callback_data":f"aw_ok:{oid}"},{"text":"❌","callback_data":f"aw_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>طلبات سحب معلقة:</b>\n\n⚠️ <b>مهم:</b> حوّل المبلغ يدويًا للمستخدم أولًا، وبعد نجاح التحويل فقط اضغط زر التأكيد. زر التأكيد يسجل إتمام السحب ولا ينفذ تحويلًا ماليًا تلقائيًا.", kb)
    elif data.startswith("aw_ok:") or data.startswith("aw_no:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير طلب السحب."); return
        action="approve" if data.startswith("aw_ok:") else "reject"
        oid=data.split(":",1)[1]
        item=next((v for v in get_list("hootpay:pending_withdraw") if str(v.get("oid",""))==oid),None)
        if not item: edit(chat_id,msg_id,"الطلب اتعالج بالفعل أو لم يعد موجودًا."); return
        result=review_financial_atomic("withdraw",oid,action,str(item["uid"]))
        if result==1:
            if action=="approve": send(str(item["uid"]),f"✅ تم قبول سحب {esc(item['amount'])} ج على {esc(item['method'])} - {esc(item['number'])}")
            else: send(str(item["uid"]),"❌ تم رفض السحب وإرجاع المبلغ إلى أرباحك المتاحة.")
            edit(chat_id,msg_id,"✅ تم اعتماد السحب." if action=="approve" else "❌ تم رفض السحب وإرجاع الرصيد.")
        elif result==2: edit(chat_id,msg_id,"الطلب اتعالج بالفعل.")
        else: edit(chat_id,msg_id,"⚠️ تعذر معالجة طلب السحب. لم يتم اعتماد أي تغيير.")
    elif data=="admin_add": save_state(uid, {"step":"add_name"}); edit(chat_id, msg_id, "➕ ابعت اسم الخدمة:")
    elif data=="admin_del":
        prods=get_products(); kb=[]
        for p in prods: kb.append([{"text":f"🗑 {esc(p['name'])}","callback_data":f"del:{p['id']}"}])
        edit(chat_id, msg_id, "اختر خدمة للحذف:", kb)
    elif data.startswith("del:"):
        pid=data[4:]
        removed=delete_products_atomic("id", pid)
        if removed is None: edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم حذف المنتج."); return
        if removed < 0: edit(chat_id, msg_id, "⚠️ لا يمكن حذف المنتج لوجود طلب شراء معلق عليه. عالج الطلب أولاً."); return
        edit(chat_id, msg_id, "✅ اتحذفت." if removed else "المنتج مش موجود أو اتحذف بالفعل.")

def handle_text(uid, chat_id, text, chat_type="", message_id=None):
    if not is_country_confirmed(uid):
        pending_state = get_state(uid)
        if pending_state.get("step") in (
            "boompay_customer_data", "boompay_api_key",
            "boompay_fulfill", "boompay_reject_reason"
        ):
            telegram_delete_message(chat_id, message_id)
        send_country_prompt(chat_id)
        return
    if text in ("🏪 BoomPay","BoomPay","/boompay"):
        send(chat_id, "افتح 🏠 القائمة لاختيار القسم والمنتج."); return
    if text in ("🏠 القائمة","القائمة"):
        kb=cats_kb()
        if not kb: send(chat_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", kb); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); send(chat_id, f"💰 <b>رصيدك</b>\n\n🟣 شحن متاح: {esc(u['topup'])} ج\n🟢 أرباح متاحة: {esc(u['earnings'])} ج\n🔒 محجوز لطلبات معلقة: {esc(u.get('held',0))} ج\n\n🛒 المتاح تقدر تشتري بيه = شحن + أرباح\n🏧 المتاح اللي تقدر تسحبه = {esc(u['earnings'])} ج (أرباح فقط)"); return
    if text in ("📋 طلباتي","طلباتي"):
        # Never serve financial history or delivery credentials from local fallback.
        if not redis or REDIS_DOWN:
            send(chat_id, "⚠️ سجل الطلبات غير متاح مؤقتًا بسبب اتصال قاعدة البيانات. لم نعرض بيانات قديمة أو ناقصة؛ حاول مرة أخرى بعد عودة الاتصال.")
            return
        u=get_user(uid)
        if REDIS_DOWN:
            send(chat_id, "⚠️ سجل الطلبات غير متاح مؤقتًا بسبب اتصال قاعدة البيانات. حاول مرة أخرى بعد عودة الاتصال.")
            return
        po=[x for x in get_list("hootpay:pending_orders") if str(x.get("uid"))==str(uid)]
        bp_pending=[x for x in get_boompay_pending() if str(x.get("uid"))==str(uid)]
        bp_history=[x for x in get_list(BOOMPAY_HISTORY_KEY) if str(x.get("uid"))==str(uid)]
        if REDIS_DOWN:
            send(chat_id, "⚠️ تعذر قراءة سجل الطلبات كاملًا. لم نعرض نتيجة قد تكون ناقصة؛ حاول مرة أخرى.")
            return
        sections=[]
        if po:
            sections.append("⏳ طلبات المتجر العادي:\n"+"\n".join(
                f"- {x.get('name','منتج')} - {x.get('price','?')} ج (معلق)" for x in po))
        if bp_pending:
            sections.append("🛍 طلبات BoomPay المعلقة:\n"+"\n".join(
                f"- {x.get('name','منتج')} - {x.get('price','?')} ج (تنفيذ يدوي — {x.get('oid','')})" for x in bp_pending))
        if u["orders"]:
            sections.append("✅ طلبات مكتملة:\n"+"\n".join(
                f"- {o.get('name','منتج')} - {o.get('price','?')} ج" for o in u["orders"]))
        if bp_history:
            sections.append("📚 سجل طلبات BoomPay:\n"+"\n".join(
                f"- {x.get('name','منتج')} - {x.get('price','?')} ج — {'مكتمل' if x.get('status')=='completed' else 'مرفوض/مسترجع'}" for x in bp_history))
            for completed in bp_history:
                if completed.get("status")=="completed":
                    delivery=decrypt_boompay_delivery(completed)
                    if delivery is None:
                        sections.append(f"⚠️ تعذر فك تشفير بيانات تسليم {completed.get('name','المنتج')}. البيانات لم تُعرض لحماية حسابك. تواصل مع الدعم.")
                    elif delivery:
                        sections.append(f"🔐 بيانات تسليم {completed.get('name','المنتج')} — الطلب {completed.get('oid','')}:\n{delivery}")
                    else:
                        sections.append(f"⚠️ لا توجد بيانات تسليم محفوظة للطلب {completed.get('oid','')}. تواصل مع الدعم.")
        history_sent = send_long_plain(chat_id, "\n\n".join(sections) if sections else "📦 مفيش طلبات.")
        if not history_sent:
            # Do not log history text or delivery credentials; only report a generic delivery failure.
            send(chat_id, "⚠️ تعذر إرسال سجل الطلبات كاملًا. بعض الرسائل قد لا تكون وصلت؛ حاول فتح «طلباتي» مرة أخرى.")
        return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); send(chat_id, f"👤 <b>حسابك</b>\n🆔 {esc(uid)}\n🟣 {esc(u['topup'])} ج\n🟢 {esc(u['earnings'])} ج\n🔒 محجوز: {esc(u.get('held',0))} ج"); return
    if text in ("💸 بيع","بيع"):
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
    if text in ("➕ شحن","شحن"): send(chat_id, "➕ <b>شحن رصيد</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"): save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="boompay_customer_data":
        if chat_type != "private":
            clear_state(uid); send(chat_id,"⚠️ تم إلغاء إدخال البيانات لأن البيانات الشخصية لا تُرسل إلا في المحادثة الخاصة مع البوت."); return
        telegram_delete_message(chat_id, message_id)
        snapshot=get_boompay_catalog()
        fields=st.get("fields") or []
        values=decrypt_boompay_customer_value(st.get("values_enc"))
        if st.get("values_enc") and not isinstance(values,dict):
            clear_state(uid); send(chat_id,"⚠️ تعذر استعادة بياناتك المشفرة بأمان. لم يتم حجز أي مبلغ؛ ابدأ الطلب من جديد."); return
        if not isinstance(values,dict): values={}
        try: field_index=int(st.get("field_index",0))
        except (TypeError,ValueError):
            clear_state(uid); send(chat_id,"⚠️ انتهت جلسة إدخال البيانات. ابدأ الطلب من جديد."); return
        if not redis or REDIS_DOWN:
            clear_state(uid); send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حجز أي مبلغ."); return
        if not isinstance(fields,list) or field_index<0 or field_index>=len(fields):
            clear_state(uid); send(chat_id,"⚠️ بيانات الطلب غير صالحة. ابدأ من جديد."); return
        value=text.strip()
        if not value or len(value)>1000:
            send(chat_id,"❌ القيمة غير صالحة. ابعت قيمة من 1 إلى 1000 حرف."); return
        values[str(fields[field_index])]=value; field_index+=1
        if field_index<len(fields):
            encrypted_values=encrypt_boompay_customer_data(values)
            if encrypted_values is None:
                clear_state(uid); send(chat_id,"⚠️ تعذر تشفير البيانات بأمان. لم يتم حجز أي مبلغ."); return
            st.pop("values",None); st["values_enc"]=encrypted_values
            st["field_index"]=field_index; save_state(uid,st)
            send(chat_id,f"📝 اكتب قيمة: <b>{esc(fields[field_index])}</b>"); return
        version=str(st.get("catalog_version","")); products=snapshot.get("products",[]) if snapshot else []
        try: product_index=int(st.get("product_index",-1))
        except (TypeError,ValueError): product_index=-1
        if version!=str(snapshot.get("version","") if snapshot else "") or product_index<0 or product_index>=len(products) or time.time()-int(snapshot.get("updated_at",0))>21600:
            clear_state(uid); send(chat_id,"⚠️ تغير الكتالوج أو انتهت صلاحيته. لم يتم حجز أي مبلغ؛ ابدأ من جديد."); return
        item=products[product_index]
        try:
            product_fields=customer_input_fields(item)
        except ValueError:
            clear_state(uid); send(chat_id,"⚠️ بيانات المنتج غير متوافقة. لم يتم حجز أي مبلغ."); return
        if [str(field).strip() for field in fields] != product_fields:
            clear_state(uid); send(chat_id,"⚠️ تغيرت بيانات المنتج المطلوبة. لم يتم حجز أي مبلغ؛ ابدأ من جديد."); return
        supplier_product=(str(item.get("delivery_type") or "").strip().lower()=="supplier"
                          or bool(str(item.get("input_key") or "").strip()))
        customer_value=values.get(product_fields[0]) if supplier_product else values
        encrypted=encrypt_boompay_customer_data(customer_value)
        if encrypted is None:
            clear_state(uid); send(chat_id,"⚠️ تعذر تشفير بيانات الطلب بأمان. لم يتم حجز أي مبلغ."); return
        order,error=reserve_boompay_order_atomic(uid,item,state.get("oid") or uuid.uuid4().hex[:16],version,encrypted)
        if error:
            clear_state(uid)
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر تأكيد الحجز بسبب مشكلة في قاعدة البيانات. راجع طلباتك قبل إعادة المحاولة.","uncertain":"⚠️ لم نتمكن من تأكيد نتيجة العملية بسبب انقطاع الاتصال. لا تعاود الشراء الآن؛ راجع (طلباتي) أو تواصل مع الدعم للتأكد من حالة الرصيد.","duplicate_update":"ℹ️ تم استلام ضغطة الشراء دي قبل كده، ومفيش حجز جديد اتعمل."}
            send(chat_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        start_boompay_qstash_for_order(order)
        clear_state(uid)
        send(chat_id,"✅ تم استلام طلبك وحجز "+esc(order["price"])+" ج.\\nالمنتج: "+esc(order["name"])+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.")
        send(ADMIN_ID,"📦 <b>طلب BoomPay يدوي جديد</b>\\nالمنتج: "+esc(order["name"])+"\\nالسعر: "+esc(order["price"])+" ج\\nالعميل: "+esc(uid)+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nتكلفة المزود: $"+esc(order["provider_usd"])+"\\nبيانات العميل محفوظة مشفرة.")
        return
    if step=="boompay_base_url":
        if not is_admin(uid) or str(chat_id) != str(uid):
            clear_state(uid)
            send(chat_id, "❌ تغيير إعدادات BoomPay متاح للأدمن في المحادثة الخاصة فقط.")
            return
        if not save_boompay_base_url(text.strip()):
            send(chat_id, "❌ الرابط غير صالح. استخدم رابط HTTPS لمضيف عام بدون بيانات دخول أو query أو fragment.")
            return
        clear_state(uid)
        send(chat_id, "✅ تم حفظ رابط BoomPay API. اختبر الاتصال من إعدادات BoomPay.")
        return
    if step=="boompay_api_key":
        update = request.get_json(silent=True) or {}
        message = update.get("message", {})
        message_id = message.get("message_id")
        if message.get("chat", {}).get("type") != "private" or str(chat_id) != str(uid):
            clear_state(uid)
            telegram_delete_message(chat_id, message_id)
            send(chat_id, "⚠️ لا ترسل مفتاح API في مجموعة. أعد العملية من المحادثة الخاصة مع البوت.")
            return
        if not is_admin(uid):
            clear_state(uid); telegram_delete_message(chat_id, message_id); return
        api_key = text.strip()
        telegram_delete_message(chat_id, message_id)
        if not api_key or len(api_key) > 4096 or any(ch.isspace() for ch in api_key):
            send(chat_id, "❌ المفتاح غير صالح. ابعت قيمة API Key فقط بدون مسافات أو أسطر."); return
        if not save_boompay_api_key(api_key):
            send(chat_id, "⚠️ لم يتم حفظ المفتاح. تأكد من اتصال Redis وإعداد BOOMPAY_ENCRYPTION_SECRET. لم يتم تخزينه في الذاكرة المؤقتة."); return
        clear_state(uid)
        send(chat_id, "✅ تم حفظ مفتاح BoomPay مشفّرًا. استخدم «اختبار الاتصال» للتأكد من صلاحيته.")
        return
    if step in ("boompay_fulfill","boompay_reject_reason"):
        if not is_admin(uid) or str(chat_id) != str(uid):
            clear_state(uid)
            send(chat_id,"❌ معالجة طلبات BoomPay متاحة للأدمن في المحادثة الخاصة فقط.")
            return
        telegram_delete_message(chat_id, message_id)
        oid=str(st.get("oid",""))
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            clear_state(uid); send(chat_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        if step=="boompay_fulfill":
            if "|" not in text:
                send(chat_id,"الصيغة غير صحيحة. ابعت: مرجع المزود | بيانات التسليم"); return
            reference,delivery=[part.strip() for part in text.split("|",1)]
            if not reference or not delivery:
                send(chat_id,"لازم تدخل مرجع المزود وبيانات التسليم معًا."); return
            if len(reference)>160 or len(delivery)>2000:
                send(chat_id,"⚠️ البيانات أطول من الحد المسموح. المرجع حتى 160 حرفًا وبيانات التسليم حتى 2000 حرف. أعد إرسالها مختصرة دون فقد أي جزء مهم."); return
            result=settle_boompay_order_atomic(oid,"completed",reference,delivery)
            if result==1:
                clear_state(uid)
                customer_notified = send(str(order["uid"]),f"✅ <b>تم تنفيذ طلبك</b>\nالمنتج: {esc(order['name'])}\nرقم الطلب: <code>{esc(oid)}</code>\n\nبيانات التسليم:\n<code>{esc(delivery)}</code>")
                if customer_notified:
                    send(chat_id,f"✅ تم تسجيل التسليم وإشعار العميل للطلب {esc(oid)}.")
                else:
                    send(chat_id,f"⚠️ تم تسجيل التسليم وحفظ البيانات، لكن تيليجرام لم يؤكد وصول الإشعار للعميل. يمكنه استرجاع البيانات من «طلباتي». رقم الطلب: {esc(oid)}.")
            elif result==2:
                clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
            elif result==-4:
                clear_state(uid); send(chat_id,"🚨 تم إيقاف استعادة التسوية لحماية بيانات مالية أحدث. لا تعاود معالجة الطلب؛ يلزم فحص سجل Redis ومطابقة حالة الطلب والرصيد يدويًا.")
            else:
                send(chat_id,"⚠️ لم يتم تأكيد نتيجة التسوية. لا تعاود تنفيذها قبل مراجعة حالة الطلب والرصيد.")
            return
        reason=text.strip()
        if not reason:
            send(chat_id,"اكتب سبب الرفض."); return
        if len(reason)>300:
            send(chat_id,"سبب الرفض يجب ألا يتجاوز 300 حرف. أعد إرساله مختصرًا."); return
        result=settle_boompay_order_atomic(oid,"rejected",reason,"")
        if result==1:
            clear_state(uid)
            customer_notified = send(str(order["uid"]),f"❌ تعذر تنفيذ طلبك. تم إرجاع {esc(order['price'])} ج إلى رصيدك.\nالسبب: {esc(reason)}")
            if customer_notified:
                send(chat_id,f"✅ تم رفض الطلب وإرجاع المبلغ وإشعار العميل. رقم الطلب: {esc(oid)}")
            else:
                send(chat_id,f"⚠️ تم رفض الطلب وإرجاع المبلغ، لكن تيليجرام لم يؤكد وصول الإشعار للعميل. يمكنه مراجعة «طلباتي». رقم الطلب: {esc(oid)}")
        elif result==2:
            clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
        elif result==-4:
            clear_state(uid); send(chat_id,"🚨 تم إيقاف استعادة التسوية لحماية بيانات مالية أحدث. لا تعاود معالجة الطلب؛ يلزم فحص سجل Redis ومطابقة حالة الطلب والرصيد يدويًا.")
        else:
            send(chat_id,"⚠️ لم يتم تأكيد نتيجة الرفض والاسترجاع. لا تعاود التنفيذ قبل مراجعة حالة الطلب والرصيد.")
        return
    if step=="market_commission":
        if not redis or REDIS_DOWN:
            send(chat_id, "⚠️ تعذر حفظ العمولة لأن قاعدة البيانات غير متاحة. لم يتم تغيير النسبة."); return
        if not is_admin(uid):
            clear_state(uid); send(chat_id, "❌ انت مش أدمن."); return
        try:
            new_rate=float(text.strip().replace(",", "."))
            if not 0 <= new_rate <= 100: raise ValueError()
        except:
            send(chat_id, "❌ النسبة غير صحيحة. ابعت رقم من 0 إلى 100، مثال 10 أو 7.5:"); return
        db_set("hootpay:marketplace:commission_rate", round(new_rate, 4))
        clear_state(uid)
        send(chat_id, f"✅ تم تحديث عمولة سوق المستخدمين إلى <b>{new_rate:g}%</b>.\nالتغيير هيطبق على الطلبات الجديدة فقط.")
        return
    if step=="cat_add_name":
        new_name=text.strip()
        if find_cat(new_name, include_hidden=True):
            send(chat_id, "❌ القسم ده موجود اصلا. اكتب اسم تاني:"); return
        dele=get_deleted_cats()
        if new_name in dele: dele.remove(new_name); save_deleted_cats(dele)
        st["cat_name"]=new_name; st["step"]="cat_add_emoji"; save_state(uid, st); send(chat_id, "ابعت ايموجي القسم:"); return
    if step=="cat_add_emoji":
        cc=get_custom_cats(); cc[st.get("cat_name","قسم")]=text.strip(); save_custom_cats(cc); clear_state(uid); send(chat_id, f"✅ اتضاف قسم: {esc(text.strip())} {esc(st.get('cat_name'))}"); return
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
        clear_state(uid); send(chat_id, f"✅ اتعدل القسم من {esc(old)} لـ {esc(new)}"); return
    if step=="cat_emoji_edit":
        cname=st.get("cat")
        cc=get_custom_cats(); cc[cname]=text.strip(); save_custom_cats(cc)
        prods=get_products()
        for p in prods:
            if p["cat"]==cname: p["emoji"]=text.strip()
        save_products(prods)
        clear_state(uid); send(chat_id, f"✅ اتعدل الايموجي بتاع قسم {esc(cname)} لـ {esc(text.strip())}"); return
    if step in ("edit_price","edit_stock","edit_name","edit_desc"):
        pid=st.get("pid")
        if step=="edit_price":
            value=valid_amount(text)
            if value is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
            field="price"
        elif step=="edit_stock":
            try:
                value=int(text.strip())
                if value < 0: raise ValueError()
            except:
                send(chat_id, "اكتب رقم صحيح أكبر من أو يساوي صفر"); return
            field="stock"
        elif step=="edit_name":
            value=text.strip()[:80]
            if not value: send(chat_id, "الاسم مينفعش يكون فاضي"); return
            field="name"
        else:
            value=text.strip()[:500]
            field="desc"
        result=update_product_field_atomic(pid, field, value)
        if result is None:
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل المنتج."); return
        if result == -3:
            send(chat_id, "⚠️ لا يمكن تعديل المخزون أثناء وجود طلب شراء معلق على المنتج. عالج الطلب أولاً."); return
        if result < 0:
            send(chat_id, "المنتج مش موجود أو التعديل غير صالح."); clear_state(uid); return
        clear_state(uid)
        send(chat_id, "✅ تم تعديل المنتج وحفظ التغيير بأمان.")
        return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]
        clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {esc(target)}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج للمستخدم {esc(target)}:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="topup_amount":
        amt=valid_amount(text)
        if amt is None: send(chat_id, "اكتب مبلغ أكبر من صفر"); return
        st["amount"]=amt; st["step"]="topup_proof"; save_state(uid, st); num=VOD_NUMBER if st['method']=="فودافون كاش" else ETS_NUMBER; send(chat_id, f"حول {esc(amt)} ج على الرقم ده:\n{num}\n\nبعد ما تحول، هتجيلك رسالة فيها رقم العملية، انسخه وابعته هنا:")
    elif step=="topup_proof":
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"method":st["method"],"proof":text[:100]}
        if not submit_topup_atomic(item):
            send(chat_id,"⚠️ طلب الشحن ده موجود بالفعل وفي انتظار المراجعة، أو تعذر الاتصال بقاعدة البيانات. راجع طلباتك قبل إعادة الإرسال.")
            return
        clear_state(uid)
        send(chat_id, f"⏳ اتبعت للأدمن وفي انتظار التأكيد.\n\nلو مستعجل تواصل مع الدعم: {SUPPORT}")
        send(ADMIN_ID, f"💰 شحن جديد\nمن: {esc(uid)}\nالمبلغ: {esc(st['amount'])} ج\nالطريقة: {esc(st['method'])}\nإثبات: {esc(text[:100])}")
    elif step=="sell_platform":
        found=find_cat(text, include_hidden=False)
        if not found:
            cats=get_all_cats()
            send(chat_id, f"❌ مفيش قسم اسمه كدا.\n\nاكتب اسم قسم موجود بالظبط.\nالأقسام المتاحة: {esc(', '.join(cats))}\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
        st["platform"]=found; st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
    elif step=="sell_username":
        st["username"]=text.strip()[:100]; st["step"]="sell_password"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>3/6 - الباسورد؟</b>")
    elif step=="sell_password":
        st["password"]=text.strip()[:100]; st["step"]="sell_recovery"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>4/6 - إيميل الريكفري أو 2FA؟</b>\nلو مفيش اكتب: مفيش")
    elif step=="sell_recovery":
        st["recovery"]=text.strip()[:100]; st["step"]="sell_price"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>5/6 - السعر؟</b>")
    elif step=="sell_price":
        price=valid_amount(text)
        if price is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["price"]=price; st["step"]="sell_desc"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>6/6 - وصف الحساب؟</b>")
    elif step=="sell_desc":
        st["desc"]=text.strip()[:300]
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"desc":st.get("desc","")}
        sell_result=submit_pending_sell_atomic(item)
        if sell_result != 1:
            if sell_result == -1:
                send(chat_id, "⚠️ الحساب ده موجود بالفعل في طلب بيع معلق أو في المتجر. مينفعش تعرض نفس الحساب للبيع مرتين.")
            else:
                send(chat_id, "⚠️ تعذر حفظ طلب البيع بأمان بسبب مشكلة في قاعدة البيانات. لم يتم إرسال الطلب؛ حاول مرة أخرى لاحقًا.")
            return
        clear_state(uid)
        send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>\n⚠ غير الباسورد بعد البيع، ومتشاركش باسوردك الحقيقي في أي مكان تاني.")
        send(ADMIN_ID, f"💸 <b>بيع جديد - في انتظار المراجعة</b>\n\n🖥 <b>المنصة:</b> {esc(st.get('platform',''))}\n👤 <b>اليوزر:</b> {esc(st.get('username',''))}\n🔑 <b>الباسورد:</b> {esc(st.get('password',''))}\n📧 <b>الريكفري:</b> {esc(st.get('recovery',''))}\n💰 <b>السعر:</b> {esc(st.get('price',''))} ج\n📝 <b>الوصف:</b> {esc(st.get('desc',''))}\n🆔 <b>من:</b> {esc(uid)}")
    elif step=="withdraw_amount":
        amt=valid_amount(text)
        if amt is None: send(chat_id, "اكتب مبلغ أكبر من صفر"); return
        if not redis or REDIS_DOWN:
            send(chat_id,"⚠️ السحب متوقف مؤقتًا لحماية رصيدك بسبب عدم اتصال قاعدة البيانات.")
            return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك المتاحة {esc(u['earnings'])} ج بس."); return
        st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method":
        method=text.strip()[:20]
        if method not in ("فودافون","اتصالات","فودافون كاش","اتصالات كاش"):
            send(chat_id,"اكتب فودافون أو اتصالات.")
            return
        st["method"]=method; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"method":st["method"],"number":text.strip()[:20]}
        ok,error=submit_withdraw_atomic(item)
        if not ok:
            if error=="duplicate":
                send(chat_id,"⏳ عندك بالفعل طلب سحب مطابق في انتظار المراجعة. لم يتم خصم أي مبلغ إضافي.")
            else:
                send(chat_id,"❌ رصيد الأرباح المتاح لم يعد كافيًا، أو تعذر الاتصال بقاعدة البيانات. لم يتم إرسال طلب السحب.")
            return
        clear_state(uid)
        send(chat_id, "⏳ اتبعت للأدمن وتم حجز المبلغ من أرباحك.")
        send(ADMIN_ID, f"🏧 سحب\nمن: {esc(uid)}\nالمبلغ: {esc(st['amount'])} ج\nالطريقة: {esc(st['method'])}\nالرقم: {esc(text.strip()[:20])}")
    elif step=="add_name": st["name"]=text.strip()[:80]; st["step"]="add_cat"; save_state(uid, st); send(chat_id, "ابعت اسم القسم بالانجليزي؟ مثال: TikTok"); return
    elif step=="add_cat":
        found=find_cat(text, include_hidden=True)
        if not found:
            send(chat_id, "❌ مفيش قسم اسمه كدا. اعمل القسم الاول من إدارة الأقسام في لوحة الأدمن، بعدين ارجع ضيف المنتج."); return
        st["cat"]=found; st["step"]="add_price"; save_state(uid, st); send(chat_id, "ابعت السعر:")
    elif step=="add_price":
        v=valid_amount(text)
        if v is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["price"]=v; st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        v=valid_amount(text)
        if v is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["stock"]=int(v); st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        nid="p"+uuid.uuid4().hex[:12]; cat=find_cat(st.get("cat",""), include_hidden=True) or st.get("cat","【entity-Canva¦canonical_name=Canva】")
        product={"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"stock":st["stock"],"desc":text.strip()[:500],"emoji":cat_emoji(cat),"seller":None}
        if not add_product_atomic(product):
            send(chat_id, "⚠️ تعذر حفظ المنتج في قاعدة البيانات. لم تتم إضافته؛ حاول مرة أخرى.")
            return
        clear_state(uid); send(chat_id, f"✅ اتحفظت: {esc(st['name'])} - {esc(st['price'])} ج في قسم {esc(cat)}")
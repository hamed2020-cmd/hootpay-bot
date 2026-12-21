import os, json, requests, re, html, time, hmac, uuid, hashlib, base64, unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlsplit, quote, parse_qsl
import ipaddress
import math
from flask import Flask, request, jsonify, make_response
from cryptography.fernet import Fernet, InvalidToken
from boompay_client import BoomPayClient, BoomPayError, BoomPayNotConfigured, BoomPayUncertainResult, BoomPayConflict, extract_product_list, normalize_product, extract_balance_usd, provider_idempotency_key, customer_input_fields, extract_order, classify_order_status, build_order_payload, fetch_usd_egp_rate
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
QSTASH_WORKER_URL = os.environ.get("QSTASH_WORKER_URL", os.environ.get("QSTASH_URL", "")).strip()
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

def account_credentials_fernet():
    if not BOOMPAY_ENCRYPTION_SECRET or len(BOOMPAY_ENCRYPTION_SECRET) < 32: return None
    derived=base64.urlsafe_b64encode(hashlib.sha256(("hootpay-account-credentials:"+BOOMPAY_ENCRYPTION_SECRET).encode()).digest())
    return Fernet(derived)

def encrypt_account_credentials(username,password,recovery):
    cipher=account_credentials_fernet()
    if cipher is None: return None
    try: return cipher.encrypt(json.dumps({"username":str(username or ""),"password":str(password or ""),"recovery":str(recovery or "")},ensure_ascii=False,separators=(",",":")).encode()).decode("ascii")
    except Exception: return None

def decrypt_account_credentials(encrypted):
    cipher=account_credentials_fernet()
    if cipher is None or not encrypted: return None
    try:
        value=json.loads(cipher.decrypt(str(encrypted).encode("ascii")).decode("utf-8"))
        return value if isinstance(value,dict) else None
    except Exception: return None

def account_delivery_text(order):
    credentials=decrypt_account_credentials(order.get("account_delivery_enc"))
    if not credentials: return "\n⚠️ تعذر فك تشفير بيانات الحساب بأمان. تواصل مع الدعم."
    return (f"\n🖥 المنصة: {esc(order.get('account_platform',''))}"
            f"\n📝 الوصف: {esc(order.get('account_desc',''))}"
            f"\n🔐 <b>بيانات الحساب:</b>\n👤 اسم المستخدم: <code>{esc(credentials.get('username',''))}</code>"
            f"\n🔑 كلمة المرور: <code>{esc(credentials.get('password',''))}</code>"
            f"\n📧 الاسترداد: <code>{esc(credentials.get('recovery','') or 'غير مسجل')}</code>"
            f"\n\n⚠️ غيّر كلمة المرور وبيانات الاسترداد فور استلام الحساب.")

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
        return v if math.isfinite(v) and v > 0 else None
    except:
        return None


def money_amount(x):
    """Normalize wallet prices to cents using the same half-up rule as Redis Lua."""
    try:
        value = Decimal(str(x))
        if not value.is_finite() or value <= 0:
            return None
        return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError, OverflowError):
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
        if ARGV[3] and ARGV[3] ~= '' and tostring(product.seller or '') ~= ARGV[3] then return -2 end
        if blocked[tostring(product.id)] then return -1 end
        removed = removed + 1
    else
        table.insert(kept, product)
    end
end
redis.call('SET', KEYS[1], cjson.encode(kept))
return removed
"""

def delete_products_atomic(mode, target, owner_uid=None):
    if not redis or REDIS_DOWN or mode not in ("id", "category"):
        return None
    try:
        result = redis.eval(
            PRODUCT_DELETE_LUA,
            keys=["hootpay:products", "hootpay:pending_orders"],
            args=[mode, str(target), str(owner_uid or "")]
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
        if ARGV[4] and ARGV[4] ~= '' and tostring(product.seller or '') ~= ARGV[4] then return -4 end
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

def update_seller_product_description_atomic(seller_uid, pid, description):
    if not redis or REDIS_DOWN:
        return None
    try:
        result = redis.eval(
            PRODUCT_FIELD_UPDATE_LUA,
            keys=["hootpay:products", "hootpay:pending_orders"],
            args=[str(pid), "desc", json.dumps(description, ensure_ascii=False), str(seller_uid)]
        )
        return int(result)
    except Exception:
        print("SELLER PRODUCT UPDATE FAILED")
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
    label = str(c).strip()
    return CAT_EMOJI.get(c, CAT_EMOJI.get(" " + label, CAT_EMOJI.get(label, '📦')))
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
        "canva":" 【entity-Canva¦canonical_name=Canva】","كانفا":" 【entity-Canva¦canonical_name=Canva】",
        "netflix":" 【entity-Netflix¦canonical_name=Netflix】","نتفليكس":" 【entity-Netflix¦canonical_name=Netflix】",
        "shahid":"Shahid VIP","shahid vip":"Shahid VIP","شاهد":"Shahid VIP",
        "youtube":"YouTube","يوتيوب":"YouTube",
        "spotify":" Spotify","سبوتيفاي":" Spotify",
        "instagram":" Instagram","insta":" Instagram","انستا":" Instagram","انستجرام":" Instagram",
        "gmail":"Gmail","جيميل":"Gmail",
        "microsoft":" Microsoft","مايكروسوفت":" Microsoft",
        "notion":" Notion","نوشن":" Notion",
        "zoom":" Zoom","زوم":" Zoom",
        "udemy":" Udemy","يودمي":" Udemy",
        "chatgpt":"ChatGPT","chat gpt":"ChatGPT",
        "facebook":" Facebook","فيسبوك":" Facebook",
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
        # Hoot Pay wallet currency is EGP for Egypt and USD elsewhere.
        # Never reinterpret a non-zero legacy balance without an explicit migration.
        expected_wallet_currency = 'EGP' if code == 'EG' else 'USD'
        if not user.get('wallet_currency'):
            balances = [user.get('topup', 0), user.get('earnings', 0), user.get('held', 0)]
            if all(isinstance(value, (int, float)) and float(value) == 0 for value in balances):
                user['wallet_currency'] = expected_wallet_currency
            else:
                user['wallet_currency_migration_required'] = True
        elif user.get('wallet_currency') != expected_wallet_currency:
            return False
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

def account_currency_for_country(country_code):
    """Hoot Pay uses EGP for Egyptian accounts and USD for all other countries."""
    return 'EGP' if str(country_code or '').upper() == 'EG' else 'USD'


def get_user_currency(uid):
    """Return the confirmed wallet currency; legacy mismatches fail closed."""
    try:
        user = get_user(uid)
        if user.get('country_confirmed') is not True:
            return None
        expected = account_currency_for_country(user.get('country_code'))
        if user.get('wallet_currency') != expected or user.get('wallet_currency_migration_required'):
            return None
        return expected
    except Exception:
        return None


def get_usd_egp_rate_cached(max_age_seconds=21600):
    """Return a recent USD/EGP reference quote, cached to avoid per-view FX calls."""
    if not redis or REDIS_DOWN:
        return None
    key = 'hootpay:fx:usd_egp_reference'
    try:
        cached = db_get(key, None)
        now = int(time.time())
        if isinstance(cached, dict):
            rate = float(cached.get('rate', 0))
            fetched_at = int(cached.get('fetched_at', 0))
            if rate > 0 and 0 <= now - fetched_at <= max_age_seconds:
                return {'rate': rate, 'date': str(cached.get('date', '')), 'fetched_at': fetched_at}
        rate, observed_date = fetch_usd_egp_rate()
        quote = {'rate': float(rate), 'date': str(observed_date), 'fetched_at': now}
        if quote['rate'] <= 0:
            return None
        db_set(key, quote)
        stored = db_get(key, None)
        if not isinstance(stored, dict) or float(stored.get('rate', 0)) != quote['rate']:
            return None
        return quote
    except Exception:
        return None


def convert_marketplace_amount(amount, from_currency, to_currency, rate):
    """Convert only between EGP and USD using one positive, explicit FX snapshot."""
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        source = str(from_currency or '').upper()
        target = str(to_currency or '').upper()
        fx = Decimal(str(rate))
        if not value.is_finite() or value < 0 or not fx.is_finite() or source not in ('EGP', 'USD') or target not in ('EGP', 'USD') or fx <= 0:
            return None
        if source == target:
            converted = value
        elif source == 'USD':
            converted = value * fx
        else:
            converted = value / fx
        return float(converted.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None


def format_currency_amount(amount, currency):
    symbol = 'ج.م' if currency == 'EGP' else '$'
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not value.is_finite():
            value = Decimal("0.00")
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        value = Decimal("0.00")
    return f"{value:,.2f} {symbol}"


def product_price_label(product, viewer_uid=None):
    currency = str(product.get('price_currency') or 'EGP').upper()
    if currency not in ('EGP', 'USD'):
        currency = 'EGP'
    label = format_currency_amount(product.get('price', 0), currency)
    viewer_currency = get_user_currency(viewer_uid) if viewer_uid is not None else None
    if viewer_currency and viewer_currency != currency:
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(product.get('price', 0), currency, viewer_currency, quote['rate']) if quote else None
        if converted is not None:
            label = format_currency_amount(converted, viewer_currency)
        else:
            label = "سعر التحويل غير متاح مؤقتًا"
    return label


def is_egyptian_user(uid):
    """Allow withdrawal features only for country-confirmed Egyptian accounts."""
    try:
        user = get_user(uid)
        return user.get('country_confirmed') is True and str(user.get('country_code', '')).upper() == 'EG'
    except Exception:
        return False


def get_marketplace_selling_scope():
    """Return 'egypt_only' by default; unknown or unavailable settings fail closed."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:marketplace_selling_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_marketplace_selling_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:marketplace_selling_scope', scope)
        return True
    except Exception:
        return False


def get_withdrawal_scope():
    """Return the configured withdrawal audience; default safely to Egyptians only."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:withdrawal_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_withdrawal_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:withdrawal_scope', scope)
        return True
    except Exception:
        return False


def can_access_withdrawal(uid):
    """Check the admin-configured audience independently from payout-rail availability."""
    return get_withdrawal_scope() == 'all' or is_egyptian_user(uid)


def can_user_sell(uid):
    if not is_country_confirmed(uid):
        return False
    scope = get_marketplace_selling_scope()
    return scope == 'all' or is_egyptian_user(uid)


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
    # Legacy Telegram WebAppData does not carry a trustworthy end-user IP country.
    # Never accept a country code supplied by the client through this webhook path.
    send(chat_id, '🔒 تأكيد الدولة متاح فقط من صفحة التأكيد الآمنة داخل البوت. افتح زر تأكيد الدولة وحاول مرة أخرى.')


def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not isinstance(u, dict):
        u = {"id":str(uid),"topup":0,"earnings":0,"held":0,"orders":[],"wallet_currency":None}
        db_set(f"hootpay:user:{uid}", u)
        return u
    if "held" not in u or not isinstance(u.get("held"), (int,float)): u["held"] = 0
    if "topup" not in u or not isinstance(u.get("topup"), (int,float)): u["topup"] = 0
    if "earnings" not in u or not isinstance(u.get("earnings"), (int,float)): u["earnings"] = 0
    if "orders" not in u or not isinstance(u.get("orders"), list): u["orders"] = []
    if "wallet_currency" not in u: u["wallet_currency"] = None
    return u
def save_user(u): db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid):
    s = db_get(f"hootpay:state:{uid}", {})
    if not isinstance(s, dict): return {}
    if str(s.get("step","")).startswith("sell_") and s.get("seller_credentials_enc"):
        credentials=decrypt_account_credentials(s.get("seller_credentials_enc"))
        if not credentials:
            s["_seller_credentials_error"]=True
        else:
            s.update(credentials)
    return s

def save_state(uid,s):
    value=dict(s) if isinstance(s,dict) else {}
    if str(value.get("step","")).startswith("sell_") and any(k in value for k in ("username","password","recovery")):
        encrypted=encrypt_account_credentials(value.get("username",""),value.get("password",""),value.get("recovery",""))
        value.pop("username",None); value.pop("password",None); value.pop("recovery",None)
        if encrypted:
            value["seller_credentials_enc"]=encrypted
            value.pop("_seller_credentials_error",None)
        else:
            value.pop("seller_credentials_enc",None)
            value["_seller_credentials_error"]=True
    db_set(f"hootpay:state:{uid}", value)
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

def get_minimum_topup(currency="EGP"):
    currency = str(currency or "").upper()
    if currency not in ("EGP", "USD"):
        return None
    default = 50.0 if currency == "EGP" else 1.0
    try:
        value = float(db_get(f"hootpay:settings:minimum_topup:{currency}", default))
        if not math.isfinite(value) or value <= 0:
            return default
        return round(value, 2)
    except (TypeError, ValueError, OverflowError):
        return default


def save_minimum_topup(currency, amount):
    currency = str(currency or "").upper()
    try:
        amount = float(amount)
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or not 0 < amount <= 1000000000:
            return False
        if not redis or REDIS_DOWN:
            return False
        key = f"hootpay:settings:minimum_topup:{currency}"
        db_set(key, round(amount, 2))
        return not REDIS_DOWN and float(db_get(key, -1)) == round(amount, 2)
    except Exception:
        return False


def get_marketplace_commission_total(currency="EGP"):
    currency = currency if currency in ("EGP", "USD") else "EGP"
    value = db_get(f"hootpay:marketplace:commission_total:{currency}", 0)
    try:
        return round(max(0, float(value)), 2)
    except:
        return 0


def _profit_decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def get_boompay_profit_totals():
    """Calculate realized BoomPay margin from completed provider orders only."""
    totals = {"EGP": Decimal("0.00"), "USD": Decimal("0.00")}
    count = 0
    unclassified = 0
    history = db_get(BOOMPAY_HISTORY_KEY, [])
    if not isinstance(history, list):
        history = []
    for order in history:
        if not isinstance(order, dict) or str(order.get("status") or "").lower() != "completed":
            continue
        if str(order.get("provider") or "").lower() != "boompay":
            continue
        currency = str(order.get("price_currency") or "").upper()
        revenue = _profit_decimal(order.get("price"))
        provider_cost_usd = _profit_decimal(order.get("provider_usd"))
        if currency not in totals or revenue is None or provider_cost_usd is None:
            unclassified += 1
            continue
        if currency == "USD":
            cost = provider_cost_usd
        else:
            provider_fx = _profit_decimal(order.get("fx_rate"))
            if provider_fx is None or provider_fx <= 0:
                unclassified += 1
                continue
            cost = provider_cost_usd * provider_fx
        totals[currency] += (revenue - cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        count += 1
    return {key: float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            for key, value in totals.items()}, count, unclassified


def get_platform_profit_report():
    boompay, boompay_count, unclassified = get_boompay_profit_totals()
    commissions = {currency: get_marketplace_commission_total(currency)
                   for currency in ("EGP", "USD")}
    sales = {}
    for currency in ("EGP", "USD"):
        try:
            sales[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_sales_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            sales[currency] = 0.0
    product_commissions = {}
    for currency in ("EGP", "USD"):
        try:
            product_commissions[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_commission_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            product_commissions[currency] = 0.0
    totals = {currency: round(commissions[currency] + boompay[currency] + product_commissions[currency], 2)
              for currency in ("EGP", "USD")}
    return {
        "commissions": commissions, "platform_product_commissions": product_commissions,
        "boompay": boompay, "totals": totals,
        "product_sales": sales, "boompay_orders": boompay_count,
        "unclassified_boompay_orders": unclassified,
    }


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
local pending_order = pending[pending_index]
if pending_order.account_sale == true then
    local force_admin_resolution = ARGV[18] == '1'
    if action == 'done' and not force_admin_resolution then
        if pending_order.escrow_status ~= 'held' then return -8 end
        if (tonumber(pending_order.escrow_until) or 0) > (tonumber(ARGV[13]) or 0) then return -9 end
    elseif action == 'rejected' and not force_admin_resolution then
        return -10
    end
end

-- Decode and validate every record before writing anything.
local buyer_raw = redis.call('GET', KEYS[2])
if not buyer_raw then return -1 end
local buyer = cjson.decode(buyer_raw)
local seller, total, ledger, products
if action == 'done' then
    local seller_raw = redis.call('GET', KEYS[3])
    if not seller_raw then return -2 end
    seller = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (ARGV[15] == 'EGP' and seller_country ~= 'EG')
        or (ARGV[15] == 'USD' and seller_country == 'EG')
        or tostring(seller.wallet_currency or '') ~= ARGV[15]
        or seller.country_confirmed ~= true
        or seller.wallet_currency_migration_required == true then return -6 end
    local buyer_country = string.upper(tostring(buyer.country_code or ''))
    if not string.match(buyer_country, '^[A-Z][A-Z]$')
        or (ARGV[16] == 'EGP' and buyer_country ~= 'EG')
        or (ARGV[16] == 'USD' and buyer_country == 'EG')
        or tostring(buyer.wallet_currency or '') ~= ARGV[16]
        or buyer.country_confirmed ~= true
        or buyer.wallet_currency_migration_required == true then return -7 end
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
    table.insert(ledger, {order=ARGV[1], seller=ARGV[12], gross=tonumber(ARGV[3]), currency=ARGV[15], buyer_currency=ARGV[16], buyer_amount=price, fx_rate=tonumber(ARGV[17]), rate=tonumber(ARGV[4]), commission=tonumber(ARGV[5]), seller_net=tonumber(ARGV[6]), time=tonumber(ARGV[13])})
else
    buyer.topup = (tonumber(buyer.topup) or 0) + (tonumber(ARGV[8]) or 0)
    buyer.earnings = (tonumber(buyer.earnings) or 0) + (tonumber(ARGV[9]) or 0)
    local found = false
    local pending_order = pending[pending_index]
    for _, product in ipairs(products) do
        if tostring(product.id) == ARGV[11] then
            local safe_pre_delivery_rollback = pending_order and pending_order.account_sale == true
                and pending_order.escrow_status == 'held' and pending_order.dispute_at == nil
            if not (pending_order and pending_order.account_sale == true) or safe_pre_delivery_rollback then
                product.stock = (tonumber(product.stock) or 0) + 1
            end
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

MARKETPLACE_ACCOUNT_DISPUTE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if tostring(order.uid or '') ~= ARGV[2] then return -2 end
        if order.account_sale ~= true then return -3 end
        if order.escrow_status == 'disputed' then return 2 end
        if order.escrow_status ~= 'held' then return -4 end
        if (tonumber(order.escrow_until) or 0) <= tonumber(ARGV[3]) then return -5 end
        order.escrow_status='disputed'
        order.dispute_at=tonumber(ARGV[3])
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if order.account_sale ~= true then return -3 end
        if order.escrow_status ~= 'disputed' then return -4 end
        order.escrow_status='held'
        order.dispute_at=nil
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


def resolve_marketplace_account_dispute(order_id):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA,keys=["hootpay:pending_orders"],args=[str(order_id)]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE RESOLUTION FAILED")
        return None


def report_marketplace_account_issue(uid, order_id, now=None):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_LUA,keys=["hootpay:pending_orders"],
            args=[str(order_id),str(uid),str(int(time.time() if now is None else now))]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE FAILED")
        return None


def process_marketplace_account_escrow_order(order_id, now=None):
    if not redis or REDIS_DOWN: return {"ok":False,"status":"database"}
    timestamp=int(time.time() if now is None else now)
    order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==str(order_id)),None)
    if not order:
        marker=db_get(f"hootpay:marketplace:settlement:{order_id}",None)
        return {"ok":True,"status":"already_processed"} if marker in ("done","rejected") else {"ok":False,"status":"missing_pending_order"}
    if not order.get("account_sale"): return {"ok":False,"status":"not_account_sale"}
    if order.get("escrow_status")=="disputed": return {"ok":True,"status":"disputed"}
    if order.get("escrow_status")!="held": return {"ok":False,"status":"invalid_escrow_state"}
    due=int(order.get("escrow_until") or 0)
    if due<=0: return {"ok":False,"status":"missing_deadline"}
    if timestamp<due:
        scheduled=publish_marketplace_account_escrow_release(order_id,due-timestamp)
        return {"ok":scheduled=="accepted","status":"rescheduled" if scheduled=="accepted" else "schedule_"+scheduled}
    settled=settle_marketplace_order_atomic(order,"done")
    if settled==2: return {"ok":True,"status":"already_processed"}
    if settled!=1: return {"ok":False,"status":"settlement_failed"}
    gross=round(float(order.get("seller_gross",order.get("price",0))),2)
    currency=str(order.get("seller_currency") or "EGP")
    rate=float(order.get("commission_rate",10)); fee=round(gross*rate/100,2); net=round(gross-fee,2)
    send(str(order["uid"]),f"✅ انتهت مدة ضمان حساب {esc(order.get('name'))} بنجاح، وتم اعتماد الطلب.")
    send(str(order["seller"]),f"💰 انتهى ضمان بيع {esc(order.get('name'))}.\nالسعر: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك المضافة: {esc(format_currency_amount(net,currency))}")
    return {"ok":True,"status":"released","seller_net":net}


def settle_marketplace_order_atomic(order, action, allow_disputed=False):
    if not redis or REDIS_DOWN or not order.get("seller"):
        return 0
    try:
        order_id = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        buyer_gross = round(float(order.get("price", 0)), 2)
        gross = round(float(order.get("seller_gross", buyer_gross)), 2)
        seller_currency = str(order.get("seller_currency") or "EGP").upper()
        buyer_currency = str(order.get("buyer_currency") or "EGP").upper()
        fx_rate = float(order.get("fx_rate", 1) or 1)
        if seller_currency not in ("EGP", "USD") or buyer_currency not in ("EGP", "USD") or gross <= 0 or buyer_gross <= 0:
            return 0
        rate = float(order.get("commission_rate", 10))
        if not 0 <= rate <= 100 or gross <= 0:
            return 0
        fee = round(gross * rate / 100, 2)
        seller_net = round(gross - fee, 2)
        buyer_order = {"name": order.get("name", ""), "price": buyer_gross, "currency": buyer_currency, "status": "done"}
        if order.get("account_sale"):
            buyer_order.update({"account_sale": True, "account_code": order.get("account_code", ""),
                "account_platform": order.get("account_platform", ""), "account_desc": order.get("account_desc", ""),
                "account_delivery_enc": order.get("account_delivery_enc", ""),
                "purchased_at": order.get("purchased_at", 0), "escrow_until": order.get("escrow_until", 0)})
        result = redis.eval(
            MARKETPLACE_SETTLEMENT_LUA,
            keys=[
                f"hootpay:marketplace:settlement:{order_id}",
                f"hootpay:user:{order['uid']}",
                f"hootpay:user:{order['seller']}",
                f"hootpay:marketplace:commission_total:{seller_currency}",
                f"hootpay:marketplace:commission_ledger:{seller_currency}",
                "hootpay:products",
                "hootpay:pending_orders"
            ],
            args=[
                order_id, action, str(gross), str(rate), str(fee),
                str(seller_net), json.dumps(buyer_order, ensure_ascii=False),
                str(order.get("use_top", 0)), str(order.get("use_earn", 0)),
                str(buyer_gross), str(order.get("pid", "")), str(order["seller"]),
                str(int(time.time())), str(order.get("uid", "")),
                seller_currency, buyer_currency, str(fx_rate), "1" if allow_disputed else "0"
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
local seller_price = math.floor((tonumber(product.price) or 0) * 100 + 0.5) / 100
if seller_price <= 0 then return -6 end
local product_currency = tostring(product.price_currency or 'EGP')
local buyer_currency = tostring(user.wallet_currency or '')
local buyer_country = string.upper(tostring(user.country_code or ''))
if not string.match(buyer_country, '^[A-Z][A-Z]$') then return -7 end
if (buyer_currency == 'EGP' and buyer_country ~= 'EG')
    or (buyer_currency == 'USD' and buyer_country == 'EG') then return -7 end
if (product_currency ~= 'EGP' and product_currency ~= 'USD')
    or (buyer_currency ~= 'EGP' and buyer_currency ~= 'USD')
    or buyer_currency ~= ARGV[5]
    or product_currency ~= ARGV[8]
    or user.country_confirmed ~= true
    or user.wallet_currency_migration_required == true then return -7 end
local actual_seller = ''
if seller ~= nil and seller ~= cjson.null then actual_seller = tostring(seller) end
if actual_seller ~= ARGV[9] then return -7 end
if actual_seller ~= '' then
    local seller_raw = redis.call('GET', KEYS[4])
    if not seller_raw then return -7 end
    local seller_user = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller_user.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (product_currency == 'EGP' and seller_country ~= 'EG')
        or (product_currency == 'USD' and seller_country == 'EG')
        or tostring(seller_user.wallet_currency or '') ~= product_currency
        or seller_user.country_confirmed ~= true
        or seller_user.wallet_currency_migration_required == true then return -7 end
end
if seller_price ~= tonumber(ARGV[10]) then return -9 end
local fx_rate = tonumber(ARGV[6]) or 0
local buyer_price = seller_price
if product_currency ~= buyer_currency then
    if fx_rate <= 0 then return -8 end
    if product_currency == 'USD' and buyer_currency == 'EGP' then
        buyer_price = math.floor((seller_price * fx_rate) * 100 + 0.5) / 100
    elseif product_currency == 'EGP' and buyer_currency == 'USD' then
        buyer_price = math.floor((seller_price / fx_rate) * 100 + 0.5) / 100
    else
        return -8
    end
end
if buyer_price <= 0 then return -6 end
local price = buyer_price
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
    price=price, buyer_currency=buyer_currency, seller_gross=seller_price,
    seller_currency=product_currency, fx_rate=fx_rate,
    fx_date=ARGV[7], use_top=use_top, use_earn=use_earn
}
if seller ~= nil and seller ~= cjson.null and tostring(seller) ~= '' then
    order.seller = tostring(seller)
    order.commission_rate = tonumber(ARGV[4]) or 10
end
if product.account_credentials_enc ~= nil and product.account_credentials_enc ~= cjson.null then
    if tostring(product.account_credentials_enc) == '' or tostring(seller or '') == '' then return -10 end
    local purchased_at=tonumber(ARGV[11]) or 0
    if purchased_at <= 0 then return -10 end
    order.account_sale=true
    order.account_code=tostring(product.account_code or '')
    order.account_platform=tostring(product.seller_platform or product.cat or '')
    order.account_desc=tostring(product.desc or '')
    order.account_delivery_enc=tostring(product.account_credentials_enc)
    order.purchased_at=purchased_at
    order.escrow_until=purchased_at+86400
    order.escrow_status='held'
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
        buyer_currency = get_user_currency(str(uid))
        if buyer_currency not in ("EGP", "USD"):
            return None, "currency"
        product = next((item for item in get_products() if str(item.get("id")) == str(pid)), None)
        if not product:
            return None, "product"
        is_account_sale = bool(product.get("seller") and (product.get("seller_platform") or product.get("account_credentials_enc")))
        if is_account_sale:
            if not product.get("account_credentials_enc") or decrypt_account_credentials(product.get("account_credentials_enc")) is None:
                return None, "account_credentials"
            if not _qstash_configuration_ready():
                return None, "escrow_not_configured"
        product_currency = str(product.get("price_currency") or "EGP").upper()
        if product_currency not in ("EGP", "USD"):
            return None, "currency"
        if product_currency == buyer_currency:
            fx_rate, fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            fx_rate, fx_date = quote["rate"], quote["date"]
        rate=10.0 if is_account_sale else get_marketplace_commission_rate()
        expected_price = money_amount(product.get("price", 0))
        if expected_price is None:
            return None, "price"
        result=redis.eval(
            MARKETPLACE_PURCHASE_LUA,
            keys=[f"hootpay:user:{uid}", "hootpay:products", "hootpay:pending_orders",
                  f"hootpay:user:{product.get('seller')}" if product.get("seller") else "hootpay:user:__admin__"],
            args=[str(uid), str(pid), str(oid), str(rate), buyer_currency, str(fx_rate), str(fx_date), product_currency, str(product.get("seller") or ""), str(expected_price), str(int(time.time()))]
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
        return None, {-1:"balance", -2:"stock", -3:"user", -4:"product", -5:"self", -6:"price", -7:"currency", -8:"fx_unavailable", -9:"product_changed", -10:"account_credentials"}.get(code, "failed")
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
if tostring(buyer.wallet_currency or '') ~= tostring(order.buyer_currency or 'EGP') then return -5 end
local products_raw = redis.call('GET', KEYS[4])
if not products_raw then return -2 end
local products = cjson.decode(products_raw)
local price = tonumber(order.price) or 0
buyer.held = math.floor(math.max(0, (tonumber(buyer.held) or 0) - price) * 100 + 0.5) / 100
local sales_total = nil
local commission_total = nil
if action == 'done' then
    local sales_raw = redis.call('GET', KEYS[5])
    sales_total = sales_raw and tonumber(cjson.decode(sales_raw)) or 0
    local commission_raw = redis.call('GET', KEYS[6])
    commission_total = commission_raw and tonumber(cjson.decode(commission_raw)) or 0
    local orders = buyer.orders or {}
    table.insert(orders, {name=tostring(order.name or ''), price=price, currency=tostring(buyer.wallet_currency or 'EGP'), status='done'})
    buyer.orders = orders
    sales_total = math.floor((sales_total + price) * 100 + 0.5) / 100
    local commission = math.floor((price * (tonumber(ARGV[8]) or 0) / 100) * 100 + 0.5) / 100
    commission_total = math.floor((commission_total + commission) * 100 + 0.5) / 100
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
if action == 'rejected' then
    redis.call('SET', KEYS[4], cjson.encode(products))
elseif action == 'done' then
    redis.call('SET', KEYS[5], cjson.encode(sales_total))
    redis.call('SET', KEYS[6], cjson.encode(commission_total))
end
redis.call('SET', KEYS[1], action)
return 1
"""

def settle_regular_order_atomic(order, action):
    if not redis or REDIS_DOWN or action not in ("done", "rejected"):
        return 0
    try:
        oid = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        rate = get_marketplace_commission_rate()
        price = float(order.get("price", 0))
        if not math.isfinite(price) or price <= 0 or not math.isfinite(rate) or not 0 <= rate <= 100:
            return 0
        result = redis.eval(
            REGULAR_ORDER_SETTLEMENT_LUA,
            keys=[
                f"hootpay:orders:settlement:{oid}",
                "hootpay:pending_orders",
                f"hootpay:user:{order['uid']}",
                "hootpay:products",
                f"hootpay:platform:product_sales_total:{str(order.get('buyer_currency') or 'EGP').upper()}",
                f"hootpay:platform:product_commission_total:{str(order.get('buyer_currency') or 'EGP').upper()}"
            ],
            args=[
                oid, action, "", "", str(order.get("uid", "")),
                str(order.get("pid", "")), str(order.get("price", 0)), str(rate)
            ]
        )
        return int(result)
    except Exception:
        print("REGULAR ORDER SETTLEMENT FAILED")
        return 0

TOPUP_SUBMIT_LUA = """
local item=cjson.decode(ARGV[1])
local currency=string.upper(tostring(item.currency or item.price_currency or 'EGP'))
if currency ~= 'EGP' and currency ~= 'USD' then return -2 end
local min_raw=redis.call('GET',KEYS[2])
local minimum=min_raw and tonumber(min_raw) or (currency == 'EGP' and 50 or 1)
local amount=tonumber(item.amount) or 0
if minimum <= 0 or amount <= 0 or amount ~= amount or amount == math.huge or amount < minimum then return -3 end
local raw=redis.call('GET',KEYS[1])
local list=raw and cjson.decode(raw) or {}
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
local scope=redis.call('GET',KEYS[3])
local country=string.upper(tostring(user.country_code or ''))
if user.country_confirmed ~= true or user.wallet_currency_migration_required == true then return -3 end
if scope ~= 'all' and country ~= 'EG' then return -4 end
if not string.match(country, '^[A-Z][A-Z]$')
    or (country == 'EG' and tostring(user.wallet_currency or '') ~= 'EGP')
    or (country ~= 'EG' and tostring(user.wallet_currency or '') ~= 'USD')
    or tostring(user.wallet_currency or '') ~= 'EGP' then return -3 end
local amount=tonumber(ARGV[2]) or 0
local earnings=tonumber(user.earnings) or 0
if amount ~= amount or amount == math.huge or amount == -math.huge
    or amount < 100 or amount ~= math.floor(amount) or amount % 100 ~= 0 then return -5 end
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
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
    u.topup=(tonumber(u.topup) or 0)+(tonumber(item.amount) or 0)
    redis.call('SET',KEYS[3],cjson.encode(u))
elseif ARGV[3]=='withdraw' and action=='reject' then
    local ur=redis.call('GET',KEYS[3])
    if not ur then return -1 end
    local u=cjson.decode(ur)
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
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
        currency = str(item.get("currency") or item.get("price_currency") or "EGP").upper()
        try:
            amount = float(item.get("amount"))
        except (TypeError, ValueError, OverflowError):
            return False
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or amount <= 0:
            return False
        r=redis.eval(
            TOPUP_SUBMIT_LUA,
            keys=["hootpay:pending_topup", f"hootpay:settings:minimum_topup:{currency}"],
            args=[json.dumps(item,ensure_ascii=False)]
        )
        return int(r) == 1
    except Exception:
        print("TOPUP SUBMIT FAILED")
        return False

def submit_withdraw_atomic(item):
    if not redis or REDIS_DOWN: return False, "database"
    try:
        amount = float(item.get("amount"))
        if not math.isfinite(amount) or not amount.is_integer() or amount < 100 or int(amount) % 100 != 0:
            return False, "amount"
        r=redis.eval(WITHDRAW_SUBMIT_LUA,keys=[f"hootpay:user:{item['uid']}","hootpay:pending_withdraw","hootpay:settings:withdrawal_scope"],args=[json.dumps(item,ensure_ascii=False),str(int(amount))])
        code=int(r)
        return (True,None) if code==1 else (False,"duplicate" if code==2 else ("balance" if code==-2 else ("currency" if code==-3 else ("scope" if code==-4 else ("amount" if code==-5 else "database")))))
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
local username_hash = tostring(item.username_hash or '')
if platform == '' or username_hash == '' then return -2 end
for _, candidate in ipairs(pending) do
    if string.lower(tostring(candidate.platform or '')) == platform
        and tostring(candidate.username_hash or '') == username_hash then return -1 end
end
for _, product in ipairs(products) do
    if string.lower(tostring(product.seller_platform or '')) == platform then
        if tostring(product.seller_username_hash or '') == username_hash then return -1 end
        if string.lower(tostring(product.seller_username or '')) == string.lower(tostring(item.username or '')) and item.username then return -1 end
    end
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
    local username_hash = tostring(product.seller_username_hash or '')
    local username = string.lower(tostring(product.seller_username or ''))
    for i, candidate in ipairs(pending) do
        if i ~= found and string.lower(tostring(candidate.platform or '')) == platform
            and username_hash ~= '' and tostring(candidate.username_hash or '') == username_hash then return -2 end
    end
    local products_raw = redis.call('GET', KEYS[3])
    local products = products_raw and cjson.decode(products_raw) or {}
    for _, candidate in ipairs(products) do
        if string.lower(tostring(candidate.seller_platform or '')) == platform then
            if username_hash ~= '' and tostring(candidate.seller_username_hash or '') == username_hash then return -2 end
            if username ~= '' and string.lower(tostring(candidate.seller_username or '')) == username then return -2 end
        end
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
        item = dict(item)
        encrypted=encrypt_account_credentials(item.get("username",""),item.get("password",""),item.get("recovery",""))
        if not encrypted: return -3
        item["credentials_enc"]=encrypted
        item["username_hash"] = hashlib.sha256((str(item.get("platform","")).strip().lower()+"\\0"+str(item.get("username","")).strip().lower()).encode("utf-8")).hexdigest()
        item.pop("username",None); item.pop("password",None); item.pop("recovery",None)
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



def notify_boompay_qstash_admin_attention(uid, order_id, product, reason="uncertain"):
    """Alert the admin when scheduling or its reservation rollback needs review."""
    try:
        product_name = product.get("name", "BoomPay") if isinstance(product, dict) else "BoomPay"
        if reason == "rollback_failed":
            detail = (
                "رفض QStash تشغيل المهمة، لكن استرداد الحجز لم يتأكد. "
                "تحقق من الطلب والرصيد قبل أي تنفيذ يدوي أو استرداد إضافي."
            )
        else:
            detail = (
                "نتيجة جدولة QStash غير مؤكدة؛ قد تكون المهمة قُبلت بالفعل. "
                "لا تنفذ الطلب يدويًا ولا ترد المبلغ قبل التحقق من سجل QStash."
            )
        delivered = send(
            ADMIN_ID,
            "⚠️ <b>مراجعة عاجلة لطلب BoomPay</b>\n"
            + detail + "\n"
            + f"العميل: <code>{esc(uid)}</code>\n"
            + f"رقم الطلب: <code>{esc(order_id)}</code>\n"
            + f"المنتج: {esc(product_name)}"
        )
        if not delivered:
            print("BOOMPAY SCHEDULING ADMIN ALERT DELIVERY NOT CONFIRMED")
            return False
        return True
    except Exception:
        print("BOOMPAY SCHEDULING ADMIN ALERT FAILED")
        return False



def reserve_boompay_order_atomic(uid, product, oid, catalog_version, customer_data_enc=""):
    if not redis or REDIS_DOWN:
        return None, "database"
    try:
        wallet_currency = get_user_currency(str(uid))
        if wallet_currency not in ("EGP", "USD"):
            return None, "currency"
        if wallet_currency == "EGP":
            wallet_fx_rate, wallet_fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            wallet_fx_rate, wallet_fx_date = quote["rate"], quote["date"]
        get_user(str(uid))
        result = redis.eval(
            BOOMPAY_RESERVE_LUA,
            keys=[f"hootpay:user:{uid}", BOOMPAY_PENDING_KEY, BOOMPAY_CATALOG_KEY],
            args=[str(uid), json.dumps(product, ensure_ascii=False), str(oid), str(int(time.time())), str(catalog_version), provider_idempotency_key(oid), str(customer_data_enc), json.dumps(product.get("required_fields") or [], ensure_ascii=False), wallet_currency, str(wallet_fx_rate), str(wallet_fx_date)]
        )
        if isinstance(result, bytes): result = result.decode()
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    if get_boompay_fulfillment_mode() == "automatic":
                        start_id = "hootpay-start-" + hashlib.sha256(str(oid).encode("utf-8")).hexdigest()[:40]
                        schedule_result = publish_boompay_qstash_tick(start_id, delay="1s")
                        if schedule_result == "uncertain":
                            # QStash may have accepted the message before a timeout.
                            # Keep the reservation held; refunding could race a live worker.
                            return None, "scheduler_uncertain"
                        if schedule_result == "rejected":
                            rollback = settle_boompay_order_atomic(
                                str(oid), "rejected", reference="QSTASH_INITIAL_SCHEDULE_REJECTED"
                            )
                            if rollback == 1:
                                return None, "scheduler"
                            print("BOOMPAY QSTASH SCHEDULE AND ROLLBACK FAILED")
                            return None, "scheduler_rollback_failed"
                    return parsed, None
                result = int(parsed)
            except Exception:
                try: result = int(result)
                except Exception: return None, "failed"
        code = int(result)
        return None, {-1:"balance", -2:"duplicate", -3:"database", -4:"currency", -5:"fx_unavailable"}.get(code, "failed")
    except Exception:
        print("BOOMPAY RESERVATION FAILED")
        return None, "database"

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
local product=cjson.decode(ARGV[2])
for _,v in ipairs(pending) do
  if tostring(v.uid)==ARGV[1] and tostring(v.provider_id)==tostring(product.provider_id) then
    return -2
  end
end
local provider_price_egp=tonumber(product.customer_price_egp) or 0
if provider_price_egp<=0 then return -3 end
local wallet_currency=tostring(user.wallet_currency or '')
if wallet_currency~=ARGV[9] or (wallet_currency~='EGP' and wallet_currency~='USD') then return -4 end
local wallet_fx_rate=tonumber(ARGV[10]) or 0
local price=provider_price_egp
if wallet_currency=='USD' then
 if wallet_fx_rate<=0 then return -5 end
 price=math.floor((provider_price_egp/wallet_fx_rate)*100+0.5)/100
end
if price<=0 then return -3 end
local topup=tonumber(user.topup) or 0
local earnings=tonumber(user.earnings) or 0
if topup+earnings<price then return -1 end
local use_top=math.min(topup,price)
local use_earn=price-use_top
user.topup=math.floor((topup-use_top)*100+0.5)/100
user.earnings=math.floor((earnings-use_earn)*100+0.5)/100
user.held=math.floor(((tonumber(user.held) or 0)+price)*100+0.5)/100
local order={oid=ARGV[3],uid=ARGV[1],provider='boompay',
 provider_id=tostring(product.provider_id),name=tostring(product.name or product.provider_id),
 provider_usd=tostring(product.price_usd),fx_rate=tostring(product.fx_rate),
 fx_date=tostring(product.fx_date),margin_percent=5,price=price,price_currency=wallet_currency,
 provider_price_egp=provider_price_egp,wallet_fx_rate=wallet_fx_rate,wallet_fx_date=ARGV[11],
 delivery_type=tostring(product.delivery_type or ''),input_key=tostring(product.input_key or ''),
 required_fields_json=ARGV[8],
 use_top=use_top,use_earn=use_earn,status='awaiting_manual_fulfillment',
 fulfillment_mode='manual',provider_idempotency_key=ARGV[6],provider_submission_state='not_submitted',
 customer_data_enc=ARGV[7],created_at=tonumber(ARGV[4])}
table.insert(pending,order)
redis.call('SET',KEYS[1],cjson.encode(user))
redis.call('SET',KEYS[2],cjson.encode(pending))
return cjson.encode(order)
"""

BOOMPAY_SETTLE_LUA = """
local marker=redis.call('GET',KEYS[1])
if marker then return 2 end
local pending_raw=redis.call('GET',KEYS[2])
local pending=pending_raw and cjson.decode(pending_raw) or {}
local idx,order=nil,nil
for i,v in ipairs(pending) do
 if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
local user_raw=redis.call('GET',KEYS[3])
if not user_raw then return -1 end
local user=cjson.decode(user_raw)
if tostring(user.wallet_currency or '') ~= tostring(order.price_currency or '') then return -6 end
local action=ARGV[2]
local submission_state=tostring(order.provider_submission_state or '')
local provider_status=tostring(order.provider_order_status or ''):upper()
if ARGV[6]=='manual' then
 if submission_state=='submitting' or submission_state=='uncertain' then
  return -4
 end
 if submission_state=='accepted' then
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='completed' and tostring(order.provider_order_code or '')~=ARGV[3] then return -5 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
elseif ARGV[6]=='system' then
 if not ARGV[7] or ARGV[7]=='' then
  -- The only pre-submission system refund is a definite initial QStash rejection.
  if action~='rejected' or submission_state~='not_submitted'
      or ARGV[3]~='QSTASH_INITIAL_SCHEDULE_REJECTED' then return -4 end
 else
  -- Automated provider settlement must be tied atomically to the accepted
  -- provider order and the status just persisted by the polling path.
  if submission_state~='accepted' then return -4 end
  if tostring(order.provider_order_code or '')~=ARGV[7] then return -5 end
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
end
local price=tonumber(order.price) or 0
local held=tonumber(user.held) or 0
-- Fail closed if the held balance cannot cover this order's reservation.
-- Never hide accounting drift by clamping held to zero during settlement.
if price<=0 or held+0.000001<price then return -3 end
user.held=math.floor((held-price)*100+0.5)/100
if action=='completed' then
 local orders=user.orders or {}
 table.insert(orders,{name=order.name,price=price,currency=order.price_currency,status='done',provider='boompay',oid=order.oid})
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
else return -2 end
local history_raw=redis.call('GET',KEYS[4])
local history=history_raw and cjson.decode(history_raw) or {}
table.insert(history,order)
table.remove(pending,idx)
redis.call('SET',KEYS[1],action)
redis.call('SET',KEYS[2],cjson.encode(pending))
redis.call('SET',KEYS[3],cjson.encode(user))
redis.call('SET',KEYS[4],cjson.encode(history))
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
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        candidates = [
            item for item in get_boompay_pending()
            if item.get("provider_submission_state") == "accepted"
            and item.get("provider_order_code")
            and str(item.get("provider_order_status") or "").strip().upper()
            not in human_action_statuses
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
                requested_provider_code = str(order.get("provider_order_code") or "")
                provider_order = extract_order(client.get_order(requested_provider_code))
                # Never bind a response to a different Hoot Pay reservation.
                if provider_order["code"] != requested_provider_code:
                    result["errors"] += 1
                    continue
                status = provider_order["status"]
                # A failed durable status write must stop all financial settlement.
                if not update_boompay_provider_status_atomic(oid, status):
                    result["errors"] += 1
                    continue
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
                                                   delivery=delivery,
                                                   provider_code=provider_order["code"]) == 1:
                        result["completed"] += 1
                elif classification == "failed":
                    if settle_boompay_order_atomic(oid, "rejected",
                                                   reference=status,
                                                   provider_code=provider_order["code"]) == 1:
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


def settle_boompay_order_atomic(oid, action, reference="", delivery="", manual=False, provider_code=""):
    if not redis or REDIS_DOWN or action not in ("completed", "rejected"):
        return 0
    try:
        order = next((x for x in get_boompay_pending() if str(x.get("oid")) == str(oid)), None)
        if not order:
            return 0
        stored_delivery = ""
        if action == "completed":
            delivery_text = str(delivery)
            # Never mark an order completed after silently truncating its
            # customer delivery payload. Leave oversized data unresolved.
            if len(delivery_text) > 2000:
                return 0
            cipher = boompay_fernet()
            if cipher is None:
                return 0
            stored_delivery = cipher.encrypt(delivery_text.encode("utf-8")).decode("ascii")
        return int(redis.eval(
            BOOMPAY_SETTLE_LUA,
            keys=[f"hootpay:boompay:settlement:{oid}", BOOMPAY_PENDING_KEY,
                  f"hootpay:user:{order['uid']}", BOOMPAY_HISTORY_KEY],
            args=[str(oid), action, str(reference)[:160], stored_delivery, str(int(time.time())), "manual" if manual else "system", str(provider_code)[:160]]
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

def boompay_category_labels(snapshot, overrides=None):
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
    if overrides is None:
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

def boompay_categories_for_snapshot(snapshot, overrides=None):
    products = snapshot.get("products", []) if snapshot else []
    if overrides is None:
        overrides = get_boompay_category_overrides()
    counts = {}
    for item in products:
        key = boompay_product_category(item, overrides)
        counts[key] = counts.get(key, 0) + 1
    return counts

def boompay_display_price(item, viewer_uid=None):
    base_egp = float(item.get("customer_price_egp") or 0)
    currency = get_user_currency(viewer_uid) if viewer_uid is not None else "EGP"
    if currency == "USD":
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(base_egp, "EGP", "USD", quote["rate"]) if quote else None
        return format_currency_amount(converted, "USD") if converted is not None else "السعر بالدولار غير متاح مؤقتًا"
    return format_currency_amount(base_egp, "EGP")


def boompay_store_keyboard(snapshot=None, page=0, category=None, viewer_uid=None):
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
        kb.append([{"text":f"{status} 📦 {item.get('name') or item.get('provider_id')} — {boompay_display_price(item, viewer_uid)}{stock_label}",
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
        if not response.ok:
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("ok") is True
    except Exception:
        return False
def bottom_keyboard(uid):
    rows=[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"}],[{"text":"🔔 إشعاراتي"}],[{"text":"👤 الحسابات"},{"text":"📦 منتجاتي"}],[{"text":"📋 طلباتي"},{"text":"👤 حسابي"}],[{"text":"💸 بيع"},{"text":"➕ شحن"}]]
    if can_access_withdrawal(uid):
        rows[-1].append({"text":"🏧 سحب"})
    rows[-1].append({"text":"🆘 الدعم"})
    return {"keyboard":rows,"resize_keyboard":True,"is_persistent":True}

def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    else: d["reply_markup"]=bottom_keyboard(chat_id)
    return tg("sendMessage", d)
def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("editMessageText", d)
def seller_label(p):
    if not p.get("seller"): return "👑 أدمن"
    return f"👤 مستخدم: {esc(p.get('seller'))}"
def get_all_account_products():
    return [p for p in get_products() if p.get("seller")]

def account_listing_in_stock(product):
    try:
        return int(product.get("stock", 0) or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return False

def get_account_products(category=None):
    products = [p for p in get_all_account_products() if account_listing_in_stock(p) and p.get("account_credentials_enc")]
    if category is not None:
        products = [p for p in products if str(p.get("cat", "")).strip() == str(category).strip()]
    return products

def get_seller_account_products(seller_uid):
    # Sellers retain access to sold-out listings so they can still review or remove them.
    return [p for p in get_all_account_products() if str(p.get("seller")) == str(seller_uid)]


def accounts_categories_kb():
    products = get_account_products()
    counts = {}
    # Keep the main account platforms visible even before the first listing arrives.
    categories = ["Facebook", "Gmail", "TikTok", "Instagram"]
    for product in products:
        category = str(product.get("cat", "")).strip()
        if category:
            categories.append(category)
            counts[category] = counts.get(category, 0) + 1
    categories = list(dict.fromkeys(categories))
    keyboard, row = [], []
    for category in sorted(categories, key=str.casefold):
        stored_category = next((str(p.get("cat", "")).strip() for p in products if str(p.get("cat", "")).strip() == category), category)
        row.append({"text": f"{cat_emoji(category)} {category} ({counts.get(category, 0)})", "callback_data": f"acc_cat:{stored_category}"})
        if len(row) == 2:
            keyboard.append(row); row = []
    if row: keyboard.append(row)
    keyboard.append([{"text": "⬅ القائمة الرئيسية", "callback_data": "menu_home"}])
    return keyboard


def account_product_card(product, viewer_uid):
    # Deliberate allow-list: never render seller_username, credentials, recovery, or internal fields.
    category = str(product.get("cat", "حساب")).strip()
    description = str(product.get("desc", ""))[:300]
    code = str(product.get("account_code") or ("ACC-" + str(product.get("id", ""))[-10:].upper()))
    return (f"👤 <b>حساب {esc(category)}</b>\\n"
            f"🆔 <b>كود الحساب:</b> <code>{esc(code)}</code>\\n\\n"
            f"💰 <b>السعر:</b> {esc(product_price_label(product, viewer_uid))}\\n\\n"
            f"📝 <b>وصف الحساب:</b>\\n{esc(description)}\\n\\n"
            "🔒 بيانات الدخول وكلمات المرور وبيانات الاسترداد غير معروضة للمشترين.")


def cats_kb():
    prods=[p for p in get_products() if not p.get("seller")]; cats=[]
    hidden=get_hidden_cats()
    custom_cats=get_custom_cats()
    product_counts={}
    for p in prods:
        product_counts[p["cat"]]=product_counts.get(p["cat"], 0)+1
        if p["cat"] not in cats and p["cat"] not in hidden: cats.append(p["cat"])
    for c in custom_cats:
        if c not in cats and c not in hidden and product_counts.get(c, 0): cats.append(c)
    boompay_snapshot = get_boompay_catalog()
    if boompay_snapshot and time.time() - int(boompay_snapshot.get("updated_at", 0)) <= 21600:
        overrides = get_boompay_category_overrides()
        labels = boompay_category_labels(boompay_snapshot, overrides)
        for category, count in boompay_categories_for_snapshot(boompay_snapshot, overrides).items():
            if count:
                cats.append(("boompay", category, count, labels.get(category, category)))
    kb=[]; row=[]
    for c in cats:
        if isinstance(c, tuple) and c[0] == "boompay":
            _, category, cnt, label = c
            row.append({"text":f"{label} ({cnt})","callback_data":f"bp_cat:{category}"})
        else:
            cnt=product_counts.get(c, 0)
            emoji=custom_cats.get(c, CAT_EMOJI.get(c, "📦"))
            row.append({"text":f"{emoji} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb
def product_card(p, show_admin=False, viewer_uid=None):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID المنتج:</b> {esc(p['id'])}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    price_label = product_price_label(p, viewer_uid)
    return f"━━━━━━━━━━━━━━\n{esc(p['emoji'])} <b>{esc(p['name'])}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {esc(price_label)}\n📦 <b>المخزون:</b> {esc(p['stock'])}  |  {status}\n📂 <b>القسم:</b> {esc(p['cat'])}{admin_info}\n\n📝 <b>الوصف:</b>\n{esc(p['desc'])}\n\n⚠ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"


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
        if int(claims.get("exp", 0)) < timestamp:
            return False
        if int(claims.get("nbf", 0)) > timestamp:
            return False
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
        if not isinstance(claims.get("body"), str) or not hmac.compare_digest(claims["body"], digest):
            return False
        return True
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        return False


def publish_marketplace_account_escrow_release(order_id, delay_seconds=86400):
    if not _qstash_configuration_ready() or not order_id: return "rejected"
    destination=quote(QSTASH_WORKER_URL,safe=":/")
    dedupe="hootpay-acct-escrow-"+hashlib.sha256((str(order_id)+":"+str(delay_seconds)+":"+str(int(time.time()))).encode()).hexdigest()[:48]
    outcome="uncertain"
    for _ in range(2):
        try:
            response=requests.post("https://qstash.upstash.io/v2/publish/"+destination,
                data=json.dumps({"type":"marketplace_account_escrow","oid":str(order_id)}).encode("utf-8"),
                headers={"Authorization":"Bearer "+QSTASH_TOKEN,"Content-Type":"application/json",
                         "Upstash-Delay":str(max(1,int(delay_seconds)))+"s","Upstash-Retries":"5",
                         "Upstash-Deduplication-Id":dedupe},timeout=8,allow_redirects=False)
            if 200<=response.status_code<300:
                try:
                    if response.json().get("messageId"): return "accepted"
                except Exception: pass
                outcome="uncertain"
            elif response.status_code in (408,409) or response.status_code>=500: outcome="uncertain"
            else: return "rejected"
        except Exception: outcome="uncertain"
    return outcome


def publish_boompay_qstash_tick(deduplication_id, delay="1s"):
    """Return accepted, rejected, or uncertain; timeouts are never definite rejection."""
    if not _qstash_configuration_ready():
        return "rejected"
    if not isinstance(deduplication_id, str) or not deduplication_id:
        return "rejected"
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
        if response.status_code in (408, 409) or response.status_code >= 500:
            # Request timeout/conflict may mean a prior publish already exists.
            return "uncertain"
        if 300 <= response.status_code < 400 or 400 <= response.status_code < 500:
            return "rejected"
        try:
            payload = response.json()
        except Exception:
            return "uncertain"
        return "accepted" if isinstance(payload, dict) and payload.get("messageId") else "uncertain"
    except requests.exceptions.RequestException:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"
    except Exception:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"


def _boompay_has_automatic_work():
    if get_boompay_fulfillment_mode() != "automatic" or not redis or REDIS_DOWN:
        return False
    try:
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        return any(
            item.get("provider_submission_state") in ("not_submitted", "uncertain", "accepted")
            and (item.get("provider_submission_state") != "accepted" or (
                item.get("provider_order_code")
                and str(item.get("provider_order_status") or "").strip().upper()
                not in human_action_statuses
            ))
            for item in get_boompay_pending()
        )
    except Exception:
        return False


def run_boompay_worker(limit=20):
    """Process automatic submissions and status checks; no-op while Manual is effective."""
    if get_boompay_fulfillment_mode() != "automatic":
        return {"ok": True, "mode": "manual", "submitted": 0,
                "uncertain": 0, "blocked": 0, "poll": None}
    candidates = [
        item for item in get_boompay_pending()
        if item.get("provider_submission_state") in ("not_submitted", "uncertain")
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
    try:
        worker_payload=json.loads(raw_body.decode("utf-8") or "{}")
    except Exception:
        return jsonify({"ok":False,"error":"invalid_worker_payload"}), 400
    if isinstance(worker_payload,dict) and worker_payload.get("type")=="marketplace_account_escrow":
        result=process_marketplace_account_escrow_order(str(worker_payload.get("oid","")))
        return jsonify(result),(200 if result.get("ok") else 503)
    result = run_boompay_worker(limit=5)
    if not result.get("ok"):
        return jsonify(result), 503
    if _boompay_has_automatic_work():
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
        schedule_result = publish_boompay_qstash_tick(
            dedupe, delay=str(BOOMPAY_QSTASH_DELAY_SECONDS) + "s"
        )
        if schedule_result != "accepted":
            return jsonify({"ok": False, "error": "qstash_reschedule_" + schedule_result}), 503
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
    # Trust only Vercel's edge-derived country header, never the client-supplied country code.
    trusted_country_code = str(request.headers.get('x-vercel-ip-country', '')).strip().upper()
    if not re.fullmatch(r'[A-Z]{2}', trusted_country_code):
        return jsonify({'ok':False,'message':'country_detection_unavailable'}), 503
    country = {
        'country_code': trusted_country_code,
        'country_name': str(payload.get('country_name') or trusted_country_code)[:80],
        'currency': str(payload.get('currency') or '')[:3].upper(),
    }
    if not save_confirmed_country(uid, country):
        return jsonify({'ok':False,'message':'save_failed'}), 503
    send(int(uid), '✅ <b>تم تأكيد دولتك وحفظها بنجاح!</b>\\n\\nالدولة: ' + esc(str(country['country_name'])) + '\\nعملة محفظة Hoot Pay: <b>' + esc(get_user_currency(uid) or 'غير متاحة') + '</b>\\n\\nتقدر تستخدم Hoot Pay دلوقتي، ومش هنطلب منك تأكيد الدولة مرة تانية.', bottom=True)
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
        handle_cb(uid, chat_id, msg_id, data, q.get("message", {}).get("chat", {}).get("type", "")); return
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

def boompay_admin_order_actions(order):
    """Return safe admin actions for a pending provider order."""
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state in ("submitting", "uncertain"):
        return False, False
    if state == "accepted":
        if status == "COMPLETED":
            return True, False
        if status in ("FAILED", "CANCELLED"):
            return False, True
        return False, False
    return True, True


def boompay_admin_order_status_label(order):
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state == "submitting":
        return "جاري الإرسال للمزود"
    if state == "uncertain":
        return "نتيجة الإرسال غير مؤكدة — مراجعة مطلوبة"
    if state == "blocked":
        return "متوقف قبل الإرسال"
    if state == "accepted":
        if status == "AWAITING_ACTIVATION_INFO":
            return "يحتاج بيانات تفعيل"
        if status == "SUPPORT_REQUIRED":
            return "يتطلب مراجعة دعم المزود"
        if status == "COMPLETED":
            return "اكتمل لدى المزود"
        if status in ("FAILED", "CANCELLED"):
            return "فشل لدى المزود — استرداد آمن متاح"
        return "حالة المزود: " + (status or "مقبول")
    return "بانتظار التنفيذ اليدوي"


def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw"); po=get_list("hootpay:pending_orders"); bp=get_boompay_pending()
    account_disputes=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="disputed"]
    held_accounts=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="held"]
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\n🚨 بلاغات الحسابات: {len(account_disputes)}\n🛍 طلبات BoomPay معلقة: {len(bp)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":"💰 أرباح المنصة","callback_data":"admin_profit"}],
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":f"🚨 بلاغات الحسابات ({len(account_disputes)})","callback_data":"admin_account_disputes"}],
        [{"text":f"🔐 حسابات تحت الضمان ({len(held_accounts)})","callback_data":"admin_account_escrows"}],
        [{"text":"📂 إدارة الأقسام","callback_data":"admin_cats"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":f"💸 عمولة السوق: {get_marketplace_commission_rate():g}%","callback_data":"admin_commission"}],
        [{"text":"💳 الحد الأدنى للشحن","callback_data":"admin_topup_limits"}],
        [{"text":f"🌍 البيع: {'لجميع الدول' if get_marketplace_selling_scope() == 'all' else 'للمصريين فقط'} — تغيير","callback_data":"admin_sell_scope_toggle"}],
        [{"text":f"🏧 نطاق السحب: {'جميع المستخدمين' if get_withdrawal_scope() == 'all' else 'المصريون فقط'} — تغيير","callback_data":"admin_withdraw_scope_toggle"}],
        [{"text":"👤 إدارة حسابات المستخدمين","callback_data":"admin_account_manage"}],
        [{"text":"🗂 تصنيف منتجات المتجر","callback_data":"admin_boompay_categories"}],
        [{"text":"🔐 إعدادات مزود BoomPay","callback_data":"admin_boompay"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
        [{"text":"🔔 إرسال إشعار لمستخدم","callback_data":"admin_notify_user"}],
        [{"text":"🗑 مسح كل المنتجات","callback_data":"admin_wipe"}],
    ])

def handle_cb(uid, chat_id, msg_id, data, chat_type=""):
    admin_prefixes = ("admin_","adisp_release:","adisp_refund:","adisp_view:","aescrow_view:","aescrow_retry:","account_edit:","account_delete_confirm:","account_delete:","bp_admin_","bp_admin_done:","bp_admin_no:","cat_view:","cat_toggle:","cat_del:","cat_rename:","cat_emoji:","cat_add_new","ao_ok:","ao_no:","mcat:","mprod:","mdel:","medit_","as_ok:","as_no:","at_ok:","at_no:","aw_ok:","aw_no:","del:")
    if data.startswith(admin_prefixes) and not is_admin(uid):
        edit(chat_id, msg_id, "❌ انت مش أدمن.")
        return
    if data=="admin_profit":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة؛ لا يمكن حساب الأرباح بأمان.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        report = get_platform_profit_report()
        body = (
            "💰 <b>أرباح منصة Hoot Pay</b>\\n\\n"
            "<b>صافي الربح المسجل:</b>\\n"
            f"🇪🇬 {format_currency_amount(report['totals']['EGP'], 'EGP')}\\n"
            f"🌍 {format_currency_amount(report['totals']['USD'], 'USD')}\\n\\n"
            "<b>تفصيل مصادر الربح:</b>\\n"
            f"• عمولات سوق المستخدمين والحسابات: {format_currency_amount(report['commissions']['EGP'], 'EGP')} + {format_currency_amount(report['commissions']['USD'], 'USD')}\\n"
            f"• عمولة منتجات المنصة بنفس نسبة البائعين: {format_currency_amount(report['platform_product_commissions']['EGP'], 'EGP')} + {format_currency_amount(report['platform_product_commissions']['USD'], 'USD')}\\n"
            f"• هامش طلبات BoomPay المكتملة: {format_currency_amount(report['boompay']['EGP'], 'EGP')} + {format_currency_amount(report['boompay']['USD'], 'USD')}\\n"
            f"• طلبات BoomPay المحسوبة: {report['boompay_orders']}\\n\\n"
            "<b>مبيعات منتجات المتجر:</b>\\n"
            f"• إجمالي المبيعات المسجل: {format_currency_amount(report['product_sales']['EGP'], 'EGP')} + {format_currency_amount(report['product_sales']['USD'], 'USD')}\\n"
            "عمولة منتجات المنصة تُحسب بنفس نسبة عمولة البائعين وقت إتمام الطلب، وتُضاف لصافي الربح؛ إجمالي المبيعات معروض منفصلًا.\\n"
            "إيداعات العملاء وأرصدتهم المحجوزة والسحوبات ليست أرباحًا للمنصة.\\n"
            + (f"\\n⚠️ توجد {report['unclassified_boompay_orders']} طلبات BoomPay مكتملة قديمة تعذر حساب هامشها لغياب بيانات تكلفة أو سعر صرف كافٍ." if report['unclassified_boompay_orders'] else "")
        )
        edit(chat_id, msg_id, body, [[{"text":"🔄 تحديث الأرباح","callback_data":"admin_profit"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_wipe":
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
        if not redis or REDIS_DOWN:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة."); return
        orders=get_boompay_pending()
        if not orders:
            edit(chat_id,msg_id,"📦 لا توجد طلبات BoomPay معلقة.",[[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]]); return
        kb=[]
        status_lines=[]
        for order in orders[:20]:
            oid = str(order.get("oid", ""))
            name = str(order.get("name", "منتج"))[:55]
            status_lines.append(
                f"• <code>{esc(oid)}</code> — {esc(name)}: "
                + esc(boompay_admin_order_status_label(order))
            )
            can_complete, can_reject = boompay_admin_order_actions(order)
            label=f"{name} — {format_currency_amount(order.get('price',0),order.get('price_currency','EGP'))} — {order.get('uid','')}"
            if can_complete:
                kb.append([{"text":"✅ تسجيل التسليم: "+label[:35],"callback_data":"bp_admin_done:"+oid}])
            if can_reject:
                kb.append([{"text":"❌ رفض واسترجاع: "+oid,"callback_data":"bp_admin_no:"+oid}])
        kb.append([{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}])
        body = (
            "📦 <b>طلبات BoomPay المعلقة</b>\n\n"
            + "\n".join(status_lines)
            + "\n\nالتسليم اليدوي متاح للطلبات غير المرسلة فقط، أو لتسجيل بيانات التسليم بعد تأكيد اكتمال الطلب لدى المزود. "
              "لا ترفض أو تسترد طلبًا أرسله المزود أو كانت نتيجة إرساله غير مؤكدة."
        )
        edit(chat_id,msg_id,body,kb)
    elif data.startswith("bp_admin_done:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة بيانات التسليم متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status != "COMPLETED"
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن تسجيل التسليم يدويًا قبل تأكيد أن BoomPay أكمل الطلب. راجع حالة الطلب لدى المزود أولًا.")
            return
        save_state(uid,{"step":"boompay_fulfill","oid":oid})
        customer_data=decrypt_boompay_customer_data(order)
        if order.get("customer_data_enc") and customer_data is None:
            edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات العميل. لا تكمل تنفيذ الطلب؛ راجع BOOMPAY_ENCRYPTION_SECRET وإعدادات التشفير أولًا.")
            return
        if isinstance(customer_data,dict):
            customer_lines="\\n".join("• "+esc(k)+": "+esc(v) for k,v in customer_data.items())
        elif isinstance(customer_data,str):
            customer_lines=esc(customer_data)
        else:
            customer_lines=""
        provider_ref_hint = ""
        if submission_state == "accepted":
            provider_ref_hint = (
                "\\n\\nمرجع BoomPay المؤكد: <code>"
                + esc(order.get("provider_order_code") or "")
                + "</code>\\nلازم تستخدم نفس المرجع حرفيًا."
            )
        edit(chat_id,msg_id,"📋 <b>بيانات العميل للطلب</b>\\n"+(customer_lines or "لا توجد بيانات إضافية.")+provider_ref_hint+"\\n\\nابعت: مرجع الطلب عند المزود ثم | ثم بيانات التسليم للعميل.\\nمثال: BP-123 | كود التفعيل")
    elif data.startswith("bp_admin_no:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة طلبات BoomPay متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status not in ("FAILED", "CANCELLED")
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض/استرداد الطلب إلا بعد تأكيد BoomPay لحالة FAILED أو CANCELLED. راجع حالة الطلب لدى المزود أولًا.")
            return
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
             boompay_store_keyboard(snapshot, page, category, uid))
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
             boompay_store_keyboard(snapshot, 0, category, uid))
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
             boompay_store_keyboard(snapshot, page, viewer_uid=uid))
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
            f"💵 السعر: <b>{esc(boompay_display_price(item, uid))}</b>",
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
            ("instructions", "📌 تعليمات الحصول على 2FA OTP"),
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
            "⚡ عند تأكيد الشراء يتم خصم الرصيد ويبدأ تجهيز طلبك مباشرة.",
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
        try:
            required_fields=customer_input_fields(item)
        except ValueError:
            edit(chat_id,msg_id,"⚠️ بيانات المنتج غير مكتملة أو غير متوافقة. لم يتم حجز أي مبلغ."); return
        if required_fields:
            save_state(uid,{"step":"boompay_customer_data","product_index":index,"catalog_version":version,"fields":required_fields,"values":{},"field_index":0})
            edit(chat_id,msg_id,f"📝 المنتج يحتاج بيانات قبل تأكيد الحجز.\\nاكتب قيمة: <b>{esc(required_fields[0])}</b>\\nلن يتم خصم أي مبلغ إلا بعد استكمال البيانات.")
            return
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version)
        if error:
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","currency":"⚠️ عملة المحفظة غير مؤكدة. لم يتم الخصم.","fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.", "scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            edit(chat_id,msg_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        edit(chat_id,msg_id,f"✅ تم استلام طلبك وحجز {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}.\n\n🛍 {esc(order['name'])}\n🆔 رقم الطلب: <code>{esc(order['oid'])}</code>\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.\nالطلب في انتظار مراجعة الإدارة وتنفيذه.")
        send(ADMIN_ID,f"📦 <b>طلب BoomPay يدوي جديد</b>\nالمنتج: {esc(order['name'])}\nسعر العميل: {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}\nالعميل: {esc(uid)}\nرقم الطلب: <code>{esc(order['oid'])}</code>\nتكلفة المزود: ${esc(order['provider_usd'])}\nمرجع سعر المزود: {esc(order['fx_rate'])} بتاريخ {esc(order['fx_date'])}\nمرجع تحويل محفظة العميل: {esc(order.get('wallet_fx_rate',1))} بتاريخ {esc(order.get('wallet_fx_date',''))}")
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
    elif data=="admin_topup_limits":
        egp_min = get_minimum_topup("EGP")
        usd_min = get_minimum_topup("USD")
        edit(chat_id, msg_id,
             "💳 <b>الحد الأدنى للشحن</b>\\n\\n"
             f"🇪🇬 المصريون: <b>{format_currency_amount(egp_min, 'EGP')}</b>\\n"
             f"🌍 غير المصريين: <b>{format_currency_amount(usd_min, 'USD')}</b>\\n\\n"
             "ملحوظة: وسائل الشحن المتاحة حاليًا بالجنيه المصري فقط؛ حد الدولار محفوظ وجاهز لتطبيقه عند إضافة وسيلة شحن بالدولار.\\n\\n"
             "اختر العملة التي تريد تغيير حدها الأدنى:",
             [[{"text":"✏ تغيير حد المصريين (EGP)","callback_data":"admin_topup_min_egp"}],
              [{"text":"✏ تغيير حد غير المصريين (USD)","callback_data":"admin_topup_min_usd"}],
              [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data in ("admin_topup_min_egp", "admin_topup_min_usd"):
        currency = "EGP" if data.endswith("_egp") else "USD"
        save_state(uid, {"step": "admin_min_topup", "currency": currency})
        edit(chat_id, msg_id,
             f"ابعت الحد الأدنى الجديد للشحن بعملة {currency}.\\n"
             f"الحد الحالي: {format_currency_amount(get_minimum_topup(currency), currency)}\\n"
             "لازم يكون رقم أكبر من صفر، ويمكنك استخدام الكسور.",
             [[{"text":"⬅ إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}]])
    elif data=="admin_commission":
        rate=get_marketplace_commission_rate()
        total_egp=get_marketplace_commission_total("EGP")
        total_usd=get_marketplace_commission_total("USD")
        save_state(uid, {"step":"market_commission"})
        edit(chat_id, msg_id, f"💸 <b>إعداد عمولة سوق المستخدمين</b>\n\nالنسبة الحالية: <b>{rate:g}%</b>\nإجمالي العمولات المسجلة: <b>{format_currency_amount(total_egp,'EGP')} + {format_currency_amount(total_usd,'USD')}</b>\n\nابعت النسبة الجديدة من 0 إلى 100.\nمثال: 10 أو 7.5", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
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
    elif data=="admin_account_escrows":
        held=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not held:
            edit(chat_id,msg_id,"لا توجد حسابات تحت الضمان حاليًا.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in held:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🔐 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"aescrow_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🔐 <b>حسابات تحت ضمان 24 ساعة: {len(held)}</b>",kb)
    elif data.startswith("aescrow_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="held"),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد تحت الضمان."); return
        remaining=max(0,int(order.get("escrow_until") or 0)-int(time.time()))
        details=(f"🔐 <b>حساب تحت الضمان</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ المحجوز: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nالمتبقي: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة")
        edit(chat_id,msg_id,details,[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}],[{"text":"⬅ حسابات تحت الضمان","callback_data":"admin_account_escrows"}]])
    elif data=="admin_account_disputes":
        disputes=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="disputed"]
        if not disputes:
            edit(chat_id,msg_id,"✅ لا توجد بلاغات حسابات معلقة.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in disputes:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🚨 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"adisp_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🚨 <b>بلاغات الحسابات المعلقة: {len(disputes)}</b>\nاختر بلاغًا لمراجعته:",kb)
    elif data.startswith("adisp_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="disputed"),None)
        if not order:
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        details=(f"🚨 <b>بلاغ حساب</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nوقت البلاغ: {esc(order.get('dispute_at','غير متاح'))}")
        edit(chat_id,msg_id,details,[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}],[{"text":"⬅ البلاغات","callback_data":"admin_account_disputes"}]])
    elif data=="admin_orders":
        lst=get_list("hootpay:pending_orders")
        regular_orders=[x for x in lst if not x.get("account_sale")]
        held_accounts=[x for x in lst if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not regular_orders:
            edit(chat_id,msg_id,f"📦 لا توجد طلبات متجر عادية معلقة.\nحسابات تحت ضمان 24 ساعة: {len(held_accounts)}.\nالبلاغات تُراجع من زر بلاغات الحسابات.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for i,x in enumerate(regular_orders):
            kb.append([{"text":f"✅ تأكيد - {esc(x['name'])[:20]} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}","callback_data":f"ao_ok:{x.get('oid', i)}"}])
            kb.append([{"text":f"❌ رفض - ID: {esc(x['uid'])}","callback_data":f"ao_no:{x.get('oid', i)}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"📦 <b>طلبات المتجر العادية المعلقة: {len(regular_orders)}</b>\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\nحسابات المستخدمين لا تُسوّى من هذه الشاشة.",kb)
        for i,x in enumerate(regular_orders):
            send(ADMIN_ID,f"📦 <b>طلب شراء #{i}</b>\n\n🛒 <b>المنتج:</b> {esc(x['name'])}\n💰 <b>المبلغ على المشتري:</b> {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\n💵 <b>سعر البائع:</b> {esc(format_currency_amount(x.get('seller_gross',x['price']),x.get('seller_currency','EGP')))}\n🆔 <b>ID العميل:</b> {esc(x['uid'])}\n📦 <b>ID المنتج:</b> {esc(x['pid'])}")
    elif data.startswith("ao_ok:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⏳ حسابات المستخدمين لا تُسوّى يدويًا قبل انتهاء ضمان الـ24 ساعة. استخدم مراجعة البلاغات عند وجود مشكلة."); return
        if x.get("seller"):
            settled=settle_marketplace_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم تتم التسوية المالية. تأكد من اتصال Upstash Redis، ولم يتم اعتماد البيع. راجع حالة الطلب قبل المحاولة مرة أخرى."); return
            gross=round(float(x.get("seller_gross",x["price"])),2)
            currency=str(x.get("seller_currency") or "EGP")
            rate=float(x.get("commission_rate", 10))
            fee=round(gross*rate/100,2)
            seller_net=round(gross-fee,2)
            send(str(x["seller"]), f"💰 تم بيع حسابك: {esc(x['name'])}\nسعر البيع: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك: {esc(format_currency_amount(seller_net,currency))}")
        else:
            settled=settle_regular_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم يتم تأكيد الطلب. تعذر تحديث الرصيد والطلب بأمان؛ لم يتم اعتماد أي تغيير."); return
        buyer_currency=str(x.get("buyer_currency") or "EGP")
        send(str(x["uid"]), f"✅ <b>تم اكتمال طلبك!</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],buyer_currency))} اتخصمت من رصيدك\n\nللاستلام تواصل مع الدعم: {SUPPORT}")
        edit(chat_id, msg_id, f"✅ تم تأكيد الطلب وخصم {esc(format_currency_amount(x['price'],buyer_currency))} من العميل {esc(x['uid'])}.")
    elif data.startswith("ao_no:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض حساب تم تسليمه تلقائيًا من شاشة الطلبات العادية. استخدم مراجعة بلاغات الحسابات."); return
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
        send(str(x["uid"]), f"❌ <b>تم رفض طلبك</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} رجعت لرصيدك\n\nتواصل مع الدعم لمعرفة السبب: {SUPPORT}")
        edit(chat_id, msg_id, f"❌ تم رفض الطلب ورجعت الفلوس للعميل {esc(x['uid'])}.")
    elif data.startswith("acc_report:"):
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 الإبلاغ عن مشكلة متاح من المحادثة الخاصة فقط."); return
        order_id=data.split(":",1)[1]
        result=report_marketplace_account_issue(uid,order_id)
        if result==1:
            order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),{})
            send(ADMIN_ID,f"🚨 <b>بلاغ على حساب مباع</b>\nالحساب: {esc(order.get('name'))}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالطلب: <code>{esc(order_id)}</code>\nتم إيقاف التسوية التلقائية لحين مراجعة البلاغ.",[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}]])
            edit(chat_id,msg_id,"🚨 تم تسجيل بلاغك وإيقاف صرف مستحقات البائع. الإدارة ستراجع المشكلة وتتواصل معك.")
        elif result==2: edit(chat_id,msg_id,"تم تسجيل بلاغك بالفعل، ومستحقات البائع ما زالت موقوفة لحين المراجعة.")
        elif result==-5: edit(chat_id,msg_id,"انتهت مدة الضمان؛ تواصل مع الدعم إذا ظهرت مشكلة.")
        else: edit(chat_id,msg_id,"تعذر تسجيل البلاغ. تأكد أن الطلب يخصك وأنه ما زال داخل مدة الضمان.")
    elif data.startswith("aescrow_retry:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="held":
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد في حالة ضمان."); return
        remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
        scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
        if scheduled=="accepted": edit(chat_id,msg_id,"✅ تمت إعادة جدولة تحرير مستحقات الحساب بعد انتهاء مدة الضمان.")
        else: edit(chat_id,msg_id,"⚠️ لم نتأكد من جدولة QStash. الأموال ما زالت محجوزة ولم يتم صرفها.")
    elif data.startswith("adisp_release:") or data.startswith("adisp_refund:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="disputed":
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        if data.startswith("adisp_release:"):
            resolved=resolve_marketplace_account_dispute(order_id)
            if resolved!=1:
                edit(chat_id,msg_id,"⚠️ تعذر إغلاق البلاغ بأمان. الأموال ما زالت محجوزة."); return
            remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
            scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
            send(str(order["uid"]),"✅ راجعت الإدارة بلاغك وأغلقت البلاغ. يستمر ضمان الحساب حتى اكتمال 24 ساعة من وقت الشراء.")
            send(str(order["seller"]),"✅ تمت مراجعة بلاغ المشتري وإغلاقه. مستحقاتك ستُحرر بعد اكتمال مدة الضمان الأصلية البالغة 24 ساعة.")
            if scheduled=="accepted":
                edit(chat_id,msg_id,"✅ تم إغلاق البلاغ. سيظل المبلغ محجوزًا حتى نهاية الـ24 ساعة الأصلية.")
            else:
                edit(chat_id,msg_id,"⚠️ تم إغلاق البلاغ لكن لم نتأكد من إعادة جدولة QStash. المبلغ ما زال محجوزًا؛ استخدم زر إعادة الجدولة من حسابات تحت الضمان.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}]])
        else:
            settled=settle_marketplace_order_atomic(order,"rejected",True)
            if settled==2: edit(chat_id,msg_id,"الطلب اتعالج بالفعل."); return
            if settled!=1: edit(chat_id,msg_id,"⚠️ تعذرت إعادة المبلغ بأمان. لم تتغير الأرصدة؛ حاول بعد التأكد من قاعدة البيانات."); return
            send(str(order["uid"]),f"↩️ قررت الإدارة رد مبلغ الحساب {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))} إلى رصيدك.")
            send(str(order["seller"]),"⚠️ قررت الإدارة إلغاء البيع ورد المبلغ للمشتري. الحساب لن يعود تلقائيًا للمخزون لأن بياناته تم تسليمها.")
            edit(chat_id,msg_id,"↩️ تم رد المبلغ للمشتري دون إعادة الحساب للمخزون.")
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
            kb.append([{"text":f"{p['emoji']} {esc(p['name'])} - {esc(format_currency_amount(p['price'],p.get('price_currency','EGP')))} | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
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
    elif data=="admin_account_manage":
        save_state(uid, {"step":"account_manage_lookup"}); edit(chat_id, msg_id, "👤 ابعت كود الحساب اللي عايز تعدّل وصفه أو تحذفه. مثال: ACC-ABC123")
    elif data.startswith("account_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو لم يعد متاحًا."); return
        save_state(uid,{"step":"account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 الوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("account_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف الحساب <code>{esc(code)}</code>؟",[[{"text":"نعم، احذف الحساب","callback_data":f"account_delete:{pid}"}],[{"text":"إلغاء","callback_data":"admin_account_manage"}]])
    elif data.startswith("account_delete:"):
        pid=data.split(":",1)[1]
        removed=delete_products_atomic("id",pid)
        if removed is None: edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed < 0: edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلق عليه. عالج الطلب أولًا."); return
        if removed == 0: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب.",[[{"text":"إدارة حساب آخر","callback_data":"admin_account_manage"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_sell_scope_toggle":
        current = get_marketplace_selling_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_marketplace_selling_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد البيع في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع الدول'
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق البيع إلى: <b>{label}</b>.\n\nنطاق السحب مستقل ويمكن تغييره من لوحة الأدمن. الشراء متاح للجميع.", [[{"text":"🔄 تغيير نطاق البيع مرة أخرى","callback_data":"admin_sell_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_withdraw_scope_toggle":
        current = get_withdrawal_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_withdrawal_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد السحب في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع المستخدمين'
        extra = "وسائل السحب الحالية (فودافون كاش واتصالات كاش) ما زالت بالجنيه المصري فقط؛ المحافظ الدولارية لن تتمكن من إرسال طلب سحب حتى إضافة وسيلة دولارية." if target == 'all' else "لن يظهر زر السحب إلا للمصريين أصحاب الدولة المؤكدة."
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق السحب إلى: <b>{label}</b>.\n\n{extra}\n\nسيتم تحديث قائمة المستخدم عند عرضها له من جديد.", [[{"text":"🔄 تغيير نطاق السحب مرة أخرى","callback_data":"admin_withdraw_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_back": admin_panel(chat_id)
    elif data=="menu_my_products":
        products=get_seller_account_products(uid)
        if not products:
            edit(chat_id,msg_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن.",[[{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}]]); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}])
        edit(chat_id,msg_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard)
    elif data.startswith("myacc_prod:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك أو لم يعد متاحًا.",[[{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}]]); return
        edit(chat_id,msg_id,account_product_card(product,uid),[
            [{"text":"✏️ تعديل الوصف","callback_data":f"myacc_edit:{pid}"}],
            [{"text":"🗑 حذف الحساب نهائيًا","callback_data":f"myacc_delete_confirm:{pid}"}],
            [{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}],
        ])
    elif data.startswith("myacc_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك تعديل هذا الحساب أو أنه لم يعد متاحًا."); return
        save_state(uid,{"step":"my_account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 <b>تعديل وصف الحساب</b>\\nالكود: <code>{esc(product.get('account_code') or ('ACC-'+str(pid)[-10:].upper()))}</code>\\nالوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("myacc_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك حذف هذا الحساب أو أنه لم يعد متاحًا."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف حسابك <code>{esc(code)}</code> نهائيًا من السوق؟",[
            [{"text":"نعم، احذف الحساب","callback_data":f"myacc_delete:{pid}"}],
            [{"text":"إلغاء","callback_data":f"myacc_prod:{pid}"}],
        ])
    elif data.startswith("myacc_delete:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك."); return
        removed=delete_products_atomic("id",pid,owner_uid=uid)
        if removed is None:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed == -2:
            edit(chat_id,msg_id,"❌ لا يمكنك حذف حساب لا تملكه."); return
        if removed < 0:
            edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلّق عليه. لم يتم حذف أي شيء."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب نهائيًا من السوق." if removed else "الحساب غير موجود أو تم حذفه بالفعل.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]])
    elif data=="menu_accounts":
        kb = accounts_categories_kb()
        if len(kb) == 1:
            edit(chat_id, msg_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        edit(chat_id, msg_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb)
    elif data.startswith("acc_cat:"):
        category = data.split(":", 1)[1]
        products = get_account_products(category)
        if not products:
            edit(chat_id, msg_id, "لا توجد حسابات متاحة في هذا القسم حاليًا.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        keyboard = []
        for product in products:
            keyboard.append([{"text": f"👤 {category} — {product_price_label(product, uid)}", "callback_data": f"acc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}])
        edit(chat_id, msg_id, f"👤 <b>حسابات {esc(category)}</b>\\nاختر حسابًا لعرض وصفه وسعره:", keyboard)
    elif data.startswith("acc_prod:"):
        pid = data.split(":", 1)[1]
        product = next((p for p in get_account_products() if str(p.get("id")) == pid), None)
        if not product:
            edit(chat_id, msg_id, "الحساب غير متاح أو تم بيعه.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        edit(chat_id, msg_id, account_product_card(product, uid), [
            [{"text":"🛒 شراء الحساب","callback_data":f"buy:{pid}"}],
            [{"text":"⬅ رجوع للقسم","callback_data":f"acc_cat:{product['cat']}"}],
        ])
    elif data=="menu_home":
        edit(chat_id, msg_id, "🏠 <b>القائمة الرئيسية</b>\\nاستخدم الأزرار بالأسفل لاختيار الخدمة.")
    elif data=="menu_shop":
        kb=cats_kb()
        if not kb: edit(chat_id, msg_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        edit(chat_id, msg_id, "🛍 <b>دليل المتجر</b>\nاختر القسم المناسب لك:", kb)
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {esc(p['name'])} - {esc(product_price_label(p, uid))}","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {esc(cat)}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p, viewer_uid=uid), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ الشراء متوقف مؤقتًا لحماية الأرصدة. قاعدة البيانات غير متاحة، حاول لاحقًا."); return
        pid=data[4:]
        selected_product=next((p for p in get_products() if str(p.get("id"))==str(pid)),None)
        if selected_product and selected_product.get("seller") and (selected_product.get("seller_platform") or selected_product.get("account_credentials_enc")) and chat_type!="private":
            edit(chat_id,msg_id,"🔒 شراء الحسابات واستلام بيانات الدخول متاحان في المحادثة الخاصة مع البوت فقط."); return
        order, error=purchase_product_atomic(uid, pid, uuid.uuid4().hex[:16])
        if error:
            messages={
                "account_credentials":"⚠️ بيانات تسليم الحساب أو إعداد التشفير غير مكتملة. لم يتم خصم أي مبلغ.",
                "escrow_not_configured":"⚠️ نظام ضمان وتسوية الـ24 ساعة غير جاهز حاليًا. لم يتم خصم أي مبلغ؛ حاول لاحقًا.",
                "balance":"❌ رصيدك مش كافي لإتمام الشراء.",
                "stock":"🔴 المنتج خلص.",
                "product":"المنتج مش موجود.",
                "self":"❌ مينفعش تشتري الحساب اللي انت عارضه للبيع.",
                "price":"⚠️ سعر المنتج غير صالح. تواصل مع الدعم.",
                "currency":"⚠️ عملة المحفظة أو المنتج غير متوافقة. لم يتم الخصم.",
                "product_changed":"⚠️ بيانات المنتج تغيرت أثناء الشراء. لم يتم الخصم؛ افتح المنتج مرة أخرى.",
                "fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.",
                "database":"⚠️ تعذر إتمام الشراء بأمان بسبب مشكلة في قاعدة البيانات. لم يتم تنفيذ العملية."
            }
            edit(chat_id, msg_id, messages.get(error, "⚠️ تعذر إتمام الشراء. حاول مرة أخرى."))
            return
        if order.get("account_sale"):
            scheduled=publish_marketplace_account_escrow_release(order["oid"],86400)
            if scheduled=="rejected":
                rollback=settle_marketplace_order_atomic(order,"rejected",True)
                if rollback==1:
                    edit(chat_id,msg_id,"⚠️ تعذر جدولة ضمان الـ24 ساعة. تم إلغاء الشراء وإرجاع المبلغ بالكامل؛ لم يتم تسليم الحساب.")
                    return
                send(ADMIN_ID,f"🚨 تعذر جدولة ضمان الحساب {esc(order.get('oid'))} وفشل الإلغاء الآمن. راجع الطلب فورًا.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            elif scheduled=="uncertain":
                send(ADMIN_ID,f"⚠️ نتيجة جدولة ضمان الحساب {esc(order.get('oid'))} غير مؤكدة. اضغط لإعادة الجدولة الآمنة أو تحقق من QStash.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            edit(chat_id,msg_id,"✅ <b>تم شراء الحساب وحجز المبلغ في الضمان لمدة 24 ساعة.</b>\n\nبيانات الحساب أصبحت متاحة في «📋 طلباتي». يمكنك الإبلاغ عن مشكلة خلال مدة الضمان.")
            send(str(order["seller"]),f"💰 تم بيع حسابك {esc(order['name'])}. مستحقاتك محجوزة لمدة 24 ساعة حتى انتهاء الضمان، والعمولة 10%.")
            send(ADMIN_ID,f"🔐 <b>بيع حساب بضمان 24 ساعة</b>\nالحساب: {esc(order['name'])}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالمبلغ: {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))}\nينتهي الضمان: {esc(time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(order['escrow_until'])))}\nالطلب: <code>{esc(order['oid'])}</code>")
        else:
            edit(chat_id, msg_id, f"⏳ <b>تم استلام طلبك وهو في انتظار تأكيد الأدمن</b>\\n\\n🛒 {esc(order['name'])}\\n💰 {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n🔒 اتحجزت من رصيدك ومش هتقدر تستخدمها لحد ما يتأكد الطلب او يترفض")
            send(ADMIN_ID, f"📦 <b>طلب شراء جديد</b>\\n\\n🛒 {esc(order['name'])}\\n💰 المشتري: {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n💵 البائع: {esc(format_currency_amount(order.get('seller_gross',order['price']), order.get('seller_currency','EGP')))}\\n🆔 ID العميل: {esc(uid)}\\n📦 ID المنتج: {esc(pid)}")
    elif data=="menu_topup":
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "🌍 شحن المحافظ بالدولار غير متاح حاليًا؛ لم يتم عرض وسائل شحن مصرية على حسابك."); return
        edit(chat_id, msg_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "⚠️ وسائل الشحن دي متاحة لمحافظ الجنيه المصري فقط."); return
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; num=VOD_NUMBER if data=="topup_vod" else ETS_NUMBER; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"حول على الرقم ده:\n{num}\n\nاكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            edit(chat_id, msg_id, scope_message); return
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            edit(chat_id,msg_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>\nاكتب اسم المنصة عشان الحساب ينزل في قسمها الصحيح.\nمثال: Facebook أو Instagram أو Gmail أو TikTok.")
    elif data=="menu_withdraw":
        if not can_access_withdrawal(uid): edit(chat_id, msg_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": edit(chat_id, msg_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 <b>اكتب مبلغ السحب بالجنيه:</b>\n\nالحد الأدنى للسحب 100 جنيه، ومبلغ السحب يكون بمضاعفات 100 فقط: 100 أو 200 أو 300 أو 400 وهكذا. لو رصيدك 150 جنيه تقدر تسحب 100 فقط ويتبقى 50 في رصيدك.")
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
            kb.append([{"text":f"✅ قبول {esc(item.get('platform',''))} - {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}","callback_data":f"as_ok:{oid}"},{"text":"❌ رفض","callback_data":f"as_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
        for item in lst:
            credentials=decrypt_account_credentials(item.get("credentials_enc")) or {}
            send(ADMIN_ID, f"📦 <b>طلب بيع {esc(item.get('oid',''))}</b>\n\n🖥 <b>المنصة:</b> {esc(item.get('platform',''))}\n👤 <b>اليوزر:</b> {esc(credentials.get('username','تعذر فك التشفير'))}\n🔑 <b>الباسورد:</b> {esc(credentials.get('password','غير متاح'))}\n📧 <b>الريكفري:</b> {esc(credentials.get('recovery','غير متاح'))}\n💰 <b>السعر:</b> {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}\n📝 <b>الوصف:</b> {esc(item.get('desc',''))}\n🆔 <b>من:</b> {esc(item.get('uid',''))}")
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
            if not _qstash_configuration_ready():
                edit(chat_id,msg_id,"⚠️ لا يمكن قبول الحساب قبل اكتمال إعداد QStash المسؤول عن تحرير مستحقات البائع بعد 24 ساعة. لم يتم نشر الحساب."); return
            cat=find_cat(pending.get("platform",""), include_hidden=True) or pending.get("platform","TikTok")
            product_id="u"+uuid.uuid4().hex[:12]
            credentials_enc=pending.get("credentials_enc")
            if not credentials_enc or decrypt_account_credentials(credentials_enc) is None:
                edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات الحساب. لم يتم قبول الحساب أو نشره."); return
            username_hash=str(pending.get("username_hash") or "")
            product={"id":product_id,"account_code":"ACC-"+uuid.uuid4().hex[:12].upper(),"name":f"{cat} - {pending.get('desc','حساب')[:25]}","cat":cat,"price":float(pending.get("price",100)),"price_currency":pending.get("price_currency") or "EGP","stock":1,"desc":pending.get("desc",""),"emoji":cat_emoji(cat),"seller":str(pending["uid"]),"seller_platform":pending.get("platform",""),"seller_username_hash":username_hash,"account_credentials_enc":credentials_enc}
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
    if not is_country_confirmed(uid): send_country_prompt(chat_id); return
    if text in ("🏪 BoomPay","BoomPay","/boompay"):
        send(chat_id, "افتح 🏠 القائمة لاختيار القسم والمنتج."); return
    if text in ("📦 منتجاتي","منتجاتي"):
        products=get_seller_account_products(uid)
        if not products:
            send(chat_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن."); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        send(chat_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard); return
    if text in ("👤 الحسابات","الحسابات"):
        kb = accounts_categories_kb()
        if len(kb) == 1:
            send(chat_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        send(chat_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb); return
    if text in ("🏠 القائمة","القائمة"):
        kb=cats_kb()
        if not kb: send(chat_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", kb); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        if currency not in ("EGP", "USD"):
            send(chat_id, "⚠️ عملة محفظتك غير مؤكدة. تواصل مع الدعم قبل أي عملية مالية."); return
        send(chat_id, f"💰 <b>رصيدك</b> — العملة: <b>{currency}</b>\n\n🟣 شحن متاح: {format_currency_amount(u['topup'], currency)}\n🟢 أرباح متاحة: {format_currency_amount(u['earnings'], currency)}\n🔒 محجوز لطلبات معلقة: {format_currency_amount(u.get('held',0), currency)}\n\n🛒 المتاح للشراء = شحن + أرباح\n🏧 السحب: {('لجميع المستخدمين' if get_withdrawal_scope() == 'all' else 'للمصريين فقط')}. وسائل السحب الحالية بالجنيه المصري فقط."); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid)
        po=[x for x in get_list("hootpay:pending_orders") if str(x.get("uid"))==str(uid)]
        bp_pending=[x for x in get_boompay_pending() if str(x.get("uid"))==str(uid)]
        bp_history=[x for x in get_list(BOOMPAY_HISTORY_KEY) if str(x.get("uid"))==str(uid)]
        if chat_type!="private" and (any(x.get("account_sale") for x in po) or any(o.get("account_sale") for o in u.get("orders",[]))):
            send(chat_id,"🔒 بيانات الحسابات المشتراة لا تظهر إلا في المحادثة الخاصة مع البوت. افتح البوت بشكل خاص ثم اضغط «📋 طلباتي»."); return
        txt=""
        report_buttons=[]
        if po:
            for x in po:
                if x.get("account_sale"):
                    state=("بلاغ قيد المراجعة" if x.get("escrow_status")=="disputed" else ("انتهت مدة الضمان - جارٍ اعتماد البيع" if int(x.get("escrow_until") or 0)<=int(time.time()) else "ضمان 24 ساعة"))
                    txt+=f"🔐 <b>{esc(x.get('name'))}</b> — {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\nالحالة: {state}\nكود الحساب: <code>{esc(x.get('account_code',''))}</code>"
                    txt+=account_delivery_text(x)
                    if x.get("escrow_status")=="held" and int(x.get("escrow_until") or 0)>int(time.time()):
                        remaining=max(0,int(x["escrow_until"])-int(time.time()))
                        txt+=f"\n⏳ متبقي تقريبًا: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة\n"
                        report_buttons.append([{"text":"🚨 الإبلاغ عن مشكلة في الحساب","callback_data":f"acc_report:{x.get('oid')}"}])
                    txt+="\n\n"
                else:
                    txt+=f"- {esc(x['name'])} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} (معلق)\n"
            txt+="\n"
        if bp_pending: txt+="🛍 <b>طلباتك المعلقة:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} (تنفيذ يدوي — {esc(x.get('oid'))})" for x in bp_pending])+"\n\n"
        if u["orders"]:
            txt+="✅ <b>طلبات مكتملة:</b>\n"
            for o in u["orders"]:
                txt+=f"- {esc(o['name'])} - {esc(format_currency_amount(o['price'],o.get('currency',u.get('wallet_currency') or 'EGP')))}\n"
                if o.get("account_sale"):
                    txt+=f"كود الحساب: <code>{esc(o.get('account_code',''))}</code>{account_delivery_text(o)}\n"
        if bp_history:
            txt+="📚 <b>سجل BoomPay:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} — {'مكتمل' if x.get('status')=='completed' else 'مرفوض/مسترجع'}" for x in bp_history])+"\n"
            for completed in bp_history:
                if completed.get("status")=="completed":
                    delivery=decrypt_boompay_delivery(completed)
                    if delivery is None:
                        txt+=f"\n⚠️ <b>تعذر فك تشفير بيانات تسليم {esc(completed.get('name'))}.</b> البيانات لم تُعرض لحماية حسابك. تواصل مع الدعم لمراجعة إعدادات التشفير.\n"
                    elif delivery:
                        txt+=f"\n🔐 <b>بيانات تسليم {esc(completed.get('name'))}:</b>\n<code>{esc(delivery)}</code>\n"
                    else:
                        txt+=f"\n⚠️ لا توجد بيانات تسليم محفوظة للطلب {esc(completed.get('oid'))}. تواصل مع الدعم.\n"
        if not po and not bp_pending and not u["orders"] and not bp_history: txt="📦 مفيش طلبات."
        send(chat_id, txt, report_buttons if report_buttons else None); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        send(chat_id, f"👤 <b>حسابك</b>\n🆔 {esc(uid)}\n💱 العملة: <b>{currency}</b>\n🟣 شحن: {esc(format_currency_amount(u['topup'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🟢 أرباح: {esc(format_currency_amount(u['earnings'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🔒 محجوز: {esc(format_currency_amount(u.get('held',0), currency)) if currency in ('EGP','USD') else 'غير متاح'}"); return
    if text in ("💸 بيع","بيع"):
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            send(chat_id, scope_message); return
        if chat_type!="private":
            send(chat_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            send(chat_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
    if text in ("➕ شحن","شحن"):
        if get_user_currency(uid) != "EGP":
            send(chat_id, "🌍 وسائل الشحن بالدولار غير متاحة حاليًا. لن يتم عرض وسائل دفع مصرية لحسابك."); return
        send(chat_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"):
        if not can_access_withdrawal(uid): send(chat_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": send(chat_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if step in ("sell_username","sell_password","sell_recovery") and message_id:
        telegram_delete_message(chat_id,message_id)
    if step and step.startswith("sell_") and st.get("_seller_credentials_error"):
        clear_state(uid); send(chat_id,"⚠️ تعذر استعادة بيانات البيع المشفرة. ألغينا الخطوة لحماية بياناتك؛ ابدأ من جديد بعد التأكد من إعداد التشفير."); return
    if step and step.startswith("sell_") and chat_type!="private":
        clear_state(uid)
        if message_id: telegram_delete_message(chat_id,message_id)
        send(chat_id,"🔒 تم إلغاء إدخال الحساب لأن بيانات البيع لا تُرسل إلا في المحادثة الخاصة."); return
    if step and step.startswith("withdraw_") and (not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP"):
        clear_state(uid)
        send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا.")
        return
    if step and step.startswith("sell_") and not can_user_sell(uid):
        clear_state(uid)
        send(chat_id, "🇪🇬 البيع متاح للمصريين فقط حاليًا، أو تأكد من دولة حسابك.")
        return
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="boompay_customer_data":
        if chat_type != "private":
            clear_state(uid); send(chat_id,"⚠️ تم إلغاء إدخال البيانات لأن البيانات الشخصية لا تُرسل إلا في المحادثة الخاصة مع البوت."); return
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
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version,encrypted)
        if error:
            clear_state(uid)
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.","scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            send(chat_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        clear_state(uid)
        send(chat_id,"✅ تم استلام طلبك وحجز "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+".\\nالمنتج: "+esc(order["name"])+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.")
        send(ADMIN_ID,"📦 <b>طلب BoomPay يدوي جديد</b>\\nالمنتج: "+esc(order["name"])+"\\nسعر العميل: "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+"\\nالعميل: "+esc(uid)+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nتكلفة المزود: $"+esc(order["provider_usd"])+"\\nمرجع تحويل محفظة العميل: "+esc(order.get("wallet_fx_rate",1))+" بتاريخ "+esc(order.get("wallet_fx_date",""))+"\\nبيانات العميل محفوظة مشفرة.")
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
            result=settle_boompay_order_atomic(oid,"completed",reference,delivery,manual=True)
            if result==1:
                clear_state(uid)
                send(str(order["uid"]),f"✅ <b>تم تنفيذ طلبك</b>\\nالمنتج: {esc(order['name'])}\\nرقم الطلب: <code>{esc(oid)}</code>\\n\\nبيانات التسليم:\\n<code>{esc(delivery)}</code>")
                send(chat_id,f"✅ تم تسجيل التسليم للطلب {esc(oid)}.")
            elif result==2:
                clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
            elif result==-4:
                clear_state(uid); send(chat_id,"⚠️ تم إيقاف الإجراء اليدوي لأن حالة المزود لا تسمح بالتسوية المطلوبة. راجع حالة الطلب لدى BoomPay أولًا.")
            elif result==-5:
                send(chat_id,"⚠️ مرجع المزود لا يطابق المرجع المؤكد في الطلب. استخدم مرجع BoomPay المعروض حرفيًا ثم أعد إرسال بيانات التسليم.")
            else:
                send(chat_id,"⚠️ لم تتم التسوية. لم يتم اعتماد التسليم أو تحرير المبلغ؛ راجع اتصال Redis وحالة الطلب.")
            return
        reason=text.strip()[:300]
        if not reason:
            send(chat_id,"اكتب سبب الرفض."); return
        result=settle_boompay_order_atomic(oid,"rejected",reason,"",manual=True)
        if result==1:
            clear_state(uid)
            send(str(order["uid"]),f"❌ تعذر تنفيذ طلبك. تم إرجاع {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))} إلى رصيدك.\\nالسبب: {esc(reason)}")
            send(chat_id,f"✅ تم رفض الطلب وإرجاع المبلغ للعميل. رقم الطلب: {esc(oid)}")
        elif result==2:
            clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
        elif result==-4:
            clear_state(uid); send(chat_id,"⚠️ تم إيقاف الاسترداد اليدوي لأن المزود قد يكون استلم الطلب. راجع حالة الطلب لدى BoomPay أولًا.")
        else:
            send(chat_id,"⚠️ تعذر الرفض والاسترجاع بأمان. لم يتم اعتماد أي تغيير.")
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
            value=money_amount(text)
            if value is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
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
    if step=="my_account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        pid=str(st.get("pid",""))
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            clear_state(uid); send(chat_id,"❌ الحساب لم يعد ضمن منتجاتك. لم يتم تعديل أي شيء."); return
        result=update_seller_product_description_atomic(uid,pid,description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result == -4:
            clear_state(uid); send(chat_id,"❌ لا تملك صلاحية تعديل هذا الحساب."); return
        if result < 0:
            clear_state(uid); send(chat_id,"❌ تعذر تعديل الوصف. ربما تم حذف الحساب."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف حسابك بنجاح. كود الحساب لم يتغير.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]]); return
    if step=="account_manage_lookup":
        code=text.strip().upper()
        clear_state(uid)
        product=next((p for p in get_all_account_products() if str(p.get("account_code") or ("ACC-"+str(p.get("id",""))[-10:].upper())).upper()==code),None)
        if not product:
            send(chat_id,"❌ لم يتم العثور على حساب بهذا الكود."); return
        actual_code=product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper())
        send(chat_id,f"👤 <b>الحساب المطلوب</b>\\nالكود: <code>{esc(actual_code)}</code>\\nالمنصة: {esc(str(product.get('cat','')).strip())}\\nالسعر: {esc(product_price_label(product,uid))}\\nالوصف: {esc(product.get('desc',''))}",[[{"text":"✏️ تعديل الوصف","callback_data":f"account_edit:{product['id']}"}],[{"text":"🗑 حذف الحساب","callback_data":f"account_delete_confirm:{product['id']}"}]])
        return
    if step=="account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        result=update_product_field_atomic(st.get("pid"),"desc",description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result < 0:
            clear_state(uid); send(chat_id,"الحساب غير موجود أو تعذر تعديله."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف الحساب مع الاحتفاظ بكوده الثابت."); return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]
        clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {esc(target)}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج للمستخدم {esc(target)}:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="admin_min_topup":
        if not is_admin(uid):
            clear_state(uid); send(chat_id, "❌ انت مش أدمن."); return
        currency = str(st.get("currency") or "").upper()
        if currency not in ("EGP", "USD"):
            clear_state(uid); send(chat_id, "⚠️ إعداد العملة غير صالح."); return
        if not redis or REDIS_DOWN:
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير الحد الأدنى."); return
        amount = valid_amount(text.strip().replace(",", "."))
        if amount is None or not save_minimum_topup(currency, amount):
            send(chat_id, "❌ المبلغ غير صالح أو تعذر حفظه. ابعت رقمًا أكبر من صفر، بحد أقصى 1,000,000,000."); return
        clear_state(uid)
        send(chat_id, f"✅ تم تحديث الحد الأدنى للشحن إلى <b>{format_currency_amount(amount, currency)}</b>.", [[{"text":"💳 إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
        return
    if step=="topup_amount":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        amt=valid_amount(text)
        minimum = get_minimum_topup("EGP")
        if amt is None: send(chat_id, "اكتب مبلغًا صحيحًا أكبر من صفر."); return
        if amt < minimum:
            send(chat_id, f"❌ الحد الأدنى للشحن حاليًا {format_currency_amount(minimum, 'EGP')}. اكتب مبلغًا مساويًا له أو أكبر."); return
        st["amount"]=amt; st["currency"]="EGP"; st["step"]="topup_proof"; save_state(uid, st); num=VOD_NUMBER if st['method']=="فودافون كاش" else ETS_NUMBER; send(chat_id, f"حول {esc(amt)} ج على الرقم ده:\n{num}\n\nبعد ما تحول، هتجيلك رسالة فيها رقم العملية، انسخه وابعته هنا:")
    elif step=="topup_proof":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        current_minimum = get_minimum_topup("EGP")
        if float(st.get("amount") or 0) < current_minimum:
            st["step"] = "topup_amount"
            save_state(uid, st)
            send(chat_id, f"⚠️ تم تحديث الحد الأدنى للشحن إلى {format_currency_amount(current_minimum, 'EGP')}. اكتب مبلغًا جديدًا مساويًا للحد أو أكبر.")
            return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"currency":st.get("currency","EGP"),"method":st["method"],"proof":text[:100]}
        if not submit_topup_atomic(item):
            send(chat_id,"⚠️ طلب الشحن ده موجود بالفعل وفي انتظار المراجعة، أو تعذر الاتصال بقاعدة البيانات. راجع طلباتك قبل إعادة الإرسال.")
            return
        clear_state(uid)
        send(chat_id, f"⏳ اتبعت للأدمن وفي انتظار التأكيد.\n\nلو مستعجل تواصل مع الدعم: {SUPPORT}")
        send(ADMIN_ID, f"💰 شحن جديد\nمن: {esc(uid)}\nالمبلغ: {esc(st['amount'])} ج\nالطريقة: {esc(st['method'])}\nإثبات: {esc(text[:100])}")
    elif step=="sell_platform":
        found=find_cat(text, include_hidden=False)
        if not found:
            cats=[str(category).strip() for category in get_all_cats()]
            send(chat_id, f"❌ مش لاقي قسم للمنصة دي.\n\nاكتب اسم منصة موجودة من الأقسام المتاحة: {esc(', '.join(cats))}\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>"); return
        st["platform"]=found; st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام، الحساب هيتضاف لقسم المنصة دي.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
    elif step=="sell_username":
        username=text.strip()
        if not username:
            send(chat_id, "❌ اسم المستخدم أو الإيميل مطلوب. ابعته مرة تانية.")
            return
        st["username"]=username[:100]; st["step"]="sell_password"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>3/6 - الباسورد؟</b>")
    elif step=="sell_password":
        password=text.strip()
        if not password:
            send(chat_id, "❌ كلمة المرور مطلوبة. ابعتها مرة تانية.")
            return
        st["password"]=password[:100]; st["step"]="sell_recovery"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>4/6 - إيميل الريكفري أو 2FA؟</b>\nلو مفيش اكتب: مفيش")
    elif step=="sell_recovery":
        st["recovery"]=text.strip()[:100]; st["step"]="sell_price"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\n<b>5/6 - السعر بعملة محفظتك ({esc(get_user_currency(uid) or 'غير متاحة')})؟</b>")
    elif step=="sell_price":
        price=money_amount(text)
        if price is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=price; st["step"]="sell_desc"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\nالسعر بعملة محفظتك: {esc(get_user_currency(uid) or 'غير متاحة')}\n<b>6/6 - وصف الحساب؟</b>\\n⚠️ اكتب وصفًا عامًا فقط، ولا تضع أي بيانات دخول أو استرداد لأنها ستظهر للمشترين.")
    elif step=="sell_desc":
        if not can_user_sell(uid) or not get_user_currency(uid):
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للبيع أو تعذر تحديد عملة محفظتك."); return
        st["desc"]=text.strip()[:300]
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"price_currency":get_user_currency(uid),"desc":st.get("desc","")}
        sell_result=submit_pending_sell_atomic(item)
        if sell_result != 1:
            if sell_result == -1:
                send(chat_id, "⚠️ الحساب ده موجود بالفعل في طلب بيع معلق أو في المتجر. مينفعش تعرض نفس الحساب للبيع مرتين.")
            elif sell_result == -3:
                send(chat_id, "⚠️ إعداد تشفير بيانات الحساب غير جاهز. لم يتم حفظ بياناتك؛ تواصل مع الدعم.")
            else:
                send(chat_id, "⚠️ تعذر حفظ طلب البيع بأمان بسبب مشكلة في قاعدة البيانات. لم يتم إرسال الطلب؛ حاول مرة أخرى لاحقًا.")
            return
        clear_state(uid)
        send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>\n⚠ غير الباسورد بعد البيع، ومتشاركش باسوردك الحقيقي في أي مكان تاني.")
        send(ADMIN_ID, f"💸 <b>طلب بيع حساب جديد في انتظار المراجعة</b>\nالمنصة: {esc(st.get('platform',''))}\nالسعر: {esc(format_currency_amount(st.get('price',0),get_user_currency(uid) or 'EGP'))}\nالبائع: {esc(uid)}\nافتح قسم البيع المعلق من لوحة الأدمن لمراجعة البيانات المشفرة.")
    elif step=="withdraw_amount":
        raw_amount=text.strip()
        if not raw_amount.isdecimal():
            send(chat_id, "❌ اكتب مبلغًا صحيحًا بدون كسور، وبداية من 100 جنيه."); return
        amt=int(raw_amount)
        if amt < 100 or amt % 100 != 0:
            send(chat_id, "❌ الحد الأدنى للسحب 100 جنيه، ومبلغ السحب لازم يكون من مضاعفات 100 فقط: 100 أو 200 أو 300 وهكذا."); return
        if not redis or REDIS_DOWN:
            send(chat_id,"⚠️ السحب متوقف مؤقتًا لحماية رصيدك بسبب عدم اتصال قاعدة البيانات.")
            return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك المتاحة {esc(format_currency_amount(u['earnings'],get_user_currency(uid) or 'EGP'))} بس."); return
        st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method":
        method=text.strip()[:20]
        if method not in ("فودافون","اتصالات","فودافون كاش","اتصالات كاش"):
            send(chat_id,"اكتب فودافون أو اتصالات.")
            return
        st["method"]=method; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        if not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا."); return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"method":st["method"],"number":text.strip()[:20]}
        ok,error=submit_withdraw_atomic(item)
        if not ok:
            if error=="duplicate":
                send(chat_id,"⏳ عندك بالفعل طلب سحب مطابق في انتظار المراجعة. لم يتم خصم أي مبلغ إضافي.")
            elif error=="scope":
                send(chat_id,"⚠️ نطاق السحب الحالي لا يسمح لحسابك بإرسال طلب سحب.")
            elif error=="currency":
                send(chat_id,"🌍 السحب بهذه العملة غير مدعوم حاليًا. لم يتم خصم أي مبلغ.")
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
        v=money_amount(text)
        if v is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=v; st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        v=valid_amount(text)
        if v is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["stock"]=int(v); st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        nid="p"+uuid.uuid4().hex[:12]; cat=find_cat(st.get("cat",""), include_hidden=True) or st.get("cat","【entity-Canva¦canonical_name=Canva】")
        product={"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"price_currency":"EGP","stock":st["stock"],"desc":text.strip()[:500],"emoji":cat_emoji(cat),"seller":None}
        if not add_product_atomic(product):
            send(chat_id, "⚠️ تعذر حفظ المنتج في قاعدة البيانات. لم تتم إضافته؛ حاول مرة أخرى.")
            return
        clear_state(uid); send(chat_id, f"✅ اتحفظت: {esc(st['name'])} - {esc(st['price'])} ج في قسم {esc(cat)}")



def product_price_label(product, viewer_uid=None):
    currency = str(product.get('price_currency') or 'EGP').upper()
    if currency not in ('EGP', 'USD'):
        currency = 'EGP'
    label = format_currency_amount(product.get('price', 0), currency)
    viewer_currency = get_user_currency(viewer_uid) if viewer_uid is not None else None
    if viewer_currency and viewer_currency != currency:
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(product.get('price', 0), currency, viewer_currency, quote['rate']) if quote else None
        if converted is not None:
            label = format_currency_amount(converted, viewer_currency)
        else:
            label = "سعر التحويل غير متاح مؤقتًا"
    return label


def is_egyptian_user(uid):
    """Allow withdrawal features only for country-confirmed Egyptian accounts."""
    try:
        user = get_user(uid)
        return user.get('country_confirmed') is True and str(user.get('country_code', '')).upper() == 'EG'
    except Exception:
        return False


def get_marketplace_selling_scope():
    """Return 'egypt_only' by default; unknown or unavailable settings fail closed."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:marketplace_selling_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_marketplace_selling_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:marketplace_selling_scope', scope)
        return True
    except Exception:
        return False


def get_withdrawal_scope():
    """Return the configured withdrawal audience; default safely to Egyptians only."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:withdrawal_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_withdrawal_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:withdrawal_scope', scope)
        return True
    except Exception:
        return False


def can_access_withdrawal(uid):
    """Check the admin-configured audience independently from payout-rail availability."""
    return get_withdrawal_scope() == 'all' or is_egyptian_user(uid)


def can_user_sell(uid):
    if not is_country_confirmed(uid):
        return False
    scope = get_marketplace_selling_scope()
    return scope == 'all' or is_egyptian_user(uid)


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
    # Legacy Telegram WebAppData does not carry a trustworthy end-user IP country.
    # Never accept a country code supplied by the client through this webhook path.
    send(chat_id, '🔒 تأكيد الدولة متاح فقط من صفحة التأكيد الآمنة داخل البوت. افتح زر تأكيد الدولة وحاول مرة أخرى.')


def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not isinstance(u, dict):
        u = {"id":str(uid),"topup":0,"earnings":0,"held":0,"orders":[],"wallet_currency":None}
        db_set(f"hootpay:user:{uid}", u)
        return u
    if "held" not in u or not isinstance(u.get("held"), (int,float)): u["held"] = 0
    if "topup" not in u or not isinstance(u.get("topup"), (int,float)): u["topup"] = 0
    if "earnings" not in u or not isinstance(u.get("earnings"), (int,float)): u["earnings"] = 0
    if "orders" not in u or not isinstance(u.get("orders"), list): u["orders"] = []
    if "wallet_currency" not in u: u["wallet_currency"] = None
    return u
def save_user(u): db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid):
    s = db_get(f"hootpay:state:{uid}", {})
    if not isinstance(s, dict): return {}
    if str(s.get("step","")).startswith("sell_") and s.get("seller_credentials_enc"):
        credentials=decrypt_account_credentials(s.get("seller_credentials_enc"))
        if not credentials:
            s["_seller_credentials_error"]=True
        else:
            s.update(credentials)
    return s

def save_state(uid,s):
    value=dict(s) if isinstance(s,dict) else {}
    if str(value.get("step","")).startswith("sell_") and any(k in value for k in ("username","password","recovery")):
        encrypted=encrypt_account_credentials(value.get("username",""),value.get("password",""),value.get("recovery",""))
        value.pop("username",None); value.pop("password",None); value.pop("recovery",None)
        if encrypted:
            value["seller_credentials_enc"]=encrypted
            value.pop("_seller_credentials_error",None)
        else:
            value.pop("seller_credentials_enc",None)
            value["_seller_credentials_error"]=True
    db_set(f"hootpay:state:{uid}", value)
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

def get_minimum_topup(currency="EGP"):
    currency = str(currency or "").upper()
    if currency not in ("EGP", "USD"):
        return None
    default = 50.0 if currency == "EGP" else 1.0
    try:
        value = float(db_get(f"hootpay:settings:minimum_topup:{currency}", default))
        if not math.isfinite(value) or value <= 0:
            return default
        return round(value, 2)
    except (TypeError, ValueError, OverflowError):
        return default


def save_minimum_topup(currency, amount):
    currency = str(currency or "").upper()
    try:
        amount = float(amount)
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or not 0 < amount <= 1000000000:
            return False
        if not redis or REDIS_DOWN:
            return False
        key = f"hootpay:settings:minimum_topup:{currency}"
        db_set(key, round(amount, 2))
        return not REDIS_DOWN and float(db_get(key, -1)) == round(amount, 2)
    except Exception:
        return False


def get_marketplace_commission_total(currency="EGP"):
    currency = currency if currency in ("EGP", "USD") else "EGP"
    value = db_get(f"hootpay:marketplace:commission_total:{currency}", 0)
    try:
        return round(max(0, float(value)), 2)
    except:
        return 0


def _profit_decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def get_boompay_profit_totals():
    """Calculate realized BoomPay margin from completed provider orders only."""
    totals = {"EGP": Decimal("0.00"), "USD": Decimal("0.00")}
    count = 0
    unclassified = 0
    history = db_get(BOOMPAY_HISTORY_KEY, [])
    if not isinstance(history, list):
        history = []
    for order in history:
        if not isinstance(order, dict) or str(order.get("status") or "").lower() != "completed":
            continue
        if str(order.get("provider") or "").lower() != "boompay":
            continue
        currency = str(order.get("price_currency") or "").upper()
        revenue = _profit_decimal(order.get("price"))
        provider_cost_usd = _profit_decimal(order.get("provider_usd"))
        if currency not in totals or revenue is None or provider_cost_usd is None:
            unclassified += 1
            continue
        if currency == "USD":
            cost = provider_cost_usd
        else:
            provider_fx = _profit_decimal(order.get("fx_rate"))
            if provider_fx is None or provider_fx <= 0:
                unclassified += 1
                continue
            cost = provider_cost_usd * provider_fx
        totals[currency] += (revenue - cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        count += 1
    return {key: float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            for key, value in totals.items()}, count, unclassified


def get_platform_profit_report():
    boompay, boompay_count, unclassified = get_boompay_profit_totals()
    commissions = {currency: get_marketplace_commission_total(currency)
                   for currency in ("EGP", "USD")}
    sales = {}
    for currency in ("EGP", "USD"):
        try:
            sales[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_sales_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            sales[currency] = 0.0
    product_commissions = {}
    for currency in ("EGP", "USD"):
        try:
            product_commissions[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_commission_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            product_commissions[currency] = 0.0
    totals = {currency: round(commissions[currency] + boompay[currency] + product_commissions[currency], 2)
              for currency in ("EGP", "USD")}
    return {
        "commissions": commissions, "platform_product_commissions": product_commissions,
        "boompay": boompay, "totals": totals,
        "product_sales": sales, "boompay_orders": boompay_count,
        "unclassified_boompay_orders": unclassified,
    }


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
local pending_order = pending[pending_index]
if pending_order.account_sale == true then
    local force_admin_resolution = ARGV[18] == '1'
    if action == 'done' and not force_admin_resolution then
        if pending_order.escrow_status ~= 'held' then return -8 end
        if (tonumber(pending_order.escrow_until) or 0) > (tonumber(ARGV[13]) or 0) then return -9 end
    elseif action == 'rejected' and not force_admin_resolution then
        return -10
    end
end

-- Decode and validate every record before writing anything.
local buyer_raw = redis.call('GET', KEYS[2])
if not buyer_raw then return -1 end
local buyer = cjson.decode(buyer_raw)
local seller, total, ledger, products
if action == 'done' then
    local seller_raw = redis.call('GET', KEYS[3])
    if not seller_raw then return -2 end
    seller = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (ARGV[15] == 'EGP' and seller_country ~= 'EG')
        or (ARGV[15] == 'USD' and seller_country == 'EG')
        or tostring(seller.wallet_currency or '') ~= ARGV[15]
        or seller.country_confirmed ~= true
        or seller.wallet_currency_migration_required == true then return -6 end
    local buyer_country = string.upper(tostring(buyer.country_code or ''))
    if not string.match(buyer_country, '^[A-Z][A-Z]$')
        or (ARGV[16] == 'EGP' and buyer_country ~= 'EG')
        or (ARGV[16] == 'USD' and buyer_country == 'EG')
        or tostring(buyer.wallet_currency or '') ~= ARGV[16]
        or buyer.country_confirmed ~= true
        or buyer.wallet_currency_migration_required == true then return -7 end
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
    table.insert(ledger, {order=ARGV[1], seller=ARGV[12], gross=tonumber(ARGV[3]), currency=ARGV[15], buyer_currency=ARGV[16], buyer_amount=price, fx_rate=tonumber(ARGV[17]), rate=tonumber(ARGV[4]), commission=tonumber(ARGV[5]), seller_net=tonumber(ARGV[6]), time=tonumber(ARGV[13])})
else
    buyer.topup = (tonumber(buyer.topup) or 0) + (tonumber(ARGV[8]) or 0)
    buyer.earnings = (tonumber(buyer.earnings) or 0) + (tonumber(ARGV[9]) or 0)
    local found = false
    local pending_order = pending[pending_index]
    for _, product in ipairs(products) do
        if tostring(product.id) == ARGV[11] then
            local safe_pre_delivery_rollback = pending_order and pending_order.account_sale == true
                and pending_order.escrow_status == 'held' and pending_order.dispute_at == nil
            if not (pending_order and pending_order.account_sale == true) or safe_pre_delivery_rollback then
                product.stock = (tonumber(product.stock) or 0) + 1
            end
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

MARKETPLACE_ACCOUNT_DISPUTE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if tostring(order.uid or '') ~= ARGV[2] then return -2 end
        if order.account_sale ~= true then return -3 end
        if order.escrow_status == 'disputed' then return 2 end
        if order.escrow_status ~= 'held' then return -4 end
        if (tonumber(order.escrow_until) or 0) <= tonumber(ARGV[3]) then return -5 end
        order.escrow_status='disputed'
        order.dispute_at=tonumber(ARGV[3])
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if order.account_sale ~= true then return -3 end
        if order.escrow_status ~= 'disputed' then return -4 end
        order.escrow_status='held'
        order.dispute_at=nil
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


def resolve_marketplace_account_dispute(order_id):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA,keys=["hootpay:pending_orders"],args=[str(order_id)]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE RESOLUTION FAILED")
        return None


def report_marketplace_account_issue(uid, order_id, now=None):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_LUA,keys=["hootpay:pending_orders"],
            args=[str(order_id),str(uid),str(int(time.time() if now is None else now))]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE FAILED")
        return None


def process_marketplace_account_escrow_order(order_id, now=None):
    if not redis or REDIS_DOWN: return {"ok":False,"status":"database"}
    timestamp=int(time.time() if now is None else now)
    order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==str(order_id)),None)
    if not order:
        marker=db_get(f"hootpay:marketplace:settlement:{order_id}",None)
        return {"ok":True,"status":"already_processed"} if marker in ("done","rejected") else {"ok":False,"status":"missing_pending_order"}
    if not order.get("account_sale"): return {"ok":False,"status":"not_account_sale"}
    if order.get("escrow_status")=="disputed": return {"ok":True,"status":"disputed"}
    if order.get("escrow_status")!="held": return {"ok":False,"status":"invalid_escrow_state"}
    due=int(order.get("escrow_until") or 0)
    if due<=0: return {"ok":False,"status":"missing_deadline"}
    if timestamp<due:
        scheduled=publish_marketplace_account_escrow_release(order_id,due-timestamp)
        return {"ok":scheduled=="accepted","status":"rescheduled" if scheduled=="accepted" else "schedule_"+scheduled}
    settled=settle_marketplace_order_atomic(order,"done")
    if settled==2: return {"ok":True,"status":"already_processed"}
    if settled!=1: return {"ok":False,"status":"settlement_failed"}
    gross=round(float(order.get("seller_gross",order.get("price",0))),2)
    currency=str(order.get("seller_currency") or "EGP")
    rate=float(order.get("commission_rate",10)); fee=round(gross*rate/100,2); net=round(gross-fee,2)
    send(str(order["uid"]),f"✅ انتهت مدة ضمان حساب {esc(order.get('name'))} بنجاح، وتم اعتماد الطلب.")
    send(str(order["seller"]),f"💰 انتهى ضمان بيع {esc(order.get('name'))}.\nالسعر: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك المضافة: {esc(format_currency_amount(net,currency))}")
    return {"ok":True,"status":"released","seller_net":net}


def settle_marketplace_order_atomic(order, action, allow_disputed=False):
    if not redis or REDIS_DOWN or not order.get("seller"):
        return 0
    try:
        order_id = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        buyer_gross = round(float(order.get("price", 0)), 2)
        gross = round(float(order.get("seller_gross", buyer_gross)), 2)
        seller_currency = str(order.get("seller_currency") or "EGP").upper()
        buyer_currency = str(order.get("buyer_currency") or "EGP").upper()
        fx_rate = float(order.get("fx_rate", 1) or 1)
        if seller_currency not in ("EGP", "USD") or buyer_currency not in ("EGP", "USD") or gross <= 0 or buyer_gross <= 0:
            return 0
        rate = float(order.get("commission_rate", 10))
        if not 0 <= rate <= 100 or gross <= 0:
            return 0
        fee = round(gross * rate / 100, 2)
        seller_net = round(gross - fee, 2)
        buyer_order = {"name": order.get("name", ""), "price": buyer_gross, "currency": buyer_currency, "status": "done"}
        if order.get("account_sale"):
            buyer_order.update({"account_sale": True, "account_code": order.get("account_code", ""),
                "account_platform": order.get("account_platform", ""), "account_desc": order.get("account_desc", ""),
                "account_delivery_enc": order.get("account_delivery_enc", ""),
                "purchased_at": order.get("purchased_at", 0), "escrow_until": order.get("escrow_until", 0)})
        result = redis.eval(
            MARKETPLACE_SETTLEMENT_LUA,
            keys=[
                f"hootpay:marketplace:settlement:{order_id}",
                f"hootpay:user:{order['uid']}",
                f"hootpay:user:{order['seller']}",
                f"hootpay:marketplace:commission_total:{seller_currency}",
                f"hootpay:marketplace:commission_ledger:{seller_currency}",
                "hootpay:products",
                "hootpay:pending_orders"
            ],
            args=[
                order_id, action, str(gross), str(rate), str(fee),
                str(seller_net), json.dumps(buyer_order, ensure_ascii=False),
                str(order.get("use_top", 0)), str(order.get("use_earn", 0)),
                str(buyer_gross), str(order.get("pid", "")), str(order["seller"]),
                str(int(time.time())), str(order.get("uid", "")),
                seller_currency, buyer_currency, str(fx_rate), "1" if allow_disputed else "0"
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
local seller_price = math.floor((tonumber(product.price) or 0) * 100 + 0.5) / 100
if seller_price <= 0 then return -6 end
local product_currency = tostring(product.price_currency or 'EGP')
local buyer_currency = tostring(user.wallet_currency or '')
local buyer_country = string.upper(tostring(user.country_code or ''))
if not string.match(buyer_country, '^[A-Z][A-Z]$') then return -7 end
if (buyer_currency == 'EGP' and buyer_country ~= 'EG')
    or (buyer_currency == 'USD' and buyer_country == 'EG') then return -7 end
if (product_currency ~= 'EGP' and product_currency ~= 'USD')
    or (buyer_currency ~= 'EGP' and buyer_currency ~= 'USD')
    or buyer_currency ~= ARGV[5]
    or product_currency ~= ARGV[8]
    or user.country_confirmed ~= true
    or user.wallet_currency_migration_required == true then return -7 end
local actual_seller = ''
if seller ~= nil and seller ~= cjson.null then actual_seller = tostring(seller) end
if actual_seller ~= ARGV[9] then return -7 end
if actual_seller ~= '' then
    local seller_raw = redis.call('GET', KEYS[4])
    if not seller_raw then return -7 end
    local seller_user = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller_user.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (product_currency == 'EGP' and seller_country ~= 'EG')
        or (product_currency == 'USD' and seller_country == 'EG')
        or tostring(seller_user.wallet_currency or '') ~= product_currency
        or seller_user.country_confirmed ~= true
        or seller_user.wallet_currency_migration_required == true then return -7 end
end
if seller_price ~= tonumber(ARGV[10]) then return -9 end
local fx_rate = tonumber(ARGV[6]) or 0
local buyer_price = seller_price
if product_currency ~= buyer_currency then
    if fx_rate <= 0 then return -8 end
    if product_currency == 'USD' and buyer_currency == 'EGP' then
        buyer_price = math.floor((seller_price * fx_rate) * 100 + 0.5) / 100
    elseif product_currency == 'EGP' and buyer_currency == 'USD' then
        buyer_price = math.floor((seller_price / fx_rate) * 100 + 0.5) / 100
    else
        return -8
    end
end
if buyer_price <= 0 then return -6 end
local price = buyer_price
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
    price=price, buyer_currency=buyer_currency, seller_gross=seller_price,
    seller_currency=product_currency, fx_rate=fx_rate,
    fx_date=ARGV[7], use_top=use_top, use_earn=use_earn
}
if seller ~= nil and seller ~= cjson.null and tostring(seller) ~= '' then
    order.seller = tostring(seller)
    order.commission_rate = tonumber(ARGV[4]) or 10
end
if product.account_credentials_enc ~= nil and product.account_credentials_enc ~= cjson.null then
    if tostring(product.account_credentials_enc) == '' or tostring(seller or '') == '' then return -10 end
    local purchased_at=tonumber(ARGV[11]) or 0
    if purchased_at <= 0 then return -10 end
    order.account_sale=true
    order.account_code=tostring(product.account_code or '')
    order.account_platform=tostring(product.seller_platform or product.cat or '')
    order.account_desc=tostring(product.desc or '')
    order.account_delivery_enc=tostring(product.account_credentials_enc)
    order.purchased_at=purchased_at
    order.escrow_until=purchased_at+86400
    order.escrow_status='held'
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
        buyer_currency = get_user_currency(str(uid))
        if buyer_currency not in ("EGP", "USD"):
            return None, "currency"
        product = next((item for item in get_products() if str(item.get("id")) == str(pid)), None)
        if not product:
            return None, "product"
        is_account_sale = bool(product.get("seller") and (product.get("seller_platform") or product.get("account_credentials_enc")))
        if is_account_sale:
            if not product.get("account_credentials_enc") or decrypt_account_credentials(product.get("account_credentials_enc")) is None:
                return None, "account_credentials"
            if not _qstash_configuration_ready():
                return None, "escrow_not_configured"
        product_currency = str(product.get("price_currency") or "EGP").upper()
        if product_currency not in ("EGP", "USD"):
            return None, "currency"
        if product_currency == buyer_currency:
            fx_rate, fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            fx_rate, fx_date = quote["rate"], quote["date"]
        rate=10.0 if is_account_sale else get_marketplace_commission_rate()
        result=redis.eval(
            MARKETPLACE_PURCHASE_LUA,
            keys=[f"hootpay:user:{uid}", "hootpay:products", "hootpay:pending_orders",
                  f"hootpay:user:{product.get('seller')}" if product.get("seller") else "hootpay:user:__admin__"],
            expected_price = money_amount(product.get("price", 0))
        if expected_price is None:
            return None, "price"
        args=[str(uid), str(pid), str(oid), str(rate), buyer_currency, str(fx_rate), str(fx_date), product_currency, str(product.get("seller") or ""), str(expected_price), str(int(time.time()))]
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
        return None, {-1:"balance", -2:"stock", -3:"user", -4:"product", -5:"self", -6:"price", -7:"currency", -8:"fx_unavailable", -9:"product_changed", -10:"account_credentials"}.get(code, "failed")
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
if tostring(buyer.wallet_currency or '') ~= tostring(order.buyer_currency or 'EGP') then return -5 end
local products_raw = redis.call('GET', KEYS[4])
if not products_raw then return -2 end
local products = cjson.decode(products_raw)
local price = tonumber(order.price) or 0
buyer.held = math.floor(math.max(0, (tonumber(buyer.held) or 0) - price) * 100 + 0.5) / 100
local sales_total = nil
local commission_total = nil
if action == 'done' then
    local sales_raw = redis.call('GET', KEYS[5])
    sales_total = sales_raw and tonumber(cjson.decode(sales_raw)) or 0
    local commission_raw = redis.call('GET', KEYS[6])
    commission_total = commission_raw and tonumber(cjson.decode(commission_raw)) or 0
    local orders = buyer.orders or {}
    table.insert(orders, {name=tostring(order.name or ''), price=price, currency=tostring(buyer.wallet_currency or 'EGP'), status='done'})
    buyer.orders = orders
    sales_total = math.floor((sales_total + price) * 100 + 0.5) / 100
    local commission = math.floor((price * (tonumber(ARGV[8]) or 0) / 100) * 100 + 0.5) / 100
    commission_total = math.floor((commission_total + commission) * 100 + 0.5) / 100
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
if action == 'rejected' then
    redis.call('SET', KEYS[4], cjson.encode(products))
elseif action == 'done' then
    redis.call('SET', KEYS[5], cjson.encode(sales_total))
    redis.call('SET', KEYS[6], cjson.encode(commission_total))
end
redis.call('SET', KEYS[1], action)
return 1
"""

def settle_regular_order_atomic(order, action):
    if not redis or REDIS_DOWN or action not in ("done", "rejected"):
        return 0
    try:
        oid = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        rate = get_marketplace_commission_rate()
        price = float(order.get("price", 0))
        if not math.isfinite(price) or price <= 0 or not math.isfinite(rate) or not 0 <= rate <= 100:
            return 0
        result = redis.eval(
            REGULAR_ORDER_SETTLEMENT_LUA,
            keys=[
                f"hootpay:orders:settlement:{oid}",
                "hootpay:pending_orders",
                f"hootpay:user:{order['uid']}",
                "hootpay:products",
                f"hootpay:platform:product_sales_total:{str(order.get('buyer_currency') or 'EGP').upper()}",
                f"hootpay:platform:product_commission_total:{str(order.get('buyer_currency') or 'EGP').upper()}"
            ],
            args=[
                oid, action, "", "", str(order.get("uid", "")),
                str(order.get("pid", "")), str(order.get("price", 0)), str(rate)
            ]
        )
        return int(result)
    except Exception:
        print("REGULAR ORDER SETTLEMENT FAILED")
        return 0

TOPUP_SUBMIT_LUA = """
local item=cjson.decode(ARGV[1])
local currency=string.upper(tostring(item.currency or item.price_currency or 'EGP'))
if currency ~= 'EGP' and currency ~= 'USD' then return -2 end
local min_raw=redis.call('GET',KEYS[2])
local minimum=min_raw and tonumber(min_raw) or (currency == 'EGP' and 50 or 1)
local amount=tonumber(item.amount) or 0
if minimum <= 0 or amount <= 0 or amount ~= amount or amount == math.huge or amount < minimum then return -3 end
local raw=redis.call('GET',KEYS[1])
local list=raw and cjson.decode(raw) or {}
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
local scope=redis.call('GET',KEYS[3])
local country=string.upper(tostring(user.country_code or ''))
if user.country_confirmed ~= true or user.wallet_currency_migration_required == true then return -3 end
if scope ~= 'all' and country ~= 'EG' then return -4 end
if not string.match(country, '^[A-Z][A-Z]$')
    or (country == 'EG' and tostring(user.wallet_currency or '') ~= 'EGP')
    or (country ~= 'EG' and tostring(user.wallet_currency or '') ~= 'USD')
    or tostring(user.wallet_currency or '') ~= 'EGP' then return -3 end
local amount=tonumber(ARGV[2]) or 0
local earnings=tonumber(user.earnings) or 0
if amount ~= amount or amount == math.huge or amount == -math.huge
    or amount < 100 or amount ~= math.floor(amount) or amount % 100 ~= 0 then return -5 end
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
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
    u.topup=(tonumber(u.topup) or 0)+(tonumber(item.amount) or 0)
    redis.call('SET',KEYS[3],cjson.encode(u))
elseif ARGV[3]=='withdraw' and action=='reject' then
    local ur=redis.call('GET',KEYS[3])
    if not ur then return -1 end
    local u=cjson.decode(ur)
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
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
        currency = str(item.get("currency") or item.get("price_currency") or "EGP").upper()
        try:
            amount = float(item.get("amount"))
        except (TypeError, ValueError, OverflowError):
            return False
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or amount <= 0:
            return False
        r=redis.eval(
            TOPUP_SUBMIT_LUA,
            keys=["hootpay:pending_topup", f"hootpay:settings:minimum_topup:{currency}"],
            args=[json.dumps(item,ensure_ascii=False)]
        )
        return int(r) == 1
    except Exception:
        print("TOPUP SUBMIT FAILED")
        return False

def submit_withdraw_atomic(item):
    if not redis or REDIS_DOWN: return False, "database"
    try:
        amount = float(item.get("amount"))
        if not math.isfinite(amount) or not amount.is_integer() or amount < 100 or int(amount) % 100 != 0:
            return False, "amount"
        r=redis.eval(WITHDRAW_SUBMIT_LUA,keys=[f"hootpay:user:{item['uid']}","hootpay:pending_withdraw","hootpay:settings:withdrawal_scope"],args=[json.dumps(item,ensure_ascii=False),str(int(amount))])
        code=int(r)
        return (True,None) if code==1 else (False,"duplicate" if code==2 else ("balance" if code==-2 else ("currency" if code==-3 else ("scope" if code==-4 else ("amount" if code==-5 else "database")))))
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
local username_hash = tostring(item.username_hash or '')
if platform == '' or username_hash == '' then return -2 end
for _, candidate in ipairs(pending) do
    if string.lower(tostring(candidate.platform or '')) == platform
        and tostring(candidate.username_hash or '') == username_hash then return -1 end
end
for _, product in ipairs(products) do
    if string.lower(tostring(product.seller_platform or '')) == platform then
        if tostring(product.seller_username_hash or '') == username_hash then return -1 end
        if string.lower(tostring(product.seller_username or '')) == string.lower(tostring(item.username or '')) and item.username then return -1 end
    end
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
    local username_hash = tostring(product.seller_username_hash or '')
    local username = string.lower(tostring(product.seller_username or ''))
    for i, candidate in ipairs(pending) do
        if i ~= found and string.lower(tostring(candidate.platform or '')) == platform
            and username_hash ~= '' and tostring(candidate.username_hash or '') == username_hash then return -2 end
    end
    local products_raw = redis.call('GET', KEYS[3])
    local products = products_raw and cjson.decode(products_raw) or {}
    for _, candidate in ipairs(products) do
        if string.lower(tostring(candidate.seller_platform or '')) == platform then
            if username_hash ~= '' and tostring(candidate.seller_username_hash or '') == username_hash then return -2 end
            if username ~= '' and string.lower(tostring(candidate.seller_username or '')) == username then return -2 end
        end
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
        item = dict(item)
        encrypted=encrypt_account_credentials(item.get("username",""),item.get("password",""),item.get("recovery",""))
        if not encrypted: return -3
        item["credentials_enc"]=encrypted
        item["username_hash"] = hashlib.sha256((str(item.get("platform","")).strip().lower()+"\\0"+str(item.get("username","")).strip().lower()).encode("utf-8")).hexdigest()
        item.pop("username",None); item.pop("password",None); item.pop("recovery",None)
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



def notify_boompay_qstash_admin_attention(uid, order_id, product, reason="uncertain"):
    """Alert the admin when scheduling or its reservation rollback needs review."""
    try:
        product_name = product.get("name", "BoomPay") if isinstance(product, dict) else "BoomPay"
        if reason == "rollback_failed":
            detail = (
                "رفض QStash تشغيل المهمة، لكن استرداد الحجز لم يتأكد. "
                "تحقق من الطلب والرصيد قبل أي تنفيذ يدوي أو استرداد إضافي."
            )
        else:
            detail = (
                "نتيجة جدولة QStash غير مؤكدة؛ قد تكون المهمة قُبلت بالفعل. "
                "لا تنفذ الطلب يدويًا ولا ترد المبلغ قبل التحقق من سجل QStash."
            )
        delivered = send(
            ADMIN_ID,
            "⚠️ <b>مراجعة عاجلة لطلب BoomPay</b>\n"
            + detail + "\n"
            + f"العميل: <code>{esc(uid)}</code>\n"
            + f"رقم الطلب: <code>{esc(order_id)}</code>\n"
            + f"المنتج: {esc(product_name)}"
        )
        if not delivered:
            print("BOOMPAY SCHEDULING ADMIN ALERT DELIVERY NOT CONFIRMED")
            return False
        return True
    except Exception:
        print("BOOMPAY SCHEDULING ADMIN ALERT FAILED")
        return False



def reserve_boompay_order_atomic(uid, product, oid, catalog_version, customer_data_enc=""):
    if not redis or REDIS_DOWN:
        return None, "database"
    try:
        wallet_currency = get_user_currency(str(uid))
        if wallet_currency not in ("EGP", "USD"):
            return None, "currency"
        if wallet_currency == "EGP":
            wallet_fx_rate, wallet_fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            wallet_fx_rate, wallet_fx_date = quote["rate"], quote["date"]
        get_user(str(uid))
        result = redis.eval(
            BOOMPAY_RESERVE_LUA,
            keys=[f"hootpay:user:{uid}", BOOMPAY_PENDING_KEY, BOOMPAY_CATALOG_KEY],
            args=[str(uid), json.dumps(product, ensure_ascii=False), str(oid), str(int(time.time())), str(catalog_version), provider_idempotency_key(oid), str(customer_data_enc), json.dumps(product.get("required_fields") or [], ensure_ascii=False), wallet_currency, str(wallet_fx_rate), str(wallet_fx_date)]
        )
        if isinstance(result, bytes): result = result.decode()
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    if get_boompay_fulfillment_mode() == "automatic":
                        start_id = "hootpay-start-" + hashlib.sha256(str(oid).encode("utf-8")).hexdigest()[:40]
                        schedule_result = publish_boompay_qstash_tick(start_id, delay="1s")
                        if schedule_result == "uncertain":
                            # QStash may have accepted the message before a timeout.
                            # Keep the reservation held; refunding could race a live worker.
                            return None, "scheduler_uncertain"
                        if schedule_result == "rejected":
                            rollback = settle_boompay_order_atomic(
                                str(oid), "rejected", reference="QSTASH_INITIAL_SCHEDULE_REJECTED"
                            )
                            if rollback == 1:
                                return None, "scheduler"
                            print("BOOMPAY QSTASH SCHEDULE AND ROLLBACK FAILED")
                            return None, "scheduler_rollback_failed"
                    return parsed, None
                result = int(parsed)
            except Exception:
                try: result = int(result)
                except Exception: return None, "failed"
        code = int(result)
        return None, {-1:"balance", -2:"duplicate", -3:"database", -4:"currency", -5:"fx_unavailable"}.get(code, "failed")
    except Exception:
        print("BOOMPAY RESERVATION FAILED")
        return None, "database"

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
local product=cjson.decode(ARGV[2])
for _,v in ipairs(pending) do
  if tostring(v.uid)==ARGV[1] and tostring(v.provider_id)==tostring(product.provider_id) then
    return -2
  end
end
local provider_price_egp=tonumber(product.customer_price_egp) or 0
if provider_price_egp<=0 then return -3 end
local wallet_currency=tostring(user.wallet_currency or '')
if wallet_currency~=ARGV[9] or (wallet_currency~='EGP' and wallet_currency~='USD') then return -4 end
local wallet_fx_rate=tonumber(ARGV[10]) or 0
local price=provider_price_egp
if wallet_currency=='USD' then
 if wallet_fx_rate<=0 then return -5 end
 price=math.floor((provider_price_egp/wallet_fx_rate)*100+0.5)/100
end
if price<=0 then return -3 end
local topup=tonumber(user.topup) or 0
local earnings=tonumber(user.earnings) or 0
if topup+earnings<price then return -1 end
local use_top=math.min(topup,price)
local use_earn=price-use_top
user.topup=math.floor((topup-use_top)*100+0.5)/100
user.earnings=math.floor((earnings-use_earn)*100+0.5)/100
user.held=math.floor(((tonumber(user.held) or 0)+price)*100+0.5)/100
local order={oid=ARGV[3],uid=ARGV[1],provider='boompay',
 provider_id=tostring(product.provider_id),name=tostring(product.name or product.provider_id),
 provider_usd=tostring(product.price_usd),fx_rate=tostring(product.fx_rate),
 fx_date=tostring(product.fx_date),margin_percent=5,price=price,price_currency=wallet_currency,
 provider_price_egp=provider_price_egp,wallet_fx_rate=wallet_fx_rate,wallet_fx_date=ARGV[11],
 delivery_type=tostring(product.delivery_type or ''),input_key=tostring(product.input_key or ''),
 required_fields_json=ARGV[8],
 use_top=use_top,use_earn=use_earn,status='awaiting_manual_fulfillment',
 fulfillment_mode='manual',provider_idempotency_key=ARGV[6],provider_submission_state='not_submitted',
 customer_data_enc=ARGV[7],created_at=tonumber(ARGV[4])}
table.insert(pending,order)
redis.call('SET',KEYS[1],cjson.encode(user))
redis.call('SET',KEYS[2],cjson.encode(pending))
return cjson.encode(order)
"""

BOOMPAY_SETTLE_LUA = """
local marker=redis.call('GET',KEYS[1])
if marker then return 2 end
local pending_raw=redis.call('GET',KEYS[2])
local pending=pending_raw and cjson.decode(pending_raw) or {}
local idx,order=nil,nil
for i,v in ipairs(pending) do
 if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
local user_raw=redis.call('GET',KEYS[3])
if not user_raw then return -1 end
local user=cjson.decode(user_raw)
if tostring(user.wallet_currency or '') ~= tostring(order.price_currency or '') then return -6 end
local action=ARGV[2]
local submission_state=tostring(order.provider_submission_state or '')
local provider_status=tostring(order.provider_order_status or ''):upper()
if ARGV[6]=='manual' then
 if submission_state=='submitting' or submission_state=='uncertain' then
  return -4
 end
 if submission_state=='accepted' then
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='completed' and tostring(order.provider_order_code or '')~=ARGV[3] then return -5 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
elseif ARGV[6]=='system' then
 if not ARGV[7] or ARGV[7]=='' then
  -- The only pre-submission system refund is a definite initial QStash rejection.
  if action~='rejected' or submission_state~='not_submitted'
      or ARGV[3]~='QSTASH_INITIAL_SCHEDULE_REJECTED' then return -4 end
 else
  -- Automated provider settlement must be tied atomically to the accepted
  -- provider order and the status just persisted by the polling path.
  if submission_state~='accepted' then return -4 end
  if tostring(order.provider_order_code or '')~=ARGV[7] then return -5 end
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
end
local price=tonumber(order.price) or 0
local held=tonumber(user.held) or 0
-- Fail closed if the held balance cannot cover this order's reservation.
-- Never hide accounting drift by clamping held to zero during settlement.
if price<=0 or held+0.000001<price then return -3 end
user.held=math.floor((held-price)*100+0.5)/100
if action=='completed' then
 local orders=user.orders or {}
 table.insert(orders,{name=order.name,price=price,currency=order.price_currency,status='done',provider='boompay',oid=order.oid})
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
else return -2 end
local history_raw=redis.call('GET',KEYS[4])
local history=history_raw and cjson.decode(history_raw) or {}
table.insert(history,order)
table.remove(pending,idx)
redis.call('SET',KEYS[1],action)
redis.call('SET',KEYS[2],cjson.encode(pending))
redis.call('SET',KEYS[3],cjson.encode(user))
redis.call('SET',KEYS[4],cjson.encode(history))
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
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        candidates = [
            item for item in get_boompay_pending()
            if item.get("provider_submission_state") == "accepted"
            and item.get("provider_order_code")
            and str(item.get("provider_order_status") or "").strip().upper()
            not in human_action_statuses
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
                requested_provider_code = str(order.get("provider_order_code") or "")
                provider_order = extract_order(client.get_order(requested_provider_code))
                # Never bind a response to a different Hoot Pay reservation.
                if provider_order["code"] != requested_provider_code:
                    result["errors"] += 1
                    continue
                status = provider_order["status"]
                # A failed durable status write must stop all financial settlement.
                if not update_boompay_provider_status_atomic(oid, status):
                    result["errors"] += 1
                    continue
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
                                                   delivery=delivery,
                                                   provider_code=provider_order["code"]) == 1:
                        result["completed"] += 1
                elif classification == "failed":
                    if settle_boompay_order_atomic(oid, "rejected",
                                                   reference=status,
                                                   provider_code=provider_order["code"]) == 1:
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


def settle_boompay_order_atomic(oid, action, reference="", delivery="", manual=False, provider_code=""):
    if not redis or REDIS_DOWN or action not in ("completed", "rejected"):
        return 0
    try:
        order = next((x for x in get_boompay_pending() if str(x.get("oid")) == str(oid)), None)
        if not order:
            return 0
        stored_delivery = ""
        if action == "completed":
            delivery_text = str(delivery)
            # Never mark an order completed after silently truncating its
            # customer delivery payload. Leave oversized data unresolved.
            if len(delivery_text) > 2000:
                return 0
            cipher = boompay_fernet()
            if cipher is None:
                return 0
            stored_delivery = cipher.encrypt(delivery_text.encode("utf-8")).decode("ascii")
        return int(redis.eval(
            BOOMPAY_SETTLE_LUA,
            keys=[f"hootpay:boompay:settlement:{oid}", BOOMPAY_PENDING_KEY,
                  f"hootpay:user:{order['uid']}", BOOMPAY_HISTORY_KEY],
            args=[str(oid), action, str(reference)[:160], stored_delivery, str(int(time.time())), "manual" if manual else "system", str(provider_code)[:160]]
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

def boompay_category_labels(snapshot, overrides=None):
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
    if overrides is None:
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

def boompay_categories_for_snapshot(snapshot, overrides=None):
    products = snapshot.get("products", []) if snapshot else []
    if overrides is None:
        overrides = get_boompay_category_overrides()
    counts = {}
    for item in products:
        key = boompay_product_category(item, overrides)
        counts[key] = counts.get(key, 0) + 1
    return counts

def boompay_display_price(item, viewer_uid=None):
    base_egp = float(item.get("customer_price_egp") or 0)
    currency = get_user_currency(viewer_uid) if viewer_uid is not None else "EGP"
    if currency == "USD":
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(base_egp, "EGP", "USD", quote["rate"]) if quote else None
        return format_currency_amount(converted, "USD") if converted is not None else "السعر بالدولار غير متاح مؤقتًا"
    return format_currency_amount(base_egp, "EGP")


def boompay_store_keyboard(snapshot=None, page=0, category=None, viewer_uid=None):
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
        kb.append([{"text":f"{status} 📦 {item.get('name') or item.get('provider_id')} — {boompay_display_price(item, viewer_uid)}{stock_label}",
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
        if not response.ok:
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("ok") is True
    except Exception:
        return False

NOTIFICATION_ADD_LUA = """
local raw = redis.call('GET', KEYS[1])
local items = {}
if raw then
    local ok, decoded = pcall(cjson.decode, raw)
    if not ok or type(decoded) ~= 'table' then return -1 end
    items = decoded
end
local ok_item, item = pcall(cjson.decode, ARGV[1])
if not ok_item or type(item) ~= 'table' then return -1 end
table.insert(items, 1, item)
while #items > 50 do table.remove(items) end
redis.call('SET', KEYS[1], cjson.encode(items))
return #items
"""

NOTIFICATION_MARK_READ_LUA = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local ok, items = pcall(cjson.decode, raw)
if not ok or type(items) ~= 'table' then return -1 end
local changed = 0
for i = 1, #items do
    if type(items[i]) == 'table' and tostring(items[i].id or '') == ARGV[1] then
        if items[i].read ~= true then
            items[i].read = true
            changed = 1
        end
        break
    end
end
if changed == 1 then redis.call('SET', KEYS[1], cjson.encode(items)) end
return changed
"""

def user_notifications_key(uid):
    return f"hootpay:notifications:{uid}"

def get_user_notifications(uid):
    value = db_get(user_notifications_key(uid), [])
    return value if isinstance(value, list) else []

def add_user_notification(uid, message, sender_uid=None):
    if not redis or REDIS_DOWN:
        return False
    item = {
        "id": uuid.uuid4().hex[:12],
        "message": str(message),
        "sender": str(sender_uid or ADMIN_ID),
        "created_at": int(time.time()),
        "read": False,
    }
    try:
        result = redis.eval(
            NOTIFICATION_ADD_LUA,
            keys=[user_notifications_key(uid)],
            args=[json.dumps(item, ensure_ascii=False, separators=(",", ":"))],
        )
        return int(result) > 0
    except Exception:
        print("USER NOTIFICATION SAVE FAILED")
        return False

def mark_user_notification_read(uid, notification_id):
    if not redis or REDIS_DOWN:
        return False
    try:
        result = redis.eval(
            NOTIFICATION_MARK_READ_LUA,
            keys=[user_notifications_key(uid)],
            args=[str(notification_id)],
        )
        return int(result) == 1
    except Exception:
        print("USER NOTIFICATION READ UPDATE FAILED")
        return False

def show_user_notifications(chat_id, uid, page=0, message_id=None):
    if not redis or REDIS_DOWN:
        text_value = "⚠️ صندوق الإشعارات غير متاح مؤقتًا. حاول مرة أخرى."
        if message_id is not None:
            edit(chat_id, message_id, text_value)
        else:
            send(chat_id, text_value)
        return
    notifications = get_user_notifications(uid)
    page_size = 10
    page_count = max(1, (len(notifications) + page_size - 1) // page_size)
    try:
        page = max(0, min(int(page), page_count - 1))
    except (TypeError, ValueError):
        page = 0
    start = page * page_size
    visible = notifications[start:start + page_size]
    if not visible:
        body = "🔔 <b>صندوق الإشعارات</b>\\n\\nلا توجد إشعارات حتى الآن."
        keyboard = [[{"text": "⬅ لوحة الأدمن" if is_admin(uid) else "🏠 القائمة", "callback_data": "admin_back" if is_admin(uid) else "notifications_close"}]]
    else:
        unread = sum(1 for item in notifications if isinstance(item, dict) and not item.get("read"))
        body = f"🔔 <b>إشعاراتك</b> — غير المقروء: {unread}\\nاختر إشعارًا لعرضه:"
        keyboard = []
        for item in visible:
            if not isinstance(item, dict):
                continue
            first_line = str(item.get("message", "")).strip().splitlines()
            title = (first_line[0][:48] if first_line else "رسالة من الإدارة")
            marker = "🆕" if not item.get("read") else "📩"
            stamp = int(item.get("created_at") or 0)
            date_label = time.strftime("%d/%m %H:%M", time.gmtime(stamp)) if stamp > 0 else ""
            keyboard.append([{"text": f"{marker} {title} {date_label}".strip()[:60],
                              "callback_data": f"notification_view:{item.get('id','')}:{page}"}])
        nav = []
        if page > 0:
            nav.append({"text": "⬅️ الأحدث", "callback_data": f"notifications_page:{page - 1}"})
        if page + 1 < page_count:
            nav.append({"text": "الأقدم ➡️", "callback_data": f"notifications_page:{page + 1}"})
        if nav:
            keyboard.append(nav)
        keyboard.append([{"text": "🏠 القائمة", "callback_data": "notifications_close"}])
    if message_id is not None:
        edit(chat_id, message_id, body, keyboard)
    else:
        send(chat_id, body, keyboard)

def show_user_notification(chat_id, uid, notification_id, page=0, message_id=None):
    item = next((value for value in get_user_notifications(uid)
                 if isinstance(value, dict) and str(value.get("id")) == str(notification_id)), None)
    if not item:
        text_value = "⚠️ الإشعار غير موجود أو تم حذفه."
        if message_id is not None:
            edit(chat_id, message_id, text_value, [[{"text": "⬅ الإشعارات", "callback_data": f"notifications_page:{page}"}]])
        else:
            send(chat_id, text_value, [[{"text": "⬅ الإشعارات", "callback_data": f"notifications_page:{page}"}]])
        return
    if not item.get("read"):
        mark_user_notification_read(uid, notification_id)
    stamp = int(item.get("created_at") or 0)
    date_label = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(stamp)) if stamp > 0 else "وقت غير محدد"
    body = "🔔 <b>رسالة من إدارة Hoot Pay</b>\\n" + esc(date_label) + "\\n\\n" + esc(item.get("message", ""))
    keyboard = [[{"text": "⬅️ رجوع للإشعارات", "callback_data": f"notifications_page:{page}"}]]
    if message_id is not None:
        edit(chat_id, message_id, body, keyboard)
    else:
        send(chat_id, body, keyboard)

def bottom_keyboard(uid):
    rows=[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"}],[{"text":"🔔 إشعاراتي"}],[{"text":"👤 الحسابات"},{"text":"📦 منتجاتي"}],[{"text":"📋 طلباتي"},{"text":"👤 حسابي"}],[{"text":"💸 بيع"},{"text":"➕ شحن"}]]
    if can_access_withdrawal(uid):
        rows[-1].append({"text":"🏧 سحب"})
    rows[-1].append({"text":"🆘 الدعم"})
    return {"keyboard":rows,"resize_keyboard":True,"is_persistent":True}

def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    else: d["reply_markup"]=bottom_keyboard(chat_id)
    return tg("sendMessage", d)
def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("editMessageText", d)
def seller_label(p):
    if not p.get("seller"): return "👑 أدمن"
    return f"👤 مستخدم: {esc(p.get('seller'))}"
def get_all_account_products():
    return [p for p in get_products() if p.get("seller")]

def account_listing_in_stock(product):
    try:
        return int(product.get("stock", 0) or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return False

def get_account_products(category=None):
    products = [p for p in get_all_account_products() if account_listing_in_stock(p) and p.get("account_credentials_enc")]
    if category is not None:
        products = [p for p in products if str(p.get("cat", "")).strip() == str(category).strip()]
    return products

def get_seller_account_products(seller_uid):
    # Sellers retain access to sold-out listings so they can still review or remove them.
    return [p for p in get_all_account_products() if str(p.get("seller")) == str(seller_uid)]


def accounts_categories_kb():
    products = get_account_products()
    counts = {}
    # Keep the main account platforms visible even before the first listing arrives.
    categories = ["Facebook", "Gmail", "TikTok", "Instagram"]
    for product in products:
        category = str(product.get("cat", "")).strip()
        if category:
            categories.append(category)
            counts[category] = counts.get(category, 0) + 1
    categories = list(dict.fromkeys(categories))
    keyboard, row = [], []
    for category in sorted(categories, key=str.casefold):
        stored_category = next((str(p.get("cat", "")).strip() for p in products if str(p.get("cat", "")).strip() == category), category)
        row.append({"text": f"{cat_emoji(category)} {category} ({counts.get(category, 0)})", "callback_data": f"acc_cat:{stored_category}"})
        if len(row) == 2:
            keyboard.append(row); row = []
    if row: keyboard.append(row)
    keyboard.append([{"text": "⬅ القائمة الرئيسية", "callback_data": "menu_home"}])
    return keyboard


def account_product_card(product, viewer_uid):
    # Deliberate allow-list: never render seller_username, credentials, recovery, or internal fields.
    category = str(product.get("cat", "حساب")).strip()
    description = str(product.get("desc", ""))[:300]
    code = str(product.get("account_code") or ("ACC-" + str(product.get("id", ""))[-10:].upper()))
    return (f"👤 <b>حساب {esc(category)}</b>\\n"
            f"🆔 <b>كود الحساب:</b> <code>{esc(code)}</code>\\n\\n"
            f"💰 <b>السعر:</b> {esc(product_price_label(product, viewer_uid))}\\n\\n"
            f"📝 <b>وصف الحساب:</b>\\n{esc(description)}\\n\\n"
            "🔒 بيانات الدخول وكلمات المرور وبيانات الاسترداد غير معروضة للمشترين.")


def cats_kb():
    prods=[p for p in get_products() if not p.get("seller")]; cats=[]
    hidden=get_hidden_cats()
    custom_cats=get_custom_cats()
    product_counts={}
    for p in prods:
        product_counts[p["cat"]]=product_counts.get(p["cat"], 0)+1
        if p["cat"] not in cats and p["cat"] not in hidden: cats.append(p["cat"])
    for c in custom_cats:
        if c not in cats and c not in hidden and product_counts.get(c, 0): cats.append(c)
    boompay_snapshot = get_boompay_catalog()
    if boompay_snapshot and time.time() - int(boompay_snapshot.get("updated_at", 0)) <= 21600:
        overrides = get_boompay_category_overrides()
        labels = boompay_category_labels(boompay_snapshot, overrides)
        for category, count in boompay_categories_for_snapshot(boompay_snapshot, overrides).items():
            if count:
                cats.append(("boompay", category, count, labels.get(category, category)))
    kb=[]; row=[]
    for c in cats:
        if isinstance(c, tuple) and c[0] == "boompay":
            _, category, cnt, label = c
            row.append({"text":f"{label} ({cnt})","callback_data":f"bp_cat:{category}"})
        else:
            cnt=product_counts.get(c, 0)
            emoji=custom_cats.get(c, CAT_EMOJI.get(c, "📦"))
            row.append({"text":f"{emoji} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb
def product_card(p, show_admin=False, viewer_uid=None):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID المنتج:</b> {esc(p['id'])}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    price_label = product_price_label(p, viewer_uid)
    return f"━━━━━━━━━━━━━━\n{esc(p['emoji'])} <b>{esc(p['name'])}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {esc(price_label)}\n📦 <b>المخزون:</b> {esc(p['stock'])}  |  {status}\n📂 <b>القسم:</b> {esc(p['cat'])}{admin_info}\n\n📝 <b>الوصف:</b>\n{esc(p['desc'])}\n\n⚠ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"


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
        if int(claims.get("exp", 0)) < timestamp:
            return False
        if int(claims.get("nbf", 0)) > timestamp:
            return False
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
        if not isinstance(claims.get("body"), str) or not hmac.compare_digest(claims["body"], digest):
            return False
        return True
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        return False


def publish_marketplace_account_escrow_release(order_id, delay_seconds=86400):
    if not _qstash_configuration_ready() or not order_id: return "rejected"
    destination=quote(QSTASH_WORKER_URL,safe=":/")
    dedupe="hootpay-acct-escrow-"+hashlib.sha256((str(order_id)+":"+str(delay_seconds)+":"+str(int(time.time()))).encode()).hexdigest()[:48]
    outcome="uncertain"
    for _ in range(2):
        try:
            response=requests.post("https://qstash.upstash.io/v2/publish/"+destination,
                data=json.dumps({"type":"marketplace_account_escrow","oid":str(order_id)}).encode("utf-8"),
                headers={"Authorization":"Bearer "+QSTASH_TOKEN,"Content-Type":"application/json",
                         "Upstash-Delay":str(max(1,int(delay_seconds)))+"s","Upstash-Retries":"5",
                         "Upstash-Deduplication-Id":dedupe},timeout=8,allow_redirects=False)
            if 200<=response.status_code<300:
                try:
                    if response.json().get("messageId"): return "accepted"
                except Exception: pass
                outcome="uncertain"
            elif response.status_code in (408,409) or response.status_code>=500: outcome="uncertain"
            else: return "rejected"
        except Exception: outcome="uncertain"
    return outcome


def publish_boompay_qstash_tick(deduplication_id, delay="1s"):
    """Return accepted, rejected, or uncertain; timeouts are never definite rejection."""
    if not _qstash_configuration_ready():
        return "rejected"
    if not isinstance(deduplication_id, str) or not deduplication_id:
        return "rejected"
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
        if response.status_code in (408, 409) or response.status_code >= 500:
            # Request timeout/conflict may mean a prior publish already exists.
            return "uncertain"
        if 300 <= response.status_code < 400 or 400 <= response.status_code < 500:
            return "rejected"
        try:
            payload = response.json()
        except Exception:
            return "uncertain"
        return "accepted" if isinstance(payload, dict) and payload.get("messageId") else "uncertain"
    except requests.exceptions.RequestException:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"
    except Exception:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"


def _boompay_has_automatic_work():
    if get_boompay_fulfillment_mode() != "automatic" or not redis or REDIS_DOWN:
        return False
    try:
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        return any(
            item.get("provider_submission_state") in ("not_submitted", "uncertain", "accepted")
            and (item.get("provider_submission_state") != "accepted" or (
                item.get("provider_order_code")
                and str(item.get("provider_order_status") or "").strip().upper()
                not in human_action_statuses
            ))
            for item in get_boompay_pending()
        )
    except Exception:
        return False


def run_boompay_worker(limit=20):
    """Process automatic submissions and status checks; no-op while Manual is effective."""
    if get_boompay_fulfillment_mode() != "automatic":
        return {"ok": True, "mode": "manual", "submitted": 0,
                "uncertain": 0, "blocked": 0, "poll": None}
    candidates = [
        item for item in get_boompay_pending()
        if item.get("provider_submission_state") in ("not_submitted", "uncertain")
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
    try:
        worker_payload=json.loads(raw_body.decode("utf-8") or "{}")
    except Exception:
        return jsonify({"ok":False,"error":"invalid_worker_payload"}), 400
    if isinstance(worker_payload,dict) and worker_payload.get("type")=="marketplace_account_escrow":
        result=process_marketplace_account_escrow_order(str(worker_payload.get("oid","")))
        return jsonify(result),(200 if result.get("ok") else 503)
    result = run_boompay_worker(limit=5)
    if not result.get("ok"):
        return jsonify(result), 503
    if _boompay_has_automatic_work():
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
        schedule_result = publish_boompay_qstash_tick(
            dedupe, delay=str(BOOMPAY_QSTASH_DELAY_SECONDS) + "s"
        )
        if schedule_result != "accepted":
            return jsonify({"ok": False, "error": "qstash_reschedule_" + schedule_result}), 503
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
    # Trust only Vercel's edge-derived country header, never the client-supplied country code.
    trusted_country_code = str(request.headers.get('x-vercel-ip-country', '')).strip().upper()
    if not re.fullmatch(r'[A-Z]{2}', trusted_country_code):
        return jsonify({'ok':False,'message':'country_detection_unavailable'}), 503
    country = {
        'country_code': trusted_country_code,
        'country_name': str(payload.get('country_name') or trusted_country_code)[:80],
        'currency': str(payload.get('currency') or '')[:3].upper(),
    }
    if not save_confirmed_country(uid, country):
        return jsonify({'ok':False,'message':'save_failed'}), 503
    send(int(uid), '✅ <b>تم تأكيد دولتك وحفظها بنجاح!</b>\\n\\nالدولة: ' + esc(str(country['country_name'])) + '\\nعملة محفظة Hoot Pay: <b>' + esc(get_user_currency(uid) or 'غير متاحة') + '</b>\\n\\nتقدر تستخدم Hoot Pay دلوقتي، ومش هنطلب منك تأكيد الدولة مرة تانية.', bottom=True)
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
        handle_cb(uid, chat_id, msg_id, data, q.get("message", {}).get("chat", {}).get("type", "")); return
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

def boompay_admin_order_actions(order):
    """Return safe admin actions for a pending provider order."""
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state in ("submitting", "uncertain"):
        return False, False
    if state == "accepted":
        if status == "COMPLETED":
            return True, False
        if status in ("FAILED", "CANCELLED"):
            return False, True
        return False, False
    return True, True


def boompay_admin_order_status_label(order):
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state == "submitting":
        return "جاري الإرسال للمزود"
    if state == "uncertain":
        return "نتيجة الإرسال غير مؤكدة — مراجعة مطلوبة"
    if state == "blocked":
        return "متوقف قبل الإرسال"
    if state == "accepted":
        if status == "AWAITING_ACTIVATION_INFO":
            return "يحتاج بيانات تفعيل"
        if status == "SUPPORT_REQUIRED":
            return "يتطلب مراجعة دعم المزود"
        if status == "COMPLETED":
            return "اكتمل لدى المزود"
        if status in ("FAILED", "CANCELLED"):
            return "فشل لدى المزود — استرداد آمن متاح"
        return "حالة المزود: " + (status or "مقبول")
    return "بانتظار التنفيذ اليدوي"


def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw"); po=get_list("hootpay:pending_orders"); bp=get_boompay_pending()
    account_disputes=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="disputed"]
    held_accounts=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="held"]
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\n🚨 بلاغات الحسابات: {len(account_disputes)}\n🛍 طلبات BoomPay معلقة: {len(bp)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":"💰 أرباح المنصة","callback_data":"admin_profit"}],
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":f"🚨 بلاغات الحسابات ({len(account_disputes)})","callback_data":"admin_account_disputes"}],
        [{"text":f"🔐 حسابات تحت الضمان ({len(held_accounts)})","callback_data":"admin_account_escrows"}],
        [{"text":"📂 إدارة الأقسام","callback_data":"admin_cats"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":f"💸 عمولة السوق: {get_marketplace_commission_rate():g}%","callback_data":"admin_commission"}],
        [{"text":"💳 الحد الأدنى للشحن","callback_data":"admin_topup_limits"}],
        [{"text":f"🌍 البيع: {'لجميع الدول' if get_marketplace_selling_scope() == 'all' else 'للمصريين فقط'} — تغيير","callback_data":"admin_sell_scope_toggle"}],
        [{"text":f"🏧 نطاق السحب: {'جميع المستخدمين' if get_withdrawal_scope() == 'all' else 'المصريون فقط'} — تغيير","callback_data":"admin_withdraw_scope_toggle"}],
        [{"text":"👤 إدارة حسابات المستخدمين","callback_data":"admin_account_manage"}],
        [{"text":"🗂 تصنيف منتجات المتجر","callback_data":"admin_boompay_categories"}],
        [{"text":"🔐 إعدادات مزود BoomPay","callback_data":"admin_boompay"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
        [{"text":"🔔 إرسال إشعار لمستخدم","callback_data":"admin_notify_user"}],
        [{"text":"🗑 مسح كل المنتجات","callback_data":"admin_wipe"}],
    ])

def handle_cb(uid, chat_id, msg_id, data, chat_type=""):
    admin_prefixes = ("admin_","adisp_release:","adisp_refund:","adisp_view:","aescrow_view:","aescrow_retry:","account_edit:","account_delete_confirm:","account_delete:","bp_admin_","bp_admin_done:","bp_admin_no:","cat_view:","cat_toggle:","cat_del:","cat_rename:","cat_emoji:","cat_add_new","ao_ok:","ao_no:","mcat:","mprod:","mdel:","medit_","as_ok:","as_no:","at_ok:","at_no:","aw_ok:","aw_no:","del:")
    if data.startswith(admin_prefixes) and not is_admin(uid):
        edit(chat_id, msg_id, "❌ انت مش أدمن.")
        return
    if data=="admin_notify_cancel":
        clear_state(uid)
        edit(chat_id, msg_id, "تم إلغاء إرسال الإشعار.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_notify_user":
        if chat_type != "private" or str(chat_id) != str(uid):
            edit(chat_id, msg_id, "🔒 إرسال الإشعارات متاح للأدمن في المحادثة الخاصة مع البوت فقط.")
            return
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يبدأ إرسال أي إشعار.")
            return
        save_state(uid, {"step": "admin_notify_user_id"})
        edit(chat_id, msg_id, "🔔 <b>إرسال إشعار لمستخدم</b>\\n\\nابعت ID المستخدم المستهدف. تقدر تجيبه من «حسابي» عند المستخدم.",
             [[{"text":"❌ إلغاء","callback_data":"admin_notify_cancel"}]])
    elif data=="notifications_list" or data.startswith("notifications_page:"):
        if chat_type != "private":
            edit(chat_id, msg_id, "🔒 صندوق الإشعارات متاح في المحادثة الخاصة فقط.")
            return
        page = data.split(":", 1)[1] if ":" in data else 0
        show_user_notifications(chat_id, uid, page, msg_id)
    elif data.startswith("notification_view:"):
        if chat_type != "private":
            edit(chat_id, msg_id, "🔒 الإشعارات متاحة في المحادثة الخاصة فقط.")
            return
        parts = data.split(":")
        notification_id = parts[1] if len(parts) > 1 else ""
        page = parts[2] if len(parts) > 2 else 0
        show_user_notification(chat_id, uid, notification_id, page, msg_id)
    elif data=="notifications_close":
        edit(chat_id, msg_id, "🏠 استخدم القائمة بالأسفل.")
    elif data=="admin_profit":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة؛ لا يمكن حساب الأرباح بأمان.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        report = get_platform_profit_report()
        body = (
            "💰 <b>أرباح منصة Hoot Pay</b>\\n\\n"
            "<b>صافي الربح المسجل:</b>\\n"
            f"🇪🇬 {format_currency_amount(report['totals']['EGP'], 'EGP')}\\n"
            f"🌍 {format_currency_amount(report['totals']['USD'], 'USD')}\\n\\n"
            "<b>تفصيل مصادر الربح:</b>\\n"
            f"• عمولات سوق المستخدمين والحسابات: {format_currency_amount(report['commissions']['EGP'], 'EGP')} + {format_currency_amount(report['commissions']['USD'], 'USD')}\\n"
            f"• عمولة منتجات المنصة بنفس نسبة البائعين: {format_currency_amount(report['platform_product_commissions']['EGP'], 'EGP')} + {format_currency_amount(report['platform_product_commissions']['USD'], 'USD')}\\n"
            f"• هامش طلبات BoomPay المكتملة: {format_currency_amount(report['boompay']['EGP'], 'EGP')} + {format_currency_amount(report['boompay']['USD'], 'USD')}\\n"
            f"• طلبات BoomPay المحسوبة: {report['boompay_orders']}\\n\\n"
            "<b>مبيعات منتجات المتجر:</b>\\n"
            f"• إجمالي المبيعات المسجل: {format_currency_amount(report['product_sales']['EGP'], 'EGP')} + {format_currency_amount(report['product_sales']['USD'], 'USD')}\\n"
            "عمولة منتجات المنصة تُحسب بنفس نسبة عمولة البائعين وقت إتمام الطلب، وتُضاف لصافي الربح؛ إجمالي المبيعات معروض منفصلًا.\\n"
            "إيداعات العملاء وأرصدتهم المحجوزة والسحوبات ليست أرباحًا للمنصة.\\n"
            + (f"\\n⚠️ توجد {report['unclassified_boompay_orders']} طلبات BoomPay مكتملة قديمة تعذر حساب هامشها لغياب بيانات تكلفة أو سعر صرف كافٍ." if report['unclassified_boompay_orders'] else "")
        )
        edit(chat_id, msg_id, body, [[{"text":"🔄 تحديث الأرباح","callback_data":"admin_profit"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_wipe":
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
        if not redis or REDIS_DOWN:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة."); return
        orders=get_boompay_pending()
        if not orders:
            edit(chat_id,msg_id,"📦 لا توجد طلبات BoomPay معلقة.",[[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]]); return
        kb=[]
        status_lines=[]
        for order in orders[:20]:
            oid = str(order.get("oid", ""))
            name = str(order.get("name", "منتج"))[:55]
            status_lines.append(
                f"• <code>{esc(oid)}</code> — {esc(name)}: "
                + esc(boompay_admin_order_status_label(order))
            )
            can_complete, can_reject = boompay_admin_order_actions(order)
            label=f"{name} — {format_currency_amount(order.get('price',0),order.get('price_currency','EGP'))} — {order.get('uid','')}"
            if can_complete:
                kb.append([{"text":"✅ تسجيل التسليم: "+label[:35],"callback_data":"bp_admin_done:"+oid}])
            if can_reject:
                kb.append([{"text":"❌ رفض واسترجاع: "+oid,"callback_data":"bp_admin_no:"+oid}])
        kb.append([{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}])
        body = (
            "📦 <b>طلبات BoomPay المعلقة</b>\n\n"
            + "\n".join(status_lines)
            + "\n\nالتسليم اليدوي متاح للطلبات غير المرسلة فقط، أو لتسجيل بيانات التسليم بعد تأكيد اكتمال الطلب لدى المزود. "
              "لا ترفض أو تسترد طلبًا أرسله المزود أو كانت نتيجة إرساله غير مؤكدة."
        )
        edit(chat_id,msg_id,body,kb)
    elif data.startswith("bp_admin_done:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة بيانات التسليم متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status != "COMPLETED"
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن تسجيل التسليم يدويًا قبل تأكيد أن BoomPay أكمل الطلب. راجع حالة الطلب لدى المزود أولًا.")
            return
        save_state(uid,{"step":"boompay_fulfill","oid":oid})
        customer_data=decrypt_boompay_customer_data(order)
        if order.get("customer_data_enc") and customer_data is None:
            edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات العميل. لا تكمل تنفيذ الطلب؛ راجع BOOMPAY_ENCRYPTION_SECRET وإعدادات التشفير أولًا.")
            return
        if isinstance(customer_data,dict):
            customer_lines="\\n".join("• "+esc(k)+": "+esc(v) for k,v in customer_data.items())
        elif isinstance(customer_data,str):
            customer_lines=esc(customer_data)
        else:
            customer_lines=""
        provider_ref_hint = ""
        if submission_state == "accepted":
            provider_ref_hint = (
                "\\n\\nمرجع BoomPay المؤكد: <code>"
                + esc(order.get("provider_order_code") or "")
                + "</code>\\nلازم تستخدم نفس المرجع حرفيًا."
            )
        edit(chat_id,msg_id,"📋 <b>بيانات العميل للطلب</b>\\n"+(customer_lines or "لا توجد بيانات إضافية.")+provider_ref_hint+"\\n\\nابعت: مرجع الطلب عند المزود ثم | ثم بيانات التسليم للعميل.\\nمثال: BP-123 | كود التفعيل")
    elif data.startswith("bp_admin_no:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة طلبات BoomPay متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status not in ("FAILED", "CANCELLED")
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض/استرداد الطلب إلا بعد تأكيد BoomPay لحالة FAILED أو CANCELLED. راجع حالة الطلب لدى المزود أولًا.")
            return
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
             boompay_store_keyboard(snapshot, page, category, uid))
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
             boompay_store_keyboard(snapshot, 0, category, uid))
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
             boompay_store_keyboard(snapshot, page, viewer_uid=uid))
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
            f"💵 السعر: <b>{esc(boompay_display_price(item, uid))}</b>",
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
            ("instructions", "📌 تعليمات الحصول على 2FA OTP"),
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
            "⚡ عند تأكيد الشراء يتم خصم الرصيد ويبدأ تجهيز طلبك مباشرة.",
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
        try:
            required_fields=customer_input_fields(item)
        except ValueError:
            edit(chat_id,msg_id,"⚠️ بيانات المنتج غير مكتملة أو غير متوافقة. لم يتم حجز أي مبلغ."); return
        if required_fields:
            save_state(uid,{"step":"boompay_customer_data","product_index":index,"catalog_version":version,"fields":required_fields,"values":{},"field_index":0})
            edit(chat_id,msg_id,f"📝 المنتج يحتاج بيانات قبل تأكيد الحجز.\\nاكتب قيمة: <b>{esc(required_fields[0])}</b>\\nلن يتم خصم أي مبلغ إلا بعد استكمال البيانات.")
            return
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version)
        if error:
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","currency":"⚠️ عملة المحفظة غير مؤكدة. لم يتم الخصم.","fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.", "scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            edit(chat_id,msg_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        edit(chat_id,msg_id,f"✅ تم استلام طلبك وحجز {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}.\n\n🛍 {esc(order['name'])}\n🆔 رقم الطلب: <code>{esc(order['oid'])}</code>\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.\nالطلب في انتظار مراجعة الإدارة وتنفيذه.")
        send(ADMIN_ID,f"📦 <b>طلب BoomPay يدوي جديد</b>\nالمنتج: {esc(order['name'])}\nسعر العميل: {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}\nالعميل: {esc(uid)}\nرقم الطلب: <code>{esc(order['oid'])}</code>\nتكلفة المزود: ${esc(order['provider_usd'])}\nمرجع سعر المزود: {esc(order['fx_rate'])} بتاريخ {esc(order['fx_date'])}\nمرجع تحويل محفظة العميل: {esc(order.get('wallet_fx_rate',1))} بتاريخ {esc(order.get('wallet_fx_date',''))}")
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
    elif data=="admin_topup_limits":
        egp_min = get_minimum_topup("EGP")
        usd_min = get_minimum_topup("USD")
        edit(chat_id, msg_id,
             "💳 <b>الحد الأدنى للشحن</b>\\n\\n"
             f"🇪🇬 المصريون: <b>{format_currency_amount(egp_min, 'EGP')}</b>\\n"
             f"🌍 غير المصريين: <b>{format_currency_amount(usd_min, 'USD')}</b>\\n\\n"
             "ملحوظة: وسائل الشحن المتاحة حاليًا بالجنيه المصري فقط؛ حد الدولار محفوظ وجاهز لتطبيقه عند إضافة وسيلة شحن بالدولار.\\n\\n"
             "اختر العملة التي تريد تغيير حدها الأدنى:",
             [[{"text":"✏ تغيير حد المصريين (EGP)","callback_data":"admin_topup_min_egp"}],
              [{"text":"✏ تغيير حد غير المصريين (USD)","callback_data":"admin_topup_min_usd"}],
              [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data in ("admin_topup_min_egp", "admin_topup_min_usd"):
        currency = "EGP" if data.endswith("_egp") else "USD"
        save_state(uid, {"step": "admin_min_topup", "currency": currency})
        edit(chat_id, msg_id,
             f"ابعت الحد الأدنى الجديد للشحن بعملة {currency}.\\n"
             f"الحد الحالي: {format_currency_amount(get_minimum_topup(currency), currency)}\\n"
             "لازم يكون رقم أكبر من صفر، ويمكنك استخدام الكسور.",
             [[{"text":"⬅ إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}]])
    elif data=="admin_commission":
        rate=get_marketplace_commission_rate()
        total_egp=get_marketplace_commission_total("EGP")
        total_usd=get_marketplace_commission_total("USD")
        save_state(uid, {"step":"market_commission"})
        edit(chat_id, msg_id, f"💸 <b>إعداد عمولة سوق المستخدمين</b>\n\nالنسبة الحالية: <b>{rate:g}%</b>\nإجمالي العمولات المسجلة: <b>{format_currency_amount(total_egp,'EGP')} + {format_currency_amount(total_usd,'USD')}</b>\n\nابعت النسبة الجديدة من 0 إلى 100.\nمثال: 10 أو 7.5", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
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
    elif data=="admin_account_escrows":
        held=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not held:
            edit(chat_id,msg_id,"لا توجد حسابات تحت الضمان حاليًا.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in held:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🔐 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"aescrow_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🔐 <b>حسابات تحت ضمان 24 ساعة: {len(held)}</b>",kb)
    elif data.startswith("aescrow_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="held"),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد تحت الضمان."); return
        remaining=max(0,int(order.get("escrow_until") or 0)-int(time.time()))
        details=(f"🔐 <b>حساب تحت الضمان</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ المحجوز: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nالمتبقي: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة")
        edit(chat_id,msg_id,details,[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}],[{"text":"⬅ حسابات تحت الضمان","callback_data":"admin_account_escrows"}]])
    elif data=="admin_account_disputes":
        disputes=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="disputed"]
        if not disputes:
            edit(chat_id,msg_id,"✅ لا توجد بلاغات حسابات معلقة.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in disputes:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🚨 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"adisp_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🚨 <b>بلاغات الحسابات المعلقة: {len(disputes)}</b>\nاختر بلاغًا لمراجعته:",kb)
    elif data.startswith("adisp_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="disputed"),None)
        if not order:
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        details=(f"🚨 <b>بلاغ حساب</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nوقت البلاغ: {esc(order.get('dispute_at','غير متاح'))}")
        edit(chat_id,msg_id,details,[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}],[{"text":"⬅ البلاغات","callback_data":"admin_account_disputes"}]])
    elif data=="admin_orders":
        lst=get_list("hootpay:pending_orders")
        regular_orders=[x for x in lst if not x.get("account_sale")]
        held_accounts=[x for x in lst if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not regular_orders:
            edit(chat_id,msg_id,f"📦 لا توجد طلبات متجر عادية معلقة.\nحسابات تحت ضمان 24 ساعة: {len(held_accounts)}.\nالبلاغات تُراجع من زر بلاغات الحسابات.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for i,x in enumerate(regular_orders):
            kb.append([{"text":f"✅ تأكيد - {esc(x['name'])[:20]} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}","callback_data":f"ao_ok:{x.get('oid', i)}"}])
            kb.append([{"text":f"❌ رفض - ID: {esc(x['uid'])}","callback_data":f"ao_no:{x.get('oid', i)}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"📦 <b>طلبات المتجر العادية المعلقة: {len(regular_orders)}</b>\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\nحسابات المستخدمين لا تُسوّى من هذه الشاشة.",kb)
        for i,x in enumerate(regular_orders):
            send(ADMIN_ID,f"📦 <b>طلب شراء #{i}</b>\n\n🛒 <b>المنتج:</b> {esc(x['name'])}\n💰 <b>المبلغ على المشتري:</b> {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\n💵 <b>سعر البائع:</b> {esc(format_currency_amount(x.get('seller_gross',x['price']),x.get('seller_currency','EGP')))}\n🆔 <b>ID العميل:</b> {esc(x['uid'])}\n📦 <b>ID المنتج:</b> {esc(x['pid'])}")
    elif data.startswith("ao_ok:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⏳ حسابات المستخدمين لا تُسوّى يدويًا قبل انتهاء ضمان الـ24 ساعة. استخدم مراجعة البلاغات عند وجود مشكلة."); return
        if x.get("seller"):
            settled=settle_marketplace_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم تتم التسوية المالية. تأكد من اتصال Upstash Redis، ولم يتم اعتماد البيع. راجع حالة الطلب قبل المحاولة مرة أخرى."); return
            gross=round(float(x.get("seller_gross",x["price"])),2)
            currency=str(x.get("seller_currency") or "EGP")
            rate=float(x.get("commission_rate", 10))
            fee=round(gross*rate/100,2)
            seller_net=round(gross-fee,2)
            send(str(x["seller"]), f"💰 تم بيع حسابك: {esc(x['name'])}\nسعر البيع: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك: {esc(format_currency_amount(seller_net,currency))}")
        else:
            settled=settle_regular_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم يتم تأكيد الطلب. تعذر تحديث الرصيد والطلب بأمان؛ لم يتم اعتماد أي تغيير."); return
        buyer_currency=str(x.get("buyer_currency") or "EGP")
        send(str(x["uid"]), f"✅ <b>تم اكتمال طلبك!</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],buyer_currency))} اتخصمت من رصيدك\n\nللاستلام تواصل مع الدعم: {SUPPORT}")
        edit(chat_id, msg_id, f"✅ تم تأكيد الطلب وخصم {esc(format_currency_amount(x['price'],buyer_currency))} من العميل {esc(x['uid'])}.")
    elif data.startswith("ao_no:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض حساب تم تسليمه تلقائيًا من شاشة الطلبات العادية. استخدم مراجعة بلاغات الحسابات."); return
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
        send(str(x["uid"]), f"❌ <b>تم رفض طلبك</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} رجعت لرصيدك\n\nتواصل مع الدعم لمعرفة السبب: {SUPPORT}")
        edit(chat_id, msg_id, f"❌ تم رفض الطلب ورجعت الفلوس للعميل {esc(x['uid'])}.")
    elif data.startswith("acc_report:"):
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 الإبلاغ عن مشكلة متاح من المحادثة الخاصة فقط."); return
        order_id=data.split(":",1)[1]
        result=report_marketplace_account_issue(uid,order_id)
        if result==1:
            order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),{})
            send(ADMIN_ID,f"🚨 <b>بلاغ على حساب مباع</b>\nالحساب: {esc(order.get('name'))}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالطلب: <code>{esc(order_id)}</code>\nتم إيقاف التسوية التلقائية لحين مراجعة البلاغ.",[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}]])
            edit(chat_id,msg_id,"🚨 تم تسجيل بلاغك وإيقاف صرف مستحقات البائع. الإدارة ستراجع المشكلة وتتواصل معك.")
        elif result==2: edit(chat_id,msg_id,"تم تسجيل بلاغك بالفعل، ومستحقات البائع ما زالت موقوفة لحين المراجعة.")
        elif result==-5: edit(chat_id,msg_id,"انتهت مدة الضمان؛ تواصل مع الدعم إذا ظهرت مشكلة.")
        else: edit(chat_id,msg_id,"تعذر تسجيل البلاغ. تأكد أن الطلب يخصك وأنه ما زال داخل مدة الضمان.")
    elif data.startswith("aescrow_retry:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="held":
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد في حالة ضمان."); return
        remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
        scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
        if scheduled=="accepted": edit(chat_id,msg_id,"✅ تمت إعادة جدولة تحرير مستحقات الحساب بعد انتهاء مدة الضمان.")
        else: edit(chat_id,msg_id,"⚠️ لم نتأكد من جدولة QStash. الأموال ما زالت محجوزة ولم يتم صرفها.")
    elif data.startswith("adisp_release:") or data.startswith("adisp_refund:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="disputed":
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        if data.startswith("adisp_release:"):
            resolved=resolve_marketplace_account_dispute(order_id)
            if resolved!=1:
                edit(chat_id,msg_id,"⚠️ تعذر إغلاق البلاغ بأمان. الأموال ما زالت محجوزة."); return
            remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
            scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
            send(str(order["uid"]),"✅ راجعت الإدارة بلاغك وأغلقت البلاغ. يستمر ضمان الحساب حتى اكتمال 24 ساعة من وقت الشراء.")
            send(str(order["seller"]),"✅ تمت مراجعة بلاغ المشتري وإغلاقه. مستحقاتك ستُحرر بعد اكتمال مدة الضمان الأصلية البالغة 24 ساعة.")
            if scheduled=="accepted":
                edit(chat_id,msg_id,"✅ تم إغلاق البلاغ. سيظل المبلغ محجوزًا حتى نهاية الـ24 ساعة الأصلية.")
            else:
                edit(chat_id,msg_id,"⚠️ تم إغلاق البلاغ لكن لم نتأكد من إعادة جدولة QStash. المبلغ ما زال محجوزًا؛ استخدم زر إعادة الجدولة من حسابات تحت الضمان.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}]])
        else:
            settled=settle_marketplace_order_atomic(order,"rejected",True)
            if settled==2: edit(chat_id,msg_id,"الطلب اتعالج بالفعل."); return
            if settled!=1: edit(chat_id,msg_id,"⚠️ تعذرت إعادة المبلغ بأمان. لم تتغير الأرصدة؛ حاول بعد التأكد من قاعدة البيانات."); return
            send(str(order["uid"]),f"↩️ قررت الإدارة رد مبلغ الحساب {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))} إلى رصيدك.")
            send(str(order["seller"]),"⚠️ قررت الإدارة إلغاء البيع ورد المبلغ للمشتري. الحساب لن يعود تلقائيًا للمخزون لأن بياناته تم تسليمها.")
            edit(chat_id,msg_id,"↩️ تم رد المبلغ للمشتري دون إعادة الحساب للمخزون.")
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
            kb.append([{"text":f"{p['emoji']} {esc(p['name'])} - {esc(format_currency_amount(p['price'],p.get('price_currency','EGP')))} | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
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
    elif data=="admin_account_manage":
        save_state(uid, {"step":"account_manage_lookup"}); edit(chat_id, msg_id, "👤 ابعت كود الحساب اللي عايز تعدّل وصفه أو تحذفه. مثال: ACC-ABC123")
    elif data.startswith("account_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو لم يعد متاحًا."); return
        save_state(uid,{"step":"account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 الوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("account_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف الحساب <code>{esc(code)}</code>؟",[[{"text":"نعم، احذف الحساب","callback_data":f"account_delete:{pid}"}],[{"text":"إلغاء","callback_data":"admin_account_manage"}]])
    elif data.startswith("account_delete:"):
        pid=data.split(":",1)[1]
        removed=delete_products_atomic("id",pid)
        if removed is None: edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed < 0: edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلق عليه. عالج الطلب أولًا."); return
        if removed == 0: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب.",[[{"text":"إدارة حساب آخر","callback_data":"admin_account_manage"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_sell_scope_toggle":
        current = get_marketplace_selling_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_marketplace_selling_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد البيع في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع الدول'
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق البيع إلى: <b>{label}</b>.\n\nنطاق السحب مستقل ويمكن تغييره من لوحة الأدمن. الشراء متاح للجميع.", [[{"text":"🔄 تغيير نطاق البيع مرة أخرى","callback_data":"admin_sell_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_withdraw_scope_toggle":
        current = get_withdrawal_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_withdrawal_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد السحب في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع المستخدمين'
        extra = "وسائل السحب الحالية (فودافون كاش واتصالات كاش) ما زالت بالجنيه المصري فقط؛ المحافظ الدولارية لن تتمكن من إرسال طلب سحب حتى إضافة وسيلة دولارية." if target == 'all' else "لن يظهر زر السحب إلا للمصريين أصحاب الدولة المؤكدة."
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق السحب إلى: <b>{label}</b>.\n\n{extra}\n\nسيتم تحديث قائمة المستخدم عند عرضها له من جديد.", [[{"text":"🔄 تغيير نطاق السحب مرة أخرى","callback_data":"admin_withdraw_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_back": admin_panel(chat_id)
    elif data=="menu_my_products":
        products=get_seller_account_products(uid)
        if not products:
            edit(chat_id,msg_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن.",[[{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}]]); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}])
        edit(chat_id,msg_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard)
    elif data.startswith("myacc_prod:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك أو لم يعد متاحًا.",[[{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}]]); return
        edit(chat_id,msg_id,account_product_card(product,uid),[
            [{"text":"✏️ تعديل الوصف","callback_data":f"myacc_edit:{pid}"}],
            [{"text":"🗑 حذف الحساب نهائيًا","callback_data":f"myacc_delete_confirm:{pid}"}],
            [{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}],
        ])
    elif data.startswith("myacc_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك تعديل هذا الحساب أو أنه لم يعد متاحًا."); return
        save_state(uid,{"step":"my_account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 <b>تعديل وصف الحساب</b>\\nالكود: <code>{esc(product.get('account_code') or ('ACC-'+str(pid)[-10:].upper()))}</code>\\nالوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("myacc_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك حذف هذا الحساب أو أنه لم يعد متاحًا."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف حسابك <code>{esc(code)}</code> نهائيًا من السوق؟",[
            [{"text":"نعم، احذف الحساب","callback_data":f"myacc_delete:{pid}"}],
            [{"text":"إلغاء","callback_data":f"myacc_prod:{pid}"}],
        ])
    elif data.startswith("myacc_delete:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك."); return
        removed=delete_products_atomic("id",pid,owner_uid=uid)
        if removed is None:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed == -2:
            edit(chat_id,msg_id,"❌ لا يمكنك حذف حساب لا تملكه."); return
        if removed < 0:
            edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلّق عليه. لم يتم حذف أي شيء."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب نهائيًا من السوق." if removed else "الحساب غير موجود أو تم حذفه بالفعل.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]])
    elif data=="menu_accounts":
        kb = accounts_categories_kb()
        if len(kb) == 1:
            edit(chat_id, msg_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        edit(chat_id, msg_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb)
    elif data.startswith("acc_cat:"):
        category = data.split(":", 1)[1]
        products = get_account_products(category)
        if not products:
            edit(chat_id, msg_id, "لا توجد حسابات متاحة في هذا القسم حاليًا.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        keyboard = []
        for product in products:
            keyboard.append([{"text": f"👤 {category} — {product_price_label(product, uid)}", "callback_data": f"acc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}])
        edit(chat_id, msg_id, f"👤 <b>حسابات {esc(category)}</b>\\nاختر حسابًا لعرض وصفه وسعره:", keyboard)
    elif data.startswith("acc_prod:"):
        pid = data.split(":", 1)[1]
        product = next((p for p in get_account_products() if str(p.get("id")) == pid), None)
        if not product:
            edit(chat_id, msg_id, "الحساب غير متاح أو تم بيعه.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        edit(chat_id, msg_id, account_product_card(product, uid), [
            [{"text":"🛒 شراء الحساب","callback_data":f"buy:{pid}"}],
            [{"text":"⬅ رجوع للقسم","callback_data":f"acc_cat:{product['cat']}"}],
        ])
    elif data=="menu_home":
        edit(chat_id, msg_id, "🏠 <b>القائمة الرئيسية</b>\\nاستخدم الأزرار بالأسفل لاختيار الخدمة.")
    elif data=="menu_shop":
        kb=cats_kb()
        if not kb: edit(chat_id, msg_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        edit(chat_id, msg_id, "🛍 <b>دليل المتجر</b>\nاختر القسم المناسب لك:", kb)
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {esc(p['name'])} - {esc(product_price_label(p, uid))}","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {esc(cat)}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p, viewer_uid=uid), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ الشراء متوقف مؤقتًا لحماية الأرصدة. قاعدة البيانات غير متاحة، حاول لاحقًا."); return
        pid=data[4:]
        selected_product=next((p for p in get_products() if str(p.get("id"))==str(pid)),None)
        if selected_product and selected_product.get("seller") and (selected_product.get("seller_platform") or selected_product.get("account_credentials_enc")) and chat_type!="private":
            edit(chat_id,msg_id,"🔒 شراء الحسابات واستلام بيانات الدخول متاحان في المحادثة الخاصة مع البوت فقط."); return
        order, error=purchase_product_atomic(uid, pid, uuid.uuid4().hex[:16])
        if error:
            messages={
                "account_credentials":"⚠️ بيانات تسليم الحساب أو إعداد التشفير غير مكتملة. لم يتم خصم أي مبلغ.",
                "escrow_not_configured":"⚠️ نظام ضمان وتسوية الـ24 ساعة غير جاهز حاليًا. لم يتم خصم أي مبلغ؛ حاول لاحقًا.",
                "balance":"❌ رصيدك مش كافي لإتمام الشراء.",
                "stock":"🔴 المنتج خلص.",
                "product":"المنتج مش موجود.",
                "self":"❌ مينفعش تشتري الحساب اللي انت عارضه للبيع.",
                "price":"⚠️ سعر المنتج غير صالح. تواصل مع الدعم.",
                "currency":"⚠️ عملة المحفظة أو المنتج غير متوافقة. لم يتم الخصم.",
                "product_changed":"⚠️ بيانات المنتج تغيرت أثناء الشراء. لم يتم الخصم؛ افتح المنتج مرة أخرى.",
                "fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.",
                "database":"⚠️ تعذر إتمام الشراء بأمان بسبب مشكلة في قاعدة البيانات. لم يتم تنفيذ العملية."
            }
            edit(chat_id, msg_id, messages.get(error, "⚠️ تعذر إتمام الشراء. حاول مرة أخرى."))
            return
        if order.get("account_sale"):
            scheduled=publish_marketplace_account_escrow_release(order["oid"],86400)
            if scheduled=="rejected":
                rollback=settle_marketplace_order_atomic(order,"rejected",True)
                if rollback==1:
                    edit(chat_id,msg_id,"⚠️ تعذر جدولة ضمان الـ24 ساعة. تم إلغاء الشراء وإرجاع المبلغ بالكامل؛ لم يتم تسليم الحساب.")
                    return
                send(ADMIN_ID,f"🚨 تعذر جدولة ضمان الحساب {esc(order.get('oid'))} وفشل الإلغاء الآمن. راجع الطلب فورًا.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            elif scheduled=="uncertain":
                send(ADMIN_ID,f"⚠️ نتيجة جدولة ضمان الحساب {esc(order.get('oid'))} غير مؤكدة. اضغط لإعادة الجدولة الآمنة أو تحقق من QStash.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            edit(chat_id,msg_id,"✅ <b>تم شراء الحساب وحجز المبلغ في الضمان لمدة 24 ساعة.</b>\n\nبيانات الحساب أصبحت متاحة في «📋 طلباتي». يمكنك الإبلاغ عن مشكلة خلال مدة الضمان.")
            send(str(order["seller"]),f"💰 تم بيع حسابك {esc(order['name'])}. مستحقاتك محجوزة لمدة 24 ساعة حتى انتهاء الضمان، والعمولة 10%.")
            send(ADMIN_ID,f"🔐 <b>بيع حساب بضمان 24 ساعة</b>\nالحساب: {esc(order['name'])}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالمبلغ: {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))}\nينتهي الضمان: {esc(time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(order['escrow_until'])))}\nالطلب: <code>{esc(order['oid'])}</code>")
        else:
            edit(chat_id, msg_id, f"⏳ <b>تم استلام طلبك وهو في انتظار تأكيد الأدمن</b>\\n\\n🛒 {esc(order['name'])}\\n💰 {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n🔒 اتحجزت من رصيدك ومش هتقدر تستخدمها لحد ما يتأكد الطلب او يترفض")
            send(ADMIN_ID, f"📦 <b>طلب شراء جديد</b>\\n\\n🛒 {esc(order['name'])}\\n💰 المشتري: {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n💵 البائع: {esc(format_currency_amount(order.get('seller_gross',order['price']), order.get('seller_currency','EGP')))}\\n🆔 ID العميل: {esc(uid)}\\n📦 ID المنتج: {esc(pid)}")
    elif data=="menu_topup":
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "🌍 شحن المحافظ بالدولار غير متاح حاليًا؛ لم يتم عرض وسائل شحن مصرية على حسابك."); return
        edit(chat_id, msg_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "⚠️ وسائل الشحن دي متاحة لمحافظ الجنيه المصري فقط."); return
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; num=VOD_NUMBER if data=="topup_vod" else ETS_NUMBER; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"حول على الرقم ده:\n{num}\n\nاكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            edit(chat_id, msg_id, scope_message); return
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            edit(chat_id,msg_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>\nاكتب اسم المنصة عشان الحساب ينزل في قسمها الصحيح.\nمثال: Facebook أو Instagram أو Gmail أو TikTok.")
    elif data=="menu_withdraw":
        if not can_access_withdrawal(uid): edit(chat_id, msg_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": edit(chat_id, msg_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 <b>اكتب مبلغ السحب بالجنيه:</b>\n\nالحد الأدنى للسحب 100 جنيه، ومبلغ السحب يكون بمضاعفات 100 فقط: 100 أو 200 أو 300 أو 400 وهكذا. لو رصيدك 150 جنيه تقدر تسحب 100 فقط ويتبقى 50 في رصيدك.")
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
            kb.append([{"text":f"✅ قبول {esc(item.get('platform',''))} - {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}","callback_data":f"as_ok:{oid}"},{"text":"❌ رفض","callback_data":f"as_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
        for item in lst:
            credentials=decrypt_account_credentials(item.get("credentials_enc")) or {}
            send(ADMIN_ID, f"📦 <b>طلب بيع {esc(item.get('oid',''))}</b>\n\n🖥 <b>المنصة:</b> {esc(item.get('platform',''))}\n👤 <b>اليوزر:</b> {esc(credentials.get('username','تعذر فك التشفير'))}\n🔑 <b>الباسورد:</b> {esc(credentials.get('password','غير متاح'))}\n📧 <b>الريكفري:</b> {esc(credentials.get('recovery','غير متاح'))}\n💰 <b>السعر:</b> {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}\n📝 <b>الوصف:</b> {esc(item.get('desc',''))}\n🆔 <b>من:</b> {esc(item.get('uid',''))}")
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
            if not _qstash_configuration_ready():
                edit(chat_id,msg_id,"⚠️ لا يمكن قبول الحساب قبل اكتمال إعداد QStash المسؤول عن تحرير مستحقات البائع بعد 24 ساعة. لم يتم نشر الحساب."); return
            cat=find_cat(pending.get("platform",""), include_hidden=True) or pending.get("platform","TikTok")
            product_id="u"+uuid.uuid4().hex[:12]
            credentials_enc=pending.get("credentials_enc")
            if not credentials_enc or decrypt_account_credentials(credentials_enc) is None:
                edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات الحساب. لم يتم قبول الحساب أو نشره."); return
            username_hash=str(pending.get("username_hash") or "")
            product={"id":product_id,"account_code":"ACC-"+uuid.uuid4().hex[:12].upper(),"name":f"{cat} - {pending.get('desc','حساب')[:25]}","cat":cat,"price":float(pending.get("price",100)),"price_currency":pending.get("price_currency") or "EGP","stock":1,"desc":pending.get("desc",""),"emoji":cat_emoji(cat),"seller":str(pending["uid"]),"seller_platform":pending.get("platform",""),"seller_username_hash":username_hash,"account_credentials_enc":credentials_enc}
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
    if not is_country_confirmed(uid): send_country_prompt(chat_id); return
    pending_state = get_state(uid)
    pending_step = pending_state.get("step")
    if pending_step in ("admin_notify_user_id", "admin_notify_message"):
        if text.strip().lower() in ("إلغاء", "الغاء", "/cancel"):
            clear_state(uid)
            send(chat_id, "تم إلغاء إرسال الإشعار.")
            return
        if not is_admin(uid) or chat_type != "private" or str(chat_id) != str(uid):
            clear_state(uid)
            send(chat_id, "❌ خطوة إرسال الإشعارات متاحة للأدمن في المحادثة الخاصة فقط.")
            return
        if not redis or REDIS_DOWN:
            clear_state(uid)
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم حفظ الإشعار.")
            return
        if pending_step == "admin_notify_user_id":
            target = text.strip()
            if not re.fullmatch(r"[1-9][0-9]{4,19}", target):
                send(chat_id, "❌ ID غير صالح. ابعت رقم Telegram ID صحيحًا.")
                return
            target_user = db_get(f"hootpay:user:{target}", None)
            if not isinstance(target_user, dict):
                clear_state(uid)
                send(chat_id, "❌ المستخدم غير موجود في Hoot Pay أو لم يؤكد حسابه بعد. لم يتم إرسال أي شيء.")
                return
            save_state(uid, {"step": "admin_notify_message", "target_uid": target})
            send(chat_id, f"✅ المستخدم: <code>{esc(target)}</code>\\n\\nاكتب نص الإشعار الذي تريد إرساله (حتى 700 حرف).",
                 [[{"text":"❌ إلغاء","callback_data":"admin_notify_cancel"}]])
            return
        target = str(pending_state.get("target_uid") or "")
        message = text.strip()
        if not target or not message or len(message) > 700:
            send(chat_id, "❌ نص الإشعار مطلوب وبحد أقصى 700 حرف. ابعت الرسالة مرة أخرى.")
            return
        if not isinstance(db_get(f"hootpay:user:{target}", None), dict):
            clear_state(uid)
            send(chat_id, "❌ لم يعد حساب المستخدم موجودًا. لم يتم إرسال الإشعار.")
            return
        if not add_user_notification(target, message, uid):
            send(chat_id, "⚠️ تعذر حفظ الإشعار في صندوق المستخدم. لم يتم الإرسال.")
            return
        clear_state(uid)
        delivered = send(target, "🔔 <b>رسالة من إدارة Hoot Pay</b>\\n\\n" + esc(message),
                         [[{"text": "🔔 فتح صندوق الإشعارات", "callback_data": "notifications_list"}]])
        status = "وتم إرسالها فورًا إلى تيليجرام." if delivered else "لكن تعذر إرسال تنبيه فوري إلى تيليجرام؛ ستظل محفوظة في صندوق الإشعارات."
        send(chat_id, f"✅ تم حفظ الإشعار للمستخدم <code>{esc(target)}</code> {status}",
             [[{"text": "🔔 إرسال إشعار آخر", "callback_data": "admin_notify_user"}],
              [{"text": "⬅ لوحة الأدمن", "callback_data": "admin_back"}]])
        return
    if text in ("🔔 إشعاراتي", "إشعاراتي", "/notifications"):
        if chat_type != "private":
            send(chat_id, "🔒 صندوق الإشعارات متاح في المحادثة الخاصة فقط.")
            return
        show_user_notifications(chat_id, uid)
        return
    if text in ("🏪 BoomPay","BoomPay","/boompay"):
        send(chat_id, "افتح 🏠 القائمة لاختيار القسم والمنتج."); return
    if text in ("📦 منتجاتي","منتجاتي"):
        products=get_seller_account_products(uid)
        if not products:
            send(chat_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن."); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        send(chat_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard); return
    if text in ("👤 الحسابات","الحسابات"):
        kb = accounts_categories_kb()
        if len(kb) == 1:
            send(chat_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        send(chat_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb); return
    if text in ("🏠 القائمة","القائمة"):
        kb=cats_kb()
        if not kb: send(chat_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", kb); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        if currency not in ("EGP", "USD"):
            send(chat_id, "⚠️ عملة محفظتك غير مؤكدة. تواصل مع الدعم قبل أي عملية مالية."); return
        send(chat_id, f"💰 <b>رصيدك</b> — العملة: <b>{currency}</b>\n\n🟣 شحن متاح: {format_currency_amount(u['topup'], currency)}\n🟢 أرباح متاحة: {format_currency_amount(u['earnings'], currency)}\n🔒 محجوز لطلبات معلقة: {format_currency_amount(u.get('held',0), currency)}\n\n🛒 المتاح للشراء = شحن + أرباح\n🏧 السحب: {('لجميع المستخدمين' if get_withdrawal_scope() == 'all' else 'للمصريين فقط')}. وسائل السحب الحالية بالجنيه المصري فقط."); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid)
        po=[x for x in get_list("hootpay:pending_orders") if str(x.get("uid"))==str(uid)]
        bp_pending=[x for x in get_boompay_pending() if str(x.get("uid"))==str(uid)]
        bp_history=[x for x in get_list(BOOMPAY_HISTORY_KEY) if str(x.get("uid"))==str(uid)]
        if chat_type!="private" and (any(x.get("account_sale") for x in po) or any(o.get("account_sale") for o in u.get("orders",[]))):
            send(chat_id,"🔒 بيانات الحسابات المشتراة لا تظهر إلا في المحادثة الخاصة مع البوت. افتح البوت بشكل خاص ثم اضغط «📋 طلباتي»."); return
        txt=""
        report_buttons=[]
        if po:
            for x in po:
                if x.get("account_sale"):
                    state=("بلاغ قيد المراجعة" if x.get("escrow_status")=="disputed" else ("انتهت مدة الضمان - جارٍ اعتماد البيع" if int(x.get("escrow_until") or 0)<=int(time.time()) else "ضمان 24 ساعة"))
                    txt+=f"🔐 <b>{esc(x.get('name'))}</b> — {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\nالحالة: {state}\nكود الحساب: <code>{esc(x.get('account_code',''))}</code>"
                    txt+=account_delivery_text(x)
                    if x.get("escrow_status")=="held" and int(x.get("escrow_until") or 0)>int(time.time()):
                        remaining=max(0,int(x["escrow_until"])-int(time.time()))
                        txt+=f"\n⏳ متبقي تقريبًا: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة\n"
                        report_buttons.append([{"text":"🚨 الإبلاغ عن مشكلة في الحساب","callback_data":f"acc_report:{x.get('oid')}"}])
                    txt+="\n\n"
                else:
                    txt+=f"- {esc(x['name'])} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} (معلق)\n"
            txt+="\n"
        if bp_pending: txt+="🛍 <b>طلباتك المعلقة:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} (تنفيذ يدوي — {esc(x.get('oid'))})" for x in bp_pending])+"\n\n"
        if u["orders"]:
            txt+="✅ <b>طلبات مكتملة:</b>\n"
            for o in u["orders"]:
                txt+=f"- {esc(o['name'])} - {esc(format_currency_amount(o['price'],o.get('currency',u.get('wallet_currency') or 'EGP')))}\n"
                if o.get("account_sale"):
                    txt+=f"كود الحساب: <code>{esc(o.get('account_code',''))}</code>{account_delivery_text(o)}\n"
        if bp_history:
            txt+="📚 <b>سجل BoomPay:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} — {'مكتمل' if x.get('status')=='completed' else 'مرفوض/مسترجع'}" for x in bp_history])+"\n"
            for completed in bp_history:
                if completed.get("status")=="completed":
                    delivery=decrypt_boompay_delivery(completed)
                    if delivery is None:
                        txt+=f"\n⚠️ <b>تعذر فك تشفير بيانات تسليم {esc(completed.get('name'))}.</b> البيانات لم تُعرض لحماية حسابك. تواصل مع الدعم لمراجعة إعدادات التشفير.\n"
                    elif delivery:
                        txt+=f"\n🔐 <b>بيانات تسليم {esc(completed.get('name'))}:</b>\n<code>{esc(delivery)}</code>\n"
                    else:
                        txt+=f"\n⚠️ لا توجد بيانات تسليم محفوظة للطلب {esc(completed.get('oid'))}. تواصل مع الدعم.\n"
        if not po and not bp_pending and not u["orders"] and not bp_history: txt="📦 مفيش طلبات."
        send(chat_id, txt, report_buttons if report_buttons else None); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        send(chat_id, f"👤 <b>حسابك</b>\n🆔 {esc(uid)}\n💱 العملة: <b>{currency}</b>\n🟣 شحن: {esc(format_currency_amount(u['topup'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🟢 أرباح: {esc(format_currency_amount(u['earnings'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🔒 محجوز: {esc(format_currency_amount(u.get('held',0), currency)) if currency in ('EGP','USD') else 'غير متاح'}"); return
    if text in ("💸 بيع","بيع"):
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            send(chat_id, scope_message); return
        if chat_type!="private":
            send(chat_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            send(chat_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
    if text in ("➕ شحن","شحن"):
        if get_user_currency(uid) != "EGP":
            send(chat_id, "🌍 وسائل الشحن بالدولار غير متاحة حاليًا. لن يتم عرض وسائل دفع مصرية لحسابك."); return
        send(chat_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"):
        if not can_access_withdrawal(uid): send(chat_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": send(chat_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if step in ("sell_username","sell_password","sell_recovery") and message_id:
        telegram_delete_message(chat_id,message_id)
    if step and step.startswith("sell_") and st.get("_seller_credentials_error"):
        clear_state(uid); send(chat_id,"⚠️ تعذر استعادة بيانات البيع المشفرة. ألغينا الخطوة لحماية بياناتك؛ ابدأ من جديد بعد التأكد من إعداد التشفير."); return
    if step and step.startswith("sell_") and chat_type!="private":
        clear_state(uid)
        if message_id: telegram_delete_message(chat_id,message_id)
        send(chat_id,"🔒 تم إلغاء إدخال الحساب لأن بيانات البيع لا تُرسل إلا في المحادثة الخاصة."); return
    if step and step.startswith("withdraw_") and (not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP"):
        clear_state(uid)
        send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا.")
        return
    if step and step.startswith("sell_") and not can_user_sell(uid):
        clear_state(uid)
        send(chat_id, "🇪🇬 البيع متاح للمصريين فقط حاليًا، أو تأكد من دولة حسابك.")
        return
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="boompay_customer_data":
        if chat_type != "private":
            clear_state(uid); send(chat_id,"⚠️ تم إلغاء إدخال البيانات لأن البيانات الشخصية لا تُرسل إلا في المحادثة الخاصة مع البوت."); return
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
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version,encrypted)
        if error:
            clear_state(uid)
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.","scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            send(chat_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        clear_state(uid)
        send(chat_id,"✅ تم استلام طلبك وحجز "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+".\\nالمنتج: "+esc(order["name"])+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.")
        send(ADMIN_ID,"📦 <b>طلب BoomPay يدوي جديد</b>\\nالمنتج: "+esc(order["name"])+"\\nسعر العميل: "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+"\\nالعميل: "+esc(uid)+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nتكلفة المزود: $"+esc(order["provider_usd"])+"\\nمرجع تحويل محفظة العميل: "+esc(order.get("wallet_fx_rate",1))+" بتاريخ "+esc(order.get("wallet_fx_date",""))+"\\nبيانات العميل محفوظة مشفرة.")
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
            result=settle_boompay_order_atomic(oid,"completed",reference,delivery,manual=True)
            if result==1:
                clear_state(uid)
                send(str(order["uid"]),f"✅ <b>تم تنفيذ طلبك</b>\\nالمنتج: {esc(order['name'])}\\nرقم الطلب: <code>{esc(oid)}</code>\\n\\nبيانات التسليم:\\n<code>{esc(delivery)}</code>")
                send(chat_id,f"✅ تم تسجيل التسليم للطلب {esc(oid)}.")
            elif result==2:
                clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
            elif result==-4:
                clear_state(uid); send(chat_id,"⚠️ تم إيقاف الإجراء اليدوي لأن حالة المزود لا تسمح بالتسوية المطلوبة. راجع حالة الطلب لدى BoomPay أولًا.")
            elif result==-5:
                send(chat_id,"⚠️ مرجع المزود لا يطابق المرجع المؤكد في الطلب. استخدم مرجع BoomPay المعروض حرفيًا ثم أعد إرسال بيانات التسليم.")
            else:
                send(chat_id,"⚠️ لم تتم التسوية. لم يتم اعتماد التسليم أو تحرير المبلغ؛ راجع اتصال Redis وحالة الطلب.")
            return
        reason=text.strip()[:300]
        if not reason:
            send(chat_id,"اكتب سبب الرفض."); return
        result=settle_boompay_order_atomic(oid,"rejected",reason,"",manual=True)
        if result==1:
            clear_state(uid)
            send(str(order["uid"]),f"❌ تعذر تنفيذ طلبك. تم إرجاع {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))} إلى رصيدك.\\nالسبب: {esc(reason)}")
            send(chat_id,f"✅ تم رفض الطلب وإرجاع المبلغ للعميل. رقم الطلب: {esc(oid)}")
        elif result==2:
            clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
        elif result==-4:
            clear_state(uid); send(chat_id,"⚠️ تم إيقاف الاسترداد اليدوي لأن المزود قد يكون استلم الطلب. راجع حالة الطلب لدى BoomPay أولًا.")
        else:
            send(chat_id,"⚠️ تعذر الرفض والاسترجاع بأمان. لم يتم اعتماد أي تغيير.")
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
            value=money_amount(text)
            if value is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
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
    if step=="my_account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        pid=str(st.get("pid",""))
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            clear_state(uid); send(chat_id,"❌ الحساب لم يعد ضمن منتجاتك. لم يتم تعديل أي شيء."); return
        result=update_seller_product_description_atomic(uid,pid,description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result == -4:
            clear_state(uid); send(chat_id,"❌ لا تملك صلاحية تعديل هذا الحساب."); return
        if result < 0:
            clear_state(uid); send(chat_id,"❌ تعذر تعديل الوصف. ربما تم حذف الحساب."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف حسابك بنجاح. كود الحساب لم يتغير.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]]); return
    if step=="account_manage_lookup":
        code=text.strip().upper()
        clear_state(uid)
        product=next((p for p in get_all_account_products() if str(p.get("account_code") or ("ACC-"+str(p.get("id",""))[-10:].upper())).upper()==code),None)
        if not product:
            send(chat_id,"❌ لم يتم العثور على حساب بهذا الكود."); return
        actual_code=product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper())
        send(chat_id,f"👤 <b>الحساب المطلوب</b>\\nالكود: <code>{esc(actual_code)}</code>\\nالمنصة: {esc(str(product.get('cat','')).strip())}\\nالسعر: {esc(product_price_label(product,uid))}\\nالوصف: {esc(product.get('desc',''))}",[[{"text":"✏️ تعديل الوصف","callback_data":f"account_edit:{product['id']}"}],[{"text":"🗑 حذف الحساب","callback_data":f"account_delete_confirm:{product['id']}"}]])
        return
    if step=="account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        result=update_product_field_atomic(st.get("pid"),"desc",description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result < 0:
            clear_state(uid); send(chat_id,"الحساب غير موجود أو تعذر تعديله."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف الحساب مع الاحتفاظ بكوده الثابت."); return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]
        clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {esc(target)}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج للمستخدم {esc(target)}:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="admin_min_topup":
        if not is_admin(uid):
            clear_state(uid); send(chat_id, "❌ انت مش أدمن."); return
        currency = str(st.get("currency") or "").upper()
        if currency not in ("EGP", "USD"):
            clear_state(uid); send(chat_id, "⚠️ إعداد العملة غير صالح."); return
        if not redis or REDIS_DOWN:
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير الحد الأدنى."); return
        amount = valid_amount(text.strip().replace(",", "."))
        if amount is None or not save_minimum_topup(currency, amount):
            send(chat_id, "❌ المبلغ غير صالح أو تعذر حفظه. ابعت رقمًا أكبر من صفر، بحد أقصى 1,000,000,000."); return
        clear_state(uid)
        send(chat_id, f"✅ تم تحديث الحد الأدنى للشحن إلى <b>{format_currency_amount(amount, currency)}</b>.", [[{"text":"💳 إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
        return
    if step=="topup_amount":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        amt=valid_amount(text)
        minimum = get_minimum_topup("EGP")
        if amt is None: send(chat_id, "اكتب مبلغًا صحيحًا أكبر من صفر."); return
        if amt < minimum:
            send(chat_id, f"❌ الحد الأدنى للشحن حاليًا {format_currency_amount(minimum, 'EGP')}. اكتب مبلغًا مساويًا له أو أكبر."); return
        st["amount"]=amt; st["currency"]="EGP"; st["step"]="topup_proof"; save_state(uid, st); num=VOD_NUMBER if st['method']=="فودافون كاش" else ETS_NUMBER; send(chat_id, f"حول {esc(amt)} ج على الرقم ده:\n{num}\n\nبعد ما تحول، هتجيلك رسالة فيها رقم العملية، انسخه وابعته هنا:")
    elif step=="topup_proof":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        current_minimum = get_minimum_topup("EGP")
        if float(st.get("amount") or 0) < current_minimum:
            st["step"] = "topup_amount"
            save_state(uid, st)
            send(chat_id, f"⚠️ تم تحديث الحد الأدنى للشحن إلى {format_currency_amount(current_minimum, 'EGP')}. اكتب مبلغًا جديدًا مساويًا للحد أو أكبر.")
            return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"currency":st.get("currency","EGP"),"method":st["method"],"proof":text[:100]}
        if not submit_topup_atomic(item):
            send(chat_id,"⚠️ طلب الشحن ده موجود بالفعل وفي انتظار المراجعة، أو تعذر الاتصال بقاعدة البيانات. راجع طلباتك قبل إعادة الإرسال.")
            return
        clear_state(uid)
        send(chat_id, f"⏳ اتبعت للأدمن وفي انتظار التأكيد.\n\nلو مستعجل تواصل مع الدعم: {SUPPORT}")
        send(ADMIN_ID, f"💰 شحن جديد\nمن: {esc(uid)}\nالمبلغ: {esc(st['amount'])} ج\nالطريقة: {esc(st['method'])}\nإثبات: {esc(text[:100])}")
    elif step=="sell_platform":
        found=find_cat(text, include_hidden=False)
        if not found:
            cats=[str(category).strip() for category in get_all_cats()]
            send(chat_id, f"❌ مش لاقي قسم للمنصة دي.\n\nاكتب اسم منصة موجودة من الأقسام المتاحة: {esc(', '.join(cats))}\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>"); return
        st["platform"]=found; st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام، الحساب هيتضاف لقسم المنصة دي.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
    elif step=="sell_username":
        username=text.strip()
        if not username:
            send(chat_id, "❌ اسم المستخدم أو الإيميل مطلوب. ابعته مرة تانية.")
            return
        st["username"]=username[:100]; st["step"]="sell_password"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>3/6 - الباسورد؟</b>")
    elif step=="sell_password":
        password=text.strip()
        if not password:
            send(chat_id, "❌ كلمة المرور مطلوبة. ابعتها مرة تانية.")
            return
        st["password"]=password[:100]; st["step"]="sell_recovery"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>4/6 - إيميل الريكفري أو 2FA؟</b>\nلو مفيش اكتب: مفيش")
    elif step=="sell_recovery":
        st["recovery"]=text.strip()[:100]; st["step"]="sell_price"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\n<b>5/6 - السعر بعملة محفظتك ({esc(get_user_currency(uid) or 'غير متاحة')})؟</b>")
    elif step=="sell_price":
        price=money_amount(text)
        if price is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=price; st["step"]="sell_desc"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\nالسعر بعملة محفظتك: {esc(get_user_currency(uid) or 'غير متاحة')}\n<b>6/6 - وصف الحساب؟</b>\\n⚠️ اكتب وصفًا عامًا فقط، ولا تضع أي بيانات دخول أو استرداد لأنها ستظهر للمشترين.")
    elif step=="sell_desc":
        if not can_user_sell(uid) or not get_user_currency(uid):
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للبيع أو تعذر تحديد عملة محفظتك."); return
        st["desc"]=text.strip()[:300]
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"price_currency":get_user_currency(uid),"desc":st.get("desc","")}
        sell_result=submit_pending_sell_atomic(item)
        if sell_result != 1:
            if sell_result == -1:
                send(chat_id, "⚠️ الحساب ده موجود بالفعل في طلب بيع معلق أو في المتجر. مينفعش تعرض نفس الحساب للبيع مرتين.")
            elif sell_result == -3:
                send(chat_id, "⚠️ إعداد تشفير بيانات الحساب غير جاهز. لم يتم حفظ بياناتك؛ تواصل مع الدعم.")
            else:
                send(chat_id, "⚠️ تعذر حفظ طلب البيع بأمان بسبب مشكلة في قاعدة البيانات. لم يتم إرسال الطلب؛ حاول مرة أخرى لاحقًا.")
            return
        clear_state(uid)
        send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>\n⚠ غير الباسورد بعد البيع، ومتشاركش باسوردك الحقيقي في أي مكان تاني.")
        send(ADMIN_ID, f"💸 <b>طلب بيع حساب جديد في انتظار المراجعة</b>\nالمنصة: {esc(st.get('platform',''))}\nالسعر: {esc(format_currency_amount(st.get('price',0),get_user_currency(uid) or 'EGP'))}\nالبائع: {esc(uid)}\nافتح قسم البيع المعلق من لوحة الأدمن لمراجعة البيانات المشفرة.")
    elif step=="withdraw_amount":
        raw_amount=text.strip()
        if not raw_amount.isdecimal():
            send(chat_id, "❌ اكتب مبلغًا صحيحًا بدون كسور، وبداية من 100 جنيه."); return
        amt=int(raw_amount)
        if amt < 100 or amt % 100 != 0:
            send(chat_id, "❌ الحد الأدنى للسحب 100 جنيه، ومبلغ السحب لازم يكون من مضاعفات 100 فقط: 100 أو 200 أو 300 وهكذا."); return
        if not redis or REDIS_DOWN:
            send(chat_id,"⚠️ السحب متوقف مؤقتًا لحماية رصيدك بسبب عدم اتصال قاعدة البيانات.")
            return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك المتاحة {esc(format_currency_amount(u['earnings'],get_user_currency(uid) or 'EGP'))} بس."); return
        st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method":
        method=text.strip()[:20]
        if method not in ("فودافون","اتصالات","فودافون كاش","اتصالات كاش"):
            send(chat_id,"اكتب فودافون أو اتصالات.")
            return
        st["method"]=method; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        if not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا."); return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"method":st["method"],"number":text.strip()[:20]}
        ok,error=submit_withdraw_atomic(item)
        if not ok:
            if error=="duplicate":
                send(chat_id,"⏳ عندك بالفعل طلب سحب مطابق في انتظار المراجعة. لم يتم خصم أي مبلغ إضافي.")
            elif error=="scope":
                send(chat_id,"⚠️ نطاق السحب الحالي لا يسمح لحسابك بإرسال طلب سحب.")
            elif error=="currency":
                send(chat_id,"🌍 السحب بهذه العملة غير مدعوم حاليًا. لم يتم خصم أي مبلغ.")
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
        v=money_amount(text)
        if v is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=v; st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        v=valid_amount(text)
        if v is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["stock"]=int(v); st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        nid="p"+uuid.uuid4().hex[:12]; cat=find_cat(st.get("cat",""), include_hidden=True) or st.get("cat","【entity-Canva¦canonical_name=Canva】")
        product={"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"price_currency":"EGP","stock":st["stock"],"desc":text.strip()[:500],"emoji":cat_emoji(cat),"seller":None}
        if not add_product_atomic(product):
            send(chat_id, "⚠️ تعذر حفظ المنتج في قاعدة البيانات. لم تتم إضافته؛ حاول مرة أخرى.")
            return
        clear_state(uid); send(chat_id, f"✅ اتحفظت: {esc(st['name'])} - {esc(st['price'])} ج في قسم {esc(cat)}")
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not value.is_finite():
            value = Decimal("0.00")
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        value = Decimal("0.00")
    return f"{value:,.2f} {symbol}"


def product_price_label(product, viewer_uid=None):
    currency = str(product.get('price_currency') or 'EGP').upper()
    if currency not in ('EGP', 'USD'):
        currency = 'EGP'
    label = format_currency_amount(product.get('price', 0), currency)
    viewer_currency = get_user_currency(viewer_uid) if viewer_uid is not None else None
    if viewer_currency and viewer_currency != currency:
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(product.get('price', 0), currency, viewer_currency, quote['rate']) if quote else None
        if converted is not None:
            label = format_currency_amount(converted, viewer_currency)
        else:
            label = "سعر التحويل غير متاح مؤقتًا"
    return label


def is_egyptian_user(uid):
    """Allow withdrawal features only for country-confirmed Egyptian accounts."""
    try:
        user = get_user(uid)
        return user.get('country_confirmed') is True and str(user.get('country_code', '')).upper() == 'EG'
    except Exception:
        return False


def get_marketplace_selling_scope():
    """Return 'egypt_only' by default; unknown or unavailable settings fail closed."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:marketplace_selling_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_marketplace_selling_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:marketplace_selling_scope', scope)
        return True
    except Exception:
        return False


def get_withdrawal_scope():
    """Return the configured withdrawal audience; default safely to Egyptians only."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:withdrawal_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_withdrawal_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:withdrawal_scope', scope)
        return True
    except Exception:
        return False


def can_access_withdrawal(uid):
    """Check the admin-configured audience independently from payout-rail availability."""
    return get_withdrawal_scope() == 'all' or is_egyptian_user(uid)


def can_user_sell(uid):
    if not is_country_confirmed(uid):
        return False
    scope = get_marketplace_selling_scope()
    return scope == 'all' or is_egyptian_user(uid)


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
    # Legacy Telegram WebAppData does not carry a trustworthy end-user IP country.
    # Never accept a country code supplied by the client through this webhook path.
    send(chat_id, '🔒 تأكيد الدولة متاح فقط من صفحة التأكيد الآمنة داخل البوت. افتح زر تأكيد الدولة وحاول مرة أخرى.')


def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not isinstance(u, dict):
        u = {"id":str(uid),"topup":0,"earnings":0,"held":0,"orders":[],"wallet_currency":None}
        db_set(f"hootpay:user:{uid}", u)
        return u
    if "held" not in u or not isinstance(u.get("held"), (int,float)): u["held"] = 0
    if "topup" not in u or not isinstance(u.get("topup"), (int,float)): u["topup"] = 0
    if "earnings" not in u or not isinstance(u.get("earnings"), (int,float)): u["earnings"] = 0
    if "orders" not in u or not isinstance(u.get("orders"), list): u["orders"] = []
    if "wallet_currency" not in u: u["wallet_currency"] = None
    return u
def save_user(u): db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid):
    s = db_get(f"hootpay:state:{uid}", {})
    if not isinstance(s, dict): return {}
    if str(s.get("step","")).startswith("sell_") and s.get("seller_credentials_enc"):
        credentials=decrypt_account_credentials(s.get("seller_credentials_enc"))
        if not credentials:
            s["_seller_credentials_error"]=True
        else:
            s.update(credentials)
    return s

def save_state(uid,s):
    value=dict(s) if isinstance(s,dict) else {}
    if str(value.get("step","")).startswith("sell_") and any(k in value for k in ("username","password","recovery")):
        encrypted=encrypt_account_credentials(value.get("username",""),value.get("password",""),value.get("recovery",""))
        value.pop("username",None); value.pop("password",None); value.pop("recovery",None)
        if encrypted:
            value["seller_credentials_enc"]=encrypted
            value.pop("_seller_credentials_error",None)
        else:
            value.pop("seller_credentials_enc",None)
            value["_seller_credentials_error"]=True
    db_set(f"hootpay:state:{uid}", value)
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

def get_minimum_topup(currency="EGP"):
    currency = str(currency or "").upper()
    if currency not in ("EGP", "USD"):
        return None
    default = 50.0 if currency == "EGP" else 1.0
    try:
        value = float(db_get(f"hootpay:settings:minimum_topup:{currency}", default))
        if not math.isfinite(value) or value <= 0:
            return default
        return round(value, 2)
    except (TypeError, ValueError, OverflowError):
        return default


def save_minimum_topup(currency, amount):
    currency = str(currency or "").upper()
    try:
        amount = float(amount)
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or not 0 < amount <= 1000000000:
            return False
        if not redis or REDIS_DOWN:
            return False
        key = f"hootpay:settings:minimum_topup:{currency}"
        db_set(key, round(amount, 2))
        return not REDIS_DOWN and float(db_get(key, -1)) == round(amount, 2)
    except Exception:
        return False


def get_marketplace_commission_total(currency="EGP"):
    currency = currency if currency in ("EGP", "USD") else "EGP"
    value = db_get(f"hootpay:marketplace:commission_total:{currency}", 0)
    try:
        return round(max(0, float(value)), 2)
    except:
        return 0


def _profit_decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def get_boompay_profit_totals():
    """Calculate realized BoomPay margin from completed provider orders only."""
    totals = {"EGP": Decimal("0.00"), "USD": Decimal("0.00")}
    count = 0
    unclassified = 0
    history = db_get(BOOMPAY_HISTORY_KEY, [])
    if not isinstance(history, list):
        history = []
    for order in history:
        if not isinstance(order, dict) or str(order.get("status") or "").lower() != "completed":
            continue
        if str(order.get("provider") or "").lower() != "boompay":
            continue
        currency = str(order.get("price_currency") or "").upper()
        revenue = _profit_decimal(order.get("price"))
        provider_cost_usd = _profit_decimal(order.get("provider_usd"))
        if currency not in totals or revenue is None or provider_cost_usd is None:
            unclassified += 1
            continue
        if currency == "USD":
            cost = provider_cost_usd
        else:
            provider_fx = _profit_decimal(order.get("fx_rate"))
            if provider_fx is None or provider_fx <= 0:
                unclassified += 1
                continue
            cost = provider_cost_usd * provider_fx
        totals[currency] += (revenue - cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        count += 1
    return {key: float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            for key, value in totals.items()}, count, unclassified


def get_platform_profit_report():
    boompay, boompay_count, unclassified = get_boompay_profit_totals()
    commissions = {currency: get_marketplace_commission_total(currency)
                   for currency in ("EGP", "USD")}
    sales = {}
    for currency in ("EGP", "USD"):
        try:
            sales[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_sales_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            sales[currency] = 0.0
    product_commissions = {}
    for currency in ("EGP", "USD"):
        try:
            product_commissions[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_commission_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            product_commissions[currency] = 0.0
    totals = {currency: round(commissions[currency] + boompay[currency] + product_commissions[currency], 2)
              for currency in ("EGP", "USD")}
    return {
        "commissions": commissions, "platform_product_commissions": product_commissions,
        "boompay": boompay, "totals": totals,
        "product_sales": sales, "boompay_orders": boompay_count,
        "unclassified_boompay_orders": unclassified,
    }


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
local pending_order = pending[pending_index]
if pending_order.account_sale == true then
    local force_admin_resolution = ARGV[18] == '1'
    if action == 'done' and not force_admin_resolution then
        if pending_order.escrow_status ~= 'held' then return -8 end
        if (tonumber(pending_order.escrow_until) or 0) > (tonumber(ARGV[13]) or 0) then return -9 end
    elseif action == 'rejected' and not force_admin_resolution then
        return -10
    end
end

-- Decode and validate every record before writing anything.
local buyer_raw = redis.call('GET', KEYS[2])
if not buyer_raw then return -1 end
local buyer = cjson.decode(buyer_raw)
local seller, total, ledger, products
if action == 'done' then
    local seller_raw = redis.call('GET', KEYS[3])
    if not seller_raw then return -2 end
    seller = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (ARGV[15] == 'EGP' and seller_country ~= 'EG')
        or (ARGV[15] == 'USD' and seller_country == 'EG')
        or tostring(seller.wallet_currency or '') ~= ARGV[15]
        or seller.country_confirmed ~= true
        or seller.wallet_currency_migration_required == true then return -6 end
    local buyer_country = string.upper(tostring(buyer.country_code or ''))
    if not string.match(buyer_country, '^[A-Z][A-Z]$')
        or (ARGV[16] == 'EGP' and buyer_country ~= 'EG')
        or (ARGV[16] == 'USD' and buyer_country == 'EG')
        or tostring(buyer.wallet_currency or '') ~= ARGV[16]
        or buyer.country_confirmed ~= true
        or buyer.wallet_currency_migration_required == true then return -7 end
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
    table.insert(ledger, {order=ARGV[1], seller=ARGV[12], gross=tonumber(ARGV[3]), currency=ARGV[15], buyer_currency=ARGV[16], buyer_amount=price, fx_rate=tonumber(ARGV[17]), rate=tonumber(ARGV[4]), commission=tonumber(ARGV[5]), seller_net=tonumber(ARGV[6]), time=tonumber(ARGV[13])})
else
    buyer.topup = (tonumber(buyer.topup) or 0) + (tonumber(ARGV[8]) or 0)
    buyer.earnings = (tonumber(buyer.earnings) or 0) + (tonumber(ARGV[9]) or 0)
    local found = false
    local pending_order = pending[pending_index]
    for _, product in ipairs(products) do
        if tostring(product.id) == ARGV[11] then
            local safe_pre_delivery_rollback = pending_order and pending_order.account_sale == true
                and pending_order.escrow_status == 'held' and pending_order.dispute_at == nil
            if not (pending_order and pending_order.account_sale == true) or safe_pre_delivery_rollback then
                product.stock = (tonumber(product.stock) or 0) + 1
            end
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

MARKETPLACE_ACCOUNT_DISPUTE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if tostring(order.uid or '') ~= ARGV[2] then return -2 end
        if order.account_sale ~= true then return -3 end
        if order.escrow_status == 'disputed' then return 2 end
        if order.escrow_status ~= 'held' then return -4 end
        if (tonumber(order.escrow_until) or 0) <= tonumber(ARGV[3]) then return -5 end
        order.escrow_status='disputed'
        order.dispute_at=tonumber(ARGV[3])
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if order.account_sale ~= true then return -3 end
        if order.escrow_status ~= 'disputed' then return -4 end
        order.escrow_status='held'
        order.dispute_at=nil
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


def resolve_marketplace_account_dispute(order_id):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA,keys=["hootpay:pending_orders"],args=[str(order_id)]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE RESOLUTION FAILED")
        return None


def report_marketplace_account_issue(uid, order_id, now=None):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_LUA,keys=["hootpay:pending_orders"],
            args=[str(order_id),str(uid),str(int(time.time() if now is None else now))]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE FAILED")
        return None


def process_marketplace_account_escrow_order(order_id, now=None):
    if not redis or REDIS_DOWN: return {"ok":False,"status":"database"}
    timestamp=int(time.time() if now is None else now)
    order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==str(order_id)),None)
    if not order:
        marker=db_get(f"hootpay:marketplace:settlement:{order_id}",None)
        return {"ok":True,"status":"already_processed"} if marker in ("done","rejected") else {"ok":False,"status":"missing_pending_order"}
    if not order.get("account_sale"): return {"ok":False,"status":"not_account_sale"}
    if order.get("escrow_status")=="disputed": return {"ok":True,"status":"disputed"}
    if order.get("escrow_status")!="held": return {"ok":False,"status":"invalid_escrow_state"}
    due=int(order.get("escrow_until") or 0)
    if due<=0: return {"ok":False,"status":"missing_deadline"}
    if timestamp<due:
        scheduled=publish_marketplace_account_escrow_release(order_id,due-timestamp)
        return {"ok":scheduled=="accepted","status":"rescheduled" if scheduled=="accepted" else "schedule_"+scheduled}
    settled=settle_marketplace_order_atomic(order,"done")
    if settled==2: return {"ok":True,"status":"already_processed"}
    if settled!=1: return {"ok":False,"status":"settlement_failed"}
    gross=round(float(order.get("seller_gross",order.get("price",0))),2)
    currency=str(order.get("seller_currency") or "EGP")
    rate=float(order.get("commission_rate",10)); fee=round(gross*rate/100,2); net=round(gross-fee,2)
    send(str(order["uid"]),f"✅ انتهت مدة ضمان حساب {esc(order.get('name'))} بنجاح، وتم اعتماد الطلب.")
    send(str(order["seller"]),f"💰 انتهى ضمان بيع {esc(order.get('name'))}.\nالسعر: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك المضافة: {esc(format_currency_amount(net,currency))}")
    return {"ok":True,"status":"released","seller_net":net}


def settle_marketplace_order_atomic(order, action, allow_disputed=False):
    if not redis or REDIS_DOWN or not order.get("seller"):
        return 0
    try:
        order_id = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        buyer_gross = round(float(order.get("price", 0)), 2)
        gross = round(float(order.get("seller_gross", buyer_gross)), 2)
        seller_currency = str(order.get("seller_currency") or "EGP").upper()
        buyer_currency = str(order.get("buyer_currency") or "EGP").upper()
        fx_rate = float(order.get("fx_rate", 1) or 1)
        if seller_currency not in ("EGP", "USD") or buyer_currency not in ("EGP", "USD") or gross <= 0 or buyer_gross <= 0:
            return 0
        rate = float(order.get("commission_rate", 10))
        if not 0 <= rate <= 100 or gross <= 0:
            return 0
        fee = round(gross * rate / 100, 2)
        seller_net = round(gross - fee, 2)
        buyer_order = {"name": order.get("name", ""), "price": buyer_gross, "currency": buyer_currency, "status": "done"}
        if order.get("account_sale"):
            buyer_order.update({"account_sale": True, "account_code": order.get("account_code", ""),
                "account_platform": order.get("account_platform", ""), "account_desc": order.get("account_desc", ""),
                "account_delivery_enc": order.get("account_delivery_enc", ""),
                "purchased_at": order.get("purchased_at", 0), "escrow_until": order.get("escrow_until", 0)})
        result = redis.eval(
            MARKETPLACE_SETTLEMENT_LUA,
            keys=[
                f"hootpay:marketplace:settlement:{order_id}",
                f"hootpay:user:{order['uid']}",
                f"hootpay:user:{order['seller']}",
                f"hootpay:marketplace:commission_total:{seller_currency}",
                f"hootpay:marketplace:commission_ledger:{seller_currency}",
                "hootpay:products",
                "hootpay:pending_orders"
            ],
            args=[
                order_id, action, str(gross), str(rate), str(fee),
                str(seller_net), json.dumps(buyer_order, ensure_ascii=False),
                str(order.get("use_top", 0)), str(order.get("use_earn", 0)),
                str(buyer_gross), str(order.get("pid", "")), str(order["seller"]),
                str(int(time.time())), str(order.get("uid", "")),
                seller_currency, buyer_currency, str(fx_rate), "1" if allow_disputed else "0"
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
local seller_price = math.floor((tonumber(product.price) or 0) * 100 + 0.5) / 100
if seller_price <= 0 then return -6 end
local product_currency = tostring(product.price_currency or 'EGP')
local buyer_currency = tostring(user.wallet_currency or '')
local buyer_country = string.upper(tostring(user.country_code or ''))
if not string.match(buyer_country, '^[A-Z][A-Z]$') then return -7 end
if (buyer_currency == 'EGP' and buyer_country ~= 'EG')
    or (buyer_currency == 'USD' and buyer_country == 'EG') then return -7 end
if (product_currency ~= 'EGP' and product_currency ~= 'USD')
    or (buyer_currency ~= 'EGP' and buyer_currency ~= 'USD')
    or buyer_currency ~= ARGV[5]
    or product_currency ~= ARGV[8]
    or user.country_confirmed ~= true
    or user.wallet_currency_migration_required == true then return -7 end
local actual_seller = ''
if seller ~= nil and seller ~= cjson.null then actual_seller = tostring(seller) end
if actual_seller ~= ARGV[9] then return -7 end
if actual_seller ~= '' then
    local seller_raw = redis.call('GET', KEYS[4])
    if not seller_raw then return -7 end
    local seller_user = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller_user.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (product_currency == 'EGP' and seller_country ~= 'EG')
        or (product_currency == 'USD' and seller_country == 'EG')
        or tostring(seller_user.wallet_currency or '') ~= product_currency
        or seller_user.country_confirmed ~= true
        or seller_user.wallet_currency_migration_required == true then return -7 end
end
if seller_price ~= tonumber(ARGV[10]) then return -9 end
local fx_rate = tonumber(ARGV[6]) or 0
local buyer_price = seller_price
if product_currency ~= buyer_currency then
    if fx_rate <= 0 then return -8 end
    if product_currency == 'USD' and buyer_currency == 'EGP' then
        buyer_price = math.floor((seller_price * fx_rate) * 100 + 0.5) / 100
    elseif product_currency == 'EGP' and buyer_currency == 'USD' then
        buyer_price = math.floor((seller_price / fx_rate) * 100 + 0.5) / 100
    else
        return -8
    end
end
if buyer_price <= 0 then return -6 end
local price = buyer_price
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
    price=price, buyer_currency=buyer_currency, seller_gross=seller_price,
    seller_currency=product_currency, fx_rate=fx_rate,
    fx_date=ARGV[7], use_top=use_top, use_earn=use_earn
}
if seller ~= nil and seller ~= cjson.null and tostring(seller) ~= '' then
    order.seller = tostring(seller)
    order.commission_rate = tonumber(ARGV[4]) or 10
end
if product.account_credentials_enc ~= nil and product.account_credentials_enc ~= cjson.null then
    if tostring(product.account_credentials_enc) == '' or tostring(seller or '') == '' then return -10 end
    local purchased_at=tonumber(ARGV[11]) or 0
    if purchased_at <= 0 then return -10 end
    order.account_sale=true
    order.account_code=tostring(product.account_code or '')
    order.account_platform=tostring(product.seller_platform or product.cat or '')
    order.account_desc=tostring(product.desc or '')
    order.account_delivery_enc=tostring(product.account_credentials_enc)
    order.purchased_at=purchased_at
    order.escrow_until=purchased_at+86400
    order.escrow_status='held'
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
        buyer_currency = get_user_currency(str(uid))
        if buyer_currency not in ("EGP", "USD"):
            return None, "currency"
        product = next((item for item in get_products() if str(item.get("id")) == str(pid)), None)
        if not product:
            return None, "product"
        is_account_sale = bool(product.get("seller") and (product.get("seller_platform") or product.get("account_credentials_enc")))
        if is_account_sale:
            if not product.get("account_credentials_enc") or decrypt_account_credentials(product.get("account_credentials_enc")) is None:
                return None, "account_credentials"
            if not _qstash_configuration_ready():
                return None, "escrow_not_configured"
        product_currency = str(product.get("price_currency") or "EGP").upper()
        if product_currency not in ("EGP", "USD"):
            return None, "currency"
        if product_currency == buyer_currency:
            fx_rate, fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            fx_rate, fx_date = quote["rate"], quote["date"]
        rate=10.0 if is_account_sale else get_marketplace_commission_rate()
        expected_price = money_amount(product.get("price", 0))
        if expected_price is None:
            return None, "price"
        result=redis.eval(
            MARKETPLACE_PURCHASE_LUA,
            keys=[f"hootpay:user:{uid}", "hootpay:products", "hootpay:pending_orders",
                  f"hootpay:user:{product.get('seller')}" if product.get("seller") else "hootpay:user:__admin__"],
            args=[str(uid), str(pid), str(oid), str(rate), buyer_currency, str(fx_rate), str(fx_date), product_currency, str(product.get("seller") or ""), str(expected_price), str(int(time.time()))]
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
        return None, {-1:"balance", -2:"stock", -3:"user", -4:"product", -5:"self", -6:"price", -7:"currency", -8:"fx_unavailable", -9:"product_changed", -10:"account_credentials"}.get(code, "failed")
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
if tostring(buyer.wallet_currency or '') ~= tostring(order.buyer_currency or 'EGP') then return -5 end
local products_raw = redis.call('GET', KEYS[4])
if not products_raw then return -2 end
local products = cjson.decode(products_raw)
local price = tonumber(order.price) or 0
buyer.held = math.floor(math.max(0, (tonumber(buyer.held) or 0) - price) * 100 + 0.5) / 100
local sales_total = nil
local commission_total = nil
if action == 'done' then
    local sales_raw = redis.call('GET', KEYS[5])
    sales_total = sales_raw and tonumber(cjson.decode(sales_raw)) or 0
    local commission_raw = redis.call('GET', KEYS[6])
    commission_total = commission_raw and tonumber(cjson.decode(commission_raw)) or 0
    local orders = buyer.orders or {}
    table.insert(orders, {name=tostring(order.name or ''), price=price, currency=tostring(buyer.wallet_currency or 'EGP'), status='done'})
    buyer.orders = orders
    sales_total = math.floor((sales_total + price) * 100 + 0.5) / 100
    local commission = math.floor((price * (tonumber(ARGV[8]) or 0) / 100) * 100 + 0.5) / 100
    commission_total = math.floor((commission_total + commission) * 100 + 0.5) / 100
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
if action == 'rejected' then
    redis.call('SET', KEYS[4], cjson.encode(products))
elseif action == 'done' then
    redis.call('SET', KEYS[5], cjson.encode(sales_total))
    redis.call('SET', KEYS[6], cjson.encode(commission_total))
end
redis.call('SET', KEYS[1], action)
return 1
"""

def settle_regular_order_atomic(order, action):
    if not redis or REDIS_DOWN or action not in ("done", "rejected"):
        return 0
    try:
        oid = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        rate = get_marketplace_commission_rate()
        price = float(order.get("price", 0))
        if not math.isfinite(price) or price <= 0 or not math.isfinite(rate) or not 0 <= rate <= 100:
            return 0
        result = redis.eval(
            REGULAR_ORDER_SETTLEMENT_LUA,
            keys=[
                f"hootpay:orders:settlement:{oid}",
                "hootpay:pending_orders",
                f"hootpay:user:{order['uid']}",
                "hootpay:products",
                f"hootpay:platform:product_sales_total:{str(order.get('buyer_currency') or 'EGP').upper()}",
                f"hootpay:platform:product_commission_total:{str(order.get('buyer_currency') or 'EGP').upper()}"
            ],
            args=[
                oid, action, "", "", str(order.get("uid", "")),
                str(order.get("pid", "")), str(order.get("price", 0)), str(rate)
            ]
        )
        return int(result)
    except Exception:
        print("REGULAR ORDER SETTLEMENT FAILED")
        return 0

TOPUP_SUBMIT_LUA = """
local item=cjson.decode(ARGV[1])
local currency=string.upper(tostring(item.currency or item.price_currency or 'EGP'))
if currency ~= 'EGP' and currency ~= 'USD' then return -2 end
local min_raw=redis.call('GET',KEYS[2])
local minimum=min_raw and tonumber(min_raw) or (currency == 'EGP' and 50 or 1)
local amount=tonumber(item.amount) or 0
if minimum <= 0 or amount <= 0 or amount ~= amount or amount == math.huge or amount < minimum then return -3 end
local raw=redis.call('GET',KEYS[1])
local list=raw and cjson.decode(raw) or {}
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
local scope=redis.call('GET',KEYS[3])
local country=string.upper(tostring(user.country_code or ''))
if user.country_confirmed ~= true or user.wallet_currency_migration_required == true then return -3 end
if scope ~= 'all' and country ~= 'EG' then return -4 end
if not string.match(country, '^[A-Z][A-Z]$')
    or (country == 'EG' and tostring(user.wallet_currency or '') ~= 'EGP')
    or (country ~= 'EG' and tostring(user.wallet_currency or '') ~= 'USD')
    or tostring(user.wallet_currency or '') ~= 'EGP' then return -3 end
local amount=tonumber(ARGV[2]) or 0
local earnings=tonumber(user.earnings) or 0
if amount ~= amount or amount == math.huge or amount == -math.huge
    or amount < 100 or amount ~= math.floor(amount) or amount % 100 ~= 0 then return -5 end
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
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
    u.topup=(tonumber(u.topup) or 0)+(tonumber(item.amount) or 0)
    redis.call('SET',KEYS[3],cjson.encode(u))
elseif ARGV[3]=='withdraw' and action=='reject' then
    local ur=redis.call('GET',KEYS[3])
    if not ur then return -1 end
    local u=cjson.decode(ur)
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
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
        currency = str(item.get("currency") or item.get("price_currency") or "EGP").upper()
        try:
            amount = float(item.get("amount"))
        except (TypeError, ValueError, OverflowError):
            return False
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or amount <= 0:
            return False
        r=redis.eval(
            TOPUP_SUBMIT_LUA,
            keys=["hootpay:pending_topup", f"hootpay:settings:minimum_topup:{currency}"],
            args=[json.dumps(item,ensure_ascii=False)]
        )
        return int(r) == 1
    except Exception:
        print("TOPUP SUBMIT FAILED")
        return False

def submit_withdraw_atomic(item):
    if not redis or REDIS_DOWN: return False, "database"
    try:
        amount = float(item.get("amount"))
        if not math.isfinite(amount) or not amount.is_integer() or amount < 100 or int(amount) % 100 != 0:
            return False, "amount"
        r=redis.eval(WITHDRAW_SUBMIT_LUA,keys=[f"hootpay:user:{item['uid']}","hootpay:pending_withdraw","hootpay:settings:withdrawal_scope"],args=[json.dumps(item,ensure_ascii=False),str(int(amount))])
        code=int(r)
        return (True,None) if code==1 else (False,"duplicate" if code==2 else ("balance" if code==-2 else ("currency" if code==-3 else ("scope" if code==-4 else ("amount" if code==-5 else "database")))))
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
local username_hash = tostring(item.username_hash or '')
if platform == '' or username_hash == '' then return -2 end
for _, candidate in ipairs(pending) do
    if string.lower(tostring(candidate.platform or '')) == platform
        and tostring(candidate.username_hash or '') == username_hash then return -1 end
end
for _, product in ipairs(products) do
    if string.lower(tostring(product.seller_platform or '')) == platform then
        if tostring(product.seller_username_hash or '') == username_hash then return -1 end
        if string.lower(tostring(product.seller_username or '')) == string.lower(tostring(item.username or '')) and item.username then return -1 end
    end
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
    local username_hash = tostring(product.seller_username_hash or '')
    local username = string.lower(tostring(product.seller_username or ''))
    for i, candidate in ipairs(pending) do
        if i ~= found and string.lower(tostring(candidate.platform or '')) == platform
            and username_hash ~= '' and tostring(candidate.username_hash or '') == username_hash then return -2 end
    end
    local products_raw = redis.call('GET', KEYS[3])
    local products = products_raw and cjson.decode(products_raw) or {}
    for _, candidate in ipairs(products) do
        if string.lower(tostring(candidate.seller_platform or '')) == platform then
            if username_hash ~= '' and tostring(candidate.seller_username_hash or '') == username_hash then return -2 end
            if username ~= '' and string.lower(tostring(candidate.seller_username or '')) == username then return -2 end
        end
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
        item = dict(item)
        encrypted=encrypt_account_credentials(item.get("username",""),item.get("password",""),item.get("recovery",""))
        if not encrypted: return -3
        item["credentials_enc"]=encrypted
        item["username_hash"] = hashlib.sha256((str(item.get("platform","")).strip().lower()+"\\0"+str(item.get("username","")).strip().lower()).encode("utf-8")).hexdigest()
        item.pop("username",None); item.pop("password",None); item.pop("recovery",None)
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



def notify_boompay_qstash_admin_attention(uid, order_id, product, reason="uncertain"):
    """Alert the admin when scheduling or its reservation rollback needs review."""
    try:
        product_name = product.get("name", "BoomPay") if isinstance(product, dict) else "BoomPay"
        if reason == "rollback_failed":
            detail = (
                "رفض QStash تشغيل المهمة، لكن استرداد الحجز لم يتأكد. "
                "تحقق من الطلب والرصيد قبل أي تنفيذ يدوي أو استرداد إضافي."
            )
        else:
            detail = (
                "نتيجة جدولة QStash غير مؤكدة؛ قد تكون المهمة قُبلت بالفعل. "
                "لا تنفذ الطلب يدويًا ولا ترد المبلغ قبل التحقق من سجل QStash."
            )
        delivered = send(
            ADMIN_ID,
            "⚠️ <b>مراجعة عاجلة لطلب BoomPay</b>\n"
            + detail + "\n"
            + f"العميل: <code>{esc(uid)}</code>\n"
            + f"رقم الطلب: <code>{esc(order_id)}</code>\n"
            + f"المنتج: {esc(product_name)}"
        )
        if not delivered:
            print("BOOMPAY SCHEDULING ADMIN ALERT DELIVERY NOT CONFIRMED")
            return False
        return True
    except Exception:
        print("BOOMPAY SCHEDULING ADMIN ALERT FAILED")
        return False



def reserve_boompay_order_atomic(uid, product, oid, catalog_version, customer_data_enc=""):
    if not redis or REDIS_DOWN:
        return None, "database"
    try:
        wallet_currency = get_user_currency(str(uid))
        if wallet_currency not in ("EGP", "USD"):
            return None, "currency"
        if wallet_currency == "EGP":
            wallet_fx_rate, wallet_fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            wallet_fx_rate, wallet_fx_date = quote["rate"], quote["date"]
        get_user(str(uid))
        result = redis.eval(
            BOOMPAY_RESERVE_LUA,
            keys=[f"hootpay:user:{uid}", BOOMPAY_PENDING_KEY, BOOMPAY_CATALOG_KEY],
            args=[str(uid), json.dumps(product, ensure_ascii=False), str(oid), str(int(time.time())), str(catalog_version), provider_idempotency_key(oid), str(customer_data_enc), json.dumps(product.get("required_fields") or [], ensure_ascii=False), wallet_currency, str(wallet_fx_rate), str(wallet_fx_date)]
        )
        if isinstance(result, bytes): result = result.decode()
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    if get_boompay_fulfillment_mode() == "automatic":
                        start_id = "hootpay-start-" + hashlib.sha256(str(oid).encode("utf-8")).hexdigest()[:40]
                        schedule_result = publish_boompay_qstash_tick(start_id, delay="1s")
                        if schedule_result == "uncertain":
                            # QStash may have accepted the message before a timeout.
                            # Keep the reservation held; refunding could race a live worker.
                            return None, "scheduler_uncertain"
                        if schedule_result == "rejected":
                            rollback = settle_boompay_order_atomic(
                                str(oid), "rejected", reference="QSTASH_INITIAL_SCHEDULE_REJECTED"
                            )
                            if rollback == 1:
                                return None, "scheduler"
                            print("BOOMPAY QSTASH SCHEDULE AND ROLLBACK FAILED")
                            return None, "scheduler_rollback_failed"
                    return parsed, None
                result = int(parsed)
            except Exception:
                try: result = int(result)
                except Exception: return None, "failed"
        code = int(result)
        return None, {-1:"balance", -2:"duplicate", -3:"database", -4:"currency", -5:"fx_unavailable"}.get(code, "failed")
    except Exception:
        print("BOOMPAY RESERVATION FAILED")
        return None, "database"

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
local product=cjson.decode(ARGV[2])
for _,v in ipairs(pending) do
  if tostring(v.uid)==ARGV[1] and tostring(v.provider_id)==tostring(product.provider_id) then
    return -2
  end
end
local provider_price_egp=tonumber(product.customer_price_egp) or 0
if provider_price_egp<=0 then return -3 end
local wallet_currency=tostring(user.wallet_currency or '')
if wallet_currency~=ARGV[9] or (wallet_currency~='EGP' and wallet_currency~='USD') then return -4 end
local wallet_fx_rate=tonumber(ARGV[10]) or 0
local price=provider_price_egp
if wallet_currency=='USD' then
 if wallet_fx_rate<=0 then return -5 end
 price=math.floor((provider_price_egp/wallet_fx_rate)*100+0.5)/100
end
if price<=0 then return -3 end
local topup=tonumber(user.topup) or 0
local earnings=tonumber(user.earnings) or 0
if topup+earnings<price then return -1 end
local use_top=math.min(topup,price)
local use_earn=price-use_top
user.topup=math.floor((topup-use_top)*100+0.5)/100
user.earnings=math.floor((earnings-use_earn)*100+0.5)/100
user.held=math.floor(((tonumber(user.held) or 0)+price)*100+0.5)/100
local order={oid=ARGV[3],uid=ARGV[1],provider='boompay',
 provider_id=tostring(product.provider_id),name=tostring(product.name or product.provider_id),
 provider_usd=tostring(product.price_usd),fx_rate=tostring(product.fx_rate),
 fx_date=tostring(product.fx_date),margin_percent=5,price=price,price_currency=wallet_currency,
 provider_price_egp=provider_price_egp,wallet_fx_rate=wallet_fx_rate,wallet_fx_date=ARGV[11],
 delivery_type=tostring(product.delivery_type or ''),input_key=tostring(product.input_key or ''),
 required_fields_json=ARGV[8],
 use_top=use_top,use_earn=use_earn,status='awaiting_manual_fulfillment',
 fulfillment_mode='manual',provider_idempotency_key=ARGV[6],provider_submission_state='not_submitted',
 customer_data_enc=ARGV[7],created_at=tonumber(ARGV[4])}
table.insert(pending,order)
redis.call('SET',KEYS[1],cjson.encode(user))
redis.call('SET',KEYS[2],cjson.encode(pending))
return cjson.encode(order)
"""

BOOMPAY_SETTLE_LUA = """
local marker=redis.call('GET',KEYS[1])
if marker then return 2 end
local pending_raw=redis.call('GET',KEYS[2])
local pending=pending_raw and cjson.decode(pending_raw) or {}
local idx,order=nil,nil
for i,v in ipairs(pending) do
 if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
local user_raw=redis.call('GET',KEYS[3])
if not user_raw then return -1 end
local user=cjson.decode(user_raw)
if tostring(user.wallet_currency or '') ~= tostring(order.price_currency or '') then return -6 end
local action=ARGV[2]
local submission_state=tostring(order.provider_submission_state or '')
local provider_status=tostring(order.provider_order_status or ''):upper()
if ARGV[6]=='manual' then
 if submission_state=='submitting' or submission_state=='uncertain' then
  return -4
 end
 if submission_state=='accepted' then
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='completed' and tostring(order.provider_order_code or '')~=ARGV[3] then return -5 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
elseif ARGV[6]=='system' then
 if not ARGV[7] or ARGV[7]=='' then
  -- The only pre-submission system refund is a definite initial QStash rejection.
  if action~='rejected' or submission_state~='not_submitted'
      or ARGV[3]~='QSTASH_INITIAL_SCHEDULE_REJECTED' then return -4 end
 else
  -- Automated provider settlement must be tied atomically to the accepted
  -- provider order and the status just persisted by the polling path.
  if submission_state~='accepted' then return -4 end
  if tostring(order.provider_order_code or '')~=ARGV[7] then return -5 end
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
end
local price=tonumber(order.price) or 0
local held=tonumber(user.held) or 0
-- Fail closed if the held balance cannot cover this order's reservation.
-- Never hide accounting drift by clamping held to zero during settlement.
if price<=0 or held+0.000001<price then return -3 end
user.held=math.floor((held-price)*100+0.5)/100
if action=='completed' then
 local orders=user.orders or {}
 table.insert(orders,{name=order.name,price=price,currency=order.price_currency,status='done',provider='boompay',oid=order.oid})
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
else return -2 end
local history_raw=redis.call('GET',KEYS[4])
local history=history_raw and cjson.decode(history_raw) or {}
table.insert(history,order)
table.remove(pending,idx)
redis.call('SET',KEYS[1],action)
redis.call('SET',KEYS[2],cjson.encode(pending))
redis.call('SET',KEYS[3],cjson.encode(user))
redis.call('SET',KEYS[4],cjson.encode(history))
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
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        candidates = [
            item for item in get_boompay_pending()
            if item.get("provider_submission_state") == "accepted"
            and item.get("provider_order_code")
            and str(item.get("provider_order_status") or "").strip().upper()
            not in human_action_statuses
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
                requested_provider_code = str(order.get("provider_order_code") or "")
                provider_order = extract_order(client.get_order(requested_provider_code))
                # Never bind a response to a different Hoot Pay reservation.
                if provider_order["code"] != requested_provider_code:
                    result["errors"] += 1
                    continue
                status = provider_order["status"]
                # A failed durable status write must stop all financial settlement.
                if not update_boompay_provider_status_atomic(oid, status):
                    result["errors"] += 1
                    continue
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
                                                   delivery=delivery,
                                                   provider_code=provider_order["code"]) == 1:
                        result["completed"] += 1
                elif classification == "failed":
                    if settle_boompay_order_atomic(oid, "rejected",
                                                   reference=status,
                                                   provider_code=provider_order["code"]) == 1:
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


def settle_boompay_order_atomic(oid, action, reference="", delivery="", manual=False, provider_code=""):
    if not redis or REDIS_DOWN or action not in ("completed", "rejected"):
        return 0
    try:
        order = next((x for x in get_boompay_pending() if str(x.get("oid")) == str(oid)), None)
        if not order:
            return 0
        stored_delivery = ""
        if action == "completed":
            delivery_text = str(delivery)
            # Never mark an order completed after silently truncating its
            # customer delivery payload. Leave oversized data unresolved.
            if len(delivery_text) > 2000:
                return 0
            cipher = boompay_fernet()
            if cipher is None:
                return 0
            stored_delivery = cipher.encrypt(delivery_text.encode("utf-8")).decode("ascii")
        return int(redis.eval(
            BOOMPAY_SETTLE_LUA,
            keys=[f"hootpay:boompay:settlement:{oid}", BOOMPAY_PENDING_KEY,
                  f"hootpay:user:{order['uid']}", BOOMPAY_HISTORY_KEY],
            args=[str(oid), action, str(reference)[:160], stored_delivery, str(int(time.time())), "manual" if manual else "system", str(provider_code)[:160]]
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

def boompay_category_labels(snapshot, overrides=None):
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
    if overrides is None:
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

def boompay_categories_for_snapshot(snapshot, overrides=None):
    products = snapshot.get("products", []) if snapshot else []
    if overrides is None:
        overrides = get_boompay_category_overrides()
    counts = {}
    for item in products:
        key = boompay_product_category(item, overrides)
        counts[key] = counts.get(key, 0) + 1
    return counts

def boompay_display_price(item, viewer_uid=None):
    base_egp = float(item.get("customer_price_egp") or 0)
    currency = get_user_currency(viewer_uid) if viewer_uid is not None else "EGP"
    if currency == "USD":
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(base_egp, "EGP", "USD", quote["rate"]) if quote else None
        return format_currency_amount(converted, "USD") if converted is not None else "السعر بالدولار غير متاح مؤقتًا"
    return format_currency_amount(base_egp, "EGP")


def boompay_store_keyboard(snapshot=None, page=0, category=None, viewer_uid=None):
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
        kb.append([{"text":f"{status} 📦 {item.get('name') or item.get('provider_id')} — {boompay_display_price(item, viewer_uid)}{stock_label}",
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
        if not response.ok:
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("ok") is True
    except Exception:
        return False
def bottom_keyboard(uid):
    rows=[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"}],[{"text":"🔔 إشعاراتي"}],[{"text":"👤 الحسابات"},{"text":"📦 منتجاتي"}],[{"text":"📋 طلباتي"},{"text":"👤 حسابي"}],[{"text":"💸 بيع"},{"text":"➕ شحن"}]]
    if can_access_withdrawal(uid):
        rows[-1].append({"text":"🏧 سحب"})
    rows[-1].append({"text":"🆘 الدعم"})
    return {"keyboard":rows,"resize_keyboard":True,"is_persistent":True}

def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    else: d["reply_markup"]=bottom_keyboard(chat_id)
    return tg("sendMessage", d)
def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("editMessageText", d)
def seller_label(p):
    if not p.get("seller"): return "👑 أدمن"
    return f"👤 مستخدم: {esc(p.get('seller'))}"
def get_all_account_products():
    return [p for p in get_products() if p.get("seller")]

def account_listing_in_stock(product):
    try:
        return int(product.get("stock", 0) or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return False

def get_account_products(category=None):
    products = [p for p in get_all_account_products() if account_listing_in_stock(p) and p.get("account_credentials_enc")]
    if category is not None:
        products = [p for p in products if str(p.get("cat", "")).strip() == str(category).strip()]
    return products

def get_seller_account_products(seller_uid):
    # Sellers retain access to sold-out listings so they can still review or remove them.
    return [p for p in get_all_account_products() if str(p.get("seller")) == str(seller_uid)]


def accounts_categories_kb():
    products = get_account_products()
    counts = {}
    # Keep the main account platforms visible even before the first listing arrives.
    categories = ["Facebook", "Gmail", "TikTok", "Instagram"]
    for product in products:
        category = str(product.get("cat", "")).strip()
        if category:
            categories.append(category)
            counts[category] = counts.get(category, 0) + 1
    categories = list(dict.fromkeys(categories))
    keyboard, row = [], []
    for category in sorted(categories, key=str.casefold):
        stored_category = next((str(p.get("cat", "")).strip() for p in products if str(p.get("cat", "")).strip() == category), category)
        row.append({"text": f"{cat_emoji(category)} {category} ({counts.get(category, 0)})", "callback_data": f"acc_cat:{stored_category}"})
        if len(row) == 2:
            keyboard.append(row); row = []
    if row: keyboard.append(row)
    keyboard.append([{"text": "⬅ القائمة الرئيسية", "callback_data": "menu_home"}])
    return keyboard


def account_product_card(product, viewer_uid):
    # Deliberate allow-list: never render seller_username, credentials, recovery, or internal fields.
    category = str(product.get("cat", "حساب")).strip()
    description = str(product.get("desc", ""))[:300]
    code = str(product.get("account_code") or ("ACC-" + str(product.get("id", ""))[-10:].upper()))
    return (f"👤 <b>حساب {esc(category)}</b>\\n"
            f"🆔 <b>كود الحساب:</b> <code>{esc(code)}</code>\\n\\n"
            f"💰 <b>السعر:</b> {esc(product_price_label(product, viewer_uid))}\\n\\n"
            f"📝 <b>وصف الحساب:</b>\\n{esc(description)}\\n\\n"
            "🔒 بيانات الدخول وكلمات المرور وبيانات الاسترداد غير معروضة للمشترين.")


def cats_kb():
    prods=[p for p in get_products() if not p.get("seller")]; cats=[]
    hidden=get_hidden_cats()
    custom_cats=get_custom_cats()
    product_counts={}
    for p in prods:
        product_counts[p["cat"]]=product_counts.get(p["cat"], 0)+1
        if p["cat"] not in cats and p["cat"] not in hidden: cats.append(p["cat"])
    for c in custom_cats:
        if c not in cats and c not in hidden and product_counts.get(c, 0): cats.append(c)
    boompay_snapshot = get_boompay_catalog()
    if boompay_snapshot and time.time() - int(boompay_snapshot.get("updated_at", 0)) <= 21600:
        overrides = get_boompay_category_overrides()
        labels = boompay_category_labels(boompay_snapshot, overrides)
        for category, count in boompay_categories_for_snapshot(boompay_snapshot, overrides).items():
            if count:
                cats.append(("boompay", category, count, labels.get(category, category)))
    kb=[]; row=[]
    for c in cats:
        if isinstance(c, tuple) and c[0] == "boompay":
            _, category, cnt, label = c
            row.append({"text":f"{label} ({cnt})","callback_data":f"bp_cat:{category}"})
        else:
            cnt=product_counts.get(c, 0)
            emoji=custom_cats.get(c, CAT_EMOJI.get(c, "📦"))
            row.append({"text":f"{emoji} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb
def product_card(p, show_admin=False, viewer_uid=None):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID المنتج:</b> {esc(p['id'])}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    price_label = product_price_label(p, viewer_uid)
    return f"━━━━━━━━━━━━━━\n{esc(p['emoji'])} <b>{esc(p['name'])}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {esc(price_label)}\n📦 <b>المخزون:</b> {esc(p['stock'])}  |  {status}\n📂 <b>القسم:</b> {esc(p['cat'])}{admin_info}\n\n📝 <b>الوصف:</b>\n{esc(p['desc'])}\n\n⚠ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"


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
        if int(claims.get("exp", 0)) < timestamp:
            return False
        if int(claims.get("nbf", 0)) > timestamp:
            return False
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
        if not isinstance(claims.get("body"), str) or not hmac.compare_digest(claims["body"], digest):
            return False
        return True
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        return False


def publish_marketplace_account_escrow_release(order_id, delay_seconds=86400):
    if not _qstash_configuration_ready() or not order_id: return "rejected"
    destination=quote(QSTASH_WORKER_URL,safe=":/")
    dedupe="hootpay-acct-escrow-"+hashlib.sha256((str(order_id)+":"+str(delay_seconds)+":"+str(int(time.time()))).encode()).hexdigest()[:48]
    outcome="uncertain"
    for _ in range(2):
        try:
            response=requests.post("https://qstash.upstash.io/v2/publish/"+destination,
                data=json.dumps({"type":"marketplace_account_escrow","oid":str(order_id)}).encode("utf-8"),
                headers={"Authorization":"Bearer "+QSTASH_TOKEN,"Content-Type":"application/json",
                         "Upstash-Delay":str(max(1,int(delay_seconds)))+"s","Upstash-Retries":"5",
                         "Upstash-Deduplication-Id":dedupe},timeout=8,allow_redirects=False)
            if 200<=response.status_code<300:
                try:
                    if response.json().get("messageId"): return "accepted"
                except Exception: pass
                outcome="uncertain"
            elif response.status_code in (408,409) or response.status_code>=500: outcome="uncertain"
            else: return "rejected"
        except Exception: outcome="uncertain"
    return outcome


def publish_boompay_qstash_tick(deduplication_id, delay="1s"):
    """Return accepted, rejected, or uncertain; timeouts are never definite rejection."""
    if not _qstash_configuration_ready():
        return "rejected"
    if not isinstance(deduplication_id, str) or not deduplication_id:
        return "rejected"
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
        if response.status_code in (408, 409) or response.status_code >= 500:
            # Request timeout/conflict may mean a prior publish already exists.
            return "uncertain"
        if 300 <= response.status_code < 400 or 400 <= response.status_code < 500:
            return "rejected"
        try:
            payload = response.json()
        except Exception:
            return "uncertain"
        return "accepted" if isinstance(payload, dict) and payload.get("messageId") else "uncertain"
    except requests.exceptions.RequestException:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"
    except Exception:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"


def _boompay_has_automatic_work():
    if get_boompay_fulfillment_mode() != "automatic" or not redis or REDIS_DOWN:
        return False
    try:
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        return any(
            item.get("provider_submission_state") in ("not_submitted", "uncertain", "accepted")
            and (item.get("provider_submission_state") != "accepted" or (
                item.get("provider_order_code")
                and str(item.get("provider_order_status") or "").strip().upper()
                not in human_action_statuses
            ))
            for item in get_boompay_pending()
        )
    except Exception:
        return False


def run_boompay_worker(limit=20):
    """Process automatic submissions and status checks; no-op while Manual is effective."""
    if get_boompay_fulfillment_mode() != "automatic":
        return {"ok": True, "mode": "manual", "submitted": 0,
                "uncertain": 0, "blocked": 0, "poll": None}
    candidates = [
        item for item in get_boompay_pending()
        if item.get("provider_submission_state") in ("not_submitted", "uncertain")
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
    try:
        worker_payload=json.loads(raw_body.decode("utf-8") or "{}")
    except Exception:
        return jsonify({"ok":False,"error":"invalid_worker_payload"}), 400
    if isinstance(worker_payload,dict) and worker_payload.get("type")=="marketplace_account_escrow":
        result=process_marketplace_account_escrow_order(str(worker_payload.get("oid","")))
        return jsonify(result),(200 if result.get("ok") else 503)
    result = run_boompay_worker(limit=5)
    if not result.get("ok"):
        return jsonify(result), 503
    if _boompay_has_automatic_work():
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
        schedule_result = publish_boompay_qstash_tick(
            dedupe, delay=str(BOOMPAY_QSTASH_DELAY_SECONDS) + "s"
        )
        if schedule_result != "accepted":
            return jsonify({"ok": False, "error": "qstash_reschedule_" + schedule_result}), 503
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
    # Trust only Vercel's edge-derived country header, never the client-supplied country code.
    trusted_country_code = str(request.headers.get('x-vercel-ip-country', '')).strip().upper()
    if not re.fullmatch(r'[A-Z]{2}', trusted_country_code):
        return jsonify({'ok':False,'message':'country_detection_unavailable'}), 503
    country = {
        'country_code': trusted_country_code,
        'country_name': str(payload.get('country_name') or trusted_country_code)[:80],
        'currency': str(payload.get('currency') or '')[:3].upper(),
    }
    if not save_confirmed_country(uid, country):
        return jsonify({'ok':False,'message':'save_failed'}), 503
    send(int(uid), '✅ <b>تم تأكيد دولتك وحفظها بنجاح!</b>\\n\\nالدولة: ' + esc(str(country['country_name'])) + '\\nعملة محفظة Hoot Pay: <b>' + esc(get_user_currency(uid) or 'غير متاحة') + '</b>\\n\\nتقدر تستخدم Hoot Pay دلوقتي، ومش هنطلب منك تأكيد الدولة مرة تانية.', bottom=True)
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
        handle_cb(uid, chat_id, msg_id, data, q.get("message", {}).get("chat", {}).get("type", "")); return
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

def boompay_admin_order_actions(order):
    """Return safe admin actions for a pending provider order."""
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state in ("submitting", "uncertain"):
        return False, False
    if state == "accepted":
        if status == "COMPLETED":
            return True, False
        if status in ("FAILED", "CANCELLED"):
            return False, True
        return False, False
    return True, True


def boompay_admin_order_status_label(order):
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state == "submitting":
        return "جاري الإرسال للمزود"
    if state == "uncertain":
        return "نتيجة الإرسال غير مؤكدة — مراجعة مطلوبة"
    if state == "blocked":
        return "متوقف قبل الإرسال"
    if state == "accepted":
        if status == "AWAITING_ACTIVATION_INFO":
            return "يحتاج بيانات تفعيل"
        if status == "SUPPORT_REQUIRED":
            return "يتطلب مراجعة دعم المزود"
        if status == "COMPLETED":
            return "اكتمل لدى المزود"
        if status in ("FAILED", "CANCELLED"):
            return "فشل لدى المزود — استرداد آمن متاح"
        return "حالة المزود: " + (status or "مقبول")
    return "بانتظار التنفيذ اليدوي"


def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw"); po=get_list("hootpay:pending_orders"); bp=get_boompay_pending()
    account_disputes=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="disputed"]
    held_accounts=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="held"]
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\n🚨 بلاغات الحسابات: {len(account_disputes)}\n🛍 طلبات BoomPay معلقة: {len(bp)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":"💰 أرباح المنصة","callback_data":"admin_profit"}],
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":f"🚨 بلاغات الحسابات ({len(account_disputes)})","callback_data":"admin_account_disputes"}],
        [{"text":f"🔐 حسابات تحت الضمان ({len(held_accounts)})","callback_data":"admin_account_escrows"}],
        [{"text":"📂 إدارة الأقسام","callback_data":"admin_cats"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":f"💸 عمولة السوق: {get_marketplace_commission_rate():g}%","callback_data":"admin_commission"}],
        [{"text":"💳 الحد الأدنى للشحن","callback_data":"admin_topup_limits"}],
        [{"text":f"🌍 البيع: {'لجميع الدول' if get_marketplace_selling_scope() == 'all' else 'للمصريين فقط'} — تغيير","callback_data":"admin_sell_scope_toggle"}],
        [{"text":f"🏧 نطاق السحب: {'جميع المستخدمين' if get_withdrawal_scope() == 'all' else 'المصريون فقط'} — تغيير","callback_data":"admin_withdraw_scope_toggle"}],
        [{"text":"👤 إدارة حسابات المستخدمين","callback_data":"admin_account_manage"}],
        [{"text":"🗂 تصنيف منتجات المتجر","callback_data":"admin_boompay_categories"}],
        [{"text":"🔐 إعدادات مزود BoomPay","callback_data":"admin_boompay"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
        [{"text":"🔔 إرسال إشعار لمستخدم","callback_data":"admin_notify_user"}],
        [{"text":"🗑 مسح كل المنتجات","callback_data":"admin_wipe"}],
    ])

def handle_cb(uid, chat_id, msg_id, data, chat_type=""):
    admin_prefixes = ("admin_","adisp_release:","adisp_refund:","adisp_view:","aescrow_view:","aescrow_retry:","account_edit:","account_delete_confirm:","account_delete:","bp_admin_","bp_admin_done:","bp_admin_no:","cat_view:","cat_toggle:","cat_del:","cat_rename:","cat_emoji:","cat_add_new","ao_ok:","ao_no:","mcat:","mprod:","mdel:","medit_","as_ok:","as_no:","at_ok:","at_no:","aw_ok:","aw_no:","del:")
    if data.startswith(admin_prefixes) and not is_admin(uid):
        edit(chat_id, msg_id, "❌ انت مش أدمن.")
        return
    if data=="admin_profit":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة؛ لا يمكن حساب الأرباح بأمان.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        report = get_platform_profit_report()
        body = (
            "💰 <b>أرباح منصة Hoot Pay</b>\\n\\n"
            "<b>صافي الربح المسجل:</b>\\n"
            f"🇪🇬 {format_currency_amount(report['totals']['EGP'], 'EGP')}\\n"
            f"🌍 {format_currency_amount(report['totals']['USD'], 'USD')}\\n\\n"
            "<b>تفصيل مصادر الربح:</b>\\n"
            f"• عمولات سوق المستخدمين والحسابات: {format_currency_amount(report['commissions']['EGP'], 'EGP')} + {format_currency_amount(report['commissions']['USD'], 'USD')}\\n"
            f"• عمولة منتجات المنصة بنفس نسبة البائعين: {format_currency_amount(report['platform_product_commissions']['EGP'], 'EGP')} + {format_currency_amount(report['platform_product_commissions']['USD'], 'USD')}\\n"
            f"• هامش طلبات BoomPay المكتملة: {format_currency_amount(report['boompay']['EGP'], 'EGP')} + {format_currency_amount(report['boompay']['USD'], 'USD')}\\n"
            f"• طلبات BoomPay المحسوبة: {report['boompay_orders']}\\n\\n"
            "<b>مبيعات منتجات المتجر:</b>\\n"
            f"• إجمالي المبيعات المسجل: {format_currency_amount(report['product_sales']['EGP'], 'EGP')} + {format_currency_amount(report['product_sales']['USD'], 'USD')}\\n"
            "عمولة منتجات المنصة تُحسب بنفس نسبة عمولة البائعين وقت إتمام الطلب، وتُضاف لصافي الربح؛ إجمالي المبيعات معروض منفصلًا.\\n"
            "إيداعات العملاء وأرصدتهم المحجوزة والسحوبات ليست أرباحًا للمنصة.\\n"
            + (f"\\n⚠️ توجد {report['unclassified_boompay_orders']} طلبات BoomPay مكتملة قديمة تعذر حساب هامشها لغياب بيانات تكلفة أو سعر صرف كافٍ." if report['unclassified_boompay_orders'] else "")
        )
        edit(chat_id, msg_id, body, [[{"text":"🔄 تحديث الأرباح","callback_data":"admin_profit"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_wipe":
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
        if not redis or REDIS_DOWN:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة."); return
        orders=get_boompay_pending()
        if not orders:
            edit(chat_id,msg_id,"📦 لا توجد طلبات BoomPay معلقة.",[[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]]); return
        kb=[]
        status_lines=[]
        for order in orders[:20]:
            oid = str(order.get("oid", ""))
            name = str(order.get("name", "منتج"))[:55]
            status_lines.append(
                f"• <code>{esc(oid)}</code> — {esc(name)}: "
                + esc(boompay_admin_order_status_label(order))
            )
            can_complete, can_reject = boompay_admin_order_actions(order)
            label=f"{name} — {format_currency_amount(order.get('price',0),order.get('price_currency','EGP'))} — {order.get('uid','')}"
            if can_complete:
                kb.append([{"text":"✅ تسجيل التسليم: "+label[:35],"callback_data":"bp_admin_done:"+oid}])
            if can_reject:
                kb.append([{"text":"❌ رفض واسترجاع: "+oid,"callback_data":"bp_admin_no:"+oid}])
        kb.append([{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}])
        body = (
            "📦 <b>طلبات BoomPay المعلقة</b>\n\n"
            + "\n".join(status_lines)
            + "\n\nالتسليم اليدوي متاح للطلبات غير المرسلة فقط، أو لتسجيل بيانات التسليم بعد تأكيد اكتمال الطلب لدى المزود. "
              "لا ترفض أو تسترد طلبًا أرسله المزود أو كانت نتيجة إرساله غير مؤكدة."
        )
        edit(chat_id,msg_id,body,kb)
    elif data.startswith("bp_admin_done:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة بيانات التسليم متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status != "COMPLETED"
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن تسجيل التسليم يدويًا قبل تأكيد أن BoomPay أكمل الطلب. راجع حالة الطلب لدى المزود أولًا.")
            return
        save_state(uid,{"step":"boompay_fulfill","oid":oid})
        customer_data=decrypt_boompay_customer_data(order)
        if order.get("customer_data_enc") and customer_data is None:
            edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات العميل. لا تكمل تنفيذ الطلب؛ راجع BOOMPAY_ENCRYPTION_SECRET وإعدادات التشفير أولًا.")
            return
        if isinstance(customer_data,dict):
            customer_lines="\\n".join("• "+esc(k)+": "+esc(v) for k,v in customer_data.items())
        elif isinstance(customer_data,str):
            customer_lines=esc(customer_data)
        else:
            customer_lines=""
        provider_ref_hint = ""
        if submission_state == "accepted":
            provider_ref_hint = (
                "\\n\\nمرجع BoomPay المؤكد: <code>"
                + esc(order.get("provider_order_code") or "")
                + "</code>\\nلازم تستخدم نفس المرجع حرفيًا."
            )
        edit(chat_id,msg_id,"📋 <b>بيانات العميل للطلب</b>\\n"+(customer_lines or "لا توجد بيانات إضافية.")+provider_ref_hint+"\\n\\nابعت: مرجع الطلب عند المزود ثم | ثم بيانات التسليم للعميل.\\nمثال: BP-123 | كود التفعيل")
    elif data.startswith("bp_admin_no:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة طلبات BoomPay متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status not in ("FAILED", "CANCELLED")
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض/استرداد الطلب إلا بعد تأكيد BoomPay لحالة FAILED أو CANCELLED. راجع حالة الطلب لدى المزود أولًا.")
            return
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
             boompay_store_keyboard(snapshot, page, category, uid))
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
             boompay_store_keyboard(snapshot, 0, category, uid))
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
             boompay_store_keyboard(snapshot, page, viewer_uid=uid))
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
            f"💵 السعر: <b>{esc(boompay_display_price(item, uid))}</b>",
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
            ("instructions", "📌 تعليمات الحصول على 2FA OTP"),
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
            "⚡ عند تأكيد الشراء يتم خصم الرصيد ويبدأ تجهيز طلبك مباشرة.",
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
        try:
            required_fields=customer_input_fields(item)
        except ValueError:
            edit(chat_id,msg_id,"⚠️ بيانات المنتج غير مكتملة أو غير متوافقة. لم يتم حجز أي مبلغ."); return
        if required_fields:
            save_state(uid,{"step":"boompay_customer_data","product_index":index,"catalog_version":version,"fields":required_fields,"values":{},"field_index":0})
            edit(chat_id,msg_id,f"📝 المنتج يحتاج بيانات قبل تأكيد الحجز.\\nاكتب قيمة: <b>{esc(required_fields[0])}</b>\\nلن يتم خصم أي مبلغ إلا بعد استكمال البيانات.")
            return
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version)
        if error:
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","currency":"⚠️ عملة المحفظة غير مؤكدة. لم يتم الخصم.","fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.", "scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            edit(chat_id,msg_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        edit(chat_id,msg_id,f"✅ تم استلام طلبك وحجز {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}.\n\n🛍 {esc(order['name'])}\n🆔 رقم الطلب: <code>{esc(order['oid'])}</code>\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.\nالطلب في انتظار مراجعة الإدارة وتنفيذه.")
        send(ADMIN_ID,f"📦 <b>طلب BoomPay يدوي جديد</b>\nالمنتج: {esc(order['name'])}\nسعر العميل: {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}\nالعميل: {esc(uid)}\nرقم الطلب: <code>{esc(order['oid'])}</code>\nتكلفة المزود: ${esc(order['provider_usd'])}\nمرجع سعر المزود: {esc(order['fx_rate'])} بتاريخ {esc(order['fx_date'])}\nمرجع تحويل محفظة العميل: {esc(order.get('wallet_fx_rate',1))} بتاريخ {esc(order.get('wallet_fx_date',''))}")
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
    elif data=="admin_topup_limits":
        egp_min = get_minimum_topup("EGP")
        usd_min = get_minimum_topup("USD")
        edit(chat_id, msg_id,
             "💳 <b>الحد الأدنى للشحن</b>\\n\\n"
             f"🇪🇬 المصريون: <b>{format_currency_amount(egp_min, 'EGP')}</b>\\n"
             f"🌍 غير المصريين: <b>{format_currency_amount(usd_min, 'USD')}</b>\\n\\n"
             "ملحوظة: وسائل الشحن المتاحة حاليًا بالجنيه المصري فقط؛ حد الدولار محفوظ وجاهز لتطبيقه عند إضافة وسيلة شحن بالدولار.\\n\\n"
             "اختر العملة التي تريد تغيير حدها الأدنى:",
             [[{"text":"✏ تغيير حد المصريين (EGP)","callback_data":"admin_topup_min_egp"}],
              [{"text":"✏ تغيير حد غير المصريين (USD)","callback_data":"admin_topup_min_usd"}],
              [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data in ("admin_topup_min_egp", "admin_topup_min_usd"):
        currency = "EGP" if data.endswith("_egp") else "USD"
        save_state(uid, {"step": "admin_min_topup", "currency": currency})
        edit(chat_id, msg_id,
             f"ابعت الحد الأدنى الجديد للشحن بعملة {currency}.\\n"
             f"الحد الحالي: {format_currency_amount(get_minimum_topup(currency), currency)}\\n"
             "لازم يكون رقم أكبر من صفر، ويمكنك استخدام الكسور.",
             [[{"text":"⬅ إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}]])
    elif data=="admin_commission":
        rate=get_marketplace_commission_rate()
        total_egp=get_marketplace_commission_total("EGP")
        total_usd=get_marketplace_commission_total("USD")
        save_state(uid, {"step":"market_commission"})
        edit(chat_id, msg_id, f"💸 <b>إعداد عمولة سوق المستخدمين</b>\n\nالنسبة الحالية: <b>{rate:g}%</b>\nإجمالي العمولات المسجلة: <b>{format_currency_amount(total_egp,'EGP')} + {format_currency_amount(total_usd,'USD')}</b>\n\nابعت النسبة الجديدة من 0 إلى 100.\nمثال: 10 أو 7.5", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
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
    elif data=="admin_account_escrows":
        held=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not held:
            edit(chat_id,msg_id,"لا توجد حسابات تحت الضمان حاليًا.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in held:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🔐 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"aescrow_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🔐 <b>حسابات تحت ضمان 24 ساعة: {len(held)}</b>",kb)
    elif data.startswith("aescrow_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="held"),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد تحت الضمان."); return
        remaining=max(0,int(order.get("escrow_until") or 0)-int(time.time()))
        details=(f"🔐 <b>حساب تحت الضمان</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ المحجوز: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nالمتبقي: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة")
        edit(chat_id,msg_id,details,[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}],[{"text":"⬅ حسابات تحت الضمان","callback_data":"admin_account_escrows"}]])
    elif data=="admin_account_disputes":
        disputes=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="disputed"]
        if not disputes:
            edit(chat_id,msg_id,"✅ لا توجد بلاغات حسابات معلقة.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in disputes:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🚨 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"adisp_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🚨 <b>بلاغات الحسابات المعلقة: {len(disputes)}</b>\nاختر بلاغًا لمراجعته:",kb)
    elif data.startswith("adisp_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="disputed"),None)
        if not order:
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        details=(f"🚨 <b>بلاغ حساب</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nوقت البلاغ: {esc(order.get('dispute_at','غير متاح'))}")
        edit(chat_id,msg_id,details,[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}],[{"text":"⬅ البلاغات","callback_data":"admin_account_disputes"}]])
    elif data=="admin_orders":
        lst=get_list("hootpay:pending_orders")
        regular_orders=[x for x in lst if not x.get("account_sale")]
        held_accounts=[x for x in lst if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not regular_orders:
            edit(chat_id,msg_id,f"📦 لا توجد طلبات متجر عادية معلقة.\nحسابات تحت ضمان 24 ساعة: {len(held_accounts)}.\nالبلاغات تُراجع من زر بلاغات الحسابات.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for i,x in enumerate(regular_orders):
            kb.append([{"text":f"✅ تأكيد - {esc(x['name'])[:20]} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}","callback_data":f"ao_ok:{x.get('oid', i)}"}])
            kb.append([{"text":f"❌ رفض - ID: {esc(x['uid'])}","callback_data":f"ao_no:{x.get('oid', i)}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"📦 <b>طلبات المتجر العادية المعلقة: {len(regular_orders)}</b>\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\nحسابات المستخدمين لا تُسوّى من هذه الشاشة.",kb)
        for i,x in enumerate(regular_orders):
            send(ADMIN_ID,f"📦 <b>طلب شراء #{i}</b>\n\n🛒 <b>المنتج:</b> {esc(x['name'])}\n💰 <b>المبلغ على المشتري:</b> {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\n💵 <b>سعر البائع:</b> {esc(format_currency_amount(x.get('seller_gross',x['price']),x.get('seller_currency','EGP')))}\n🆔 <b>ID العميل:</b> {esc(x['uid'])}\n📦 <b>ID المنتج:</b> {esc(x['pid'])}")
    elif data.startswith("ao_ok:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⏳ حسابات المستخدمين لا تُسوّى يدويًا قبل انتهاء ضمان الـ24 ساعة. استخدم مراجعة البلاغات عند وجود مشكلة."); return
        if x.get("seller"):
            settled=settle_marketplace_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم تتم التسوية المالية. تأكد من اتصال Upstash Redis، ولم يتم اعتماد البيع. راجع حالة الطلب قبل المحاولة مرة أخرى."); return
            gross=round(float(x.get("seller_gross",x["price"])),2)
            currency=str(x.get("seller_currency") or "EGP")
            rate=float(x.get("commission_rate", 10))
            fee=round(gross*rate/100,2)
            seller_net=round(gross-fee,2)
            send(str(x["seller"]), f"💰 تم بيع حسابك: {esc(x['name'])}\nسعر البيع: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك: {esc(format_currency_amount(seller_net,currency))}")
        else:
            settled=settle_regular_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم يتم تأكيد الطلب. تعذر تحديث الرصيد والطلب بأمان؛ لم يتم اعتماد أي تغيير."); return
        buyer_currency=str(x.get("buyer_currency") or "EGP")
        send(str(x["uid"]), f"✅ <b>تم اكتمال طلبك!</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],buyer_currency))} اتخصمت من رصيدك\n\nللاستلام تواصل مع الدعم: {SUPPORT}")
        edit(chat_id, msg_id, f"✅ تم تأكيد الطلب وخصم {esc(format_currency_amount(x['price'],buyer_currency))} من العميل {esc(x['uid'])}.")
    elif data.startswith("ao_no:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض حساب تم تسليمه تلقائيًا من شاشة الطلبات العادية. استخدم مراجعة بلاغات الحسابات."); return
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
        send(str(x["uid"]), f"❌ <b>تم رفض طلبك</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} رجعت لرصيدك\n\nتواصل مع الدعم لمعرفة السبب: {SUPPORT}")
        edit(chat_id, msg_id, f"❌ تم رفض الطلب ورجعت الفلوس للعميل {esc(x['uid'])}.")
    elif data.startswith("acc_report:"):
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 الإبلاغ عن مشكلة متاح من المحادثة الخاصة فقط."); return
        order_id=data.split(":",1)[1]
        result=report_marketplace_account_issue(uid,order_id)
        if result==1:
            order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),{})
            send(ADMIN_ID,f"🚨 <b>بلاغ على حساب مباع</b>\nالحساب: {esc(order.get('name'))}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالطلب: <code>{esc(order_id)}</code>\nتم إيقاف التسوية التلقائية لحين مراجعة البلاغ.",[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}]])
            edit(chat_id,msg_id,"🚨 تم تسجيل بلاغك وإيقاف صرف مستحقات البائع. الإدارة ستراجع المشكلة وتتواصل معك.")
        elif result==2: edit(chat_id,msg_id,"تم تسجيل بلاغك بالفعل، ومستحقات البائع ما زالت موقوفة لحين المراجعة.")
        elif result==-5: edit(chat_id,msg_id,"انتهت مدة الضمان؛ تواصل مع الدعم إذا ظهرت مشكلة.")
        else: edit(chat_id,msg_id,"تعذر تسجيل البلاغ. تأكد أن الطلب يخصك وأنه ما زال داخل مدة الضمان.")
    elif data.startswith("aescrow_retry:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="held":
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد في حالة ضمان."); return
        remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
        scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
        if scheduled=="accepted": edit(chat_id,msg_id,"✅ تمت إعادة جدولة تحرير مستحقات الحساب بعد انتهاء مدة الضمان.")
        else: edit(chat_id,msg_id,"⚠️ لم نتأكد من جدولة QStash. الأموال ما زالت محجوزة ولم يتم صرفها.")
    elif data.startswith("adisp_release:") or data.startswith("adisp_refund:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="disputed":
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        if data.startswith("adisp_release:"):
            resolved=resolve_marketplace_account_dispute(order_id)
            if resolved!=1:
                edit(chat_id,msg_id,"⚠️ تعذر إغلاق البلاغ بأمان. الأموال ما زالت محجوزة."); return
            remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
            scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
            send(str(order["uid"]),"✅ راجعت الإدارة بلاغك وأغلقت البلاغ. يستمر ضمان الحساب حتى اكتمال 24 ساعة من وقت الشراء.")
            send(str(order["seller"]),"✅ تمت مراجعة بلاغ المشتري وإغلاقه. مستحقاتك ستُحرر بعد اكتمال مدة الضمان الأصلية البالغة 24 ساعة.")
            if scheduled=="accepted":
                edit(chat_id,msg_id,"✅ تم إغلاق البلاغ. سيظل المبلغ محجوزًا حتى نهاية الـ24 ساعة الأصلية.")
            else:
                edit(chat_id,msg_id,"⚠️ تم إغلاق البلاغ لكن لم نتأكد من إعادة جدولة QStash. المبلغ ما زال محجوزًا؛ استخدم زر إعادة الجدولة من حسابات تحت الضمان.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}]])
        else:
            settled=settle_marketplace_order_atomic(order,"rejected",True)
            if settled==2: edit(chat_id,msg_id,"الطلب اتعالج بالفعل."); return
            if settled!=1: edit(chat_id,msg_id,"⚠️ تعذرت إعادة المبلغ بأمان. لم تتغير الأرصدة؛ حاول بعد التأكد من قاعدة البيانات."); return
            send(str(order["uid"]),f"↩️ قررت الإدارة رد مبلغ الحساب {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))} إلى رصيدك.")
            send(str(order["seller"]),"⚠️ قررت الإدارة إلغاء البيع ورد المبلغ للمشتري. الحساب لن يعود تلقائيًا للمخزون لأن بياناته تم تسليمها.")
            edit(chat_id,msg_id,"↩️ تم رد المبلغ للمشتري دون إعادة الحساب للمخزون.")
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
            kb.append([{"text":f"{p['emoji']} {esc(p['name'])} - {esc(format_currency_amount(p['price'],p.get('price_currency','EGP')))} | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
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
    elif data=="admin_account_manage":
        save_state(uid, {"step":"account_manage_lookup"}); edit(chat_id, msg_id, "👤 ابعت كود الحساب اللي عايز تعدّل وصفه أو تحذفه. مثال: ACC-ABC123")
    elif data.startswith("account_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو لم يعد متاحًا."); return
        save_state(uid,{"step":"account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 الوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("account_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف الحساب <code>{esc(code)}</code>؟",[[{"text":"نعم، احذف الحساب","callback_data":f"account_delete:{pid}"}],[{"text":"إلغاء","callback_data":"admin_account_manage"}]])
    elif data.startswith("account_delete:"):
        pid=data.split(":",1)[1]
        removed=delete_products_atomic("id",pid)
        if removed is None: edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed < 0: edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلق عليه. عالج الطلب أولًا."); return
        if removed == 0: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب.",[[{"text":"إدارة حساب آخر","callback_data":"admin_account_manage"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_sell_scope_toggle":
        current = get_marketplace_selling_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_marketplace_selling_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد البيع في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع الدول'
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق البيع إلى: <b>{label}</b>.\n\nنطاق السحب مستقل ويمكن تغييره من لوحة الأدمن. الشراء متاح للجميع.", [[{"text":"🔄 تغيير نطاق البيع مرة أخرى","callback_data":"admin_sell_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_withdraw_scope_toggle":
        current = get_withdrawal_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_withdrawal_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد السحب في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع المستخدمين'
        extra = "وسائل السحب الحالية (فودافون كاش واتصالات كاش) ما زالت بالجنيه المصري فقط؛ المحافظ الدولارية لن تتمكن من إرسال طلب سحب حتى إضافة وسيلة دولارية." if target == 'all' else "لن يظهر زر السحب إلا للمصريين أصحاب الدولة المؤكدة."
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق السحب إلى: <b>{label}</b>.\n\n{extra}\n\nسيتم تحديث قائمة المستخدم عند عرضها له من جديد.", [[{"text":"🔄 تغيير نطاق السحب مرة أخرى","callback_data":"admin_withdraw_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_back": admin_panel(chat_id)
    elif data=="menu_my_products":
        products=get_seller_account_products(uid)
        if not products:
            edit(chat_id,msg_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن.",[[{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}]]); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}])
        edit(chat_id,msg_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard)
    elif data.startswith("myacc_prod:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك أو لم يعد متاحًا.",[[{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}]]); return
        edit(chat_id,msg_id,account_product_card(product,uid),[
            [{"text":"✏️ تعديل الوصف","callback_data":f"myacc_edit:{pid}"}],
            [{"text":"🗑 حذف الحساب نهائيًا","callback_data":f"myacc_delete_confirm:{pid}"}],
            [{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}],
        ])
    elif data.startswith("myacc_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك تعديل هذا الحساب أو أنه لم يعد متاحًا."); return
        save_state(uid,{"step":"my_account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 <b>تعديل وصف الحساب</b>\\nالكود: <code>{esc(product.get('account_code') or ('ACC-'+str(pid)[-10:].upper()))}</code>\\nالوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("myacc_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك حذف هذا الحساب أو أنه لم يعد متاحًا."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف حسابك <code>{esc(code)}</code> نهائيًا من السوق؟",[
            [{"text":"نعم، احذف الحساب","callback_data":f"myacc_delete:{pid}"}],
            [{"text":"إلغاء","callback_data":f"myacc_prod:{pid}"}],
        ])
    elif data.startswith("myacc_delete:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك."); return
        removed=delete_products_atomic("id",pid,owner_uid=uid)
        if removed is None:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed == -2:
            edit(chat_id,msg_id,"❌ لا يمكنك حذف حساب لا تملكه."); return
        if removed < 0:
            edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلّق عليه. لم يتم حذف أي شيء."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب نهائيًا من السوق." if removed else "الحساب غير موجود أو تم حذفه بالفعل.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]])
    elif data=="menu_accounts":
        kb = accounts_categories_kb()
        if len(kb) == 1:
            edit(chat_id, msg_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        edit(chat_id, msg_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb)
    elif data.startswith("acc_cat:"):
        category = data.split(":", 1)[1]
        products = get_account_products(category)
        if not products:
            edit(chat_id, msg_id, "لا توجد حسابات متاحة في هذا القسم حاليًا.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        keyboard = []
        for product in products:
            keyboard.append([{"text": f"👤 {category} — {product_price_label(product, uid)}", "callback_data": f"acc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}])
        edit(chat_id, msg_id, f"👤 <b>حسابات {esc(category)}</b>\\nاختر حسابًا لعرض وصفه وسعره:", keyboard)
    elif data.startswith("acc_prod:"):
        pid = data.split(":", 1)[1]
        product = next((p for p in get_account_products() if str(p.get("id")) == pid), None)
        if not product:
            edit(chat_id, msg_id, "الحساب غير متاح أو تم بيعه.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        edit(chat_id, msg_id, account_product_card(product, uid), [
            [{"text":"🛒 شراء الحساب","callback_data":f"buy:{pid}"}],
            [{"text":"⬅ رجوع للقسم","callback_data":f"acc_cat:{product['cat']}"}],
        ])
    elif data=="menu_home":
        edit(chat_id, msg_id, "🏠 <b>القائمة الرئيسية</b>\\nاستخدم الأزرار بالأسفل لاختيار الخدمة.")
    elif data=="menu_shop":
        kb=cats_kb()
        if not kb: edit(chat_id, msg_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        edit(chat_id, msg_id, "🛍 <b>دليل المتجر</b>\nاختر القسم المناسب لك:", kb)
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {esc(p['name'])} - {esc(product_price_label(p, uid))}","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {esc(cat)}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p, viewer_uid=uid), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ الشراء متوقف مؤقتًا لحماية الأرصدة. قاعدة البيانات غير متاحة، حاول لاحقًا."); return
        pid=data[4:]
        selected_product=next((p for p in get_products() if str(p.get("id"))==str(pid)),None)
        if selected_product and selected_product.get("seller") and (selected_product.get("seller_platform") or selected_product.get("account_credentials_enc")) and chat_type!="private":
            edit(chat_id,msg_id,"🔒 شراء الحسابات واستلام بيانات الدخول متاحان في المحادثة الخاصة مع البوت فقط."); return
        order, error=purchase_product_atomic(uid, pid, uuid.uuid4().hex[:16])
        if error:
            messages={
                "account_credentials":"⚠️ بيانات تسليم الحساب أو إعداد التشفير غير مكتملة. لم يتم خصم أي مبلغ.",
                "escrow_not_configured":"⚠️ نظام ضمان وتسوية الـ24 ساعة غير جاهز حاليًا. لم يتم خصم أي مبلغ؛ حاول لاحقًا.",
                "balance":"❌ رصيدك مش كافي لإتمام الشراء.",
                "stock":"🔴 المنتج خلص.",
                "product":"المنتج مش موجود.",
                "self":"❌ مينفعش تشتري الحساب اللي انت عارضه للبيع.",
                "price":"⚠️ سعر المنتج غير صالح. تواصل مع الدعم.",
                "currency":"⚠️ عملة المحفظة أو المنتج غير متوافقة. لم يتم الخصم.",
                "product_changed":"⚠️ بيانات المنتج تغيرت أثناء الشراء. لم يتم الخصم؛ افتح المنتج مرة أخرى.",
                "fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.",
                "database":"⚠️ تعذر إتمام الشراء بأمان بسبب مشكلة في قاعدة البيانات. لم يتم تنفيذ العملية."
            }
            edit(chat_id, msg_id, messages.get(error, "⚠️ تعذر إتمام الشراء. حاول مرة أخرى."))
            return
        if order.get("account_sale"):
            scheduled=publish_marketplace_account_escrow_release(order["oid"],86400)
            if scheduled=="rejected":
                rollback=settle_marketplace_order_atomic(order,"rejected",True)
                if rollback==1:
                    edit(chat_id,msg_id,"⚠️ تعذر جدولة ضمان الـ24 ساعة. تم إلغاء الشراء وإرجاع المبلغ بالكامل؛ لم يتم تسليم الحساب.")
                    return
                send(ADMIN_ID,f"🚨 تعذر جدولة ضمان الحساب {esc(order.get('oid'))} وفشل الإلغاء الآمن. راجع الطلب فورًا.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            elif scheduled=="uncertain":
                send(ADMIN_ID,f"⚠️ نتيجة جدولة ضمان الحساب {esc(order.get('oid'))} غير مؤكدة. اضغط لإعادة الجدولة الآمنة أو تحقق من QStash.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            edit(chat_id,msg_id,"✅ <b>تم شراء الحساب وحجز المبلغ في الضمان لمدة 24 ساعة.</b>\n\nبيانات الحساب أصبحت متاحة في «📋 طلباتي». يمكنك الإبلاغ عن مشكلة خلال مدة الضمان.")
            send(str(order["seller"]),f"💰 تم بيع حسابك {esc(order['name'])}. مستحقاتك محجوزة لمدة 24 ساعة حتى انتهاء الضمان، والعمولة 10%.")
            send(ADMIN_ID,f"🔐 <b>بيع حساب بضمان 24 ساعة</b>\nالحساب: {esc(order['name'])}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالمبلغ: {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))}\nينتهي الضمان: {esc(time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(order['escrow_until'])))}\nالطلب: <code>{esc(order['oid'])}</code>")
        else:
            edit(chat_id, msg_id, f"⏳ <b>تم استلام طلبك وهو في انتظار تأكيد الأدمن</b>\\n\\n🛒 {esc(order['name'])}\\n💰 {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n🔒 اتحجزت من رصيدك ومش هتقدر تستخدمها لحد ما يتأكد الطلب او يترفض")
            send(ADMIN_ID, f"📦 <b>طلب شراء جديد</b>\\n\\n🛒 {esc(order['name'])}\\n💰 المشتري: {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n💵 البائع: {esc(format_currency_amount(order.get('seller_gross',order['price']), order.get('seller_currency','EGP')))}\\n🆔 ID العميل: {esc(uid)}\\n📦 ID المنتج: {esc(pid)}")
    elif data=="menu_topup":
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "🌍 شحن المحافظ بالدولار غير متاح حاليًا؛ لم يتم عرض وسائل شحن مصرية على حسابك."); return
        edit(chat_id, msg_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "⚠️ وسائل الشحن دي متاحة لمحافظ الجنيه المصري فقط."); return
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; num=VOD_NUMBER if data=="topup_vod" else ETS_NUMBER; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"حول على الرقم ده:\n{num}\n\nاكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            edit(chat_id, msg_id, scope_message); return
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            edit(chat_id,msg_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>\nاكتب اسم المنصة عشان الحساب ينزل في قسمها الصحيح.\nمثال: Facebook أو Instagram أو Gmail أو TikTok.")
    elif data=="menu_withdraw":
        if not can_access_withdrawal(uid): edit(chat_id, msg_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": edit(chat_id, msg_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 <b>اكتب مبلغ السحب بالجنيه:</b>\n\nالحد الأدنى للسحب 100 جنيه، ومبلغ السحب يكون بمضاعفات 100 فقط: 100 أو 200 أو 300 أو 400 وهكذا. لو رصيدك 150 جنيه تقدر تسحب 100 فقط ويتبقى 50 في رصيدك.")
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
            kb.append([{"text":f"✅ قبول {esc(item.get('platform',''))} - {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}","callback_data":f"as_ok:{oid}"},{"text":"❌ رفض","callback_data":f"as_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
        for item in lst:
            credentials=decrypt_account_credentials(item.get("credentials_enc")) or {}
            send(ADMIN_ID, f"📦 <b>طلب بيع {esc(item.get('oid',''))}</b>\n\n🖥 <b>المنصة:</b> {esc(item.get('platform',''))}\n👤 <b>اليوزر:</b> {esc(credentials.get('username','تعذر فك التشفير'))}\n🔑 <b>الباسورد:</b> {esc(credentials.get('password','غير متاح'))}\n📧 <b>الريكفري:</b> {esc(credentials.get('recovery','غير متاح'))}\n💰 <b>السعر:</b> {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}\n📝 <b>الوصف:</b> {esc(item.get('desc',''))}\n🆔 <b>من:</b> {esc(item.get('uid',''))}")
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
            if not _qstash_configuration_ready():
                edit(chat_id,msg_id,"⚠️ لا يمكن قبول الحساب قبل اكتمال إعداد QStash المسؤول عن تحرير مستحقات البائع بعد 24 ساعة. لم يتم نشر الحساب."); return
            cat=find_cat(pending.get("platform",""), include_hidden=True) or pending.get("platform","TikTok")
            product_id="u"+uuid.uuid4().hex[:12]
            credentials_enc=pending.get("credentials_enc")
            if not credentials_enc or decrypt_account_credentials(credentials_enc) is None:
                edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات الحساب. لم يتم قبول الحساب أو نشره."); return
            username_hash=str(pending.get("username_hash") or "")
            product={"id":product_id,"account_code":"ACC-"+uuid.uuid4().hex[:12].upper(),"name":f"{cat} - {pending.get('desc','حساب')[:25]}","cat":cat,"price":float(pending.get("price",100)),"price_currency":pending.get("price_currency") or "EGP","stock":1,"desc":pending.get("desc",""),"emoji":cat_emoji(cat),"seller":str(pending["uid"]),"seller_platform":pending.get("platform",""),"seller_username_hash":username_hash,"account_credentials_enc":credentials_enc}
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
    if not is_country_confirmed(uid): send_country_prompt(chat_id); return
    if text in ("🏪 BoomPay","BoomPay","/boompay"):
        send(chat_id, "افتح 🏠 القائمة لاختيار القسم والمنتج."); return
    if text in ("📦 منتجاتي","منتجاتي"):
        products=get_seller_account_products(uid)
        if not products:
            send(chat_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن."); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        send(chat_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard); return
    if text in ("👤 الحسابات","الحسابات"):
        kb = accounts_categories_kb()
        if len(kb) == 1:
            send(chat_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        send(chat_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb); return
    if text in ("🏠 القائمة","القائمة"):
        kb=cats_kb()
        if not kb: send(chat_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", kb); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        if currency not in ("EGP", "USD"):
            send(chat_id, "⚠️ عملة محفظتك غير مؤكدة. تواصل مع الدعم قبل أي عملية مالية."); return
        send(chat_id, f"💰 <b>رصيدك</b> — العملة: <b>{currency}</b>\n\n🟣 شحن متاح: {format_currency_amount(u['topup'], currency)}\n🟢 أرباح متاحة: {format_currency_amount(u['earnings'], currency)}\n🔒 محجوز لطلبات معلقة: {format_currency_amount(u.get('held',0), currency)}\n\n🛒 المتاح للشراء = شحن + أرباح\n🏧 السحب: {('لجميع المستخدمين' if get_withdrawal_scope() == 'all' else 'للمصريين فقط')}. وسائل السحب الحالية بالجنيه المصري فقط."); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid)
        po=[x for x in get_list("hootpay:pending_orders") if str(x.get("uid"))==str(uid)]
        bp_pending=[x for x in get_boompay_pending() if str(x.get("uid"))==str(uid)]
        bp_history=[x for x in get_list(BOOMPAY_HISTORY_KEY) if str(x.get("uid"))==str(uid)]
        if chat_type!="private" and (any(x.get("account_sale") for x in po) or any(o.get("account_sale") for o in u.get("orders",[]))):
            send(chat_id,"🔒 بيانات الحسابات المشتراة لا تظهر إلا في المحادثة الخاصة مع البوت. افتح البوت بشكل خاص ثم اضغط «📋 طلباتي»."); return
        txt=""
        report_buttons=[]
        if po:
            for x in po:
                if x.get("account_sale"):
                    state=("بلاغ قيد المراجعة" if x.get("escrow_status")=="disputed" else ("انتهت مدة الضمان - جارٍ اعتماد البيع" if int(x.get("escrow_until") or 0)<=int(time.time()) else "ضمان 24 ساعة"))
                    txt+=f"🔐 <b>{esc(x.get('name'))}</b> — {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\nالحالة: {state}\nكود الحساب: <code>{esc(x.get('account_code',''))}</code>"
                    txt+=account_delivery_text(x)
                    if x.get("escrow_status")=="held" and int(x.get("escrow_until") or 0)>int(time.time()):
                        remaining=max(0,int(x["escrow_until"])-int(time.time()))
                        txt+=f"\n⏳ متبقي تقريبًا: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة\n"
                        report_buttons.append([{"text":"🚨 الإبلاغ عن مشكلة في الحساب","callback_data":f"acc_report:{x.get('oid')}"}])
                    txt+="\n\n"
                else:
                    txt+=f"- {esc(x['name'])} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} (معلق)\n"
            txt+="\n"
        if bp_pending: txt+="🛍 <b>طلباتك المعلقة:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} (تنفيذ يدوي — {esc(x.get('oid'))})" for x in bp_pending])+"\n\n"
        if u["orders"]:
            txt+="✅ <b>طلبات مكتملة:</b>\n"
            for o in u["orders"]:
                txt+=f"- {esc(o['name'])} - {esc(format_currency_amount(o['price'],o.get('currency',u.get('wallet_currency') or 'EGP')))}\n"
                if o.get("account_sale"):
                    txt+=f"كود الحساب: <code>{esc(o.get('account_code',''))}</code>{account_delivery_text(o)}\n"
        if bp_history:
            txt+="📚 <b>سجل BoomPay:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} — {'مكتمل' if x.get('status')=='completed' else 'مرفوض/مسترجع'}" for x in bp_history])+"\n"
            for completed in bp_history:
                if completed.get("status")=="completed":
                    delivery=decrypt_boompay_delivery(completed)
                    if delivery is None:
                        txt+=f"\n⚠️ <b>تعذر فك تشفير بيانات تسليم {esc(completed.get('name'))}.</b> البيانات لم تُعرض لحماية حسابك. تواصل مع الدعم لمراجعة إعدادات التشفير.\n"
                    elif delivery:
                        txt+=f"\n🔐 <b>بيانات تسليم {esc(completed.get('name'))}:</b>\n<code>{esc(delivery)}</code>\n"
                    else:
                        txt+=f"\n⚠️ لا توجد بيانات تسليم محفوظة للطلب {esc(completed.get('oid'))}. تواصل مع الدعم.\n"
        if not po and not bp_pending and not u["orders"] and not bp_history: txt="📦 مفيش طلبات."
        send(chat_id, txt, report_buttons if report_buttons else None); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        send(chat_id, f"👤 <b>حسابك</b>\n🆔 {esc(uid)}\n💱 العملة: <b>{currency}</b>\n🟣 شحن: {esc(format_currency_amount(u['topup'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🟢 أرباح: {esc(format_currency_amount(u['earnings'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🔒 محجوز: {esc(format_currency_amount(u.get('held',0), currency)) if currency in ('EGP','USD') else 'غير متاح'}"); return
    if text in ("💸 بيع","بيع"):
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            send(chat_id, scope_message); return
        if chat_type!="private":
            send(chat_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            send(chat_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
    if text in ("➕ شحن","شحن"):
        if get_user_currency(uid) != "EGP":
            send(chat_id, "🌍 وسائل الشحن بالدولار غير متاحة حاليًا. لن يتم عرض وسائل دفع مصرية لحسابك."); return
        send(chat_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"):
        if not can_access_withdrawal(uid): send(chat_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": send(chat_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if step in ("sell_username","sell_password","sell_recovery") and message_id:
        telegram_delete_message(chat_id,message_id)
    if step and step.startswith("sell_") and st.get("_seller_credentials_error"):
        clear_state(uid); send(chat_id,"⚠️ تعذر استعادة بيانات البيع المشفرة. ألغينا الخطوة لحماية بياناتك؛ ابدأ من جديد بعد التأكد من إعداد التشفير."); return
    if step and step.startswith("sell_") and chat_type!="private":
        clear_state(uid)
        if message_id: telegram_delete_message(chat_id,message_id)
        send(chat_id,"🔒 تم إلغاء إدخال الحساب لأن بيانات البيع لا تُرسل إلا في المحادثة الخاصة."); return
    if step and step.startswith("withdraw_") and (not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP"):
        clear_state(uid)
        send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا.")
        return
    if step and step.startswith("sell_") and not can_user_sell(uid):
        clear_state(uid)
        send(chat_id, "🇪🇬 البيع متاح للمصريين فقط حاليًا، أو تأكد من دولة حسابك.")
        return
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="boompay_customer_data":
        if chat_type != "private":
            clear_state(uid); send(chat_id,"⚠️ تم إلغاء إدخال البيانات لأن البيانات الشخصية لا تُرسل إلا في المحادثة الخاصة مع البوت."); return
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
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version,encrypted)
        if error:
            clear_state(uid)
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.","scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            send(chat_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        clear_state(uid)
        send(chat_id,"✅ تم استلام طلبك وحجز "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+".\\nالمنتج: "+esc(order["name"])+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.")
        send(ADMIN_ID,"📦 <b>طلب BoomPay يدوي جديد</b>\\nالمنتج: "+esc(order["name"])+"\\nسعر العميل: "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+"\\nالعميل: "+esc(uid)+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nتكلفة المزود: $"+esc(order["provider_usd"])+"\\nمرجع تحويل محفظة العميل: "+esc(order.get("wallet_fx_rate",1))+" بتاريخ "+esc(order.get("wallet_fx_date",""))+"\\nبيانات العميل محفوظة مشفرة.")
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
            result=settle_boompay_order_atomic(oid,"completed",reference,delivery,manual=True)
            if result==1:
                clear_state(uid)
                send(str(order["uid"]),f"✅ <b>تم تنفيذ طلبك</b>\\nالمنتج: {esc(order['name'])}\\nرقم الطلب: <code>{esc(oid)}</code>\\n\\nبيانات التسليم:\\n<code>{esc(delivery)}</code>")
                send(chat_id,f"✅ تم تسجيل التسليم للطلب {esc(oid)}.")
            elif result==2:
                clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
            elif result==-4:
                clear_state(uid); send(chat_id,"⚠️ تم إيقاف الإجراء اليدوي لأن حالة المزود لا تسمح بالتسوية المطلوبة. راجع حالة الطلب لدى BoomPay أولًا.")
            elif result==-5:
                send(chat_id,"⚠️ مرجع المزود لا يطابق المرجع المؤكد في الطلب. استخدم مرجع BoomPay المعروض حرفيًا ثم أعد إرسال بيانات التسليم.")
            else:
                send(chat_id,"⚠️ لم تتم التسوية. لم يتم اعتماد التسليم أو تحرير المبلغ؛ راجع اتصال Redis وحالة الطلب.")
            return
        reason=text.strip()[:300]
        if not reason:
            send(chat_id,"اكتب سبب الرفض."); return
        result=settle_boompay_order_atomic(oid,"rejected",reason,"",manual=True)
        if result==1:
            clear_state(uid)
            send(str(order["uid"]),f"❌ تعذر تنفيذ طلبك. تم إرجاع {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))} إلى رصيدك.\\nالسبب: {esc(reason)}")
            send(chat_id,f"✅ تم رفض الطلب وإرجاع المبلغ للعميل. رقم الطلب: {esc(oid)}")
        elif result==2:
            clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
        elif result==-4:
            clear_state(uid); send(chat_id,"⚠️ تم إيقاف الاسترداد اليدوي لأن المزود قد يكون استلم الطلب. راجع حالة الطلب لدى BoomPay أولًا.")
        else:
            send(chat_id,"⚠️ تعذر الرفض والاسترجاع بأمان. لم يتم اعتماد أي تغيير.")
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
            value=money_amount(text)
            if value is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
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
    if step=="my_account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        pid=str(st.get("pid",""))
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            clear_state(uid); send(chat_id,"❌ الحساب لم يعد ضمن منتجاتك. لم يتم تعديل أي شيء."); return
        result=update_seller_product_description_atomic(uid,pid,description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result == -4:
            clear_state(uid); send(chat_id,"❌ لا تملك صلاحية تعديل هذا الحساب."); return
        if result < 0:
            clear_state(uid); send(chat_id,"❌ تعذر تعديل الوصف. ربما تم حذف الحساب."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف حسابك بنجاح. كود الحساب لم يتغير.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]]); return
    if step=="account_manage_lookup":
        code=text.strip().upper()
        clear_state(uid)
        product=next((p for p in get_all_account_products() if str(p.get("account_code") or ("ACC-"+str(p.get("id",""))[-10:].upper())).upper()==code),None)
        if not product:
            send(chat_id,"❌ لم يتم العثور على حساب بهذا الكود."); return
        actual_code=product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper())
        send(chat_id,f"👤 <b>الحساب المطلوب</b>\\nالكود: <code>{esc(actual_code)}</code>\\nالمنصة: {esc(str(product.get('cat','')).strip())}\\nالسعر: {esc(product_price_label(product,uid))}\\nالوصف: {esc(product.get('desc',''))}",[[{"text":"✏️ تعديل الوصف","callback_data":f"account_edit:{product['id']}"}],[{"text":"🗑 حذف الحساب","callback_data":f"account_delete_confirm:{product['id']}"}]])
        return
    if step=="account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        result=update_product_field_atomic(st.get("pid"),"desc",description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result < 0:
            clear_state(uid); send(chat_id,"الحساب غير موجود أو تعذر تعديله."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف الحساب مع الاحتفاظ بكوده الثابت."); return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]
        clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {esc(target)}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج للمستخدم {esc(target)}:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="admin_min_topup":
        if not is_admin(uid):
            clear_state(uid); send(chat_id, "❌ انت مش أدمن."); return
        currency = str(st.get("currency") or "").upper()
        if currency not in ("EGP", "USD"):
            clear_state(uid); send(chat_id, "⚠️ إعداد العملة غير صالح."); return
        if not redis or REDIS_DOWN:
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير الحد الأدنى."); return
        amount = valid_amount(text.strip().replace(",", "."))
        if amount is None or not save_minimum_topup(currency, amount):
            send(chat_id, "❌ المبلغ غير صالح أو تعذر حفظه. ابعت رقمًا أكبر من صفر، بحد أقصى 1,000,000,000."); return
        clear_state(uid)
        send(chat_id, f"✅ تم تحديث الحد الأدنى للشحن إلى <b>{format_currency_amount(amount, currency)}</b>.", [[{"text":"💳 إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
        return
    if step=="topup_amount":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        amt=valid_amount(text)
        minimum = get_minimum_topup("EGP")
        if amt is None: send(chat_id, "اكتب مبلغًا صحيحًا أكبر من صفر."); return
        if amt < minimum:
            send(chat_id, f"❌ الحد الأدنى للشحن حاليًا {format_currency_amount(minimum, 'EGP')}. اكتب مبلغًا مساويًا له أو أكبر."); return
        st["amount"]=amt; st["currency"]="EGP"; st["step"]="topup_proof"; save_state(uid, st); num=VOD_NUMBER if st['method']=="فودافون كاش" else ETS_NUMBER; send(chat_id, f"حول {esc(amt)} ج على الرقم ده:\n{num}\n\nبعد ما تحول، هتجيلك رسالة فيها رقم العملية، انسخه وابعته هنا:")
    elif step=="topup_proof":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        current_minimum = get_minimum_topup("EGP")
        if float(st.get("amount") or 0) < current_minimum:
            st["step"] = "topup_amount"
            save_state(uid, st)
            send(chat_id, f"⚠️ تم تحديث الحد الأدنى للشحن إلى {format_currency_amount(current_minimum, 'EGP')}. اكتب مبلغًا جديدًا مساويًا للحد أو أكبر.")
            return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"currency":st.get("currency","EGP"),"method":st["method"],"proof":text[:100]}
        if not submit_topup_atomic(item):
            send(chat_id,"⚠️ طلب الشحن ده موجود بالفعل وفي انتظار المراجعة، أو تعذر الاتصال بقاعدة البيانات. راجع طلباتك قبل إعادة الإرسال.")
            return
        clear_state(uid)
        send(chat_id, f"⏳ اتبعت للأدمن وفي انتظار التأكيد.\n\nلو مستعجل تواصل مع الدعم: {SUPPORT}")
        send(ADMIN_ID, f"💰 شحن جديد\nمن: {esc(uid)}\nالمبلغ: {esc(st['amount'])} ج\nالطريقة: {esc(st['method'])}\nإثبات: {esc(text[:100])}")
    elif step=="sell_platform":
        found=find_cat(text, include_hidden=False)
        if not found:
            cats=[str(category).strip() for category in get_all_cats()]
            send(chat_id, f"❌ مش لاقي قسم للمنصة دي.\n\nاكتب اسم منصة موجودة من الأقسام المتاحة: {esc(', '.join(cats))}\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>"); return
        st["platform"]=found; st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام، الحساب هيتضاف لقسم المنصة دي.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
    elif step=="sell_username":
        username=text.strip()
        if not username:
            send(chat_id, "❌ اسم المستخدم أو الإيميل مطلوب. ابعته مرة تانية.")
            return
        st["username"]=username[:100]; st["step"]="sell_password"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>3/6 - الباسورد؟</b>")
    elif step=="sell_password":
        password=text.strip()
        if not password:
            send(chat_id, "❌ كلمة المرور مطلوبة. ابعتها مرة تانية.")
            return
        st["password"]=password[:100]; st["step"]="sell_recovery"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>4/6 - إيميل الريكفري أو 2FA؟</b>\nلو مفيش اكتب: مفيش")
    elif step=="sell_recovery":
        st["recovery"]=text.strip()[:100]; st["step"]="sell_price"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\n<b>5/6 - السعر بعملة محفظتك ({esc(get_user_currency(uid) or 'غير متاحة')})؟</b>")
    elif step=="sell_price":
        price=money_amount(text)
        if price is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=price; st["step"]="sell_desc"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\nالسعر بعملة محفظتك: {esc(get_user_currency(uid) or 'غير متاحة')}\n<b>6/6 - وصف الحساب؟</b>\\n⚠️ اكتب وصفًا عامًا فقط، ولا تضع أي بيانات دخول أو استرداد لأنها ستظهر للمشترين.")
    elif step=="sell_desc":
        if not can_user_sell(uid) or not get_user_currency(uid):
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للبيع أو تعذر تحديد عملة محفظتك."); return
        st["desc"]=text.strip()[:300]
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"price_currency":get_user_currency(uid),"desc":st.get("desc","")}
        sell_result=submit_pending_sell_atomic(item)
        if sell_result != 1:
            if sell_result == -1:
                send(chat_id, "⚠️ الحساب ده موجود بالفعل في طلب بيع معلق أو في المتجر. مينفعش تعرض نفس الحساب للبيع مرتين.")
            elif sell_result == -3:
                send(chat_id, "⚠️ إعداد تشفير بيانات الحساب غير جاهز. لم يتم حفظ بياناتك؛ تواصل مع الدعم.")
            else:
                send(chat_id, "⚠️ تعذر حفظ طلب البيع بأمان بسبب مشكلة في قاعدة البيانات. لم يتم إرسال الطلب؛ حاول مرة أخرى لاحقًا.")
            return
        clear_state(uid)
        send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>\n⚠ غير الباسورد بعد البيع، ومتشاركش باسوردك الحقيقي في أي مكان تاني.")
        send(ADMIN_ID, f"💸 <b>طلب بيع حساب جديد في انتظار المراجعة</b>\nالمنصة: {esc(st.get('platform',''))}\nالسعر: {esc(format_currency_amount(st.get('price',0),get_user_currency(uid) or 'EGP'))}\nالبائع: {esc(uid)}\nافتح قسم البيع المعلق من لوحة الأدمن لمراجعة البيانات المشفرة.")
    elif step=="withdraw_amount":
        raw_amount=text.strip()
        if not raw_amount.isdecimal():
            send(chat_id, "❌ اكتب مبلغًا صحيحًا بدون كسور، وبداية من 100 جنيه."); return
        amt=int(raw_amount)
        if amt < 100 or amt % 100 != 0:
            send(chat_id, "❌ الحد الأدنى للسحب 100 جنيه، ومبلغ السحب لازم يكون من مضاعفات 100 فقط: 100 أو 200 أو 300 وهكذا."); return
        if not redis or REDIS_DOWN:
            send(chat_id,"⚠️ السحب متوقف مؤقتًا لحماية رصيدك بسبب عدم اتصال قاعدة البيانات.")
            return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك المتاحة {esc(format_currency_amount(u['earnings'],get_user_currency(uid) or 'EGP'))} بس."); return
        st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method":
        method=text.strip()[:20]
        if method not in ("فودافون","اتصالات","فودافون كاش","اتصالات كاش"):
            send(chat_id,"اكتب فودافون أو اتصالات.")
            return
        st["method"]=method; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        if not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا."); return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"method":st["method"],"number":text.strip()[:20]}
        ok,error=submit_withdraw_atomic(item)
        if not ok:
            if error=="duplicate":
                send(chat_id,"⏳ عندك بالفعل طلب سحب مطابق في انتظار المراجعة. لم يتم خصم أي مبلغ إضافي.")
            elif error=="scope":
                send(chat_id,"⚠️ نطاق السحب الحالي لا يسمح لحسابك بإرسال طلب سحب.")
            elif error=="currency":
                send(chat_id,"🌍 السحب بهذه العملة غير مدعوم حاليًا. لم يتم خصم أي مبلغ.")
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
        v=money_amount(text)
        if v is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=v; st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        v=valid_amount(text)
        if v is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["stock"]=int(v); st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        nid="p"+uuid.uuid4().hex[:12]; cat=find_cat(st.get("cat",""), include_hidden=True) or st.get("cat","【entity-Canva¦canonical_name=Canva】")
        product={"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"price_currency":"EGP","stock":st["stock"],"desc":text.strip()[:500],"emoji":cat_emoji(cat),"seller":None}
        if not add_product_atomic(product):
            send(chat_id, "⚠️ تعذر حفظ المنتج في قاعدة البيانات. لم تتم إضافته؛ حاول مرة أخرى.")
            return
        clear_state(uid); send(chat_id, f"✅ اتحفظت: {esc(st['name'])} - {esc(st['price'])} ج في قسم {esc(cat)}")
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not value.is_finite():
            value = Decimal("0.00")
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        value = Decimal("0.00")
    return f"{value:,.2f} {symbol}"


def product_price_label(product, viewer_uid=None):
    currency = str(product.get('price_currency') or 'EGP').upper()
    if currency not in ('EGP', 'USD'):
        currency = 'EGP'
    label = format_currency_amount(product.get('price', 0), currency)
    viewer_currency = get_user_currency(viewer_uid) if viewer_uid is not None else None
    if viewer_currency and viewer_currency != currency:
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(product.get('price', 0), currency, viewer_currency, quote['rate']) if quote else None
        if converted is not None:
            label = format_currency_amount(converted, viewer_currency)
        else:
            label = "سعر التحويل غير متاح مؤقتًا"
    return label


def is_egyptian_user(uid):
    """Allow withdrawal features only for country-confirmed Egyptian accounts."""
    try:
        user = get_user(uid)
        return user.get('country_confirmed') is True and str(user.get('country_code', '')).upper() == 'EG'
    except Exception:
        return False


def get_marketplace_selling_scope():
    """Return 'egypt_only' by default; unknown or unavailable settings fail closed."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:marketplace_selling_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_marketplace_selling_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:marketplace_selling_scope', scope)
        return True
    except Exception:
        return False


def get_withdrawal_scope():
    """Return the configured withdrawal audience; default safely to Egyptians only."""
    if not redis or REDIS_DOWN:
        return 'egypt_only'
    try:
        value = redis.get('hootpay:settings:withdrawal_scope')
        if isinstance(value, bytes): value = value.decode('utf-8')
        return value if value in ('egypt_only', 'all') else 'egypt_only'
    except Exception:
        return 'egypt_only'


def save_withdrawal_scope(scope):
    if scope not in ('egypt_only', 'all') or not redis or REDIS_DOWN:
        return False
    try:
        redis.set('hootpay:settings:withdrawal_scope', scope)
        return True
    except Exception:
        return False


def can_access_withdrawal(uid):
    """Check the admin-configured audience independently from payout-rail availability."""
    return get_withdrawal_scope() == 'all' or is_egyptian_user(uid)


def can_user_sell(uid):
    if not is_country_confirmed(uid):
        return False
    scope = get_marketplace_selling_scope()
    return scope == 'all' or is_egyptian_user(uid)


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
    # Legacy Telegram WebAppData does not carry a trustworthy end-user IP country.
    # Never accept a country code supplied by the client through this webhook path.
    send(chat_id, '🔒 تأكيد الدولة متاح فقط من صفحة التأكيد الآمنة داخل البوت. افتح زر تأكيد الدولة وحاول مرة أخرى.')


def get_user(uid):
    u = db_get(f"hootpay:user:{uid}", None)
    if not isinstance(u, dict):
        u = {"id":str(uid),"topup":0,"earnings":0,"held":0,"orders":[],"wallet_currency":None}
        db_set(f"hootpay:user:{uid}", u)
        return u
    if "held" not in u or not isinstance(u.get("held"), (int,float)): u["held"] = 0
    if "topup" not in u or not isinstance(u.get("topup"), (int,float)): u["topup"] = 0
    if "earnings" not in u or not isinstance(u.get("earnings"), (int,float)): u["earnings"] = 0
    if "orders" not in u or not isinstance(u.get("orders"), list): u["orders"] = []
    if "wallet_currency" not in u: u["wallet_currency"] = None
    return u
def save_user(u): db_set(f"hootpay:user:{u['id']}", u)
def get_state(uid):
    s = db_get(f"hootpay:state:{uid}", {})
    if not isinstance(s, dict): return {}
    if str(s.get("step","")).startswith("sell_") and s.get("seller_credentials_enc"):
        credentials=decrypt_account_credentials(s.get("seller_credentials_enc"))
        if not credentials:
            s["_seller_credentials_error"]=True
        else:
            s.update(credentials)
    return s

def save_state(uid,s):
    value=dict(s) if isinstance(s,dict) else {}
    if str(value.get("step","")).startswith("sell_") and any(k in value for k in ("username","password","recovery")):
        encrypted=encrypt_account_credentials(value.get("username",""),value.get("password",""),value.get("recovery",""))
        value.pop("username",None); value.pop("password",None); value.pop("recovery",None)
        if encrypted:
            value["seller_credentials_enc"]=encrypted
            value.pop("_seller_credentials_error",None)
        else:
            value.pop("seller_credentials_enc",None)
            value["_seller_credentials_error"]=True
    db_set(f"hootpay:state:{uid}", value)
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

def get_minimum_topup(currency="EGP"):
    currency = str(currency or "").upper()
    if currency not in ("EGP", "USD"):
        return None
    default = 50.0 if currency == "EGP" else 1.0
    try:
        value = float(db_get(f"hootpay:settings:minimum_topup:{currency}", default))
        if not math.isfinite(value) or value <= 0:
            return default
        return round(value, 2)
    except (TypeError, ValueError, OverflowError):
        return default


def save_minimum_topup(currency, amount):
    currency = str(currency or "").upper()
    try:
        amount = float(amount)
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or not 0 < amount <= 1000000000:
            return False
        if not redis or REDIS_DOWN:
            return False
        key = f"hootpay:settings:minimum_topup:{currency}"
        db_set(key, round(amount, 2))
        return not REDIS_DOWN and float(db_get(key, -1)) == round(amount, 2)
    except Exception:
        return False


def get_marketplace_commission_total(currency="EGP"):
    currency = currency if currency in ("EGP", "USD") else "EGP"
    value = db_get(f"hootpay:marketplace:commission_total:{currency}", 0)
    try:
        return round(max(0, float(value)), 2)
    except:
        return 0


def _profit_decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def get_boompay_profit_totals():
    """Calculate realized BoomPay margin from completed provider orders only."""
    totals = {"EGP": Decimal("0.00"), "USD": Decimal("0.00")}
    count = 0
    unclassified = 0
    history = db_get(BOOMPAY_HISTORY_KEY, [])
    if not isinstance(history, list):
        history = []
    for order in history:
        if not isinstance(order, dict) or str(order.get("status") or "").lower() != "completed":
            continue
        if str(order.get("provider") or "").lower() != "boompay":
            continue
        currency = str(order.get("price_currency") or "").upper()
        revenue = _profit_decimal(order.get("price"))
        provider_cost_usd = _profit_decimal(order.get("provider_usd"))
        if currency not in totals or revenue is None or provider_cost_usd is None:
            unclassified += 1
            continue
        if currency == "USD":
            cost = provider_cost_usd
        else:
            provider_fx = _profit_decimal(order.get("fx_rate"))
            if provider_fx is None or provider_fx <= 0:
                unclassified += 1
                continue
            cost = provider_cost_usd * provider_fx
        totals[currency] += (revenue - cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        count += 1
    return {key: float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            for key, value in totals.items()}, count, unclassified


def get_platform_profit_report():
    boompay, boompay_count, unclassified = get_boompay_profit_totals()
    commissions = {currency: get_marketplace_commission_total(currency)
                   for currency in ("EGP", "USD")}
    sales = {}
    for currency in ("EGP", "USD"):
        try:
            sales[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_sales_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            sales[currency] = 0.0
    product_commissions = {}
    for currency in ("EGP", "USD"):
        try:
            product_commissions[currency] = round(max(0, float(db_get(
                f"hootpay:platform:product_commission_total:{currency}", 0
            ))), 2)
        except (TypeError, ValueError):
            product_commissions[currency] = 0.0
    totals = {currency: round(commissions[currency] + boompay[currency] + product_commissions[currency], 2)
              for currency in ("EGP", "USD")}
    return {
        "commissions": commissions, "platform_product_commissions": product_commissions,
        "boompay": boompay, "totals": totals,
        "product_sales": sales, "boompay_orders": boompay_count,
        "unclassified_boompay_orders": unclassified,
    }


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
local pending_order = pending[pending_index]
if pending_order.account_sale == true then
    local force_admin_resolution = ARGV[18] == '1'
    if action == 'done' and not force_admin_resolution then
        if pending_order.escrow_status ~= 'held' then return -8 end
        if (tonumber(pending_order.escrow_until) or 0) > (tonumber(ARGV[13]) or 0) then return -9 end
    elseif action == 'rejected' and not force_admin_resolution then
        return -10
    end
end

-- Decode and validate every record before writing anything.
local buyer_raw = redis.call('GET', KEYS[2])
if not buyer_raw then return -1 end
local buyer = cjson.decode(buyer_raw)
local seller, total, ledger, products
if action == 'done' then
    local seller_raw = redis.call('GET', KEYS[3])
    if not seller_raw then return -2 end
    seller = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (ARGV[15] == 'EGP' and seller_country ~= 'EG')
        or (ARGV[15] == 'USD' and seller_country == 'EG')
        or tostring(seller.wallet_currency or '') ~= ARGV[15]
        or seller.country_confirmed ~= true
        or seller.wallet_currency_migration_required == true then return -6 end
    local buyer_country = string.upper(tostring(buyer.country_code or ''))
    if not string.match(buyer_country, '^[A-Z][A-Z]$')
        or (ARGV[16] == 'EGP' and buyer_country ~= 'EG')
        or (ARGV[16] == 'USD' and buyer_country == 'EG')
        or tostring(buyer.wallet_currency or '') ~= ARGV[16]
        or buyer.country_confirmed ~= true
        or buyer.wallet_currency_migration_required == true then return -7 end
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
    table.insert(ledger, {order=ARGV[1], seller=ARGV[12], gross=tonumber(ARGV[3]), currency=ARGV[15], buyer_currency=ARGV[16], buyer_amount=price, fx_rate=tonumber(ARGV[17]), rate=tonumber(ARGV[4]), commission=tonumber(ARGV[5]), seller_net=tonumber(ARGV[6]), time=tonumber(ARGV[13])})
else
    buyer.topup = (tonumber(buyer.topup) or 0) + (tonumber(ARGV[8]) or 0)
    buyer.earnings = (tonumber(buyer.earnings) or 0) + (tonumber(ARGV[9]) or 0)
    local found = false
    local pending_order = pending[pending_index]
    for _, product in ipairs(products) do
        if tostring(product.id) == ARGV[11] then
            local safe_pre_delivery_rollback = pending_order and pending_order.account_sale == true
                and pending_order.escrow_status == 'held' and pending_order.dispute_at == nil
            if not (pending_order and pending_order.account_sale == true) or safe_pre_delivery_rollback then
                product.stock = (tonumber(product.stock) or 0) + 1
            end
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

MARKETPLACE_ACCOUNT_DISPUTE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if tostring(order.uid or '') ~= ARGV[2] then return -2 end
        if order.account_sale ~= true then return -3 end
        if order.escrow_status == 'disputed' then return 2 end
        if order.escrow_status ~= 'held' then return -4 end
        if (tonumber(order.escrow_until) or 0) <= tonumber(ARGV[3]) then return -5 end
        order.escrow_status='disputed'
        order.dispute_at=tonumber(ARGV[3])
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA = """
local raw=redis.call('GET',KEYS[1])
if not raw then return -1 end
local orders=cjson.decode(raw)
for i,order in ipairs(orders) do
    if tostring(order.oid or '') == ARGV[1] then
        if order.account_sale ~= true then return -3 end
        if order.escrow_status ~= 'disputed' then return -4 end
        order.escrow_status='held'
        order.dispute_at=nil
        orders[i]=order
        redis.call('SET',KEYS[1],cjson.encode(orders))
        return 1
    end
end
return -1
"""


def resolve_marketplace_account_dispute(order_id):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA,keys=["hootpay:pending_orders"],args=[str(order_id)]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE RESOLUTION FAILED")
        return None


def report_marketplace_account_issue(uid, order_id, now=None):
    if not redis or REDIS_DOWN: return None
    try:
        return int(redis.eval(MARKETPLACE_ACCOUNT_DISPUTE_LUA,keys=["hootpay:pending_orders"],
            args=[str(order_id),str(uid),str(int(time.time() if now is None else now))]))
    except Exception:
        print("MARKETPLACE ACCOUNT DISPUTE FAILED")
        return None


def process_marketplace_account_escrow_order(order_id, now=None):
    if not redis or REDIS_DOWN: return {"ok":False,"status":"database"}
    timestamp=int(time.time() if now is None else now)
    order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==str(order_id)),None)
    if not order:
        marker=db_get(f"hootpay:marketplace:settlement:{order_id}",None)
        return {"ok":True,"status":"already_processed"} if marker in ("done","rejected") else {"ok":False,"status":"missing_pending_order"}
    if not order.get("account_sale"): return {"ok":False,"status":"not_account_sale"}
    if order.get("escrow_status")=="disputed": return {"ok":True,"status":"disputed"}
    if order.get("escrow_status")!="held": return {"ok":False,"status":"invalid_escrow_state"}
    due=int(order.get("escrow_until") or 0)
    if due<=0: return {"ok":False,"status":"missing_deadline"}
    if timestamp<due:
        scheduled=publish_marketplace_account_escrow_release(order_id,due-timestamp)
        return {"ok":scheduled=="accepted","status":"rescheduled" if scheduled=="accepted" else "schedule_"+scheduled}
    settled=settle_marketplace_order_atomic(order,"done")
    if settled==2: return {"ok":True,"status":"already_processed"}
    if settled!=1: return {"ok":False,"status":"settlement_failed"}
    gross=round(float(order.get("seller_gross",order.get("price",0))),2)
    currency=str(order.get("seller_currency") or "EGP")
    rate=float(order.get("commission_rate",10)); fee=round(gross*rate/100,2); net=round(gross-fee,2)
    send(str(order["uid"]),f"✅ انتهت مدة ضمان حساب {esc(order.get('name'))} بنجاح، وتم اعتماد الطلب.")
    send(str(order["seller"]),f"💰 انتهى ضمان بيع {esc(order.get('name'))}.\nالسعر: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك المضافة: {esc(format_currency_amount(net,currency))}")
    return {"ok":True,"status":"released","seller_net":net}


def settle_marketplace_order_atomic(order, action, allow_disputed=False):
    if not redis or REDIS_DOWN or not order.get("seller"):
        return 0
    try:
        order_id = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        buyer_gross = round(float(order.get("price", 0)), 2)
        gross = round(float(order.get("seller_gross", buyer_gross)), 2)
        seller_currency = str(order.get("seller_currency") or "EGP").upper()
        buyer_currency = str(order.get("buyer_currency") or "EGP").upper()
        fx_rate = float(order.get("fx_rate", 1) or 1)
        if seller_currency not in ("EGP", "USD") or buyer_currency not in ("EGP", "USD") or gross <= 0 or buyer_gross <= 0:
            return 0
        rate = float(order.get("commission_rate", 10))
        if not 0 <= rate <= 100 or gross <= 0:
            return 0
        fee = round(gross * rate / 100, 2)
        seller_net = round(gross - fee, 2)
        buyer_order = {"name": order.get("name", ""), "price": buyer_gross, "currency": buyer_currency, "status": "done"}
        if order.get("account_sale"):
            buyer_order.update({"account_sale": True, "account_code": order.get("account_code", ""),
                "account_platform": order.get("account_platform", ""), "account_desc": order.get("account_desc", ""),
                "account_delivery_enc": order.get("account_delivery_enc", ""),
                "purchased_at": order.get("purchased_at", 0), "escrow_until": order.get("escrow_until", 0)})
        result = redis.eval(
            MARKETPLACE_SETTLEMENT_LUA,
            keys=[
                f"hootpay:marketplace:settlement:{order_id}",
                f"hootpay:user:{order['uid']}",
                f"hootpay:user:{order['seller']}",
                f"hootpay:marketplace:commission_total:{seller_currency}",
                f"hootpay:marketplace:commission_ledger:{seller_currency}",
                "hootpay:products",
                "hootpay:pending_orders"
            ],
            args=[
                order_id, action, str(gross), str(rate), str(fee),
                str(seller_net), json.dumps(buyer_order, ensure_ascii=False),
                str(order.get("use_top", 0)), str(order.get("use_earn", 0)),
                str(buyer_gross), str(order.get("pid", "")), str(order["seller"]),
                str(int(time.time())), str(order.get("uid", "")),
                seller_currency, buyer_currency, str(fx_rate), "1" if allow_disputed else "0"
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
local seller_price = math.floor((tonumber(product.price) or 0) * 100 + 0.5) / 100
if seller_price <= 0 then return -6 end
local product_currency = tostring(product.price_currency or 'EGP')
local buyer_currency = tostring(user.wallet_currency or '')
local buyer_country = string.upper(tostring(user.country_code or ''))
if not string.match(buyer_country, '^[A-Z][A-Z]$') then return -7 end
if (buyer_currency == 'EGP' and buyer_country ~= 'EG')
    or (buyer_currency == 'USD' and buyer_country == 'EG') then return -7 end
if (product_currency ~= 'EGP' and product_currency ~= 'USD')
    or (buyer_currency ~= 'EGP' and buyer_currency ~= 'USD')
    or buyer_currency ~= ARGV[5]
    or product_currency ~= ARGV[8]
    or user.country_confirmed ~= true
    or user.wallet_currency_migration_required == true then return -7 end
local actual_seller = ''
if seller ~= nil and seller ~= cjson.null then actual_seller = tostring(seller) end
if actual_seller ~= ARGV[9] then return -7 end
if actual_seller ~= '' then
    local seller_raw = redis.call('GET', KEYS[4])
    if not seller_raw then return -7 end
    local seller_user = cjson.decode(seller_raw)
    local seller_country = string.upper(tostring(seller_user.country_code or ''))
    if not string.match(seller_country, '^[A-Z][A-Z]$')
        or (product_currency == 'EGP' and seller_country ~= 'EG')
        or (product_currency == 'USD' and seller_country == 'EG')
        or tostring(seller_user.wallet_currency or '') ~= product_currency
        or seller_user.country_confirmed ~= true
        or seller_user.wallet_currency_migration_required == true then return -7 end
end
if seller_price ~= tonumber(ARGV[10]) then return -9 end
local fx_rate = tonumber(ARGV[6]) or 0
local buyer_price = seller_price
if product_currency ~= buyer_currency then
    if fx_rate <= 0 then return -8 end
    if product_currency == 'USD' and buyer_currency == 'EGP' then
        buyer_price = math.floor((seller_price * fx_rate) * 100 + 0.5) / 100
    elseif product_currency == 'EGP' and buyer_currency == 'USD' then
        buyer_price = math.floor((seller_price / fx_rate) * 100 + 0.5) / 100
    else
        return -8
    end
end
if buyer_price <= 0 then return -6 end
local price = buyer_price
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
    price=price, buyer_currency=buyer_currency, seller_gross=seller_price,
    seller_currency=product_currency, fx_rate=fx_rate,
    fx_date=ARGV[7], use_top=use_top, use_earn=use_earn
}
if seller ~= nil and seller ~= cjson.null and tostring(seller) ~= '' then
    order.seller = tostring(seller)
    order.commission_rate = tonumber(ARGV[4]) or 10
end
if product.account_credentials_enc ~= nil and product.account_credentials_enc ~= cjson.null then
    if tostring(product.account_credentials_enc) == '' or tostring(seller or '') == '' then return -10 end
    local purchased_at=tonumber(ARGV[11]) or 0
    if purchased_at <= 0 then return -10 end
    order.account_sale=true
    order.account_code=tostring(product.account_code or '')
    order.account_platform=tostring(product.seller_platform or product.cat or '')
    order.account_desc=tostring(product.desc or '')
    order.account_delivery_enc=tostring(product.account_credentials_enc)
    order.purchased_at=purchased_at
    order.escrow_until=purchased_at+86400
    order.escrow_status='held'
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
        buyer_currency = get_user_currency(str(uid))
        if buyer_currency not in ("EGP", "USD"):
            return None, "currency"
        product = next((item for item in get_products() if str(item.get("id")) == str(pid)), None)
        if not product:
            return None, "product"
        is_account_sale = bool(product.get("seller") and (product.get("seller_platform") or product.get("account_credentials_enc")))
        if is_account_sale:
            if not product.get("account_credentials_enc") or decrypt_account_credentials(product.get("account_credentials_enc")) is None:
                return None, "account_credentials"
            if not _qstash_configuration_ready():
                return None, "escrow_not_configured"
        product_currency = str(product.get("price_currency") or "EGP").upper()
        if product_currency not in ("EGP", "USD"):
            return None, "currency"
        if product_currency == buyer_currency:
            fx_rate, fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            fx_rate, fx_date = quote["rate"], quote["date"]
        rate=10.0 if is_account_sale else get_marketplace_commission_rate()
        result=redis.eval(
            MARKETPLACE_PURCHASE_LUA,
            keys=[f"hootpay:user:{uid}", "hootpay:products", "hootpay:pending_orders",
                  f"hootpay:user:{product.get('seller')}" if product.get("seller") else "hootpay:user:__admin__"],
            expected_price = money_amount(product.get("price", 0))
        if expected_price is None:
            return None, "price"
        args=[str(uid), str(pid), str(oid), str(rate), buyer_currency, str(fx_rate), str(fx_date), product_currency, str(product.get("seller") or ""), str(expected_price), str(int(time.time()))]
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
        return None, {-1:"balance", -2:"stock", -3:"user", -4:"product", -5:"self", -6:"price", -7:"currency", -8:"fx_unavailable", -9:"product_changed", -10:"account_credentials"}.get(code, "failed")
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
if tostring(buyer.wallet_currency or '') ~= tostring(order.buyer_currency or 'EGP') then return -5 end
local products_raw = redis.call('GET', KEYS[4])
if not products_raw then return -2 end
local products = cjson.decode(products_raw)
local price = tonumber(order.price) or 0
buyer.held = math.floor(math.max(0, (tonumber(buyer.held) or 0) - price) * 100 + 0.5) / 100
local sales_total = nil
local commission_total = nil
if action == 'done' then
    local sales_raw = redis.call('GET', KEYS[5])
    sales_total = sales_raw and tonumber(cjson.decode(sales_raw)) or 0
    local commission_raw = redis.call('GET', KEYS[6])
    commission_total = commission_raw and tonumber(cjson.decode(commission_raw)) or 0
    local orders = buyer.orders or {}
    table.insert(orders, {name=tostring(order.name or ''), price=price, currency=tostring(buyer.wallet_currency or 'EGP'), status='done'})
    buyer.orders = orders
    sales_total = math.floor((sales_total + price) * 100 + 0.5) / 100
    local commission = math.floor((price * (tonumber(ARGV[8]) or 0) / 100) * 100 + 0.5) / 100
    commission_total = math.floor((commission_total + commission) * 100 + 0.5) / 100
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
if action == 'rejected' then
    redis.call('SET', KEYS[4], cjson.encode(products))
elseif action == 'done' then
    redis.call('SET', KEYS[5], cjson.encode(sales_total))
    redis.call('SET', KEYS[6], cjson.encode(commission_total))
end
redis.call('SET', KEYS[1], action)
return 1
"""

def settle_regular_order_atomic(order, action):
    if not redis or REDIS_DOWN or action not in ("done", "rejected"):
        return 0
    try:
        oid = str(order.get("oid") or f"legacy-{order.get('uid')}-{order.get('pid')}-{order.get('price')}")
        rate = get_marketplace_commission_rate()
        price = float(order.get("price", 0))
        if not math.isfinite(price) or price <= 0 or not math.isfinite(rate) or not 0 <= rate <= 100:
            return 0
        result = redis.eval(
            REGULAR_ORDER_SETTLEMENT_LUA,
            keys=[
                f"hootpay:orders:settlement:{oid}",
                "hootpay:pending_orders",
                f"hootpay:user:{order['uid']}",
                "hootpay:products",
                f"hootpay:platform:product_sales_total:{str(order.get('buyer_currency') or 'EGP').upper()}",
                f"hootpay:platform:product_commission_total:{str(order.get('buyer_currency') or 'EGP').upper()}"
            ],
            args=[
                oid, action, "", "", str(order.get("uid", "")),
                str(order.get("pid", "")), str(order.get("price", 0)), str(rate)
            ]
        )
        return int(result)
    except Exception:
        print("REGULAR ORDER SETTLEMENT FAILED")
        return 0

TOPUP_SUBMIT_LUA = """
local item=cjson.decode(ARGV[1])
local currency=string.upper(tostring(item.currency or item.price_currency or 'EGP'))
if currency ~= 'EGP' and currency ~= 'USD' then return -2 end
local min_raw=redis.call('GET',KEYS[2])
local minimum=min_raw and tonumber(min_raw) or (currency == 'EGP' and 50 or 1)
local amount=tonumber(item.amount) or 0
if minimum <= 0 or amount <= 0 or amount ~= amount or amount == math.huge or amount < minimum then return -3 end
local raw=redis.call('GET',KEYS[1])
local list=raw and cjson.decode(raw) or {}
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
local scope=redis.call('GET',KEYS[3])
local country=string.upper(tostring(user.country_code or ''))
if user.country_confirmed ~= true or user.wallet_currency_migration_required == true then return -3 end
if scope ~= 'all' and country ~= 'EG' then return -4 end
if not string.match(country, '^[A-Z][A-Z]$')
    or (country == 'EG' and tostring(user.wallet_currency or '') ~= 'EGP')
    or (country ~= 'EG' and tostring(user.wallet_currency or '') ~= 'USD')
    or tostring(user.wallet_currency or '') ~= 'EGP' then return -3 end
local amount=tonumber(ARGV[2]) or 0
local earnings=tonumber(user.earnings) or 0
if amount ~= amount or amount == math.huge or amount == -math.huge
    or amount < 100 or amount ~= math.floor(amount) or amount % 100 ~= 0 then return -5 end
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
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
    u.topup=(tonumber(u.topup) or 0)+(tonumber(item.amount) or 0)
    redis.call('SET',KEYS[3],cjson.encode(u))
elseif ARGV[3]=='withdraw' and action=='reject' then
    local ur=redis.call('GET',KEYS[3])
    if not ur then return -1 end
    local u=cjson.decode(ur)
    local country=string.upper(tostring(u.country_code or ''))
    if u.country_confirmed ~= true or u.wallet_currency_migration_required == true
        or country ~= 'EG' or tostring(u.wallet_currency or '') ~= 'EGP' then return -2 end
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
        currency = str(item.get("currency") or item.get("price_currency") or "EGP").upper()
        try:
            amount = float(item.get("amount"))
        except (TypeError, ValueError, OverflowError):
            return False
        if currency not in ("EGP", "USD") or not math.isfinite(amount) or amount <= 0:
            return False
        r=redis.eval(
            TOPUP_SUBMIT_LUA,
            keys=["hootpay:pending_topup", f"hootpay:settings:minimum_topup:{currency}"],
            args=[json.dumps(item,ensure_ascii=False)]
        )
        return int(r) == 1
    except Exception:
        print("TOPUP SUBMIT FAILED")
        return False

def submit_withdraw_atomic(item):
    if not redis or REDIS_DOWN: return False, "database"
    try:
        amount = float(item.get("amount"))
        if not math.isfinite(amount) or not amount.is_integer() or amount < 100 or int(amount) % 100 != 0:
            return False, "amount"
        r=redis.eval(WITHDRAW_SUBMIT_LUA,keys=[f"hootpay:user:{item['uid']}","hootpay:pending_withdraw","hootpay:settings:withdrawal_scope"],args=[json.dumps(item,ensure_ascii=False),str(int(amount))])
        code=int(r)
        return (True,None) if code==1 else (False,"duplicate" if code==2 else ("balance" if code==-2 else ("currency" if code==-3 else ("scope" if code==-4 else ("amount" if code==-5 else "database")))))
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
local username_hash = tostring(item.username_hash or '')
if platform == '' or username_hash == '' then return -2 end
for _, candidate in ipairs(pending) do
    if string.lower(tostring(candidate.platform or '')) == platform
        and tostring(candidate.username_hash or '') == username_hash then return -1 end
end
for _, product in ipairs(products) do
    if string.lower(tostring(product.seller_platform or '')) == platform then
        if tostring(product.seller_username_hash or '') == username_hash then return -1 end
        if string.lower(tostring(product.seller_username or '')) == string.lower(tostring(item.username or '')) and item.username then return -1 end
    end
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
    local username_hash = tostring(product.seller_username_hash or '')
    local username = string.lower(tostring(product.seller_username or ''))
    for i, candidate in ipairs(pending) do
        if i ~= found and string.lower(tostring(candidate.platform or '')) == platform
            and username_hash ~= '' and tostring(candidate.username_hash or '') == username_hash then return -2 end
    end
    local products_raw = redis.call('GET', KEYS[3])
    local products = products_raw and cjson.decode(products_raw) or {}
    for _, candidate in ipairs(products) do
        if string.lower(tostring(candidate.seller_platform or '')) == platform then
            if username_hash ~= '' and tostring(candidate.seller_username_hash or '') == username_hash then return -2 end
            if username ~= '' and string.lower(tostring(candidate.seller_username or '')) == username then return -2 end
        end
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
        item = dict(item)
        encrypted=encrypt_account_credentials(item.get("username",""),item.get("password",""),item.get("recovery",""))
        if not encrypted: return -3
        item["credentials_enc"]=encrypted
        item["username_hash"] = hashlib.sha256((str(item.get("platform","")).strip().lower()+"\\0"+str(item.get("username","")).strip().lower()).encode("utf-8")).hexdigest()
        item.pop("username",None); item.pop("password",None); item.pop("recovery",None)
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



def notify_boompay_qstash_admin_attention(uid, order_id, product, reason="uncertain"):
    """Alert the admin when scheduling or its reservation rollback needs review."""
    try:
        product_name = product.get("name", "BoomPay") if isinstance(product, dict) else "BoomPay"
        if reason == "rollback_failed":
            detail = (
                "رفض QStash تشغيل المهمة، لكن استرداد الحجز لم يتأكد. "
                "تحقق من الطلب والرصيد قبل أي تنفيذ يدوي أو استرداد إضافي."
            )
        else:
            detail = (
                "نتيجة جدولة QStash غير مؤكدة؛ قد تكون المهمة قُبلت بالفعل. "
                "لا تنفذ الطلب يدويًا ولا ترد المبلغ قبل التحقق من سجل QStash."
            )
        delivered = send(
            ADMIN_ID,
            "⚠️ <b>مراجعة عاجلة لطلب BoomPay</b>\n"
            + detail + "\n"
            + f"العميل: <code>{esc(uid)}</code>\n"
            + f"رقم الطلب: <code>{esc(order_id)}</code>\n"
            + f"المنتج: {esc(product_name)}"
        )
        if not delivered:
            print("BOOMPAY SCHEDULING ADMIN ALERT DELIVERY NOT CONFIRMED")
            return False
        return True
    except Exception:
        print("BOOMPAY SCHEDULING ADMIN ALERT FAILED")
        return False



def reserve_boompay_order_atomic(uid, product, oid, catalog_version, customer_data_enc=""):
    if not redis or REDIS_DOWN:
        return None, "database"
    try:
        wallet_currency = get_user_currency(str(uid))
        if wallet_currency not in ("EGP", "USD"):
            return None, "currency"
        if wallet_currency == "EGP":
            wallet_fx_rate, wallet_fx_date = 1.0, ""
        else:
            quote = get_usd_egp_rate_cached()
            if not quote:
                return None, "fx_unavailable"
            wallet_fx_rate, wallet_fx_date = quote["rate"], quote["date"]
        get_user(str(uid))
        result = redis.eval(
            BOOMPAY_RESERVE_LUA,
            keys=[f"hootpay:user:{uid}", BOOMPAY_PENDING_KEY, BOOMPAY_CATALOG_KEY],
            args=[str(uid), json.dumps(product, ensure_ascii=False), str(oid), str(int(time.time())), str(catalog_version), provider_idempotency_key(oid), str(customer_data_enc), json.dumps(product.get("required_fields") or [], ensure_ascii=False), wallet_currency, str(wallet_fx_rate), str(wallet_fx_date)]
        )
        if isinstance(result, bytes): result = result.decode()
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    if get_boompay_fulfillment_mode() == "automatic":
                        start_id = "hootpay-start-" + hashlib.sha256(str(oid).encode("utf-8")).hexdigest()[:40]
                        schedule_result = publish_boompay_qstash_tick(start_id, delay="1s")
                        if schedule_result == "uncertain":
                            # QStash may have accepted the message before a timeout.
                            # Keep the reservation held; refunding could race a live worker.
                            return None, "scheduler_uncertain"
                        if schedule_result == "rejected":
                            rollback = settle_boompay_order_atomic(
                                str(oid), "rejected", reference="QSTASH_INITIAL_SCHEDULE_REJECTED"
                            )
                            if rollback == 1:
                                return None, "scheduler"
                            print("BOOMPAY QSTASH SCHEDULE AND ROLLBACK FAILED")
                            return None, "scheduler_rollback_failed"
                    return parsed, None
                result = int(parsed)
            except Exception:
                try: result = int(result)
                except Exception: return None, "failed"
        code = int(result)
        return None, {-1:"balance", -2:"duplicate", -3:"database", -4:"currency", -5:"fx_unavailable"}.get(code, "failed")
    except Exception:
        print("BOOMPAY RESERVATION FAILED")
        return None, "database"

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
local product=cjson.decode(ARGV[2])
for _,v in ipairs(pending) do
  if tostring(v.uid)==ARGV[1] and tostring(v.provider_id)==tostring(product.provider_id) then
    return -2
  end
end
local provider_price_egp=tonumber(product.customer_price_egp) or 0
if provider_price_egp<=0 then return -3 end
local wallet_currency=tostring(user.wallet_currency or '')
if wallet_currency~=ARGV[9] or (wallet_currency~='EGP' and wallet_currency~='USD') then return -4 end
local wallet_fx_rate=tonumber(ARGV[10]) or 0
local price=provider_price_egp
if wallet_currency=='USD' then
 if wallet_fx_rate<=0 then return -5 end
 price=math.floor((provider_price_egp/wallet_fx_rate)*100+0.5)/100
end
if price<=0 then return -3 end
local topup=tonumber(user.topup) or 0
local earnings=tonumber(user.earnings) or 0
if topup+earnings<price then return -1 end
local use_top=math.min(topup,price)
local use_earn=price-use_top
user.topup=math.floor((topup-use_top)*100+0.5)/100
user.earnings=math.floor((earnings-use_earn)*100+0.5)/100
user.held=math.floor(((tonumber(user.held) or 0)+price)*100+0.5)/100
local order={oid=ARGV[3],uid=ARGV[1],provider='boompay',
 provider_id=tostring(product.provider_id),name=tostring(product.name or product.provider_id),
 provider_usd=tostring(product.price_usd),fx_rate=tostring(product.fx_rate),
 fx_date=tostring(product.fx_date),margin_percent=5,price=price,price_currency=wallet_currency,
 provider_price_egp=provider_price_egp,wallet_fx_rate=wallet_fx_rate,wallet_fx_date=ARGV[11],
 delivery_type=tostring(product.delivery_type or ''),input_key=tostring(product.input_key or ''),
 required_fields_json=ARGV[8],
 use_top=use_top,use_earn=use_earn,status='awaiting_manual_fulfillment',
 fulfillment_mode='manual',provider_idempotency_key=ARGV[6],provider_submission_state='not_submitted',
 customer_data_enc=ARGV[7],created_at=tonumber(ARGV[4])}
table.insert(pending,order)
redis.call('SET',KEYS[1],cjson.encode(user))
redis.call('SET',KEYS[2],cjson.encode(pending))
return cjson.encode(order)
"""

BOOMPAY_SETTLE_LUA = """
local marker=redis.call('GET',KEYS[1])
if marker then return 2 end
local pending_raw=redis.call('GET',KEYS[2])
local pending=pending_raw and cjson.decode(pending_raw) or {}
local idx,order=nil,nil
for i,v in ipairs(pending) do
 if tostring(v.oid)==ARGV[1] then idx,order=i,v break end
end
if not idx then return 0 end
local user_raw=redis.call('GET',KEYS[3])
if not user_raw then return -1 end
local user=cjson.decode(user_raw)
if tostring(user.wallet_currency or '') ~= tostring(order.price_currency or '') then return -6 end
local action=ARGV[2]
local submission_state=tostring(order.provider_submission_state or '')
local provider_status=tostring(order.provider_order_status or ''):upper()
if ARGV[6]=='manual' then
 if submission_state=='submitting' or submission_state=='uncertain' then
  return -4
 end
 if submission_state=='accepted' then
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='completed' and tostring(order.provider_order_code or '')~=ARGV[3] then return -5 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
elseif ARGV[6]=='system' then
 if not ARGV[7] or ARGV[7]=='' then
  -- The only pre-submission system refund is a definite initial QStash rejection.
  if action~='rejected' or submission_state~='not_submitted'
      or ARGV[3]~='QSTASH_INITIAL_SCHEDULE_REJECTED' then return -4 end
 else
  -- Automated provider settlement must be tied atomically to the accepted
  -- provider order and the status just persisted by the polling path.
  if submission_state~='accepted' then return -4 end
  if tostring(order.provider_order_code or '')~=ARGV[7] then return -5 end
  if action=='completed' and provider_status~='COMPLETED' then return -4 end
  if action=='rejected' and provider_status~='FAILED' and provider_status~='CANCELLED' then return -4 end
 end
end
local price=tonumber(order.price) or 0
local held=tonumber(user.held) or 0
-- Fail closed if the held balance cannot cover this order's reservation.
-- Never hide accounting drift by clamping held to zero during settlement.
if price<=0 or held+0.000001<price then return -3 end
user.held=math.floor((held-price)*100+0.5)/100
if action=='completed' then
 local orders=user.orders or {}
 table.insert(orders,{name=order.name,price=price,currency=order.price_currency,status='done',provider='boompay',oid=order.oid})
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
else return -2 end
local history_raw=redis.call('GET',KEYS[4])
local history=history_raw and cjson.decode(history_raw) or {}
table.insert(history,order)
table.remove(pending,idx)
redis.call('SET',KEYS[1],action)
redis.call('SET',KEYS[2],cjson.encode(pending))
redis.call('SET',KEYS[3],cjson.encode(user))
redis.call('SET',KEYS[4],cjson.encode(history))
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
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        candidates = [
            item for item in get_boompay_pending()
            if item.get("provider_submission_state") == "accepted"
            and item.get("provider_order_code")
            and str(item.get("provider_order_status") or "").strip().upper()
            not in human_action_statuses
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
                requested_provider_code = str(order.get("provider_order_code") or "")
                provider_order = extract_order(client.get_order(requested_provider_code))
                # Never bind a response to a different Hoot Pay reservation.
                if provider_order["code"] != requested_provider_code:
                    result["errors"] += 1
                    continue
                status = provider_order["status"]
                # A failed durable status write must stop all financial settlement.
                if not update_boompay_provider_status_atomic(oid, status):
                    result["errors"] += 1
                    continue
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
                                                   delivery=delivery,
                                                   provider_code=provider_order["code"]) == 1:
                        result["completed"] += 1
                elif classification == "failed":
                    if settle_boompay_order_atomic(oid, "rejected",
                                                   reference=status,
                                                   provider_code=provider_order["code"]) == 1:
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


def settle_boompay_order_atomic(oid, action, reference="", delivery="", manual=False, provider_code=""):
    if not redis or REDIS_DOWN or action not in ("completed", "rejected"):
        return 0
    try:
        order = next((x for x in get_boompay_pending() if str(x.get("oid")) == str(oid)), None)
        if not order:
            return 0
        stored_delivery = ""
        if action == "completed":
            delivery_text = str(delivery)
            # Never mark an order completed after silently truncating its
            # customer delivery payload. Leave oversized data unresolved.
            if len(delivery_text) > 2000:
                return 0
            cipher = boompay_fernet()
            if cipher is None:
                return 0
            stored_delivery = cipher.encrypt(delivery_text.encode("utf-8")).decode("ascii")
        return int(redis.eval(
            BOOMPAY_SETTLE_LUA,
            keys=[f"hootpay:boompay:settlement:{oid}", BOOMPAY_PENDING_KEY,
                  f"hootpay:user:{order['uid']}", BOOMPAY_HISTORY_KEY],
            args=[str(oid), action, str(reference)[:160], stored_delivery, str(int(time.time())), "manual" if manual else "system", str(provider_code)[:160]]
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

def boompay_category_labels(snapshot, overrides=None):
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
    if overrides is None:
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

def boompay_categories_for_snapshot(snapshot, overrides=None):
    products = snapshot.get("products", []) if snapshot else []
    if overrides is None:
        overrides = get_boompay_category_overrides()
    counts = {}
    for item in products:
        key = boompay_product_category(item, overrides)
        counts[key] = counts.get(key, 0) + 1
    return counts

def boompay_display_price(item, viewer_uid=None):
    base_egp = float(item.get("customer_price_egp") or 0)
    currency = get_user_currency(viewer_uid) if viewer_uid is not None else "EGP"
    if currency == "USD":
        quote = get_usd_egp_rate_cached()
        converted = convert_marketplace_amount(base_egp, "EGP", "USD", quote["rate"]) if quote else None
        return format_currency_amount(converted, "USD") if converted is not None else "السعر بالدولار غير متاح مؤقتًا"
    return format_currency_amount(base_egp, "EGP")


def boompay_store_keyboard(snapshot=None, page=0, category=None, viewer_uid=None):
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
        kb.append([{"text":f"{status} 📦 {item.get('name') or item.get('provider_id')} — {boompay_display_price(item, viewer_uid)}{stock_label}",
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
        if not response.ok:
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("ok") is True
    except Exception:
        return False

NOTIFICATION_ADD_LUA = """
local raw = redis.call('GET', KEYS[1])
local items = {}
if raw then
    local ok, decoded = pcall(cjson.decode, raw)
    if not ok or type(decoded) ~= 'table' then return -1 end
    items = decoded
end
local ok_item, item = pcall(cjson.decode, ARGV[1])
if not ok_item or type(item) ~= 'table' then return -1 end
table.insert(items, 1, item)
while #items > 50 do table.remove(items) end
redis.call('SET', KEYS[1], cjson.encode(items))
return #items
"""

NOTIFICATION_MARK_READ_LUA = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local ok, items = pcall(cjson.decode, raw)
if not ok or type(items) ~= 'table' then return -1 end
local changed = 0
for i = 1, #items do
    if type(items[i]) == 'table' and tostring(items[i].id or '') == ARGV[1] then
        if items[i].read ~= true then
            items[i].read = true
            changed = 1
        end
        break
    end
end
if changed == 1 then redis.call('SET', KEYS[1], cjson.encode(items)) end
return changed
"""

def user_notifications_key(uid):
    return f"hootpay:notifications:{uid}"

def get_user_notifications(uid):
    value = db_get(user_notifications_key(uid), [])
    return value if isinstance(value, list) else []

def add_user_notification(uid, message, sender_uid=None):
    if not redis or REDIS_DOWN:
        return False
    item = {
        "id": uuid.uuid4().hex[:12],
        "message": str(message),
        "sender": str(sender_uid or ADMIN_ID),
        "created_at": int(time.time()),
        "read": False,
    }
    try:
        result = redis.eval(
            NOTIFICATION_ADD_LUA,
            keys=[user_notifications_key(uid)],
            args=[json.dumps(item, ensure_ascii=False, separators=(",", ":"))],
        )
        return int(result) > 0
    except Exception:
        print("USER NOTIFICATION SAVE FAILED")
        return False

def mark_user_notification_read(uid, notification_id):
    if not redis or REDIS_DOWN:
        return False
    try:
        result = redis.eval(
            NOTIFICATION_MARK_READ_LUA,
            keys=[user_notifications_key(uid)],
            args=[str(notification_id)],
        )
        return int(result) == 1
    except Exception:
        print("USER NOTIFICATION READ UPDATE FAILED")
        return False

def show_user_notifications(chat_id, uid, page=0, message_id=None):
    if not redis or REDIS_DOWN:
        text_value = "⚠️ صندوق الإشعارات غير متاح مؤقتًا. حاول مرة أخرى."
        if message_id is not None:
            edit(chat_id, message_id, text_value)
        else:
            send(chat_id, text_value)
        return
    notifications = get_user_notifications(uid)
    page_size = 10
    page_count = max(1, (len(notifications) + page_size - 1) // page_size)
    try:
        page = max(0, min(int(page), page_count - 1))
    except (TypeError, ValueError):
        page = 0
    start = page * page_size
    visible = notifications[start:start + page_size]
    if not visible:
        body = "🔔 <b>صندوق الإشعارات</b>\\n\\nلا توجد إشعارات حتى الآن."
        keyboard = [[{"text": "⬅ لوحة الأدمن" if is_admin(uid) else "🏠 القائمة", "callback_data": "admin_back" if is_admin(uid) else "notifications_close"}]]
    else:
        unread = sum(1 for item in notifications if isinstance(item, dict) and not item.get("read"))
        body = f"🔔 <b>إشعاراتك</b> — غير المقروء: {unread}\\nاختر إشعارًا لعرضه:"
        keyboard = []
        for item in visible:
            if not isinstance(item, dict):
                continue
            first_line = str(item.get("message", "")).strip().splitlines()
            title = (first_line[0][:48] if first_line else "رسالة من الإدارة")
            marker = "🆕" if not item.get("read") else "📩"
            stamp = int(item.get("created_at") or 0)
            date_label = time.strftime("%d/%m %H:%M", time.gmtime(stamp)) if stamp > 0 else ""
            keyboard.append([{"text": f"{marker} {title} {date_label}".strip()[:60],
                              "callback_data": f"notification_view:{item.get('id','')}:{page}"}])
        nav = []
        if page > 0:
            nav.append({"text": "⬅️ الأحدث", "callback_data": f"notifications_page:{page - 1}"})
        if page + 1 < page_count:
            nav.append({"text": "الأقدم ➡️", "callback_data": f"notifications_page:{page + 1}"})
        if nav:
            keyboard.append(nav)
        keyboard.append([{"text": "🏠 القائمة", "callback_data": "notifications_close"}])
    if message_id is not None:
        edit(chat_id, message_id, body, keyboard)
    else:
        send(chat_id, body, keyboard)

def show_user_notification(chat_id, uid, notification_id, page=0, message_id=None):
    item = next((value for value in get_user_notifications(uid)
                 if isinstance(value, dict) and str(value.get("id")) == str(notification_id)), None)
    if not item:
        text_value = "⚠️ الإشعار غير موجود أو تم حذفه."
        if message_id is not None:
            edit(chat_id, message_id, text_value, [[{"text": "⬅ الإشعارات", "callback_data": f"notifications_page:{page}"}]])
        else:
            send(chat_id, text_value, [[{"text": "⬅ الإشعارات", "callback_data": f"notifications_page:{page}"}]])
        return
    if not item.get("read"):
        mark_user_notification_read(uid, notification_id)
    stamp = int(item.get("created_at") or 0)
    date_label = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(stamp)) if stamp > 0 else "وقت غير محدد"
    body = "🔔 <b>رسالة من إدارة Hoot Pay</b>\\n" + esc(date_label) + "\\n\\n" + esc(item.get("message", ""))
    keyboard = [[{"text": "⬅️ رجوع للإشعارات", "callback_data": f"notifications_page:{page}"}]]
    if message_id is not None:
        edit(chat_id, message_id, body, keyboard)
    else:
        send(chat_id, body, keyboard)

def bottom_keyboard(uid):
    rows=[[{"text":"🏠 القائمة"},{"text":"💰 الرصيد"}],[{"text":"🔔 إشعاراتي"}],[{"text":"👤 الحسابات"},{"text":"📦 منتجاتي"}],[{"text":"📋 طلباتي"},{"text":"👤 حسابي"}],[{"text":"💸 بيع"},{"text":"➕ شحن"}]]
    if can_access_withdrawal(uid):
        rows[-1].append({"text":"🏧 سحب"})
    rows[-1].append({"text":"🆘 الدعم"})
    return {"keyboard":rows,"resize_keyboard":True,"is_persistent":True}

def send(chat_id, text, kb=None, bottom=False):
    d={"chat_id":chat_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    else: d["reply_markup"]=bottom_keyboard(chat_id)
    return tg("sendMessage", d)
def edit(chat_id, msg_id, text, kb=None):
    d={"chat_id":chat_id,"message_id":msg_id,"text":text,"parse_mode":"HTML"}
    if kb: d["reply_markup"]={"inline_keyboard":kb}
    tg("editMessageText", d)
def seller_label(p):
    if not p.get("seller"): return "👑 أدمن"
    return f"👤 مستخدم: {esc(p.get('seller'))}"
def get_all_account_products():
    return [p for p in get_products() if p.get("seller")]

def account_listing_in_stock(product):
    try:
        return int(product.get("stock", 0) or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return False

def get_account_products(category=None):
    products = [p for p in get_all_account_products() if account_listing_in_stock(p) and p.get("account_credentials_enc")]
    if category is not None:
        products = [p for p in products if str(p.get("cat", "")).strip() == str(category).strip()]
    return products

def get_seller_account_products(seller_uid):
    # Sellers retain access to sold-out listings so they can still review or remove them.
    return [p for p in get_all_account_products() if str(p.get("seller")) == str(seller_uid)]


def accounts_categories_kb():
    products = get_account_products()
    counts = {}
    # Keep the main account platforms visible even before the first listing arrives.
    categories = ["Facebook", "Gmail", "TikTok", "Instagram"]
    for product in products:
        category = str(product.get("cat", "")).strip()
        if category:
            categories.append(category)
            counts[category] = counts.get(category, 0) + 1
    categories = list(dict.fromkeys(categories))
    keyboard, row = [], []
    for category in sorted(categories, key=str.casefold):
        stored_category = next((str(p.get("cat", "")).strip() for p in products if str(p.get("cat", "")).strip() == category), category)
        row.append({"text": f"{cat_emoji(category)} {category} ({counts.get(category, 0)})", "callback_data": f"acc_cat:{stored_category}"})
        if len(row) == 2:
            keyboard.append(row); row = []
    if row: keyboard.append(row)
    keyboard.append([{"text": "⬅ القائمة الرئيسية", "callback_data": "menu_home"}])
    return keyboard


def account_product_card(product, viewer_uid):
    # Deliberate allow-list: never render seller_username, credentials, recovery, or internal fields.
    category = str(product.get("cat", "حساب")).strip()
    description = str(product.get("desc", ""))[:300]
    code = str(product.get("account_code") or ("ACC-" + str(product.get("id", ""))[-10:].upper()))
    return (f"👤 <b>حساب {esc(category)}</b>\\n"
            f"🆔 <b>كود الحساب:</b> <code>{esc(code)}</code>\\n\\n"
            f"💰 <b>السعر:</b> {esc(product_price_label(product, viewer_uid))}\\n\\n"
            f"📝 <b>وصف الحساب:</b>\\n{esc(description)}\\n\\n"
            "🔒 بيانات الدخول وكلمات المرور وبيانات الاسترداد غير معروضة للمشترين.")


def cats_kb():
    prods=[p for p in get_products() if not p.get("seller")]; cats=[]
    hidden=get_hidden_cats()
    custom_cats=get_custom_cats()
    product_counts={}
    for p in prods:
        product_counts[p["cat"]]=product_counts.get(p["cat"], 0)+1
        if p["cat"] not in cats and p["cat"] not in hidden: cats.append(p["cat"])
    for c in custom_cats:
        if c not in cats and c not in hidden and product_counts.get(c, 0): cats.append(c)
    boompay_snapshot = get_boompay_catalog()
    if boompay_snapshot and time.time() - int(boompay_snapshot.get("updated_at", 0)) <= 21600:
        overrides = get_boompay_category_overrides()
        labels = boompay_category_labels(boompay_snapshot, overrides)
        for category, count in boompay_categories_for_snapshot(boompay_snapshot, overrides).items():
            if count:
                cats.append(("boompay", category, count, labels.get(category, category)))
    kb=[]; row=[]
    for c in cats:
        if isinstance(c, tuple) and c[0] == "boompay":
            _, category, cnt, label = c
            row.append({"text":f"{label} ({cnt})","callback_data":f"bp_cat:{category}"})
        else:
            cnt=product_counts.get(c, 0)
            emoji=custom_cats.get(c, CAT_EMOJI.get(c, "📦"))
            row.append({"text":f"{emoji} {c} ({cnt})","callback_data":f"cat:{c}"})
        if len(row)==3: kb.append(row); row=[]
    if row: kb.append(row)
    return kb
def product_card(p, show_admin=False, viewer_uid=None):
    status="🟢 متوفر" if p["stock"]>0 else "🔴 نفذ"
    admin_info = f"\n🆔 <b>ID المنتج:</b> {esc(p['id'])}\n👤 <b>صاحبه:</b> {seller_label(p)}" if show_admin else ""
    price_label = product_price_label(p, viewer_uid)
    return f"━━━━━━━━━━━━━━\n{esc(p['emoji'])} <b>{esc(p['name'])}</b>\n━━━━━━━━━━━━━━\n\n💰 <b>السعر:</b> {esc(price_label)}\n📦 <b>المخزون:</b> {esc(p['stock'])}  |  {status}\n📂 <b>القسم:</b> {esc(p['cat'])}{admin_info}\n\n📝 <b>الوصف:</b>\n{esc(p['desc'])}\n\n⚠ <b>تنبيه:</b>\nتأكد قبل الشراء، والاستلام عن طريق الدعم {SUPPORT}"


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
        if int(claims.get("exp", 0)) < timestamp:
            return False
        if int(claims.get("nbf", 0)) > timestamp:
            return False
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
        if not isinstance(claims.get("body"), str) or not hmac.compare_digest(claims["body"], digest):
            return False
        return True
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        return False


def publish_marketplace_account_escrow_release(order_id, delay_seconds=86400):
    if not _qstash_configuration_ready() or not order_id: return "rejected"
    destination=quote(QSTASH_WORKER_URL,safe=":/")
    dedupe="hootpay-acct-escrow-"+hashlib.sha256((str(order_id)+":"+str(delay_seconds)+":"+str(int(time.time()))).encode()).hexdigest()[:48]
    outcome="uncertain"
    for _ in range(2):
        try:
            response=requests.post("https://qstash.upstash.io/v2/publish/"+destination,
                data=json.dumps({"type":"marketplace_account_escrow","oid":str(order_id)}).encode("utf-8"),
                headers={"Authorization":"Bearer "+QSTASH_TOKEN,"Content-Type":"application/json",
                         "Upstash-Delay":str(max(1,int(delay_seconds)))+"s","Upstash-Retries":"5",
                         "Upstash-Deduplication-Id":dedupe},timeout=8,allow_redirects=False)
            if 200<=response.status_code<300:
                try:
                    if response.json().get("messageId"): return "accepted"
                except Exception: pass
                outcome="uncertain"
            elif response.status_code in (408,409) or response.status_code>=500: outcome="uncertain"
            else: return "rejected"
        except Exception: outcome="uncertain"
    return outcome


def publish_boompay_qstash_tick(deduplication_id, delay="1s"):
    """Return accepted, rejected, or uncertain; timeouts are never definite rejection."""
    if not _qstash_configuration_ready():
        return "rejected"
    if not isinstance(deduplication_id, str) or not deduplication_id:
        return "rejected"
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
        if response.status_code in (408, 409) or response.status_code >= 500:
            # Request timeout/conflict may mean a prior publish already exists.
            return "uncertain"
        if 300 <= response.status_code < 400 or 400 <= response.status_code < 500:
            return "rejected"
        try:
            payload = response.json()
        except Exception:
            return "uncertain"
        return "accepted" if isinstance(payload, dict) and payload.get("messageId") else "uncertain"
    except requests.exceptions.RequestException:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"
    except Exception:
        print("BOOMPAY QSTASH PUBLISH OUTCOME UNCERTAIN")
        return "uncertain"


def _boompay_has_automatic_work():
    if get_boompay_fulfillment_mode() != "automatic" or not redis or REDIS_DOWN:
        return False
    try:
        human_action_statuses = {"AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED", "FAILED", "CANCELLED"}
        return any(
            item.get("provider_submission_state") in ("not_submitted", "uncertain", "accepted")
            and (item.get("provider_submission_state") != "accepted" or (
                item.get("provider_order_code")
                and str(item.get("provider_order_status") or "").strip().upper()
                not in human_action_statuses
            ))
            for item in get_boompay_pending()
        )
    except Exception:
        return False


def run_boompay_worker(limit=20):
    """Process automatic submissions and status checks; no-op while Manual is effective."""
    if get_boompay_fulfillment_mode() != "automatic":
        return {"ok": True, "mode": "manual", "submitted": 0,
                "uncertain": 0, "blocked": 0, "poll": None}
    candidates = [
        item for item in get_boompay_pending()
        if item.get("provider_submission_state") in ("not_submitted", "uncertain")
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
    try:
        worker_payload=json.loads(raw_body.decode("utf-8") or "{}")
    except Exception:
        return jsonify({"ok":False,"error":"invalid_worker_payload"}), 400
    if isinstance(worker_payload,dict) and worker_payload.get("type")=="marketplace_account_escrow":
        result=process_marketplace_account_escrow_order(str(worker_payload.get("oid","")))
        return jsonify(result),(200 if result.get("ok") else 503)
    result = run_boompay_worker(limit=5)
    if not result.get("ok"):
        return jsonify(result), 503
    if _boompay_has_automatic_work():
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
        schedule_result = publish_boompay_qstash_tick(
            dedupe, delay=str(BOOMPAY_QSTASH_DELAY_SECONDS) + "s"
        )
        if schedule_result != "accepted":
            return jsonify({"ok": False, "error": "qstash_reschedule_" + schedule_result}), 503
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
    # Trust only Vercel's edge-derived country header, never the client-supplied country code.
    trusted_country_code = str(request.headers.get('x-vercel-ip-country', '')).strip().upper()
    if not re.fullmatch(r'[A-Z]{2}', trusted_country_code):
        return jsonify({'ok':False,'message':'country_detection_unavailable'}), 503
    country = {
        'country_code': trusted_country_code,
        'country_name': str(payload.get('country_name') or trusted_country_code)[:80],
        'currency': str(payload.get('currency') or '')[:3].upper(),
    }
    if not save_confirmed_country(uid, country):
        return jsonify({'ok':False,'message':'save_failed'}), 503
    send(int(uid), '✅ <b>تم تأكيد دولتك وحفظها بنجاح!</b>\\n\\nالدولة: ' + esc(str(country['country_name'])) + '\\nعملة محفظة Hoot Pay: <b>' + esc(get_user_currency(uid) or 'غير متاحة') + '</b>\\n\\nتقدر تستخدم Hoot Pay دلوقتي، ومش هنطلب منك تأكيد الدولة مرة تانية.', bottom=True)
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
        handle_cb(uid, chat_id, msg_id, data, q.get("message", {}).get("chat", {}).get("type", "")); return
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

def boompay_admin_order_actions(order):
    """Return safe admin actions for a pending provider order."""
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state in ("submitting", "uncertain"):
        return False, False
    if state == "accepted":
        if status == "COMPLETED":
            return True, False
        if status in ("FAILED", "CANCELLED"):
            return False, True
        return False, False
    return True, True


def boompay_admin_order_status_label(order):
    state = str(order.get("provider_submission_state") or "not_submitted").strip().lower()
    status = str(order.get("provider_order_status") or "").strip().upper()
    if state == "submitting":
        return "جاري الإرسال للمزود"
    if state == "uncertain":
        return "نتيجة الإرسال غير مؤكدة — مراجعة مطلوبة"
    if state == "blocked":
        return "متوقف قبل الإرسال"
    if state == "accepted":
        if status == "AWAITING_ACTIVATION_INFO":
            return "يحتاج بيانات تفعيل"
        if status == "SUPPORT_REQUIRED":
            return "يتطلب مراجعة دعم المزود"
        if status == "COMPLETED":
            return "اكتمل لدى المزود"
        if status in ("FAILED", "CANCELLED"):
            return "فشل لدى المزود — استرداد آمن متاح"
        return "حالة المزود: " + (status or "مقبول")
    return "بانتظار التنفيذ اليدوي"


def admin_panel(chat_id):
    ps=get_list("hootpay:pending_sell"); pt=get_list("hootpay:pending_topup"); pw=get_list("hootpay:pending_withdraw"); po=get_list("hootpay:pending_orders"); bp=get_boompay_pending()
    account_disputes=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="disputed"]
    held_accounts=[x for x in po if x.get("account_sale") and x.get("escrow_status")=="held"]
    send(chat_id, f"🛠 <b>لوحة الأدمن</b>\n\n📦 طلبات شراء معلقة: {len(po)}\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\n🚨 بلاغات الحسابات: {len(account_disputes)}\n🛍 طلبات BoomPay معلقة: {len(bp)}\n⏳ بيع معلق: {len(ps)}\n⏳ شحن معلق: {len(pt)}\n⏳ سحب معلق: {len(pw)}\n📦 إجمالي المنتجات: {len(get_products())}", [
        [{"text":"💰 أرباح المنصة","callback_data":"admin_profit"}],
        [{"text":f"📦 طلبات الشراء ({len(po)})","callback_data":"admin_orders"}],
        [{"text":f"🚨 بلاغات الحسابات ({len(account_disputes)})","callback_data":"admin_account_disputes"}],
        [{"text":f"🔐 حسابات تحت الضمان ({len(held_accounts)})","callback_data":"admin_account_escrows"}],
        [{"text":"📂 إدارة الأقسام","callback_data":"admin_cats"}],
        [{"text":"🛠 إدارة المنتجات","callback_data":"admin_manage"}],
        [{"text":f"بيع معلق ({len(ps)})","callback_data":"admin_sell"},{"text":f"شحن معلق ({len(pt)})","callback_data":"admin_topup"}],
        [{"text":f"سحب معلق ({len(pw)})","callback_data":"admin_withdraw"},{"text":"➕ إضافة خدمة","callback_data":"admin_add"}],
        [{"text":f"💸 عمولة السوق: {get_marketplace_commission_rate():g}%","callback_data":"admin_commission"}],
        [{"text":"💳 الحد الأدنى للشحن","callback_data":"admin_topup_limits"}],
        [{"text":f"🌍 البيع: {'لجميع الدول' if get_marketplace_selling_scope() == 'all' else 'للمصريين فقط'} — تغيير","callback_data":"admin_sell_scope_toggle"}],
        [{"text":f"🏧 نطاق السحب: {'جميع المستخدمين' if get_withdrawal_scope() == 'all' else 'المصريون فقط'} — تغيير","callback_data":"admin_withdraw_scope_toggle"}],
        [{"text":"👤 إدارة حسابات المستخدمين","callback_data":"admin_account_manage"}],
        [{"text":"🗂 تصنيف منتجات المتجر","callback_data":"admin_boompay_categories"}],
        [{"text":"🔐 إعدادات مزود BoomPay","callback_data":"admin_boompay"}],
        [{"text":"🔍 بحث ب ID مستخدم","callback_data":"admin_search"}],
        [{"text":"🔔 إرسال إشعار لمستخدم","callback_data":"admin_notify_user"}],
        [{"text":"🗑 مسح كل المنتجات","callback_data":"admin_wipe"}],
    ])

def handle_cb(uid, chat_id, msg_id, data, chat_type=""):
    admin_prefixes = ("admin_","adisp_release:","adisp_refund:","adisp_view:","aescrow_view:","aescrow_retry:","account_edit:","account_delete_confirm:","account_delete:","bp_admin_","bp_admin_done:","bp_admin_no:","cat_view:","cat_toggle:","cat_del:","cat_rename:","cat_emoji:","cat_add_new","ao_ok:","ao_no:","mcat:","mprod:","mdel:","medit_","as_ok:","as_no:","at_ok:","at_no:","aw_ok:","aw_no:","del:")
    if data.startswith(admin_prefixes) and not is_admin(uid):
        edit(chat_id, msg_id, "❌ انت مش أدمن.")
        return
    if data=="admin_notify_cancel":
        clear_state(uid)
        edit(chat_id, msg_id, "تم إلغاء إرسال الإشعار.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_notify_user":
        if chat_type != "private" or str(chat_id) != str(uid):
            edit(chat_id, msg_id, "🔒 إرسال الإشعارات متاح للأدمن في المحادثة الخاصة مع البوت فقط.")
            return
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة. لم يبدأ إرسال أي إشعار.")
            return
        save_state(uid, {"step": "admin_notify_user_id"})
        edit(chat_id, msg_id, "🔔 <b>إرسال إشعار لمستخدم</b>\\n\\nابعت ID المستخدم المستهدف. تقدر تجيبه من «حسابي» عند المستخدم.",
             [[{"text":"❌ إلغاء","callback_data":"admin_notify_cancel"}]])
    elif data=="notifications_list" or data.startswith("notifications_page:"):
        if chat_type != "private":
            edit(chat_id, msg_id, "🔒 صندوق الإشعارات متاح في المحادثة الخاصة فقط.")
            return
        page = data.split(":", 1)[1] if ":" in data else 0
        show_user_notifications(chat_id, uid, page, msg_id)
    elif data.startswith("notification_view:"):
        if chat_type != "private":
            edit(chat_id, msg_id, "🔒 الإشعارات متاحة في المحادثة الخاصة فقط.")
            return
        parts = data.split(":")
        notification_id = parts[1] if len(parts) > 1 else ""
        page = parts[2] if len(parts) > 2 else 0
        show_user_notification(chat_id, uid, notification_id, page, msg_id)
    elif data=="notifications_close":
        edit(chat_id, msg_id, "🏠 استخدم القائمة بالأسفل.")
    elif data=="admin_profit":
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ قاعدة البيانات غير متاحة؛ لا يمكن حساب الأرباح بأمان.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        report = get_platform_profit_report()
        body = (
            "💰 <b>أرباح منصة Hoot Pay</b>\\n\\n"
            "<b>صافي الربح المسجل:</b>\\n"
            f"🇪🇬 {format_currency_amount(report['totals']['EGP'], 'EGP')}\\n"
            f"🌍 {format_currency_amount(report['totals']['USD'], 'USD')}\\n\\n"
            "<b>تفصيل مصادر الربح:</b>\\n"
            f"• عمولات سوق المستخدمين والحسابات: {format_currency_amount(report['commissions']['EGP'], 'EGP')} + {format_currency_amount(report['commissions']['USD'], 'USD')}\\n"
            f"• عمولة منتجات المنصة بنفس نسبة البائعين: {format_currency_amount(report['platform_product_commissions']['EGP'], 'EGP')} + {format_currency_amount(report['platform_product_commissions']['USD'], 'USD')}\\n"
            f"• هامش طلبات BoomPay المكتملة: {format_currency_amount(report['boompay']['EGP'], 'EGP')} + {format_currency_amount(report['boompay']['USD'], 'USD')}\\n"
            f"• طلبات BoomPay المحسوبة: {report['boompay_orders']}\\n\\n"
            "<b>مبيعات منتجات المتجر:</b>\\n"
            f"• إجمالي المبيعات المسجل: {format_currency_amount(report['product_sales']['EGP'], 'EGP')} + {format_currency_amount(report['product_sales']['USD'], 'USD')}\\n"
            "عمولة منتجات المنصة تُحسب بنفس نسبة عمولة البائعين وقت إتمام الطلب، وتُضاف لصافي الربح؛ إجمالي المبيعات معروض منفصلًا.\\n"
            "إيداعات العملاء وأرصدتهم المحجوزة والسحوبات ليست أرباحًا للمنصة.\\n"
            + (f"\\n⚠️ توجد {report['unclassified_boompay_orders']} طلبات BoomPay مكتملة قديمة تعذر حساب هامشها لغياب بيانات تكلفة أو سعر صرف كافٍ." if report['unclassified_boompay_orders'] else "")
        )
        edit(chat_id, msg_id, body, [[{"text":"🔄 تحديث الأرباح","callback_data":"admin_profit"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_wipe":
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
        if not redis or REDIS_DOWN:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة."); return
        orders=get_boompay_pending()
        if not orders:
            edit(chat_id,msg_id,"📦 لا توجد طلبات BoomPay معلقة.",[[{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}]]); return
        kb=[]
        status_lines=[]
        for order in orders[:20]:
            oid = str(order.get("oid", ""))
            name = str(order.get("name", "منتج"))[:55]
            status_lines.append(
                f"• <code>{esc(oid)}</code> — {esc(name)}: "
                + esc(boompay_admin_order_status_label(order))
            )
            can_complete, can_reject = boompay_admin_order_actions(order)
            label=f"{name} — {format_currency_amount(order.get('price',0),order.get('price_currency','EGP'))} — {order.get('uid','')}"
            if can_complete:
                kb.append([{"text":"✅ تسجيل التسليم: "+label[:35],"callback_data":"bp_admin_done:"+oid}])
            if can_reject:
                kb.append([{"text":"❌ رفض واسترجاع: "+oid,"callback_data":"bp_admin_no:"+oid}])
        kb.append([{"text":"⬅ إعدادات BoomPay","callback_data":"admin_boompay"}])
        body = (
            "📦 <b>طلبات BoomPay المعلقة</b>\n\n"
            + "\n".join(status_lines)
            + "\n\nالتسليم اليدوي متاح للطلبات غير المرسلة فقط، أو لتسجيل بيانات التسليم بعد تأكيد اكتمال الطلب لدى المزود. "
              "لا ترفض أو تسترد طلبًا أرسله المزود أو كانت نتيجة إرساله غير مؤكدة."
        )
        edit(chat_id,msg_id,body,kb)
    elif data.startswith("bp_admin_done:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة بيانات التسليم متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status != "COMPLETED"
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن تسجيل التسليم يدويًا قبل تأكيد أن BoomPay أكمل الطلب. راجع حالة الطلب لدى المزود أولًا.")
            return
        save_state(uid,{"step":"boompay_fulfill","oid":oid})
        customer_data=decrypt_boompay_customer_data(order)
        if order.get("customer_data_enc") and customer_data is None:
            edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات العميل. لا تكمل تنفيذ الطلب؛ راجع BOOMPAY_ENCRYPTION_SECRET وإعدادات التشفير أولًا.")
            return
        if isinstance(customer_data,dict):
            customer_lines="\\n".join("• "+esc(k)+": "+esc(v) for k,v in customer_data.items())
        elif isinstance(customer_data,str):
            customer_lines=esc(customer_data)
        else:
            customer_lines=""
        provider_ref_hint = ""
        if submission_state == "accepted":
            provider_ref_hint = (
                "\\n\\nمرجع BoomPay المؤكد: <code>"
                + esc(order.get("provider_order_code") or "")
                + "</code>\\nلازم تستخدم نفس المرجع حرفيًا."
            )
        edit(chat_id,msg_id,"📋 <b>بيانات العميل للطلب</b>\\n"+(customer_lines or "لا توجد بيانات إضافية.")+provider_ref_hint+"\\n\\nابعت: مرجع الطلب عند المزود ثم | ثم بيانات التسليم للعميل.\\nمثال: BP-123 | كود التفعيل")
    elif data.startswith("bp_admin_no:"):
        if chat_type != "private":
            edit(chat_id,msg_id,"⚠️ معالجة طلبات BoomPay متاحة في المحادثة الخاصة مع البوت فقط."); return
        oid=data.split(":",1)[1]
        order=next((x for x in get_boompay_pending() if str(x.get("oid"))==oid),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو اتعالج بالفعل."); return
        submission_state = order.get("provider_submission_state")
        provider_status = str(order.get("provider_order_status") or "").strip().upper()
        if submission_state in ("submitting", "uncertain") or (
            submission_state == "accepted" and provider_status not in ("FAILED", "CANCELLED")
        ):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض/استرداد الطلب إلا بعد تأكيد BoomPay لحالة FAILED أو CANCELLED. راجع حالة الطلب لدى المزود أولًا.")
            return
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
             boompay_store_keyboard(snapshot, page, category, uid))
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
             boompay_store_keyboard(snapshot, 0, category, uid))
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
             boompay_store_keyboard(snapshot, page, viewer_uid=uid))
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
            f"💵 السعر: <b>{esc(boompay_display_price(item, uid))}</b>",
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
            ("instructions", "📌 تعليمات الحصول على 2FA OTP"),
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
            "⚡ عند تأكيد الشراء يتم خصم الرصيد ويبدأ تجهيز طلبك مباشرة.",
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
        try:
            required_fields=customer_input_fields(item)
        except ValueError:
            edit(chat_id,msg_id,"⚠️ بيانات المنتج غير مكتملة أو غير متوافقة. لم يتم حجز أي مبلغ."); return
        if required_fields:
            save_state(uid,{"step":"boompay_customer_data","product_index":index,"catalog_version":version,"fields":required_fields,"values":{},"field_index":0})
            edit(chat_id,msg_id,f"📝 المنتج يحتاج بيانات قبل تأكيد الحجز.\\nاكتب قيمة: <b>{esc(required_fields[0])}</b>\\nلن يتم خصم أي مبلغ إلا بعد استكمال البيانات.")
            return
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version)
        if error:
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","currency":"⚠️ عملة المحفظة غير مؤكدة. لم يتم الخصم.","fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.", "scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            edit(chat_id,msg_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        edit(chat_id,msg_id,f"✅ تم استلام طلبك وحجز {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}.\n\n🛍 {esc(order['name'])}\n🆔 رقم الطلب: <code>{esc(order['oid'])}</code>\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.\nالطلب في انتظار مراجعة الإدارة وتنفيذه.")
        send(ADMIN_ID,f"📦 <b>طلب BoomPay يدوي جديد</b>\nالمنتج: {esc(order['name'])}\nسعر العميل: {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))}\nالعميل: {esc(uid)}\nرقم الطلب: <code>{esc(order['oid'])}</code>\nتكلفة المزود: ${esc(order['provider_usd'])}\nمرجع سعر المزود: {esc(order['fx_rate'])} بتاريخ {esc(order['fx_date'])}\nمرجع تحويل محفظة العميل: {esc(order.get('wallet_fx_rate',1))} بتاريخ {esc(order.get('wallet_fx_date',''))}")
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
    elif data=="admin_topup_limits":
        egp_min = get_minimum_topup("EGP")
        usd_min = get_minimum_topup("USD")
        edit(chat_id, msg_id,
             "💳 <b>الحد الأدنى للشحن</b>\\n\\n"
             f"🇪🇬 المصريون: <b>{format_currency_amount(egp_min, 'EGP')}</b>\\n"
             f"🌍 غير المصريين: <b>{format_currency_amount(usd_min, 'USD')}</b>\\n\\n"
             "ملحوظة: وسائل الشحن المتاحة حاليًا بالجنيه المصري فقط؛ حد الدولار محفوظ وجاهز لتطبيقه عند إضافة وسيلة شحن بالدولار.\\n\\n"
             "اختر العملة التي تريد تغيير حدها الأدنى:",
             [[{"text":"✏ تغيير حد المصريين (EGP)","callback_data":"admin_topup_min_egp"}],
              [{"text":"✏ تغيير حد غير المصريين (USD)","callback_data":"admin_topup_min_usd"}],
              [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data in ("admin_topup_min_egp", "admin_topup_min_usd"):
        currency = "EGP" if data.endswith("_egp") else "USD"
        save_state(uid, {"step": "admin_min_topup", "currency": currency})
        edit(chat_id, msg_id,
             f"ابعت الحد الأدنى الجديد للشحن بعملة {currency}.\\n"
             f"الحد الحالي: {format_currency_amount(get_minimum_topup(currency), currency)}\\n"
             "لازم يكون رقم أكبر من صفر، ويمكنك استخدام الكسور.",
             [[{"text":"⬅ إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}]])
    elif data=="admin_commission":
        rate=get_marketplace_commission_rate()
        total_egp=get_marketplace_commission_total("EGP")
        total_usd=get_marketplace_commission_total("USD")
        save_state(uid, {"step":"market_commission"})
        edit(chat_id, msg_id, f"💸 <b>إعداد عمولة سوق المستخدمين</b>\n\nالنسبة الحالية: <b>{rate:g}%</b>\nإجمالي العمولات المسجلة: <b>{format_currency_amount(total_egp,'EGP')} + {format_currency_amount(total_usd,'USD')}</b>\n\nابعت النسبة الجديدة من 0 إلى 100.\nمثال: 10 أو 7.5", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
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
    elif data=="admin_account_escrows":
        held=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not held:
            edit(chat_id,msg_id,"لا توجد حسابات تحت الضمان حاليًا.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in held:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🔐 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"aescrow_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🔐 <b>حسابات تحت ضمان 24 ساعة: {len(held)}</b>",kb)
    elif data.startswith("aescrow_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="held"),None)
        if not order:
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد تحت الضمان."); return
        remaining=max(0,int(order.get("escrow_until") or 0)-int(time.time()))
        details=(f"🔐 <b>حساب تحت الضمان</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ المحجوز: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nالمتبقي: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة")
        edit(chat_id,msg_id,details,[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}],[{"text":"⬅ حسابات تحت الضمان","callback_data":"admin_account_escrows"}]])
    elif data=="admin_account_disputes":
        disputes=[x for x in get_list("hootpay:pending_orders") if x.get("account_sale") and x.get("escrow_status")=="disputed"]
        if not disputes:
            edit(chat_id,msg_id,"✅ لا توجد بلاغات حسابات معلقة.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for order in disputes:
            oid=str(order.get("oid",""))
            kb.append([{"text":f"🚨 {esc(order.get('name','حساب'))} — {esc(order.get('uid'))}","callback_data":f"adisp_view:{oid}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"🚨 <b>بلاغات الحسابات المعلقة: {len(disputes)}</b>\nاختر بلاغًا لمراجعته:",kb)
    elif data.startswith("adisp_view:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id and x.get("account_sale") and x.get("escrow_status")=="disputed"),None)
        if not order:
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        details=(f"🚨 <b>بلاغ حساب</b>\nالحساب: {esc(order.get('name'))}\nالكود: <code>{esc(order.get('account_code'))}</code>"
                 f"\nالمشتري: {esc(order.get('uid'))}\nالبائع: {esc(order.get('seller'))}"
                 f"\nالمبلغ: {esc(format_currency_amount(order.get('price',0),order.get('buyer_currency','EGP')))}"
                 f"\nوقت البلاغ: {esc(order.get('dispute_at','غير متاح'))}")
        edit(chat_id,msg_id,details,[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}],[{"text":"⬅ البلاغات","callback_data":"admin_account_disputes"}]])
    elif data=="admin_orders":
        lst=get_list("hootpay:pending_orders")
        regular_orders=[x for x in lst if not x.get("account_sale")]
        held_accounts=[x for x in lst if x.get("account_sale") and x.get("escrow_status")=="held"]
        if not regular_orders:
            edit(chat_id,msg_id,f"📦 لا توجد طلبات متجر عادية معلقة.\nحسابات تحت ضمان 24 ساعة: {len(held_accounts)}.\nالبلاغات تُراجع من زر بلاغات الحسابات.",[[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]]); return
        kb=[]
        for i,x in enumerate(regular_orders):
            kb.append([{"text":f"✅ تأكيد - {esc(x['name'])[:20]} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}","callback_data":f"ao_ok:{x.get('oid', i)}"}])
            kb.append([{"text":f"❌ رفض - ID: {esc(x['uid'])}","callback_data":f"ao_no:{x.get('oid', i)}"}])
        kb.append([{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}])
        edit(chat_id,msg_id,f"📦 <b>طلبات المتجر العادية المعلقة: {len(regular_orders)}</b>\n🔐 حسابات تحت ضمان 24 ساعة: {len(held_accounts)}\nحسابات المستخدمين لا تُسوّى من هذه الشاشة.",kb)
        for i,x in enumerate(regular_orders):
            send(ADMIN_ID,f"📦 <b>طلب شراء #{i}</b>\n\n🛒 <b>المنتج:</b> {esc(x['name'])}\n💰 <b>المبلغ على المشتري:</b> {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\n💵 <b>سعر البائع:</b> {esc(format_currency_amount(x.get('seller_gross',x['price']),x.get('seller_currency','EGP')))}\n🆔 <b>ID العميل:</b> {esc(x['uid'])}\n📦 <b>ID المنتج:</b> {esc(x['pid'])}")
    elif data.startswith("ao_ok:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⏳ حسابات المستخدمين لا تُسوّى يدويًا قبل انتهاء ضمان الـ24 ساعة. استخدم مراجعة البلاغات عند وجود مشكلة."); return
        if x.get("seller"):
            settled=settle_marketplace_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم تتم التسوية المالية. تأكد من اتصال Upstash Redis، ولم يتم اعتماد البيع. راجع حالة الطلب قبل المحاولة مرة أخرى."); return
            gross=round(float(x.get("seller_gross",x["price"])),2)
            currency=str(x.get("seller_currency") or "EGP")
            rate=float(x.get("commission_rate", 10))
            fee=round(gross*rate/100,2)
            seller_net=round(gross-fee,2)
            send(str(x["seller"]), f"💰 تم بيع حسابك: {esc(x['name'])}\nسعر البيع: {esc(format_currency_amount(gross,currency))}\nالعمولة ({rate:g}%): {esc(format_currency_amount(fee,currency))}\nصافي أرباحك: {esc(format_currency_amount(seller_net,currency))}")
        else:
            settled=settle_regular_order_atomic(x, "done")
            if settled == 2:
                edit(chat_id, msg_id, "الطلب اتعالج بالفعل."); return
            if settled != 1:
                edit(chat_id, msg_id, "⚠️ لم يتم تأكيد الطلب. تعذر تحديث الرصيد والطلب بأمان؛ لم يتم اعتماد أي تغيير."); return
        buyer_currency=str(x.get("buyer_currency") or "EGP")
        send(str(x["uid"]), f"✅ <b>تم اكتمال طلبك!</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],buyer_currency))} اتخصمت من رصيدك\n\nللاستلام تواصل مع الدعم: {SUPPORT}")
        edit(chat_id, msg_id, f"✅ تم تأكيد الطلب وخصم {esc(format_currency_amount(x['price'],buyer_currency))} من العميل {esc(x['uid'])}.")
    elif data.startswith("ao_no:"):
        order_ref=data[6:]; lst=get_list("hootpay:pending_orders")
        i=next((n for n,item in enumerate(lst) if str(item.get("oid",""))==order_ref), None)
        if i is None:
            try: i=int(order_ref)
            except: i=None
        if i is None or i<0 or i>=len(lst): edit(chat_id, msg_id, "اتعالج خلاص."); return
        x=lst[i]
        if x.get("account_sale"):
            edit(chat_id,msg_id,"⚠️ لا يمكن رفض حساب تم تسليمه تلقائيًا من شاشة الطلبات العادية. استخدم مراجعة بلاغات الحسابات."); return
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
        send(str(x["uid"]), f"❌ <b>تم رفض طلبك</b>\n\n🛒 {esc(x['name'])}\n💰 {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} رجعت لرصيدك\n\nتواصل مع الدعم لمعرفة السبب: {SUPPORT}")
        edit(chat_id, msg_id, f"❌ تم رفض الطلب ورجعت الفلوس للعميل {esc(x['uid'])}.")
    elif data.startswith("acc_report:"):
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 الإبلاغ عن مشكلة متاح من المحادثة الخاصة فقط."); return
        order_id=data.split(":",1)[1]
        result=report_marketplace_account_issue(uid,order_id)
        if result==1:
            order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),{})
            send(ADMIN_ID,f"🚨 <b>بلاغ على حساب مباع</b>\nالحساب: {esc(order.get('name'))}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالطلب: <code>{esc(order_id)}</code>\nتم إيقاف التسوية التلقائية لحين مراجعة البلاغ.",[[{"text":"✅ إغلاق البلاغ واستكمال الضمان","callback_data":f"adisp_release:{order_id}"}],[{"text":"↩️ رد المبلغ للمشتري","callback_data":f"adisp_refund:{order_id}"}]])
            edit(chat_id,msg_id,"🚨 تم تسجيل بلاغك وإيقاف صرف مستحقات البائع. الإدارة ستراجع المشكلة وتتواصل معك.")
        elif result==2: edit(chat_id,msg_id,"تم تسجيل بلاغك بالفعل، ومستحقات البائع ما زالت موقوفة لحين المراجعة.")
        elif result==-5: edit(chat_id,msg_id,"انتهت مدة الضمان؛ تواصل مع الدعم إذا ظهرت مشكلة.")
        else: edit(chat_id,msg_id,"تعذر تسجيل البلاغ. تأكد أن الطلب يخصك وأنه ما زال داخل مدة الضمان.")
    elif data.startswith("aescrow_retry:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="held":
            edit(chat_id,msg_id,"الطلب غير موجود أو لم يعد في حالة ضمان."); return
        remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
        scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
        if scheduled=="accepted": edit(chat_id,msg_id,"✅ تمت إعادة جدولة تحرير مستحقات الحساب بعد انتهاء مدة الضمان.")
        else: edit(chat_id,msg_id,"⚠️ لم نتأكد من جدولة QStash. الأموال ما زالت محجوزة ولم يتم صرفها.")
    elif data.startswith("adisp_release:") or data.startswith("adisp_refund:"):
        order_id=data.split(":",1)[1]
        order=next((x for x in get_list("hootpay:pending_orders") if str(x.get("oid"))==order_id),None)
        if not order or not order.get("account_sale") or order.get("escrow_status")!="disputed":
            edit(chat_id,msg_id,"البلاغ غير موجود أو تمت معالجته بالفعل."); return
        if data.startswith("adisp_release:"):
            resolved=resolve_marketplace_account_dispute(order_id)
            if resolved!=1:
                edit(chat_id,msg_id,"⚠️ تعذر إغلاق البلاغ بأمان. الأموال ما زالت محجوزة."); return
            remaining=max(1,int(order.get("escrow_until") or 0)-int(time.time()))
            scheduled=publish_marketplace_account_escrow_release(order_id,remaining)
            send(str(order["uid"]),"✅ راجعت الإدارة بلاغك وأغلقت البلاغ. يستمر ضمان الحساب حتى اكتمال 24 ساعة من وقت الشراء.")
            send(str(order["seller"]),"✅ تمت مراجعة بلاغ المشتري وإغلاقه. مستحقاتك ستُحرر بعد اكتمال مدة الضمان الأصلية البالغة 24 ساعة.")
            if scheduled=="accepted":
                edit(chat_id,msg_id,"✅ تم إغلاق البلاغ. سيظل المبلغ محجوزًا حتى نهاية الـ24 ساعة الأصلية.")
            else:
                edit(chat_id,msg_id,"⚠️ تم إغلاق البلاغ لكن لم نتأكد من إعادة جدولة QStash. المبلغ ما زال محجوزًا؛ استخدم زر إعادة الجدولة من حسابات تحت الضمان.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order_id}"}]])
        else:
            settled=settle_marketplace_order_atomic(order,"rejected",True)
            if settled==2: edit(chat_id,msg_id,"الطلب اتعالج بالفعل."); return
            if settled!=1: edit(chat_id,msg_id,"⚠️ تعذرت إعادة المبلغ بأمان. لم تتغير الأرصدة؛ حاول بعد التأكد من قاعدة البيانات."); return
            send(str(order["uid"]),f"↩️ قررت الإدارة رد مبلغ الحساب {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))} إلى رصيدك.")
            send(str(order["seller"]),"⚠️ قررت الإدارة إلغاء البيع ورد المبلغ للمشتري. الحساب لن يعود تلقائيًا للمخزون لأن بياناته تم تسليمها.")
            edit(chat_id,msg_id,"↩️ تم رد المبلغ للمشتري دون إعادة الحساب للمخزون.")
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
            kb.append([{"text":f"{p['emoji']} {esc(p['name'])} - {esc(format_currency_amount(p['price'],p.get('price_currency','EGP')))} | {seller_label(p)}","callback_data":f"mprod:{p['id']}"}])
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
    elif data=="admin_account_manage":
        save_state(uid, {"step":"account_manage_lookup"}); edit(chat_id, msg_id, "👤 ابعت كود الحساب اللي عايز تعدّل وصفه أو تحذفه. مثال: ACC-ABC123")
    elif data.startswith("account_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو لم يعد متاحًا."); return
        save_state(uid,{"step":"account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 الوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("account_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_all_account_products() if str(p.get("id"))==pid),None)
        if not product: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف الحساب <code>{esc(code)}</code>؟",[[{"text":"نعم، احذف الحساب","callback_data":f"account_delete:{pid}"}],[{"text":"إلغاء","callback_data":"admin_account_manage"}]])
    elif data.startswith("account_delete:"):
        pid=data.split(":",1)[1]
        removed=delete_products_atomic("id",pid)
        if removed is None: edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed < 0: edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلق عليه. عالج الطلب أولًا."); return
        if removed == 0: edit(chat_id,msg_id,"الحساب غير موجود أو تم حذفه بالفعل."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب.",[[{"text":"إدارة حساب آخر","callback_data":"admin_account_manage"}],[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_sell_scope_toggle":
        current = get_marketplace_selling_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_marketplace_selling_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد البيع في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع الدول'
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق البيع إلى: <b>{label}</b>.\n\nنطاق السحب مستقل ويمكن تغييره من لوحة الأدمن. الشراء متاح للجميع.", [[{"text":"🔄 تغيير نطاق البيع مرة أخرى","callback_data":"admin_sell_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_withdraw_scope_toggle":
        current = get_withdrawal_scope()
        target = 'egypt_only' if current == 'all' else 'all'
        if not save_withdrawal_scope(target):
            edit(chat_id, msg_id, "⚠️ تعذر حفظ إعداد السحب في قاعدة البيانات. لم يتم تغيير الوضع.", [[{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
            return
        label = 'المصريون فقط' if target == 'egypt_only' else 'جميع المستخدمين'
        extra = "وسائل السحب الحالية (فودافون كاش واتصالات كاش) ما زالت بالجنيه المصري فقط؛ المحافظ الدولارية لن تتمكن من إرسال طلب سحب حتى إضافة وسيلة دولارية." if target == 'all' else "لن يظهر زر السحب إلا للمصريين أصحاب الدولة المؤكدة."
        edit(chat_id, msg_id, f"✅ تم تغيير نطاق السحب إلى: <b>{label}</b>.\n\n{extra}\n\nسيتم تحديث قائمة المستخدم عند عرضها له من جديد.", [[{"text":"🔄 تغيير نطاق السحب مرة أخرى","callback_data":"admin_withdraw_scope_toggle"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
    elif data=="admin_back": admin_panel(chat_id)
    elif data=="menu_my_products":
        products=get_seller_account_products(uid)
        if not products:
            edit(chat_id,msg_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن.",[[{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}]]); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ القائمة الرئيسية","callback_data":"menu_home"}])
        edit(chat_id,msg_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard)
    elif data.startswith("myacc_prod:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك أو لم يعد متاحًا.",[[{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}]]); return
        edit(chat_id,msg_id,account_product_card(product,uid),[
            [{"text":"✏️ تعديل الوصف","callback_data":f"myacc_edit:{pid}"}],
            [{"text":"🗑 حذف الحساب نهائيًا","callback_data":f"myacc_delete_confirm:{pid}"}],
            [{"text":"⬅ منتجاتي","callback_data":"menu_my_products"}],
        ])
    elif data.startswith("myacc_edit:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك تعديل هذا الحساب أو أنه لم يعد متاحًا."); return
        save_state(uid,{"step":"my_account_edit_desc","pid":pid})
        edit(chat_id,msg_id,f"📝 <b>تعديل وصف الحساب</b>\\nالكود: <code>{esc(product.get('account_code') or ('ACC-'+str(pid)[-10:].upper()))}</code>\\nالوصف الحالي:\\n{esc(product.get('desc',''))}\\n\\nابعت الوصف الجديد (حتى 300 حرف). لا تضع اسم المستخدم أو كلمة المرور أو بيانات الاسترداد؛ الوصف ظاهر للمشترين:")
    elif data.startswith("myacc_delete_confirm:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"لا يمكنك حذف هذا الحساب أو أنه لم يعد متاحًا."); return
        code=product.get("account_code") or ("ACC-"+str(pid)[-10:].upper())
        edit(chat_id,msg_id,f"⚠️ هل أنت متأكد من حذف حسابك <code>{esc(code)}</code> نهائيًا من السوق؟",[
            [{"text":"نعم، احذف الحساب","callback_data":f"myacc_delete:{pid}"}],
            [{"text":"إلغاء","callback_data":f"myacc_prod:{pid}"}],
        ])
    elif data.startswith("myacc_delete:"):
        pid=data.split(":",1)[1]
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            edit(chat_id,msg_id,"الحساب غير موجود ضمن منتجاتك."); return
        removed=delete_products_atomic("id",pid,owner_uid=uid)
        if removed is None:
            edit(chat_id,msg_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم حذف الحساب."); return
        if removed == -2:
            edit(chat_id,msg_id,"❌ لا يمكنك حذف حساب لا تملكه."); return
        if removed < 0:
            edit(chat_id,msg_id,"⚠️ لا يمكن حذف الحساب لوجود طلب شراء معلّق عليه. لم يتم حذف أي شيء."); return
        edit(chat_id,msg_id,"✅ تم حذف الحساب نهائيًا من السوق." if removed else "الحساب غير موجود أو تم حذفه بالفعل.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]])
    elif data=="menu_accounts":
        kb = accounts_categories_kb()
        if len(kb) == 1:
            edit(chat_id, msg_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        edit(chat_id, msg_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb)
    elif data.startswith("acc_cat:"):
        category = data.split(":", 1)[1]
        products = get_account_products(category)
        if not products:
            edit(chat_id, msg_id, "لا توجد حسابات متاحة في هذا القسم حاليًا.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        keyboard = []
        for product in products:
            keyboard.append([{"text": f"👤 {category} — {product_price_label(product, uid)}", "callback_data": f"acc_prod:{product['id']}"}])
        keyboard.append([{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}])
        edit(chat_id, msg_id, f"👤 <b>حسابات {esc(category)}</b>\\nاختر حسابًا لعرض وصفه وسعره:", keyboard)
    elif data.startswith("acc_prod:"):
        pid = data.split(":", 1)[1]
        product = next((p for p in get_account_products() if str(p.get("id")) == pid), None)
        if not product:
            edit(chat_id, msg_id, "الحساب غير متاح أو تم بيعه.", [[{"text":"⬅ أقسام الحسابات","callback_data":"menu_accounts"}]]); return
        edit(chat_id, msg_id, account_product_card(product, uid), [
            [{"text":"🛒 شراء الحساب","callback_data":f"buy:{pid}"}],
            [{"text":"⬅ رجوع للقسم","callback_data":f"acc_cat:{product['cat']}"}],
        ])
    elif data=="menu_home":
        edit(chat_id, msg_id, "🏠 <b>القائمة الرئيسية</b>\\nاستخدم الأزرار بالأسفل لاختيار الخدمة.")
    elif data=="menu_shop":
        kb=cats_kb()
        if not kb: edit(chat_id, msg_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        edit(chat_id, msg_id, "🛍 <b>دليل المتجر</b>\nاختر القسم المناسب لك:", kb)
    elif data.startswith("cat:"):
        cat=data[4:]; kb=[]
        for p in [x for x in get_products() if x["cat"]==cat]:
            st="🟢" if p["stock"]>0 else "🔴"
            kb.append([{"text":f"{st} {p['emoji']} {esc(p['name'])} - {esc(product_price_label(p, uid))}","callback_data":f"prod:{p['id']}"}])
        kb.append([{"text":"⬅ الأقسام","callback_data":"menu_shop"}])
        edit(chat_id, msg_id, f"📂 <b>{CAT_EMOJI.get(cat,'📦')} {esc(cat)}</b>", kb)
    elif data.startswith("prod:"):
        pid=data[5:]; p=next((x for x in get_products() if x["id"]==pid), None)
        if not p: return
        edit(chat_id, msg_id, product_card(p, viewer_uid=uid), [[{"text":"🛒 شراء الآن","callback_data":f"buy:{pid}"}],[{"text":"⬅ رجوع","callback_data":f"cat:{p['cat']}"}]])
    elif data.startswith("buy:"):
        if not redis or REDIS_DOWN:
            edit(chat_id, msg_id, "⚠️ الشراء متوقف مؤقتًا لحماية الأرصدة. قاعدة البيانات غير متاحة، حاول لاحقًا."); return
        pid=data[4:]
        selected_product=next((p for p in get_products() if str(p.get("id"))==str(pid)),None)
        if selected_product and selected_product.get("seller") and (selected_product.get("seller_platform") or selected_product.get("account_credentials_enc")) and chat_type!="private":
            edit(chat_id,msg_id,"🔒 شراء الحسابات واستلام بيانات الدخول متاحان في المحادثة الخاصة مع البوت فقط."); return
        order, error=purchase_product_atomic(uid, pid, uuid.uuid4().hex[:16])
        if error:
            messages={
                "account_credentials":"⚠️ بيانات تسليم الحساب أو إعداد التشفير غير مكتملة. لم يتم خصم أي مبلغ.",
                "escrow_not_configured":"⚠️ نظام ضمان وتسوية الـ24 ساعة غير جاهز حاليًا. لم يتم خصم أي مبلغ؛ حاول لاحقًا.",
                "balance":"❌ رصيدك مش كافي لإتمام الشراء.",
                "stock":"🔴 المنتج خلص.",
                "product":"المنتج مش موجود.",
                "self":"❌ مينفعش تشتري الحساب اللي انت عارضه للبيع.",
                "price":"⚠️ سعر المنتج غير صالح. تواصل مع الدعم.",
                "currency":"⚠️ عملة المحفظة أو المنتج غير متوافقة. لم يتم الخصم.",
                "product_changed":"⚠️ بيانات المنتج تغيرت أثناء الشراء. لم يتم الخصم؛ افتح المنتج مرة أخرى.",
                "fx_unavailable":"⚠️ سعر الصرف غير متاح حاليًا. لم يتم الخصم؛ حاول لاحقًا.",
                "database":"⚠️ تعذر إتمام الشراء بأمان بسبب مشكلة في قاعدة البيانات. لم يتم تنفيذ العملية."
            }
            edit(chat_id, msg_id, messages.get(error, "⚠️ تعذر إتمام الشراء. حاول مرة أخرى."))
            return
        if order.get("account_sale"):
            scheduled=publish_marketplace_account_escrow_release(order["oid"],86400)
            if scheduled=="rejected":
                rollback=settle_marketplace_order_atomic(order,"rejected",True)
                if rollback==1:
                    edit(chat_id,msg_id,"⚠️ تعذر جدولة ضمان الـ24 ساعة. تم إلغاء الشراء وإرجاع المبلغ بالكامل؛ لم يتم تسليم الحساب.")
                    return
                send(ADMIN_ID,f"🚨 تعذر جدولة ضمان الحساب {esc(order.get('oid'))} وفشل الإلغاء الآمن. راجع الطلب فورًا.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            elif scheduled=="uncertain":
                send(ADMIN_ID,f"⚠️ نتيجة جدولة ضمان الحساب {esc(order.get('oid'))} غير مؤكدة. اضغط لإعادة الجدولة الآمنة أو تحقق من QStash.",[[{"text":"🔄 إعادة جدولة ضمان الحساب","callback_data":f"aescrow_retry:{order['oid']}"}]])
            edit(chat_id,msg_id,"✅ <b>تم شراء الحساب وحجز المبلغ في الضمان لمدة 24 ساعة.</b>\n\nبيانات الحساب أصبحت متاحة في «📋 طلباتي». يمكنك الإبلاغ عن مشكلة خلال مدة الضمان.")
            send(str(order["seller"]),f"💰 تم بيع حسابك {esc(order['name'])}. مستحقاتك محجوزة لمدة 24 ساعة حتى انتهاء الضمان، والعمولة 10%.")
            send(ADMIN_ID,f"🔐 <b>بيع حساب بضمان 24 ساعة</b>\nالحساب: {esc(order['name'])}\nالمشتري: {esc(uid)}\nالبائع: {esc(order.get('seller'))}\nالمبلغ: {esc(format_currency_amount(order['price'],order.get('buyer_currency','EGP')))}\nينتهي الضمان: {esc(time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(order['escrow_until'])))}\nالطلب: <code>{esc(order['oid'])}</code>")
        else:
            edit(chat_id, msg_id, f"⏳ <b>تم استلام طلبك وهو في انتظار تأكيد الأدمن</b>\\n\\n🛒 {esc(order['name'])}\\n💰 {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n🔒 اتحجزت من رصيدك ومش هتقدر تستخدمها لحد ما يتأكد الطلب او يترفض")
            send(ADMIN_ID, f"📦 <b>طلب شراء جديد</b>\\n\\n🛒 {esc(order['name'])}\\n💰 المشتري: {esc(format_currency_amount(order['price'], order.get('buyer_currency','EGP')))}\\n💵 البائع: {esc(format_currency_amount(order.get('seller_gross',order['price']), order.get('seller_currency','EGP')))}\\n🆔 ID العميل: {esc(uid)}\\n📦 ID المنتج: {esc(pid)}")
    elif data=="menu_topup":
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "🌍 شحن المحافظ بالدولار غير متاح حاليًا؛ لم يتم عرض وسائل شحن مصرية على حسابك."); return
        edit(chat_id, msg_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]])
    elif data in ("topup_vod","topup_ets"):
        if get_user_currency(uid) != "EGP":
            edit(chat_id, msg_id, "⚠️ وسائل الشحن دي متاحة لمحافظ الجنيه المصري فقط."); return
        method="فودافون كاش" if data=="topup_vod" else "اتصالات كاش"; num=VOD_NUMBER if data=="topup_vod" else ETS_NUMBER; save_state(uid, {"step":"topup_amount","method":method}); edit(chat_id, msg_id, f"حول على الرقم ده:\n{num}\n\nاكتب المبلغ اللي عايز تشحنه بـ {method}:")
    elif data=="menu_sell":
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            edit(chat_id, msg_id, scope_message); return
        if chat_type!="private":
            edit(chat_id,msg_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            edit(chat_id,msg_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); edit(chat_id, msg_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>\nاكتب اسم المنصة عشان الحساب ينزل في قسمها الصحيح.\nمثال: Facebook أو Instagram أو Gmail أو TikTok.")
    elif data=="menu_withdraw":
        if not can_access_withdrawal(uid): edit(chat_id, msg_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": edit(chat_id, msg_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); edit(chat_id, msg_id, "🏧 <b>اكتب مبلغ السحب بالجنيه:</b>\n\nالحد الأدنى للسحب 100 جنيه، ومبلغ السحب يكون بمضاعفات 100 فقط: 100 أو 200 أو 300 أو 400 وهكذا. لو رصيدك 150 جنيه تقدر تسحب 100 فقط ويتبقى 50 في رصيدك.")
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
            kb.append([{"text":f"✅ قبول {esc(item.get('platform',''))} - {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}","callback_data":f"as_ok:{oid}"},{"text":"❌ رفض","callback_data":f"as_no:{oid}"}])
        edit(chat_id, msg_id, "⏳ <b>بيع معلق:</b>", kb)
        for item in lst:
            credentials=decrypt_account_credentials(item.get("credentials_enc")) or {}
            send(ADMIN_ID, f"📦 <b>طلب بيع {esc(item.get('oid',''))}</b>\n\n🖥 <b>المنصة:</b> {esc(item.get('platform',''))}\n👤 <b>اليوزر:</b> {esc(credentials.get('username','تعذر فك التشفير'))}\n🔑 <b>الباسورد:</b> {esc(credentials.get('password','غير متاح'))}\n📧 <b>الريكفري:</b> {esc(credentials.get('recovery','غير متاح'))}\n💰 <b>السعر:</b> {esc(format_currency_amount(item.get('price',0),item.get('price_currency','EGP')))}\n📝 <b>الوصف:</b> {esc(item.get('desc',''))}\n🆔 <b>من:</b> {esc(item.get('uid',''))}")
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
            if not _qstash_configuration_ready():
                edit(chat_id,msg_id,"⚠️ لا يمكن قبول الحساب قبل اكتمال إعداد QStash المسؤول عن تحرير مستحقات البائع بعد 24 ساعة. لم يتم نشر الحساب."); return
            cat=find_cat(pending.get("platform",""), include_hidden=True) or pending.get("platform","TikTok")
            product_id="u"+uuid.uuid4().hex[:12]
            credentials_enc=pending.get("credentials_enc")
            if not credentials_enc or decrypt_account_credentials(credentials_enc) is None:
                edit(chat_id,msg_id,"⚠️ تعذر فك تشفير بيانات الحساب. لم يتم قبول الحساب أو نشره."); return
            username_hash=str(pending.get("username_hash") or "")
            product={"id":product_id,"account_code":"ACC-"+uuid.uuid4().hex[:12].upper(),"name":f"{cat} - {pending.get('desc','حساب')[:25]}","cat":cat,"price":float(pending.get("price",100)),"price_currency":pending.get("price_currency") or "EGP","stock":1,"desc":pending.get("desc",""),"emoji":cat_emoji(cat),"seller":str(pending["uid"]),"seller_platform":pending.get("platform",""),"seller_username_hash":username_hash,"account_credentials_enc":credentials_enc}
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
    if not is_country_confirmed(uid): send_country_prompt(chat_id); return
    pending_state = get_state(uid)
    pending_step = pending_state.get("step")
    if pending_step in ("admin_notify_user_id", "admin_notify_message"):
        if text.strip().lower() in ("إلغاء", "الغاء", "/cancel"):
            clear_state(uid)
            send(chat_id, "تم إلغاء إرسال الإشعار.")
            return
        if not is_admin(uid) or chat_type != "private" or str(chat_id) != str(uid):
            clear_state(uid)
            send(chat_id, "❌ خطوة إرسال الإشعارات متاحة للأدمن في المحادثة الخاصة فقط.")
            return
        if not redis or REDIS_DOWN:
            clear_state(uid)
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم حفظ الإشعار.")
            return
        if pending_step == "admin_notify_user_id":
            target = text.strip()
            if not re.fullmatch(r"[1-9][0-9]{4,19}", target):
                send(chat_id, "❌ ID غير صالح. ابعت رقم Telegram ID صحيحًا.")
                return
            target_user = db_get(f"hootpay:user:{target}", None)
            if not isinstance(target_user, dict):
                clear_state(uid)
                send(chat_id, "❌ المستخدم غير موجود في Hoot Pay أو لم يؤكد حسابه بعد. لم يتم إرسال أي شيء.")
                return
            save_state(uid, {"step": "admin_notify_message", "target_uid": target})
            send(chat_id, f"✅ المستخدم: <code>{esc(target)}</code>\\n\\nاكتب نص الإشعار الذي تريد إرساله (حتى 700 حرف).",
                 [[{"text":"❌ إلغاء","callback_data":"admin_notify_cancel"}]])
            return
        target = str(pending_state.get("target_uid") or "")
        message = text.strip()
        if not target or not message or len(message) > 700:
            send(chat_id, "❌ نص الإشعار مطلوب وبحد أقصى 700 حرف. ابعت الرسالة مرة أخرى.")
            return
        if not isinstance(db_get(f"hootpay:user:{target}", None), dict):
            clear_state(uid)
            send(chat_id, "❌ لم يعد حساب المستخدم موجودًا. لم يتم إرسال الإشعار.")
            return
        if not add_user_notification(target, message, uid):
            send(chat_id, "⚠️ تعذر حفظ الإشعار في صندوق المستخدم. لم يتم الإرسال.")
            return
        clear_state(uid)
        delivered = send(target, "🔔 <b>رسالة من إدارة Hoot Pay</b>\\n\\n" + esc(message),
                         [[{"text": "🔔 فتح صندوق الإشعارات", "callback_data": "notifications_list"}]])
        status = "وتم إرسالها فورًا إلى تيليجرام." if delivered else "لكن تعذر إرسال تنبيه فوري إلى تيليجرام؛ ستظل محفوظة في صندوق الإشعارات."
        send(chat_id, f"✅ تم حفظ الإشعار للمستخدم <code>{esc(target)}</code> {status}",
             [[{"text": "🔔 إرسال إشعار آخر", "callback_data": "admin_notify_user"}],
              [{"text": "⬅ لوحة الأدمن", "callback_data": "admin_back"}]])
        return
    if text in ("🔔 إشعاراتي", "إشعاراتي", "/notifications"):
        if chat_type != "private":
            send(chat_id, "🔒 صندوق الإشعارات متاح في المحادثة الخاصة فقط.")
            return
        show_user_notifications(chat_id, uid)
        return
    if text in ("🏪 BoomPay","BoomPay","/boompay"):
        send(chat_id, "افتح 🏠 القائمة لاختيار القسم والمنتج."); return
    if text in ("📦 منتجاتي","منتجاتي"):
        products=get_seller_account_products(uid)
        if not products:
            send(chat_id,"📦 <b>منتجاتي</b>\\nلم تعرض أي حساب للبيع حتى الآن."); return
        keyboard=[]
        for product in products:
            code=str(product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper()))
            keyboard.append([{"text":f"👤 {str(product.get('cat','حساب')).strip()} — {product_price_label(product,uid)} — {code}","callback_data":f"myacc_prod:{product['id']}"}])
        send(chat_id,f"📦 <b>منتجاتي</b>\\nالحسابات التي عرضتها للبيع ({len(products)}):",keyboard); return
    if text in ("👤 الحسابات","الحسابات"):
        kb = accounts_categories_kb()
        if len(kb) == 1:
            send(chat_id, "👤 <b>قسم الحسابات</b>\\nلا توجد حسابات معروضة للبيع حاليًا.", kb); return
        send(chat_id, "👤 <b>سوق الحسابات</b>\\nاختر المنصة التي تريد تصفح حساباتها:", kb); return
    if text in ("🏠 القائمة","القائمة"):
        kb=cats_kb()
        if not kb: send(chat_id, "🛒 <b>المتجر فاضي - مفيش منتجات خالص</b>"); return
        send(chat_id, "🛒 <b>المتجر - اختر قسم:</b>", kb); return
    if text in ("💰 الرصيد","الرصيد"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        if currency not in ("EGP", "USD"):
            send(chat_id, "⚠️ عملة محفظتك غير مؤكدة. تواصل مع الدعم قبل أي عملية مالية."); return
        send(chat_id, f"💰 <b>رصيدك</b> — العملة: <b>{currency}</b>\n\n🟣 شحن متاح: {format_currency_amount(u['topup'], currency)}\n🟢 أرباح متاحة: {format_currency_amount(u['earnings'], currency)}\n🔒 محجوز لطلبات معلقة: {format_currency_amount(u.get('held',0), currency)}\n\n🛒 المتاح للشراء = شحن + أرباح\n🏧 السحب: {('لجميع المستخدمين' if get_withdrawal_scope() == 'all' else 'للمصريين فقط')}. وسائل السحب الحالية بالجنيه المصري فقط."); return
    if text in ("📋 طلباتي","طلباتي"):
        u=get_user(uid)
        po=[x for x in get_list("hootpay:pending_orders") if str(x.get("uid"))==str(uid)]
        bp_pending=[x for x in get_boompay_pending() if str(x.get("uid"))==str(uid)]
        bp_history=[x for x in get_list(BOOMPAY_HISTORY_KEY) if str(x.get("uid"))==str(uid)]
        if chat_type!="private" and (any(x.get("account_sale") for x in po) or any(o.get("account_sale") for o in u.get("orders",[]))):
            send(chat_id,"🔒 بيانات الحسابات المشتراة لا تظهر إلا في المحادثة الخاصة مع البوت. افتح البوت بشكل خاص ثم اضغط «📋 طلباتي»."); return
        txt=""
        report_buttons=[]
        if po:
            for x in po:
                if x.get("account_sale"):
                    state=("بلاغ قيد المراجعة" if x.get("escrow_status")=="disputed" else ("انتهت مدة الضمان - جارٍ اعتماد البيع" if int(x.get("escrow_until") or 0)<=int(time.time()) else "ضمان 24 ساعة"))
                    txt+=f"🔐 <b>{esc(x.get('name'))}</b> — {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))}\nالحالة: {state}\nكود الحساب: <code>{esc(x.get('account_code',''))}</code>"
                    txt+=account_delivery_text(x)
                    if x.get("escrow_status")=="held" and int(x.get("escrow_until") or 0)>int(time.time()):
                        remaining=max(0,int(x["escrow_until"])-int(time.time()))
                        txt+=f"\n⏳ متبقي تقريبًا: {remaining//3600} ساعة و{(remaining%3600)//60} دقيقة\n"
                        report_buttons.append([{"text":"🚨 الإبلاغ عن مشكلة في الحساب","callback_data":f"acc_report:{x.get('oid')}"}])
                    txt+="\n\n"
                else:
                    txt+=f"- {esc(x['name'])} - {esc(format_currency_amount(x['price'],x.get('buyer_currency','EGP')))} (معلق)\n"
            txt+="\n"
        if bp_pending: txt+="🛍 <b>طلباتك المعلقة:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} (تنفيذ يدوي — {esc(x.get('oid'))})" for x in bp_pending])+"\n\n"
        if u["orders"]:
            txt+="✅ <b>طلبات مكتملة:</b>\n"
            for o in u["orders"]:
                txt+=f"- {esc(o['name'])} - {esc(format_currency_amount(o['price'],o.get('currency',u.get('wallet_currency') or 'EGP')))}\n"
                if o.get("account_sale"):
                    txt+=f"كود الحساب: <code>{esc(o.get('account_code',''))}</code>{account_delivery_text(o)}\n"
        if bp_history:
            txt+="📚 <b>سجل BoomPay:</b>\n"+"\n".join([f"- {esc(x.get('name'))} - {esc(format_currency_amount(x.get('price',0),x.get('price_currency','EGP')))} — {'مكتمل' if x.get('status')=='completed' else 'مرفوض/مسترجع'}" for x in bp_history])+"\n"
            for completed in bp_history:
                if completed.get("status")=="completed":
                    delivery=decrypt_boompay_delivery(completed)
                    if delivery is None:
                        txt+=f"\n⚠️ <b>تعذر فك تشفير بيانات تسليم {esc(completed.get('name'))}.</b> البيانات لم تُعرض لحماية حسابك. تواصل مع الدعم لمراجعة إعدادات التشفير.\n"
                    elif delivery:
                        txt+=f"\n🔐 <b>بيانات تسليم {esc(completed.get('name'))}:</b>\n<code>{esc(delivery)}</code>\n"
                    else:
                        txt+=f"\n⚠️ لا توجد بيانات تسليم محفوظة للطلب {esc(completed.get('oid'))}. تواصل مع الدعم.\n"
        if not po and not bp_pending and not u["orders"] and not bp_history: txt="📦 مفيش طلبات."
        send(chat_id, txt, report_buttons if report_buttons else None); return
    if text in ("👤 حسابي","حسابي"):
        u=get_user(uid); currency=get_user_currency(uid) or "غير محددة"
        send(chat_id, f"👤 <b>حسابك</b>\n🆔 {esc(uid)}\n💱 العملة: <b>{currency}</b>\n🟣 شحن: {esc(format_currency_amount(u['topup'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🟢 أرباح: {esc(format_currency_amount(u['earnings'], currency)) if currency in ('EGP','USD') else 'غير متاح'}\n🔒 محجوز: {esc(format_currency_amount(u.get('held',0), currency)) if currency in ('EGP','USD') else 'غير متاح'}"); return
    if text in ("💸 بيع","بيع"):
        if not can_user_sell(uid) or not get_user_currency(uid):
            scope_message = "🇪🇬 خدمة بيع الحسابات متاحة للمصريين فقط حاليًا." if get_marketplace_selling_scope() == 'egypt_only' else "⚠️ لازم تأكد دولة حسابك قبل استخدام البيع."
            send(chat_id, scope_message); return
        if chat_type!="private":
            send(chat_id,"🔒 بيع الحسابات متاح في المحادثة الخاصة فقط."); return
        if account_credentials_fernet() is None:
            send(chat_id,"⚠️ تشفير بيانات الحساب غير مضبوط. لم نبدأ جمع بياناتك؛ تواصل مع الدعم."); return
        save_state(uid, {"step":"sell_platform"}); send(chat_id, "💸 <b>بيع حساب</b>\n\n<b>1/6 - اكتب اسم المنصة بالانجليزي؟</b>\nمثال: TikTok / Canva / Netflix"); return
    if text in ("➕ شحن","شحن"):
        if get_user_currency(uid) != "EGP":
            send(chat_id, "🌍 وسائل الشحن بالدولار غير متاحة حاليًا. لن يتم عرض وسائل دفع مصرية لحسابك."); return
        send(chat_id, "➕ <b>شحن رصيد بالجنيه المصري</b>", [[{"text":"🟣 فودافون كاش","callback_data":"topup_vod"},{"text":"🟢 اتصالات كاش","callback_data":"topup_ets"}]]); return
    if text in ("🏧 سحب","سحب"):
        if not can_access_withdrawal(uid): send(chat_id, "🇪🇬 السحب متاح للمصريين فقط حسب إعدادات الإدارة الحالية."); return
        if get_user_currency(uid) != "EGP": send(chat_id, "🌍 زر السحب متاح حسب إعدادات الإدارة، لكن السحب بالدولار غير مدعوم حاليًا. وسائل السحب المتاحة حاليًا فودافون كاش واتصالات كاش بالجنيه المصري."); return
        save_state(uid, {"step":"withdraw_amount"}); send(chat_id, "🏧 اكتب المبلغ:"); return
    if text in ("🆘 الدعم","الدعم"): send(chat_id, f"🆘 الدعم: {SUPPORT}"); return
    st=get_state(uid); step=st.get("step")
    if step in ("sell_username","sell_password","sell_recovery") and message_id:
        telegram_delete_message(chat_id,message_id)
    if step and step.startswith("sell_") and st.get("_seller_credentials_error"):
        clear_state(uid); send(chat_id,"⚠️ تعذر استعادة بيانات البيع المشفرة. ألغينا الخطوة لحماية بياناتك؛ ابدأ من جديد بعد التأكد من إعداد التشفير."); return
    if step and step.startswith("sell_") and chat_type!="private":
        clear_state(uid)
        if message_id: telegram_delete_message(chat_id,message_id)
        send(chat_id,"🔒 تم إلغاء إدخال الحساب لأن بيانات البيع لا تُرسل إلا في المحادثة الخاصة."); return
    if step and step.startswith("withdraw_") and (not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP"):
        clear_state(uid)
        send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا.")
        return
    if step and step.startswith("sell_") and not can_user_sell(uid):
        clear_state(uid)
        send(chat_id, "🇪🇬 البيع متاح للمصريين فقط حاليًا، أو تأكد من دولة حسابك.")
        return
    if not step: send(chat_id, "استخدم القائمة بالأسفل."); return
    if step=="boompay_customer_data":
        if chat_type != "private":
            clear_state(uid); send(chat_id,"⚠️ تم إلغاء إدخال البيانات لأن البيانات الشخصية لا تُرسل إلا في المحادثة الخاصة مع البوت."); return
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
        order_id=uuid.uuid4().hex[:16]
        order,error=reserve_boompay_order_atomic(uid,item,order_id,version,encrypted)
        if error:
            clear_state(uid)
            if error in ("scheduler_uncertain", "scheduler_rollback_failed"):
                notify_boompay_qstash_admin_attention(uid, order_id, item, "rollback_failed" if error=="scheduler_rollback_failed" else "uncertain")
            messages={"balance":"❌ رصيدك غير كافٍ.","duplicate":"⏳ لديك طلب مطابق لهذا المنتج ما زال قيد التنفيذ.","database":"⚠️ تعذر الحجز بأمان. لم يتم خصم أي مبلغ.","scheduler":"⚠️ تعذر تشغيل التنفيذ التلقائي، وتم إلغاء الحجز وإرجاع المبلغ.","scheduler_rollback_failed":"⚠️ تعذر تشغيل التنفيذ التلقائي أو تأكيد الاسترداد. طلبك يحتاج مراجعة الدعم؛ لا تعاود الشراء.","scheduler_uncertain":"⏳ تعذر تأكيد استجابة نظام التنفيذ. تم الاحتفاظ بالحجز لحين التحقق؛ لا تعاود الشراء."}
            send(chat_id,messages.get(error,"⚠️ تعذر إنشاء الطلب.")); return
        clear_state(uid)
        send(chat_id,"✅ تم استلام طلبك وحجز "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+".\\nالمنتج: "+esc(order["name"])+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nالحالة: في انتظار التنفيذ اليدوي من الإدارة.")
        send(ADMIN_ID,"📦 <b>طلب BoomPay يدوي جديد</b>\\nالمنتج: "+esc(order["name"])+"\\nسعر العميل: "+esc(format_currency_amount(order["price"],order.get("price_currency","EGP")))+"\\nالعميل: "+esc(uid)+"\\nرقم الطلب: <code>"+esc(order["oid"])+"</code>\\nتكلفة المزود: $"+esc(order["provider_usd"])+"\\nمرجع تحويل محفظة العميل: "+esc(order.get("wallet_fx_rate",1))+" بتاريخ "+esc(order.get("wallet_fx_date",""))+"\\nبيانات العميل محفوظة مشفرة.")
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
            result=settle_boompay_order_atomic(oid,"completed",reference,delivery,manual=True)
            if result==1:
                clear_state(uid)
                send(str(order["uid"]),f"✅ <b>تم تنفيذ طلبك</b>\\nالمنتج: {esc(order['name'])}\\nرقم الطلب: <code>{esc(oid)}</code>\\n\\nبيانات التسليم:\\n<code>{esc(delivery)}</code>")
                send(chat_id,f"✅ تم تسجيل التسليم للطلب {esc(oid)}.")
            elif result==2:
                clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
            elif result==-4:
                clear_state(uid); send(chat_id,"⚠️ تم إيقاف الإجراء اليدوي لأن حالة المزود لا تسمح بالتسوية المطلوبة. راجع حالة الطلب لدى BoomPay أولًا.")
            elif result==-5:
                send(chat_id,"⚠️ مرجع المزود لا يطابق المرجع المؤكد في الطلب. استخدم مرجع BoomPay المعروض حرفيًا ثم أعد إرسال بيانات التسليم.")
            else:
                send(chat_id,"⚠️ لم تتم التسوية. لم يتم اعتماد التسليم أو تحرير المبلغ؛ راجع اتصال Redis وحالة الطلب.")
            return
        reason=text.strip()[:300]
        if not reason:
            send(chat_id,"اكتب سبب الرفض."); return
        result=settle_boompay_order_atomic(oid,"rejected",reason,"",manual=True)
        if result==1:
            clear_state(uid)
            send(str(order["uid"]),f"❌ تعذر تنفيذ طلبك. تم إرجاع {esc(format_currency_amount(order['price'],order.get('price_currency','EGP')))} إلى رصيدك.\\nالسبب: {esc(reason)}")
            send(chat_id,f"✅ تم رفض الطلب وإرجاع المبلغ للعميل. رقم الطلب: {esc(oid)}")
        elif result==2:
            clear_state(uid); send(chat_id,"الطلب اتعالج بالفعل.")
        elif result==-4:
            clear_state(uid); send(chat_id,"⚠️ تم إيقاف الاسترداد اليدوي لأن المزود قد يكون استلم الطلب. راجع حالة الطلب لدى BoomPay أولًا.")
        else:
            send(chat_id,"⚠️ تعذر الرفض والاسترجاع بأمان. لم يتم اعتماد أي تغيير.")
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
            value=money_amount(text)
            if value is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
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
    if step=="my_account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        pid=str(st.get("pid",""))
        product=next((p for p in get_seller_account_products(uid) if str(p.get("id"))==pid),None)
        if not product:
            clear_state(uid); send(chat_id,"❌ الحساب لم يعد ضمن منتجاتك. لم يتم تعديل أي شيء."); return
        result=update_seller_product_description_atomic(uid,pid,description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result == -4:
            clear_state(uid); send(chat_id,"❌ لا تملك صلاحية تعديل هذا الحساب."); return
        if result < 0:
            clear_state(uid); send(chat_id,"❌ تعذر تعديل الوصف. ربما تم حذف الحساب."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف حسابك بنجاح. كود الحساب لم يتغير.",[[{"text":"📦 منتجاتي","callback_data":"menu_my_products"}]]); return
    if step=="account_manage_lookup":
        code=text.strip().upper()
        clear_state(uid)
        product=next((p for p in get_all_account_products() if str(p.get("account_code") or ("ACC-"+str(p.get("id",""))[-10:].upper())).upper()==code),None)
        if not product:
            send(chat_id,"❌ لم يتم العثور على حساب بهذا الكود."); return
        actual_code=product.get("account_code") or ("ACC-"+str(product.get("id",""))[-10:].upper())
        send(chat_id,f"👤 <b>الحساب المطلوب</b>\\nالكود: <code>{esc(actual_code)}</code>\\nالمنصة: {esc(str(product.get('cat','')).strip())}\\nالسعر: {esc(product_price_label(product,uid))}\\nالوصف: {esc(product.get('desc',''))}",[[{"text":"✏️ تعديل الوصف","callback_data":f"account_edit:{product['id']}"}],[{"text":"🗑 حذف الحساب","callback_data":f"account_delete_confirm:{product['id']}"}]])
        return
    if step=="account_edit_desc":
        description=text.strip()[:300]
        if not description:
            send(chat_id,"❌ الوصف لا يمكن أن يكون فارغًا. ابعت الوصف الجديد:"); return
        result=update_product_field_atomic(st.get("pid"),"desc",description)
        if result is None:
            send(chat_id,"⚠️ قاعدة البيانات غير متاحة. لم يتم تعديل الوصف."); return
        if result < 0:
            clear_state(uid); send(chat_id,"الحساب غير موجود أو تعذر تعديله."); return
        clear_state(uid); send(chat_id,"✅ تم تعديل وصف الحساب مع الاحتفاظ بكوده الثابت."); return
    if step=="search_user":
        target=text.strip(); prods=[x for x in get_products() if str(x.get("seller"))==target]
        clear_state(uid)
        if not prods: send(chat_id, f"مفيش منتجات للمستخدم {esc(target)}"); return
        send(chat_id, f"🔍 لقيت {len(prods)} منتج للمستخدم {esc(target)}:")
        for p in prods:
            send(chat_id, product_card(p, show_admin=True), [[{"text":"🗑 حذف","callback_data":f"mdel:{p['id']}"},{"text":"✏ تعديل","callback_data":f"mprod:{p['id']}"}]])
        return
    if step=="admin_min_topup":
        if not is_admin(uid):
            clear_state(uid); send(chat_id, "❌ انت مش أدمن."); return
        currency = str(st.get("currency") or "").upper()
        if currency not in ("EGP", "USD"):
            clear_state(uid); send(chat_id, "⚠️ إعداد العملة غير صالح."); return
        if not redis or REDIS_DOWN:
            send(chat_id, "⚠️ قاعدة البيانات غير متاحة. لم يتم تغيير الحد الأدنى."); return
        amount = valid_amount(text.strip().replace(",", "."))
        if amount is None or not save_minimum_topup(currency, amount):
            send(chat_id, "❌ المبلغ غير صالح أو تعذر حفظه. ابعت رقمًا أكبر من صفر، بحد أقصى 1,000,000,000."); return
        clear_state(uid)
        send(chat_id, f"✅ تم تحديث الحد الأدنى للشحن إلى <b>{format_currency_amount(amount, currency)}</b>.", [[{"text":"💳 إعدادات الحد الأدنى","callback_data":"admin_topup_limits"}], [{"text":"⬅ لوحة الأدمن","callback_data":"admin_back"}]])
        return
    if step=="topup_amount":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        amt=valid_amount(text)
        minimum = get_minimum_topup("EGP")
        if amt is None: send(chat_id, "اكتب مبلغًا صحيحًا أكبر من صفر."); return
        if amt < minimum:
            send(chat_id, f"❌ الحد الأدنى للشحن حاليًا {format_currency_amount(minimum, 'EGP')}. اكتب مبلغًا مساويًا له أو أكبر."); return
        st["amount"]=amt; st["currency"]="EGP"; st["step"]="topup_proof"; save_state(uid, st); num=VOD_NUMBER if st['method']=="فودافون كاش" else ETS_NUMBER; send(chat_id, f"حول {esc(amt)} ج على الرقم ده:\n{num}\n\nبعد ما تحول، هتجيلك رسالة فيها رقم العملية، انسخه وابعته هنا:")
    elif step=="topup_proof":
        if get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ وسائل الشحن الحالية متاحة لمحافظ الجنيه المصري فقط."); return
        current_minimum = get_minimum_topup("EGP")
        if float(st.get("amount") or 0) < current_minimum:
            st["step"] = "topup_amount"
            save_state(uid, st)
            send(chat_id, f"⚠️ تم تحديث الحد الأدنى للشحن إلى {format_currency_amount(current_minimum, 'EGP')}. اكتب مبلغًا جديدًا مساويًا للحد أو أكبر.")
            return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"currency":st.get("currency","EGP"),"method":st["method"],"proof":text[:100]}
        if not submit_topup_atomic(item):
            send(chat_id,"⚠️ طلب الشحن ده موجود بالفعل وفي انتظار المراجعة، أو تعذر الاتصال بقاعدة البيانات. راجع طلباتك قبل إعادة الإرسال.")
            return
        clear_state(uid)
        send(chat_id, f"⏳ اتبعت للأدمن وفي انتظار التأكيد.\n\nلو مستعجل تواصل مع الدعم: {SUPPORT}")
        send(ADMIN_ID, f"💰 شحن جديد\nمن: {esc(uid)}\nالمبلغ: {esc(st['amount'])} ج\nالطريقة: {esc(st['method'])}\nإثبات: {esc(text[:100])}")
    elif step=="sell_platform":
        found=find_cat(text, include_hidden=False)
        if not found:
            cats=[str(category).strip() for category in get_all_cats()]
            send(chat_id, f"❌ مش لاقي قسم للمنصة دي.\n\nاكتب اسم منصة موجودة من الأقسام المتاحة: {esc(', '.join(cats))}\n\n<b>1/6 - الحساب تابع لأي منصة؟</b>"); return
        st["platform"]=found; st["step"]="sell_username"; save_state(uid, st); send(chat_id, "✅ تمام، الحساب هيتضاف لقسم المنصة دي.\n\n<b>2/6 - اليوزر أو الإيميل؟</b>")
    elif step=="sell_username":
        username=text.strip()
        if not username:
            send(chat_id, "❌ اسم المستخدم أو الإيميل مطلوب. ابعته مرة تانية.")
            return
        st["username"]=username[:100]; st["step"]="sell_password"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>3/6 - الباسورد؟</b>")
    elif step=="sell_password":
        password=text.strip()
        if not password:
            send(chat_id, "❌ كلمة المرور مطلوبة. ابعتها مرة تانية.")
            return
        st["password"]=password[:100]; st["step"]="sell_recovery"; save_state(uid, st); send(chat_id, "✅ تمام.\n\n<b>4/6 - إيميل الريكفري أو 2FA؟</b>\nلو مفيش اكتب: مفيش")
    elif step=="sell_recovery":
        st["recovery"]=text.strip()[:100]; st["step"]="sell_price"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\n<b>5/6 - السعر بعملة محفظتك ({esc(get_user_currency(uid) or 'غير متاحة')})؟</b>")
    elif step=="sell_price":
        price=money_amount(text)
        if price is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=price; st["step"]="sell_desc"; save_state(uid, st); send(chat_id, f"✅ تمام.\n\nالسعر بعملة محفظتك: {esc(get_user_currency(uid) or 'غير متاحة')}\n<b>6/6 - وصف الحساب؟</b>\\n⚠️ اكتب وصفًا عامًا فقط، ولا تضع أي بيانات دخول أو استرداد لأنها ستظهر للمشترين.")
    elif step=="sell_desc":
        if not can_user_sell(uid) or not get_user_currency(uid):
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للبيع أو تعذر تحديد عملة محفظتك."); return
        st["desc"]=text.strip()[:300]
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"platform":st.get("platform",""),"username":st.get("username",""),"password":st.get("password",""),"recovery":st.get("recovery",""),"price":st.get("price",100),"price_currency":get_user_currency(uid),"desc":st.get("desc","")}
        sell_result=submit_pending_sell_atomic(item)
        if sell_result != 1:
            if sell_result == -1:
                send(chat_id, "⚠️ الحساب ده موجود بالفعل في طلب بيع معلق أو في المتجر. مينفعش تعرض نفس الحساب للبيع مرتين.")
            elif sell_result == -3:
                send(chat_id, "⚠️ إعداد تشفير بيانات الحساب غير جاهز. لم يتم حفظ بياناتك؛ تواصل مع الدعم.")
            else:
                send(chat_id, "⚠️ تعذر حفظ طلب البيع بأمان بسبب مشكلة في قاعدة البيانات. لم يتم إرسال الطلب؛ حاول مرة أخرى لاحقًا.")
            return
        clear_state(uid)
        send(chat_id, "⏳ <b>تم استلام حسابك وهو الآن في المراجعة.</b>\n⚠ غير الباسورد بعد البيع، ومتشاركش باسوردك الحقيقي في أي مكان تاني.")
        send(ADMIN_ID, f"💸 <b>طلب بيع حساب جديد في انتظار المراجعة</b>\nالمنصة: {esc(st.get('platform',''))}\nالسعر: {esc(format_currency_amount(st.get('price',0),get_user_currency(uid) or 'EGP'))}\nالبائع: {esc(uid)}\nافتح قسم البيع المعلق من لوحة الأدمن لمراجعة البيانات المشفرة.")
    elif step=="withdraw_amount":
        raw_amount=text.strip()
        if not raw_amount.isdecimal():
            send(chat_id, "❌ اكتب مبلغًا صحيحًا بدون كسور، وبداية من 100 جنيه."); return
        amt=int(raw_amount)
        if amt < 100 or amt % 100 != 0:
            send(chat_id, "❌ الحد الأدنى للسحب 100 جنيه، ومبلغ السحب لازم يكون من مضاعفات 100 فقط: 100 أو 200 أو 300 وهكذا."); return
        if not redis or REDIS_DOWN:
            send(chat_id,"⚠️ السحب متوقف مؤقتًا لحماية رصيدك بسبب عدم اتصال قاعدة البيانات.")
            return
        u=get_user(uid)
        if amt>u["earnings"]: send(chat_id, f"❌ أرباحك المتاحة {esc(format_currency_amount(u['earnings'],get_user_currency(uid) or 'EGP'))} بس."); return
        st["amount"]=amt; st["step"]="withdraw_method"; save_state(uid, st); send(chat_id, "اكتب فودافون أو اتصالات:")
    elif step=="withdraw_method":
        method=text.strip()[:20]
        if method not in ("فودافون","اتصالات","فودافون كاش","اتصالات كاش"):
            send(chat_id,"اكتب فودافون أو اتصالات.")
            return
        st["method"]=method; st["step"]="withdraw_number"; save_state(uid, st); send(chat_id, "ابعت رقم الكاش:")
    elif step=="withdraw_number":
        if not can_access_withdrawal(uid) or get_user_currency(uid) != "EGP":
            clear_state(uid); send(chat_id, "⚠️ لم يعد حسابك مؤهلًا للسحب أو أن وسيلة السحب بعملتك غير متاحة حاليًا."); return
        item={"oid":uuid.uuid4().hex[:16],"uid":uid,"amount":st["amount"],"method":st["method"],"number":text.strip()[:20]}
        ok,error=submit_withdraw_atomic(item)
        if not ok:
            if error=="duplicate":
                send(chat_id,"⏳ عندك بالفعل طلب سحب مطابق في انتظار المراجعة. لم يتم خصم أي مبلغ إضافي.")
            elif error=="scope":
                send(chat_id,"⚠️ نطاق السحب الحالي لا يسمح لحسابك بإرسال طلب سحب.")
            elif error=="currency":
                send(chat_id,"🌍 السحب بهذه العملة غير مدعوم حاليًا. لم يتم خصم أي مبلغ.")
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
        v=money_amount(text)
        if v is None: send(chat_id, "اكتب سعرًا صحيحًا أكبر من صفر."); return
        st["price"]=v; st["step"]="add_stock"; save_state(uid, st); send(chat_id, "ابعت المخزون:")
    elif step=="add_stock":
        v=valid_amount(text)
        if v is None: send(chat_id, "اكتب رقم أكبر من صفر"); return
        st["stock"]=int(v); st["step"]="add_desc"; save_state(uid, st); send(chat_id, "ابعت الوصف:")
    elif step=="add_desc":
        nid="p"+uuid.uuid4().hex[:12]; cat=find_cat(st.get("cat",""), include_hidden=True) or st.get("cat","【entity-Canva¦canonical_name=Canva】")
        product={"id":nid,"name":st["name"],"cat":cat,"price":st["price"],"price_currency":"EGP","stock":st["stock"],"desc":text.strip()[:500],"emoji":cat_emoji(cat),"seller":None}
        if not add_product_atomic(product):
            send(chat_id, "⚠️ تعذر حفظ المنتج في قاعدة البيانات. لم تتم إضافته؛ حاول مرة أخرى.")
            return
        clear_state(uid); send(chat_id, f"✅ اتحفظت: {esc(st['name'])} - {esc(st['price'])} ج في قسم {esc(cat)}")
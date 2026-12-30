import os
import threading
import requests
import random
import secrets
from datetime import datetime
from decimal import Decimal, InvalidOperation
from flask import Flask, request, jsonify, render_template_string, session, redirect, url_for

app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=False
)

# --- إعدادات Firebase ---
API_KEY = os.environ.get("FIREBASE_API_KEY", "AIzaSyDy5bMc3G6e-56OEdmG2ok7rdX01jYSEQc")
DATABASE_URL = os.environ.get("FIREBASE_DB_URL", "https://bankakadmin-default-rtdb.firebaseio.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "shadow@2008")

# --- إعدادات mokaapp (وسيط البحث والاستيراد) ---
MOKA_BASE = "https://mokaapp.elementfx.com"
MOKA_USER = "4093235"
MOKA_PASS = "0000"
MOKA_DEVICE = "a232e8924d30d101"
MOKA_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 12; M2102J20SG Build/SKQ1.211006.001)"
}
_moka_session = requests.Session()
_moka_lock = threading.RLock()
_moka_logged_in = False

def db_url(path):
    return f"{DATABASE_URL}/{path}.json"

def generate_account_data(account):
    random_prefix = str(random.randint(1000, 9999))
    fixed_suffix = "10001"
    long_account_num = f"{random_prefix}{account}{fixed_suffix}"
    iban_num = f"SD6504{account}{fixed_suffix}"
    return long_account_num, iban_num

def parse_balance_safe(raw_value):
    if raw_value is None or isinstance(raw_value, bool):
        return Decimal('0')
    try:
        if isinstance(raw_value, int):
            return Decimal(raw_value)
        elif isinstance(raw_value, float):
            return Decimal(str(raw_value))
        elif isinstance(raw_value, str) and raw_value.strip():
            return Decimal(raw_value.strip())
    except (InvalidOperation, ValueError):
        pass
    return Decimal('0')

def get_latest_trans_time(record):
    if not isinstance(record, dict):
        return ""
    trans = record.get('transactions', {})
    if not isinstance(trans, dict):
        return ""
    times = []
    for t in trans.values():
        if isinstance(t, dict) and 'time' in t:
            times.append(str(t['time']))
    if times:
        return max(times)
    return ""

# ==========================================
# 1. دوال Firebase REST API
# ==========================================

def firebase_auth_signup_or_login(email, password):
    signup_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={API_KEY}"
    payload = {"email": email, "password": password, "returnSecureToken": True}
    try:
        r = requests.post(signup_url, json=payload, timeout=10)
        if r.status_code == 200:
            return r.json().get("localId")
        signin_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={API_KEY}"
        r2 = requests.post(signin_url, json=payload, timeout=10)
        if r2.status_code == 200:
            return r2.json().get("localId")
    except Exception:
        pass
    return f"manual_uid_{secrets.token_hex(4)}"

def firebase_put(path, data):
    try:
        return requests.put(db_url(path), json=data, timeout=10).status_code == 200
    except Exception:
        return False

def firebase_patch(path, data):
    try:
        return requests.patch(db_url(path), json=data, timeout=10).status_code == 200
    except Exception:
        return False

def firebase_get(path):
    try:
        r = requests.get(db_url(path), timeout=10)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None

def firebase_delete(path):
    try:
        return requests.delete(db_url(path), timeout=10).status_code == 200
    except Exception:
        return False

def firebase_post(path, data):
    try:
        return requests.post(db_url(path), json=data, timeout=10).status_code == 200
    except Exception:
        return False

def log_transaction(account, type_, amount, sender="admin"):
    trans_data = {
        "account": account,
        "type": type_,
        "amount": str(amount),
        "sender": sender,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    firebase_post(f"transactions/{account}", trans_data)

def create_user_rest(account, password, name, balance):
    email = f"{account}@bankak.app"
    firebase_uid = firebase_auth_signup_or_login(email, password)
    long_account_num, iban_num = generate_account_data(account)

    data = {
        "name": name, "username": name, "full_name": name,
        "name_en": name, "full_name_en": name, "name_ar": name,
        "balance": float(balance), "password": password,
        "firebaseUid": firebase_uid,
        "shortNum": long_account_num, "full_account": long_account_num,
        "account_number": long_account_num, "account": long_account_num,
        "iban": iban_num, "status": "active", "active": True, "blocked": False,
        "type": "توفير", "type_en": "Saving",
        "branch": "الخرطوم", "branch_en": "Khartoum",
        "created_at": datetime.now().isoformat(),
        "created_by": "admin_panel"
    }

    ok1 = firebase_put(f"users/{account}", data)
    ok2 = firebase_put(f"bankak/{account}", data)
    ok3 = firebase_put(f"bankak/{long_account_num}", data)

    if not (ok1 and ok2):
        print(f"[create_user_rest] FAILED writes: users={ok1} bankak={ok2} bankak_long={ok3}")
        return False

    log_transaction(account, "إنشاء حساب", balance, "system")
    return True

# ==========================================
# 1.5 دوال وسيط mokaapp
# ==========================================

def moka_login_locked(force=False):
    global _moka_logged_in
    if _moka_logged_in and not force:
        return
    body = (
        f"account_number={MOKA_USER}"
        f"&password={MOKA_PASS}"
        f"&device_id={MOKA_DEVICE}"
        "&app_version_code=29&auth_hash=&"
    )
    try:
        r = _moka_session.post(
            f"{MOKA_BASE}/api/login.php",
            data=body, headers=MOKA_HEADERS, timeout=20
        )
        r.raise_for_status()
        _moka_logged_in = True
    except Exception as e:
        print("moka login error:", e)

def moka_search(account_number):
    global _moka_logged_in
    body = (
        f"user_password={MOKA_PASS}"
        f"&user_account_number={MOKA_USER}"
        "&auth_hash="
        f"&short_account_number={account_number}&"
    )
    with _moka_lock:
        moka_login_locked()
        try:
            r = _moka_session.post(
                f"{MOKA_BASE}/api/check_internal_account.php",
                data=body, headers=MOKA_HEADERS, timeout=20
            )
            if r.status_code in (401, 403):
                _moka_logged_in = False
                moka_login_locked(force=True)
                r = _moka_session.post(
                    f"{MOKA_BASE}/api/check_internal_account.php",
                    data=body, headers=MOKA_HEADERS, timeout=20
                )
            if not r.ok:
                return None
            try:
                return r.json()
            except ValueError:
                return None
        except Exception as e:
            print("moka search error:", e)
            return None

def normalize_moka_result(account_number, d):
    if not isinstance(d, dict):
        return None
    root = d.get("data") if isinstance(d.get("data"), dict) else d

    def pick(*keys):
        for k in keys:
            v = root.get(k)
            if v in (None, ""):
                v = d.get(k)
            if v not in (None, ""):
                return v
        return None

    if d.get("found") is False or d.get("success") is False:
        return None

    name = pick("name", "full_name", "account_name", "name_ar", "name_en")
    name_en = pick("name_en", "full_name_en", "name")
    type_ar = pick("type", "account_type", "type_ar", "type_en")
    type_en = pick("type_en", "type")
    branch = pick("branch", "branch_name", "branch_ar", "branch_en")
    branch_en = pick("branch_en", "branch")
    full = pick("full_account", "fullAccount", "shortNum",
                "account_number", "account", "account_no")

    if not name and not full:
        return None

    return {
        "success": True,
        "found": True,
        "account_number": str(account_number),
        "short_account": str(account_number),
        "full_account": str(full or account_number),
        "name": str(name or name_en or "غير معروف"),
        "name_en": str(name_en or name or "غير معروف"),
        "type": str(type_ar or type_en or "توفير"),
        "type_en": str(type_en or type_ar or "توفير"),
        "branch": str(branch or branch_en or "الخرطوم"),
        "branch_en": str(branch_en or branch or "الخرطوم"),
        "balance": 0
    }

def auto_cache_account(account, result):
    """كتابة نتيجة mokaapp تلقائياً إلى Firebase."""
    try:
        long_num, iban = generate_account_data(account)
        firebase_data = {
            "name": result["name"],
            "name_en": result["name_en"],
            "full_name": result["name"],
            "full_name_en": result["name_en"],
            "type": result["type"],
            "type_en": result["type_en"],
            "branch": result["branch"],
            "branch_en": result["branch_en"],
            "shortNum": result["full_account"],
            "full_account": result["full_account"],
            "account_number": result["full_account"],
            "account": result["full_account"],
            "iban": iban,
            "balance": 0,
            "password": "1234",
            "status": "active",
            "active": True,
            "blocked": False,
            "created_by": "auto_cache",
            "created_at": datetime.now().isoformat()
        }
        ok1 = firebase_put(f"users/{account}", firebase_data)
        ok2 = firebase_put(f"bankak/{account}", firebase_data)
        print(f"[auto_cache] {account} users={ok1} bankak={ok2}")
    except Exception as e:
        print(f"[auto_cache] error for {account}: {e}")

# ==========================================
# 2. مسارات التطبيق (API)
# ==========================================

@app.route('/api/check_internal_account.php', methods=['POST', 'GET'])
def check_internal_account():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        account = data.get('account_number') or data.get('shortAcc') or data.get('account')
    else:
        account = request.args.get('account_number') or request.args.get('shortAcc') or request.args.get('account')

    if not account:
        return jsonify({"success": False, "found": False, "message": "رقم الحساب مطلوب"}), 400

    account = str(account).strip()

    # 1) ابحث في Firebase الخاص بك أولاً
    user_data = firebase_get(f"users/{account}") or firebase_get(f"bankak/{account}")
    if user_data:
        response_data = {
            "success": True,
            "found": True,
            "account_number": account,
            "short_account": account,
            "full_account": user_data.get("shortNum") or user_data.get("account_number") or user_data.get("full_account") or account,
            "name": user_data.get("name") or user_data.get("full_name") or "غير معروف",
            "name_en": user_data.get("name_en") or user_data.get("name") or "غير معروف",
            "type": user_data.get("type") or user_data.get("account_type") or "توفير",
            "type_en": user_data.get("type_en") or user_data.get("type") or "توفير",
            "branch": user_data.get("branch") or user_data.get("account_branch") or "الخرطوم",
            "branch_en": user_data.get("branch_en") or user_data.get("branch") or "الخرطوم",
            "balance": user_data.get("balance", 0)
        }
        return jsonify(response_data), 200

    # 2) إذا لم يوجد → اسأل mokaapp + خزّنه تلقائياً في Firebase
    try:
        moka_raw = moka_search(account)
        result = normalize_moka_result(account, moka_raw)
        if result:
            auto_cache_account(account, result)
            return jsonify(result), 200
    except Exception as e:
        print("proxy error:", e)

    return jsonify({
        "success": False,
        "found": False,
        "account_number": account,
        "message": "الحساب غير موجود"
    }), 200

@app.route('/api/import_account', methods=['POST'])
def import_account():
    data = request.json or {}
    account = str(data.get('account_number', '')).strip()
    if not account:
        return jsonify({"success": False, "message": "أدخل رقم الحساب"}), 400

    moka_raw = moka_search(account)
    result = normalize_moka_result(account, moka_raw)
    if not result:
        return jsonify({"success": False, "message": "الحساب غير موجود في mokaapp"}), 404

    auto_cache_account(account, result)
    log_transaction(account, "استيراد من mokaapp", 0, "admin")

    return jsonify({
        "success": True,
        "message": f"✅ تم استيراد الحساب {account} من mokaapp إلى Firebase",
        "account": account,
        "name": result["name"]
    }), 200

@app.route('/api/login.php', methods=['POST'])
def api_login():
    data = request.json or {}
    account = str(data.get('account', '')).strip()
    password = str(data.get('password', '')).strip()

    if not account or not password:
        return jsonify({"success": False, "message": "بيانات ناقصة"}), 400

    user = firebase_get(f"users/{account}") or firebase_get(f"bankak/{account}")

    if not user:
        return jsonify({"success": False, "message": "الحساب غير موجود"}), 404

    if str(user.get('password')) != password:
        return jsonify({"success": False, "message": "كلمة المرور خاطئة"}), 401

    return jsonify({
        "success": True,
        "message": "تم تسجيل الدخول",
        "user": {
            "account": account,
            "name": user.get('name'),
            "balance": user.get('balance'),
            "type": user.get('type', 'توفير'),
            "branch": user.get('branch', 'الخرطوم'),
            "full_account": user.get('shortNum')
        }
    }), 200

@app.route('/api/fetch_balance.php', methods=['POST', 'GET'])
def api_fetch_balance():
    account = request.values.get('account') or request.values.get('account_number')
    if not account:
        return jsonify({"success": False, "message": "رقم الحساب مطلوب"}), 400

    user = firebase_get(f"users/{account}") or firebase_get(f"bankak/{account}")
    if not user:
        return jsonify({"success": False, "message": "الحساب غير موجود"}), 404

    return jsonify({
        "success": True,
        "balance": user.get('balance', 0),
        "account": account,
        "name": user.get('name')
    }), 200

@app.route('/api/update_balance_2.php', methods=['POST'])
def api_update_balance():
    data = request.json or {}
    sender = str(data.get('sender', '')).strip()
    receiver = str(data.get('receiver', '')).strip()
    amount = parse_balance_safe(data.get('amount', 0))

    if not sender or not receiver or amount <= 0:
        return jsonify({"success": False, "message": "بيانات غير صالحة"}), 400

    sender_data = firebase_get(f"users/{sender}") or firebase_get(f"bankak/{sender}")
    receiver_data = firebase_get(f"users/{receiver}") or firebase_get(f"bankak/{receiver}")

    if not sender_data or not receiver_data:
        return jsonify({"success": False, "message": "أحد الحسابات غير موجود"}), 404

    sender_balance = parse_balance_safe(sender_data.get('balance', 0))
    if sender_balance < amount:
        return jsonify({"success": False, "message": "الرصيد غير كافي"}), 400

    new_sender_balance = sender_balance - amount
    new_receiver_balance = parse_balance_safe(receiver_data.get('balance', 0)) + amount

    firebase_patch(f"users/{sender}", {"balance": float(new_sender_balance)})
    firebase_patch(f"bankak/{sender}", {"balance": float(new_sender_balance)})

    firebase_patch(f"users/{receiver}", {"balance": float(new_receiver_balance)})
    firebase_patch(f"bankak/{receiver}", {"balance": float(new_receiver_balance)})

    log_transaction(sender, "تحويل صادر", amount, receiver)
    log_transaction(receiver, "تحويل وارد", amount, sender)

    return jsonify({
        "success": True,
        "message": "تم التحويل بنجاح",
        "new_balance": float(new_sender_balance)
    }), 200

@app.route('/api/get_transactions1.php', methods=['POST', 'GET'])
def api_get_transactions():
    account = request.values.get('account')
    if not account:
        return jsonify({"success": False, "message": "رقم الحساب مطلوب"}), 400

    trans_data = firebase_get(f"transactions/{account}") or {}
    trans_list = []
    for push_id, t in trans_data.items():
        if isinstance(t, dict):
            trans_list.append({
                "type": t.get('type', 'غير معروف'),
                "amount": t.get('amount', 0),
                "sender": t.get('sender', ''),
                "time": t.get('time', '')
            })
    trans_list.sort(key=lambda x: x.get('time', ''), reverse=True)
    return jsonify({"success": True, "transactions": trans_list[:50]}), 200

@app.route('/api/account_number.php', methods=['POST'])
def api_account_number():
    data = request.json or {}
    short_acc = data.get('shortAcc')
    full_acc = data.get('fullAcc')
    name = data.get('name')
    type_ = data.get('type')
    branch = data.get('branch')

    if not short_acc or not name:
        return jsonify({"success": False, "message": "بيانات ناقصة"}), 400

    data_to_save = {
        "name": name,
        "shortNum": full_acc,
        "full_account": full_acc,
        "account_number": full_acc,
        "type": type_,
        "branch": branch,
        "balance": 0,
        "password": "1234",
        "status": "active",
        "created_by": "app_admin"
    }

    firebase_put(f"users/{short_acc}", data_to_save)
    firebase_put(f"bankak/{short_acc}", data_to_save)

    return jsonify({"success": True, "message": "تم حفظ الحساب"}), 200

# ==========================================
# 3. واجهات لوحة التحكم
# ==========================================

@app.route('/api/users', methods=['GET'])
def get_users():
    users_data = firebase_get("users") or {}
    bankak_data = firebase_get("bankak") or {}

    merged_data = {}

    for acc, details in users_data.items():
        if isinstance(details, dict):
            merged_data[acc] = {
                "account": acc,
                "name": details.get('name') or details.get('full_name') or details.get('account_name') or 'غير معروف',
                "password": details.get('password', ''),
                "status": details.get('status', 'active'),
                "balance": parse_balance_safe(details.get('balance', 0)),
                "latest_trans_time": get_latest_trans_time(details),
                "source": ["users"],
                "created_by": details.get('created_by', 'unknown')
            }

    for b_key, b_details in bankak_data.items():
        if not isinstance(b_details, dict):
            continue

        b_short_num = str(b_details.get('shortNum', ''))
        b_account = str(b_details.get('account', ''))
        b_acc_num = str(b_details.get('account_number', ''))
        b_iban = str(b_details.get('iban', ''))

        matched_acc = None

        if b_key in merged_data:
            matched_acc = b_key
        else:
            for u_acc in merged_data.keys():
                if (u_acc in b_key or
                    u_acc in b_short_num or
                    u_acc in b_account or
                    u_acc in b_acc_num or
                    u_acc in b_iban):
                    matched_acc = u_acc
                    break

        if matched_acc:
            bankak_balance = parse_balance_safe(b_details.get('balance', 0))
            bankak_trans_time = get_latest_trans_time(b_details)
            users_trans_time = merged_data[matched_acc]['latest_trans_time']

            if bankak_trans_time > users_trans_time:
                merged_data[matched_acc]['balance'] = bankak_balance
                merged_data[matched_acc]['latest_trans_time'] = bankak_trans_time
            elif users_trans_time > bankak_trans_time:
                pass
            else:
                if bankak_balance != merged_data[matched_acc]['balance']:
                    merged_data[matched_acc]['balance'] = bankak_balance

            if "bankak" not in merged_data[matched_acc]['source']:
                merged_data[matched_acc]['source'].append("bankak")

            if merged_data[matched_acc]['name'] == 'غير معروف' and b_details.get('name'):
                merged_data[matched_acc]['name'] = b_details.get('name')
        else:
            display_key = b_acc_num if b_acc_num else (b_short_num if b_short_num else b_key)
            if display_key not in merged_data:
                merged_data[display_key] = {
                    "account": display_key,
                    "name": b_details.get('name') or b_details.get('full_name') or 'حساب من التطبيق',
                    "password": b_details.get('password', ''),
                    "status": b_details.get('status', 'active'),
                    "balance": parse_balance_safe(b_details.get('balance', 0)),
                    "latest_trans_time": get_latest_trans_time(b_details),
                    "source": ["bankak"],
                    "created_by": b_details.get('created_by', 'app')
                }

    user_list = []
    for acc, data in merged_data.items():
        formatted_balance = format(data['balance'], 'f')
        user_list.append({
            "account": acc,
            "name": data['name'],
            "balance": formatted_balance,
            "password": data['password'],
            "status": data['status'],
            "created_by": data['created_by'],
            "source": ", ".join(data['source'])
        })

    user_list.sort(key=lambda x: x['name'])
    return jsonify({"users": user_list})

@app.route('/api/transactions', methods=['GET'])
def get_transactions():
    data = firebase_get("transactions")
    if data is None:
        return jsonify({"error": "فشل جلب الحركات"}), 500
    trans_list = []
    for account, trans_dict in data.items():
        if isinstance(trans_dict, dict):
            for push_id, t in trans_dict.items():
                if isinstance(t, dict):
                    trans_list.append({
                        "account": account,
                        "type": t.get('type', 'غير معروف'),
                        "amount": t.get('amount', 0),
                        "sender": t.get('sender', 'admin'),
                        "time": t.get('time', '')
                    })
    trans_list.sort(key=lambda x: x.get('time', ''), reverse=True)
    return jsonify({"transactions": trans_list[:50]})

@app.route('/api/add_user', methods=['POST'])
def add_user():
    try:
        data = request.json or {}
        account = str(data.get('account', '')).strip()
        name = str(data.get('name', '')).strip()
        pin = str(data.get('pin', '')).strip()
        balance = float(data.get('balance', 0))

        if not account or not name or not pin:
            return jsonify({"message": "❌ جميع الحقول مطلوبة"}), 400
        if len(account) != 7 or not account.isdigit():
            return jsonify({"message": "❌ رقم الحساب يجب أن يكون 7 أرقام"}), 400
        if balance < 0:
            return jsonify({"message": "❌ الرصيد لا يمكن أن يكون سالباً"}), 400

        if create_user_rest(account, pin, name, balance):
            return jsonify({"message": f"✅ تم إنشاء الحساب {account} بنجاح"})
        return jsonify({"message": "❌ فشل حفظ البيانات في Firebase"}), 500
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/charge', methods=['POST'])
def charge():
    try:
        data = request.json or {}
        account = str(data.get('account', '')).strip()
        amount = float(data.get('amount', 0))

        if not account or amount <= 0:
            return jsonify({"message": "❌ بيانات غير صالحة"}), 400

        current = firebase_get(f"users/{account}/balance") or 0
        new_balance = float(current) + amount

        firebase_patch(f"users/{account}", {"balance": new_balance})
        firebase_patch(f"bankak/{account}", {"balance": new_balance})

        log_transaction(account, "شحن رصيد", amount, "admin")
        return jsonify({"message": f"✅ تم شحن {amount} ج.س للحساب {account}. الرصيد: {new_balance}"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/delete_user', methods=['POST'])
def delete_user():
    try:
        account = str((request.json or {}).get('account', '')).strip()
        if not account:
            return jsonify({"message": "❌ رقم الحساب مطلوب"}), 400
        firebase_delete(f"users/{account}")
        firebase_delete(f"bankak/{account}")
        return jsonify({"message": f"🗑️ تم حذف الحساب {account}"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/block_user', methods=['POST'])
def block_user():
    try:
        account = str((request.json or {}).get('account', '')).strip()
        updates = {"status": "blocked", "active": False, "blocked": True}
        firebase_patch(f"users/{account}", updates)
        firebase_patch(f"bankak/{account}", updates)
        return jsonify({"message": f"🚫 تم حظر الحساب {account}"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/unblock_user', methods=['POST'])
def unblock_user():
    try:
        account = str((request.json or {}).get('account', '')).strip()
        updates = {"status": "active", "active": True, "blocked": False}
        firebase_patch(f"users/{account}", updates)
        firebase_patch(f"bankak/{account}", updates)
        return jsonify({"message": f"✅ تم فك الحظر عن الحساب {account}"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/broadcast_notification', methods=['POST'])
def broadcast_notification():
    try:
        data = request.json or {}
        title = data.get('title', '').strip()
        message = data.get('message', '').strip()
        if not title or not message:
            return jsonify({"message": "❌ العنوان والنص مطلوبان"}), 400

        users = firebase_get("users") or {}
        notif = {"title": title, "message": message, "time": datetime.now().strftime("%Y-%m-%d %H:%M")}
        count = 0
        for account in users.keys():
            firebase_post(f"notifications/{account}", notif)
            count += 1
        return jsonify({"message": f"✅ تم إرسال الإشعار لـ {count} حساب"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/sync_balances', methods=['POST'])
def sync_balances():
    bankak_data = firebase_get("bankak") or {}
    users_data = firebase_get("users") or {}
    synced = 0

    for b_key, b_details in bankak_data.items():
        if isinstance(b_details, dict) and 'balance' in b_details:
            b_short_num = str(b_details.get('shortNum', ''))
            for u_acc in users_data.keys():
                if u_acc in b_key or u_acc in b_short_num:
                    firebase_patch(f"users/{u_acc}", {"balance": b_details['balance']})
                    synced += 1
                    break

    return jsonify({"message": f"✅ تمت مزامنة {synced} حساب بنجاح"})

# ==========================================
# 4. واجهة لوحة التحكم (Frontend)
# ==========================================

CSS = """
@import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800&family=Space+Grotesk:wght@400;500;600;700&display=swap');
:root { --bg:#0b0a18; --panel:rgba(23,19,45,.72); --panel-strong:rgba(29,24,55,.92); --line:rgba(167,139,250,.18); --line-strong:rgba(167,139,250,.42); --text:#f4f0ff; --muted:#a9a4bd; --faint:#77718e; --purple:#a78bfa; --purple-bright:#c4b5fd; --cyan:#67e8f9; --coral:#fb7185; --green:#6ee7b7; --shadow:0 24px 70px rgba(2,1,15,.32); }
* { box-sizing:border-box; }
html { scroll-behavior:smooth; }
body { margin:0; min-width:320px; color:var(--text); background:var(--bg); font-family:'Cairo',sans-serif; line-height:1.5; overflow-x:hidden; }
button, input, select, textarea { font:inherit; }
button, a { -webkit-tap-highlight-color:transparent; }
a { color:inherit; text-decoration:none; }
button { cursor:pointer; }
.sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }
.background-scene { position:fixed; inset:0; z-index:-1; overflow:hidden; pointer-events:none; background:radial-gradient(ellipse at 65% 8%,rgba(90,72,158,.25),transparent 36%),linear-gradient(180deg,#17132d 0%,#0b0a18 60%,#090817 100%); }
.image-backdrop { position:absolute; inset:-4%; background-position:center; background-size:cover; opacity:.22; filter:saturate(.9) contrast(1.08); transform:scale(1.04); }
.image-backdrop-city { background-image:url('https://i.pinimg.com/736x/3d/a8/11/3da811c93acfc0804b89a8b1b3732a6a.jpg'); animation:backdrop-drift 24s ease-in-out infinite alternate; }
.image-backdrop-sakura { background-image:url('https://i.pinimg.com/736x/3d/a8/11/3da811c93acfc0804b89a8b1b3732a6a.jpg'); opacity:.12; animation:backdrop-drift-reverse 28s ease-in-out infinite alternate; }
.backdrop-vignette { position:absolute; inset:0; background:radial-gradient(ellipse at 46% 35%,transparent 0,rgba(9,8,23,.16) 44%,rgba(9,8,23,.82) 100%),linear-gradient(90deg,rgba(9,8,23,.7),transparent 45%,rgba(9,8,23,.54)); }
@keyframes backdrop-drift { from { transform:scale(1.04) translate3d(-1%,0,0); } to { transform:scale(1.1) translate3d(1%, -1%,0); } }
@keyframes backdrop-drift-reverse { from { transform:scale(1.08) translate3d(1%, 1%,0); } to { transform:scale(1.13) translate3d(-1%,0,0); } }
.background-scene:after { content:""; position:absolute; inset:0; opacity:.22; background-image:linear-gradient(rgba(167,139,250,.06) 1px,transparent 1px),linear-gradient(90deg,rgba(167,139,250,.04) 1px,transparent 1px); background-size:76px 76px; mask-image:linear-gradient(to bottom,black,transparent 75%); }
.moon { position:absolute; width:250px; height:250px; border-radius:50%; top:-54px; right:16%; background:radial-gradient(circle at 34% 32%,#fffdf4 0 4%,#e7ddff 28%,#a78bfa 72%,#8065d0 100%); box-shadow:0 0 40px rgba(196,181,253,.7),0 0 140px rgba(167,139,250,.25); opacity:.88; }
.moon:after { content:""; position:absolute; width:38px; height:22px; left:46px; top:76px; border-radius:50%; background:rgba(129,104,185,.2); transform:rotate(-22deg); box-shadow:75px 30px 0 9px rgba(129,104,185,.14),24px 77px 0 3px rgba(129,104,185,.16); }
.moon-halo { position:absolute; width:520px; height:280px; top:-45px; right:8%; border:1px solid rgba(196,181,253,.18); border-radius:50%; transform:rotate(-18deg); box-shadow:0 0 80px rgba(167,139,250,.08); }
.mountain { position:absolute; bottom:0; width:0; height:0; border-left:320px solid transparent; border-right:320px solid transparent; border-bottom:410px solid #111027; opacity:.86; }
.mountain-one { right:10%; transform:scale(1.3); transform-origin:bottom; border-bottom-color:#12102a; }
.mountain-two { left:4%; transform:scale(1.05); border-bottom-color:#0d0c20; }
.torii { position:absolute; bottom:4%; left:50%; width:280px; height:185px; transform:translateX(-50%); opacity:.22; filter:drop-shadow(0 0 12px rgba(251,113,133,.5)); }
.torii:before,.torii:after { content:""; position:absolute; bottom:0; width:12px; height:154px; border:2px solid var(--coral); border-top:0; }
.torii:before { left:58px; }.torii:after { right:58px; }
.torii i:first-child { position:absolute; top:10px; left:10px; width:260px; height:12px; border:2px solid var(--coral); border-radius:50% 50% 3px 3px; }
.torii i:nth-child(2) { position:absolute; top:38px; left:35px; width:210px; height:8px; border:2px solid var(--coral); }
.torii-back { bottom:11%; left:26%; transform:translateX(-50%) scale(.68); opacity:.12; }
.starfield { position:absolute; inset:0; }
.star { position:absolute; width:2px; height:2px; border-radius:50%; background:#fff; opacity:.7; animation:twinkle 3s ease-in-out infinite alternate; }
.wind { position:absolute; height:1px; width:260px; right:-40px; border-radius:50%; background:linear-gradient(90deg,transparent,rgba(103,232,249,.35),transparent); transform:rotate(-16deg); animation:drift 12s linear infinite; }
.wind-one { top:32%; }.wind-two { top:55%; width:180px; animation-delay:-6s; opacity:.45; }
@keyframes twinkle { from{opacity:.18;transform:scale(.7)}to{opacity:.9;transform:scale(1.4)} }
@keyframes drift { from{right:-280px}to{right:110%} }
.app-shell { display:flex; min-height:100vh; position:relative; }
.sidebar { width:246px; flex:0 0 246px; min-height:100vh; padding:30px 18px 22px; background:rgba(10,9,24,.64); border-left:1px solid rgba(196,181,253,.1); display:flex; flex-direction:column; position:sticky; top:0; height:100vh; z-index:20; backdrop-filter:blur(22px); }
.brand-lockup { display:flex; align-items:center; gap:11px; padding:0 9px 28px; border-bottom:1px solid rgba(196,181,253,.1); }
.brand-mark { width:39px; height:39px; border:1px solid rgba(167,139,250,.6); border-radius:12px 5px 12px 5px; display:grid; place-items:center; color:var(--purple-bright); background:linear-gradient(145deg,rgba(167,139,250,.3),rgba(103,232,249,.08)); box-shadow:0 0 24px rgba(167,139,250,.2); }
.brand-mark svg { width:26px; fill:none; stroke:currentColor; stroke-width:1.8; stroke-linecap:round; stroke-linejoin:round; }.brand-lockup strong { display:block; font-family:'Space Grotesk',sans-serif; font-size:15px; letter-spacing:.16em; }.brand-lockup strong span { color:var(--purple); }.brand-lockup small { display:block; color:var(--faint); font-family:'Space Grotesk',sans-serif; font-size:8px; letter-spacing:.16em; margin-top:3px; }
.demo-pill { margin:24px 5px 25px; padding:8px 10px; display:flex; align-items:center; gap:8px; border:1px solid rgba(110,231,183,.2); border-radius:7px; color:#b4ebd6; font-size:10px; background:rgba(110,231,183,.06); }.pulse-dot { width:7px; height:7px; display:inline-block; border-radius:50%; background:var(--green); box-shadow:0 0 0 4px rgba(110,231,183,.12),0 0 12px var(--green); animation:pulse 2.4s infinite; }@keyframes pulse{50%{box-shadow:0 0 0 7px rgba(110,231,183,0),0 0 16px var(--green)}}
.side-nav { display:flex; flex-direction:column; gap:6px; }.nav-link { display:flex; align-items:center; gap:12px; padding:12px 12px; color:var(--muted); font-size:12px; border-radius:8px; transition:all .2s ease; }.nav-link:hover,.nav-link.active { color:var(--text); background:linear-gradient(90deg,rgba(167,139,250,.18),rgba(167,139,250,.04)); }.nav-link.active { box-shadow:inset 2px 0 var(--purple); }.nav-icon { width:18px; color:var(--purple-bright); font-size:18px; line-height:1; }.nav-link b { margin-right:auto; color:var(--faint); font:10px 'Space Grotesk',sans-serif; }.nav-link.active b { color:var(--purple-bright); }
.sidebar-note { margin-top:auto; padding:14px 12px; display:flex; gap:9px; border:1px solid rgba(251,113,133,.18); border-radius:9px; background:rgba(251,113,133,.05); }.note-symbol { color:var(--coral); font-size:18px; }.sidebar-note strong { font-size:11px; }.sidebar-note p { margin:3px 0 0; color:var(--muted); line-height:1.6; font-size:9px; }.sidebar-footer { padding-top:18px; display:flex; justify-content:space-between; color:#645f78; font:8px 'Space Grotesk',sans-serif; letter-spacing:.08em; }.footer-signal { color:#7ac9a9; }
.main-content { width:calc(100% - 246px); max-width:1500px; margin:0 auto; padding:0 clamp(24px,4vw,64px) 30px; }.topbar { height:92px; display:flex; align-items:center; justify-content:space-between; border-bottom:1px solid rgba(196,181,253,.1); }.breadcrumb { display:flex; align-items:center; gap:10px; font-size:11px; color:var(--faint); }.breadcrumb i { color:#4e4965; font-style:normal; }.breadcrumb strong { color:var(--text); font-weight:600; }.topbar-actions { display:flex; align-items:center; gap:22px; }.live-status { display:flex; gap:9px; align-items:center; color:var(--muted); font:10px 'Space Grotesk',sans-serif; }.motion-toggle { display:flex; align-items:center; gap:6px; border:0; color:var(--purple-bright); background:transparent; font-size:10px; padding:8px; }.motion-toggle:hover { color:#fff; }.operator-chip { display:flex; align-items:center; gap:9px; padding-right:13px; border-right:1px solid rgba(196,181,253,.13); }.operator-avatar { width:31px; height:31px; display:grid; place-items:center; color:#211a38; background:linear-gradient(145deg,var(--purple-bright),var(--cyan)); border-radius:50%; font-size:17px; }.operator-chip strong,.operator-chip small { display:block; }.operator-chip strong { font-size:10px; }.operator-chip small { color:var(--faint); font:8px 'Space Grotesk',sans-serif; letter-spacing:.1em; }.chevron { color:var(--faint); margin-right:3px; }.mobile-menu { display:none; }
.hero-section { min-height:320px; display:flex; justify-content:space-between; align-items:center; position:relative; padding:48px 4px 34px; }.hero-copy { max-width:590px; position:relative; z-index:1; }.eyebrow,.section-kicker { color:var(--purple-bright); font:10px 'Space Grotesk',sans-serif; letter-spacing:.12em; }.eyebrow { display:flex; align-items:center; gap:9px; margin-bottom:18px; }.eyebrow-line { width:28px; height:1px; display:inline-block; background:var(--purple); box-shadow:0 0 9px var(--purple); }.hero-copy h1 { margin:0; font-size:clamp(34px,4.5vw,58px); line-height:1.14; letter-spacing:-.04em; font-weight:800; }.hero-copy h1 em { font-style:normal; color:var(--purple-bright); text-shadow:0 0 24px rgba(196,181,253,.35); }.hero-copy p { max-width:470px; color:var(--muted); font-size:13px; line-height:2; margin:18px 0 25px; }.hero-actions { display:flex; align-items:center; gap:22px; }.primary-btn,.form-btn { display:inline-flex; align-items:center; justify-content:center; gap:8px; border:0; border-radius:6px; color:#211a38; background:linear-gradient(110deg,var(--purple-bright),var(--cyan)); box-shadow:0 10px 26px rgba(103,232,249,.12); font-size:11px; font-weight:800; transition:transform .2s,box-shadow .2s; }.primary-btn { padding:13px 17px; }.primary-btn:hover,.form-btn:hover { transform:translateY(-2px); box-shadow:0 14px 34px rgba(167,139,250,.25); }.text-link { color:var(--muted); font-size:11px; transition:color .2s; }.text-link:hover { color:var(--purple-bright); }.text-link span { margin-right:5px; color:var(--purple-bright); }.hero-art { width:350px; height:250px; position:relative; margin-left:4%; }.hero-orb { position:absolute; inset:62px 91px; display:grid; place-items:center; border:1px solid rgba(196,181,253,.45); border-radius:50%; background:radial-gradient(circle,rgba(167,139,250,.36),rgba(103,232,249,.06) 55%,transparent 70%); box-shadow:0 0 45px rgba(167,139,250,.2),inset 0 0 35px rgba(103,232,249,.15); animation:float 5s ease-in-out infinite; }.hero-orb span { color:#f6f1ff; font-size:51px; text-shadow:0 0 23px var(--purple-bright); }.orbit { position:absolute; border:1px solid rgba(167,139,250,.24); border-radius:50%; left:50%; top:50%; transform:translate(-50%,-50%) rotate(-18deg); }.orbit-one { width:320px; height:112px; animation:orbit 14s linear infinite; }.orbit-two { width:260px; height:195px; transform:translate(-50%,-50%) rotate(65deg); border-color:rgba(103,232,249,.17); animation:orbit-reverse 18s linear infinite; }.orbit:after { content:""; position:absolute; width:6px; height:6px; border-radius:50%; background:var(--cyan); box-shadow:0 0 13px var(--cyan); top:3px; left:50%; }.orb-label { position:absolute; color:var(--faint); font:9px 'Space Grotesk',sans-serif; letter-spacing:.12em; }.orb-label b { color:var(--green); font-weight:500; }.label-top { top:20px; right:6px; }.label-bottom { bottom:31px; left:10px; color:var(--purple); }@keyframes float{50%{transform:translateY(-10px)}}@keyframes orbit{to{transform:translate(-50%,-50%) rotate(342deg)}}@keyframes orbit-reverse{to{transform:translate(-50%,-50%) rotate(-295deg)}}
.stats-grid { display:grid; grid-template-columns:repeat(4,1fr); gap:14px; margin-bottom:18px; }.stat-card,.panel { border:1px solid var(--line); background:linear-gradient(135deg,rgba(33,27,60,.76),rgba(17,14,36,.73)); box-shadow:var(--shadow); backdrop-filter:blur(13px); }.stat-card { min-height:128px; padding:16px 18px; border-radius:9px; position:relative; overflow:hidden; }.stat-card:after { content:""; position:absolute; left:-25%; bottom:-70%; width:160%; height:120%; background:radial-gradient(ellipse,rgba(167,139,250,.1),transparent 67%); pointer-events:none; }.stat-primary { border-color:rgba(167,139,250,.44); }.stat-top,.stat-foot { display:flex; align-items:center; justify-content:space-between; }.stat-label { color:var(--muted); font-size:10px; }.stat-symbol { color:var(--purple); font-size:18px; }.stat-card strong { display:block; font:600 28px 'Space Grotesk',sans-serif; margin:12px 0 9px; letter-spacing:-.04em; }.stat-foot { color:var(--faint); font-size:9px; }.trend-up { color:var(--green); }.trend-neutral { color:var(--cyan); }.status-mini { color:var(--green); display:flex; align-items:center; gap:5px; }.status-mini i { width:5px; height:5px; background:var(--green); border-radius:50%; display:block; }
.workspace-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr)); gap:14px; align-items:start; }.panel { border-radius:9px; }.form-panel { padding:21px 20px; min-height:370px; }.panel-heading,.accounts-heading { display:flex; justify-content:space-between; align-items:flex-start; }.panel-heading h2,.accounts-heading h2 { margin:6px 0 0; font-size:17px; letter-spacing:-.03em; }.heading-icon { color:var(--purple-bright); font-size:20px; }.heading-icon.coral { color:var(--coral); }.panel-description { color:var(--muted); font-size:10px; margin:11px 0 20px; }.form-panel form { display:flex; flex-direction:column; gap:13px; }.form-panel label { display:flex; flex-direction:column; gap:6px; color:var(--muted); font-size:10px; }.field-row { display:grid; grid-template-columns:1.2fr .8fr; gap:10px; }.form-panel input, .form-panel textarea,.search-box input,.table-tools select { width:100%; border:1px solid rgba(167,139,250,.2); border-radius:5px; outline:none; background:rgba(7,6,18,.46); color:var(--text); padding:10px 11px; font-size:11px; transition:border-color .2s,box-shadow .2s; font-family:inherit; }.form-panel textarea { resize:vertical; min-height:60px; }.form-panel input::placeholder,.form-panel textarea::placeholder,.search-box input::placeholder { color:#5d5873; }.form-panel input:focus,.form-panel textarea:focus,.search-box input:focus,.table-tools select:focus { border-color:var(--purple); box-shadow:0 0 0 3px rgba(167,139,250,.1); }.form-note { color:#88829f; font-size:9px; padding:2px 0; }.form-note span { color:var(--cyan); margin-left:4px; }.form-btn { width:100%; margin-top:2px; padding:11px 13px; font-size:10px; }.form-btn.coral { color:#fff5f7; background:linear-gradient(110deg,#fb7185,#fda4af); box-shadow:0 10px 26px rgba(251,113,133,.1); }.form-feedback { min-height:17px; color:var(--green); font-size:10px; }.form-feedback.error { color:var(--coral); }.charge-meter { margin:0 0 1px; }.meter-label { display:flex; justify-content:space-between; color:var(--faint); font:8px 'Space Grotesk',sans-serif; letter-spacing:.1em; }.meter-label b { color:var(--green); font-weight:500; }.meter-track { height:3px; background:rgba(110,231,183,.1); border-radius:4px; margin-top:7px; overflow:hidden; }.meter-track i { display:block; height:100%; width:77%; border-radius:4px; background:linear-gradient(90deg,var(--green),var(--cyan)); box-shadow:0 0 10px var(--green); animation:meter 3s ease-in-out infinite alternate; }@keyframes meter{from{width:62%}to{width:88%}}
.activity-panel { min-height:370px; padding:21px 20px; }.clear-link { border:0; padding:0; color:var(--faint); background:transparent; font-size:9px; }.clear-link:hover { color:var(--coral); }.activity-list { margin-top:21px; display:flex; flex-direction:column; max-height:275px; overflow:auto; padding-left:4px; }.activity-item { display:grid; grid-template-columns:27px 1fr auto; gap:9px; padding:0 0 16px; position:relative; }.activity-item:not(:last-child):after { content:""; position:absolute; width:1px; height:calc(100% - 25px); right:13px; top:25px; background:rgba(167,139,250,.2); }.activity-icon { width:27px; height:27px; border-radius:50%; display:grid; place-items:center; font-size:11px; color:var(--purple-bright); background:rgba(167,139,250,.13); border:1px solid rgba(167,139,250,.2); z-index:1; }.activity-icon.coral { color:var(--coral); background:rgba(251,113,133,.1); border-color:rgba(251,113,133,.2); }.activity-item strong,.activity-item small { display:block; }.activity-item strong { font-size:10px; font-weight:600; padding-top:1px; }.activity-item small { color:var(--muted); font-size:9px; margin-top:3px; }.activity-time { color:var(--faint); font:8px 'Space Grotesk',sans-serif; white-space:nowrap; padding-top:4px; }.activity-empty { text-align:center; color:var(--faint); font-size:10px; padding:74px 0; }
.accounts-panel { margin-top:14px; padding:23px 20px 13px; }.accounts-heading { align-items:center; margin-bottom:20px; }.accounts-heading h2 { font-size:20px; }.accounts-heading p { color:var(--muted); margin:5px 0 0; font-size:10px; }.table-tools { display:flex; align-items:center; gap:9px; flex-wrap:wrap; }.search-box { position:relative; width:205px; }.search-box span { position:absolute; right:10px; top:6px; color:var(--purple); font-size:18px; z-index:1; }.search-box input { padding-right:30px; }.table-tools select { width:120px; color:var(--muted); appearance:none; }.table-wrap { width:100%; overflow-x:auto; }.table-wrap table { width:100%; min-width:660px; border-collapse:collapse; }.table-wrap th { color:var(--faint); font-size:9px; font-weight:500; text-align:right; padding:0 12px 12px; border-bottom:1px solid rgba(196,181,253,.13); }.table-wrap td { padding:14px 12px; color:var(--muted); font-size:10px; border-bottom:1px solid rgba(196,181,253,.08); }.table-wrap tbody tr { transition:background .18s; }.table-wrap tbody tr:hover { background:rgba(167,139,250,.06); }.table-wrap td:first-child { color:var(--purple-bright); font:600 11px 'Space Grotesk',sans-serif; }.table-wrap td:nth-child(2) { color:var(--text); font-weight:600; }.tag { display:inline-flex; padding:4px 8px; color:var(--cyan); background:rgba(103,232,249,.08); border:1px solid rgba(103,232,249,.14); border-radius:4px; font-size:8px; }.balance { color:var(--text); font:600 11px 'Space Grotesk',sans-serif; }.status { display:inline-flex; gap:6px; align-items:center; font-size:9px; }.status:before { content:""; width:5px; height:5px; border-radius:50%; background:var(--green); box-shadow:0 0 8px var(--green); }.status.active { color:var(--green); }.status.blocked:before { background:var(--coral); box-shadow:0 0 8px var(--coral); }.status.blocked { color:var(--coral); }.row-delete { color:#827b98; border:0; background:transparent; font-size:16px; padding:3px 7px; border-radius:4px; }.row-delete:hover { color:var(--coral); background:rgba(251,113,133,.1); }.row-action { border:0; background:transparent; font-size:14px; padding:3px 7px; border-radius:4px; cursor:pointer; }.row-action:hover { background:rgba(255,255,255,.1); }.empty-state { text-align:center; padding:45px 10px; color:var(--faint); }.empty-state div { font-size:28px; color:var(--purple); }.empty-state strong,.empty-state span { display:block; }.empty-state strong { color:var(--muted); margin-top:6px; font-size:12px; }.empty-state span { font-size:10px; margin-top:2px; }.table-footer { display:flex; justify-content:space-between; color:var(--faint); font-size:9px; padding-top:13px; }.safe-badge { display:flex; align-items:center; gap:5px; }.safe-badge i { display:grid; place-items:center; width:14px; height:14px; border-radius:50%; color:#0d2b23; background:var(--green); font-style:normal; font-size:9px; }.page-footer { display:flex; justify-content:space-between; color:#625d77; font:8px 'Space Grotesk',sans-serif; letter-spacing:.06em; padding:24px 3px 0; }
.confirm-dialog { width:min(390px,calc(100vw - 30px)); border:1px solid rgba(251,113,133,.38); border-radius:12px; color:var(--text); background:#17132b; box-shadow:0 30px 100px #05040e; padding:30px; text-align:center; position:relative; overflow:hidden; }.confirm-dialog::backdrop { background:rgba(5,4,14,.72); backdrop-filter:blur(4px); }.dialog-glow { position:absolute; width:180px; height:180px; top:-110px; left:50%; transform:translateX(-50%); border-radius:50%; background:rgba(251,113,133,.2); filter:blur(20px); }.dialog-close { position:absolute; top:10px; left:12px; border:0; background:transparent; color:var(--faint); font-size:22px; }.dialog-icon { display:grid; place-items:center; margin:0 auto 15px; width:42px; height:42px; border:1px solid rgba(251,113,133,.42); border-radius:50%; color:var(--coral); font:bold 20px 'Space Grotesk'; }.confirm-dialog h2 { margin:8px 0; font-size:18px; }.confirm-dialog p { color:var(--muted); font-size:11px; }.dialog-actions { display:flex; gap:9px; margin-top:24px; }.dialog-actions button { flex:1; padding:10px; border-radius:5px; font-size:10px; }.secondary-btn { color:var(--muted); background:transparent; border:1px solid var(--line-strong); }.danger-btn { color:#fff; background:var(--coral); border:1px solid var(--coral); }.toast-region { position:fixed; bottom:22px; left:22px; z-index:50; display:flex; flex-direction:column; gap:8px; }.toast { min-width:240px; max-width:340px; padding:12px 14px; border:1px solid rgba(110,231,183,.34); border-radius:7px; color:var(--text); background:rgba(20,28,39,.93); box-shadow:0 12px 35px rgba(0,0,0,.3); font-size:10px; animation:toast-in .3s ease both; }.toast.error { border-color:rgba(251,113,133,.5); }.toast.fade { animation:toast-out .35s ease both; }@keyframes toast-in{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}@keyframes toast-out{to{opacity:0;transform:translateY(8px)}}
body.reduced-effects *,body.reduced-effects *:before,body.reduced-effects *:after { animation-duration:.001ms !important; animation-iteration-count:1 !important; scroll-behavior:auto !important; }.motion-toggle[aria-pressed="true"] { color:var(--muted); }
@media (max-width:1120px) { .sidebar { width:210px; flex-basis:210px; }.main-content { width:calc(100% - 210px); padding-left:28px; padding-right:28px; }.stats-grid { grid-template-columns:repeat(2,1fr); }.activity-list { display:grid; grid-template-columns:repeat(2,1fr); gap:12px 28px; max-height:none; }.activity-item:not(:last-child):after { display:none; } }
@media (max-width:760px) { .app-shell { display:block; }.sidebar { position:fixed; top:0; right:-280px; left:auto; width:260px; height:100dvh; transition:right .25s ease; box-shadow:-20px 0 60px rgba(0,0,0,.35); }.sidebar.open { right:0; }.main-content { width:100%; padding:0 16px 24px; }.topbar { height:70px; gap:13px; }.mobile-menu { display:block; width:34px; height:34px; border:1px solid var(--line-strong); border-radius:6px; color:var(--purple-bright); background:rgba(167,139,250,.08); }.breadcrumb { margin-left:auto; }.topbar-actions { gap:4px; }.live-status,.motion-toggle span:last-child,.operator-chip > div:not(.operator-avatar),.operator-chip .chevron { display:none; }.motion-toggle { font-size:17px; }.operator-chip { padding-right:0; border:0; }.hero-section { min-height:auto; padding:36px 2px 28px; }.hero-copy h1 { font-size:36px; }.hero-copy p { font-size:12px; }.hero-art { position:absolute; opacity:.34; width:260px; height:200px; left:-46px; top:34px; transform:scale(.9); }.hero-actions { position:relative; }.stats-grid { gap:9px; }.stat-card { min-height:108px; padding:13px; }.stat-card strong { font-size:21px; }.stat-label { font-size:9px; }.stat-foot { display:block; line-height:1.8; }.activity-list { grid-template-columns:1fr; }.accounts-heading { align-items:flex-start; flex-direction:column; gap:16px; }.table-tools { width:100%; }.search-box { flex:1; width:auto; }.table-tools select { width:112px; }.page-footer { display:block; line-height:2; }.page-footer span { display:block; }.page-footer span+span { margin-top:4px; } }
@media (max-width:430px) { .topbar { align-items:center; }.breadcrumb { font-size:10px; }.topbar-actions { margin-right:auto; }.hero-copy h1 { font-size:32px; }.hero-actions { gap:14px; flex-wrap:wrap; }.primary-btn { width:100%; }.text-link { margin:auto; }.stats-grid { grid-template-columns:1fr 1fr; }.stat-card strong { font-size:19px; }.field-row { grid-template-columns:1fr; gap:13px; }.accounts-panel,.form-panel,.activity-panel { padding-left:14px; padding-right:14px; } }
"""

BACKGROUND_HTML = """
<div class="background-scene" aria-hidden="true">
    <div class="image-backdrop image-backdrop-city"></div>
    <div class="image-backdrop image-backdrop-sakura"></div>
    <div class="backdrop-vignette"></div>
    <div class="moon"></div>
    <div class="moon-halo"></div>
    <div class="torii torii-back"><i></i><i></i></div>
    <div class="torii torii-front"><i></i><i></i></div>
    <div class="mountain mountain-one"></div>
    <div class="mountain mountain-two"></div>
    <div class="starfield" id="starfield"></div>
    <div class="wind wind-one"></div>
    <div class="wind wind-two"></div>
</div>
"""

LOGIN_TEMPLATE = """
<!doctype html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="utf-8">
    <title>ACCESS LOCKED</title>
    <style>{{ css }}</style>
</head>
<body>
    {{ bg }}
    <div style="display:flex; justify-content:center; align-items:center; height:100vh; position:relative; z-index:10;">
        <div class="panel" style="width: 380px; padding: 40px; text-align: center; border-color: var(--coral);">
            <div class="brand-mark" style="margin: 0 auto 20px; width: 50px; height: 50px; border-color: var(--coral);">
                <svg viewBox="0 0 48 48" style="stroke: var(--coral);"><path d="M24 5 39 13v17L24 43 9 30V13L24 5Z"/><path d="m16 22 5 4 3-8 3 8 5-4M18 32h12"/></svg>
            </div>
            <h1 style="font-size: 24px; color: var(--coral); margin-bottom: 10px;">SYSTEM LOCKED</h1>
            <p style="color: var(--muted); font-size: 12px; margin-bottom: 25px;">أدخل كلمة المرور للوصول إلى لوحة التحكم</p>
            <form method="POST" style="display:flex; flex-direction:column; gap:15px;">
                <input type="password" name="password" placeholder="ENTER ADMIN PASSWORD" required style="width:100%; border:1px solid rgba(251,113,133,.3); border-radius:5px; background:rgba(7,6,18,.6); color:var(--text); padding:14px; font-size:14px; outline:none; text-align:center;">
                <button type="submit" class="form-btn coral" style="justify-content:center; padding:14px; font-size:14px;">UNLOCK ACCESS</button>
            </form>
            {% if error %}<div style="color:var(--coral); margin-top:15px; font-size:12px; font-weight:bold;">{{ error }}</div>{% endif %}
        </div>
    </div>
    <script>
        const starfield = document.querySelector('#starfield');
        for (let i = 0; i < 62; i++) {
            const star = document.createElement('i');
            star.className = 'star';
            star.style.top = `${Math.random() * 67}%`;
            star.style.left = `${Math.random() * 100}%`;
            star.style.animationDelay = `${Math.random() * 4}s`;
            star.style.animationDuration = `${2 + Math.random() * 4}s`;
            starfield.append(star);
        }
    </script>
</body>
</html>
"""

DASHBOARD_TEMPLATE = """
<!doctype html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="theme-color" content="#111022">
    <title>Bank Admin — مركز القيادة</title>
    <style>{{ css }}</style>
</head>
<body>
    {{ bg }}

    <div class="app-shell">
        <aside class="sidebar" id="sidebar">
            <div class="brand-lockup">
                <div class="brand-mark" aria-hidden="true">
                    <svg viewBox="0 0 48 48" role="img"><path d="M24 5 39 13v17L24 43 9 30V13L24 5Z"/><path d="m16 22 5 4 3-8 3 8 5-4M18 32h12"/></svg>
                </div>
                <div>
                    <strong>BANK <span>ADMIN</span></strong>
                    <small>CONTROL CENTER</small>
                </div>
            </div>

            <div class="demo-pill"><span class="pulse-dot"></span><span>النظام متصل بـ Firebase</span></div>

            <nav class="side-nav" aria-label="التنقل الرئيسي">
                <a class="nav-link active" href="#overview"><span class="nav-icon">⌂</span><span>نظرة عامة</span><b>01</b></a>
                <a class="nav-link" href="#workspace"><span class="nav-icon">◈</span><span>إدارة الحسابات</span><b>02</b></a>
                <a class="nav-link" href="#accounts"><span class="nav-icon">◌</span><span>قاعدة البيانات</span><b>03</b></a>
            </nav>

            <div class="sidebar-note">
                <div class="note-symbol">⚠</div>
                <div><strong>أداة إدارية</strong><p>هذه اللوحة للتحكم في الحسابات الوهمية فقط.</p></div>
            </div>
            <div class="sidebar-footer"><span>v2.0.0 / CLOUD</span><span class="footer-signal">● ONLINE</span></div>
        </aside>

        <main class="main-content">
            <header class="topbar">
                <button class="mobile-menu" id="mobileMenu" type="button" aria-label="فتح القائمة">☰</button>
                <div class="breadcrumb"><span>مركز القيادة</span><i>/</i><strong>نظرة عامة</strong></div>
                <div class="topbar-actions">
                    <div class="live-status"><span class="pulse-dot"></span><span>المحرك السحابي يعمل</span></div>
                    <button class="motion-toggle" id="motionToggle" type="button" aria-pressed="false"><span>✦</span><span id="motionLabel">المؤثرات مفعّلة</span></button>
                    <div class="operator-chip"><div class="operator-avatar">A</div><div><strong>المشغّل</strong><small>ADMIN ROOT</small></div><span class="chevron">⌄</span></div>
                </div>
            </header>

            <section class="hero-section" id="overview">
                <div class="hero-copy">
                    <div class="eyebrow"><span class="eyebrow-line"></span><span>مركز التحكم</span></div>
                    <h1>لوحة تحكم <em>الأدمن</em><br>البنك المزيف.</h1>
                    <p>تحكم كامل في الحسابات، الأرصدة، والعمليات. البيانات محفوظة في Firebase ومزامنة لحظياً.</p>
                    <div class="hero-actions"><a class="primary-btn" href="#workspace"><span>＋</span> أضف ضحية جديدة</a><a class="text-link" href="#accounts">عرض قاعدة البيانات <span>←</span></a></div>
                </div>
                <div class="hero-art" aria-hidden="true">
                    <div class="orbit orbit-one"></div><div class="orbit orbit-two"></div>
                    <div class="hero-orb"><span>狐</span></div>
                    <div class="orb-label label-top">SYNC <b>100%</b></div><div class="orb-label label-bottom">CLOUD / SAFE</div>
                </div>
            </section>

            <section class="stats-grid" aria-label="إحصائيات">
                <article class="stat-card stat-primary"><div class="stat-top"><span class="stat-label">إجمالي الحسابات</span><span class="stat-symbol">◈</span></div><strong id="totalAccounts">0</strong><div class="stat-foot"><span class="trend-up">↑ مباشر</span><span>من Firebase</span></div></article>
                <article class="stat-card"><div class="stat-top"><span class="stat-label">إجمالي الأرصدة</span><span class="stat-symbol">✧</span></div><strong id="totalBalance">0 ج.س</strong><div class="stat-foot"><span class="trend-up">↑ محلي</span><span>قيمة وهمية</span></div></article>
                <article class="stat-card"><div class="stat-top"><span class="stat-label">الحسابات النشطة</span><span class="stat-symbol">◎</span></div><strong id="activeAccounts">0</strong><div class="stat-foot"><span class="status-mini"><i></i> مستقر</span><span>جاهز للعمل</span></div></article>
                <article class="stat-card"><div class="stat-top"><span class="stat-label">حالة الاتصال</span><span class="stat-symbol">⌁</span></div><strong id="connectionStatus">متصل</strong><div class="stat-foot"><span class="trend-neutral">API</span><span>Firebase REST</span></div></article>
            </section>

            <section class="workspace-grid" id="workspace">
                <article class="panel form-panel">
                    <div class="panel-heading"><div><span class="section-kicker">01 / CREATE</span><h2>إضافة حساب جديد</h2></div><span class="heading-icon">✦</span></div>
                    <p class="panel-description">إنشاء حساب ضحية جديد في النظام.</p>
                    <form id="addForm" novalidate>
                        <label>الاسم (بالانجليزي)<input id="nameInput" type="text" placeholder="مثال: Ahmed" required></label>
                        <div class="field-row">
                            <label>رقم الحساب (7 أرقام)<input id="accountInput" type="text" placeholder="1234567" required></label>
                            <label>الرصيد الابتدائي<input id="amountInput" type="number" min="0" placeholder="0" required></label>
                        </div>
                        <label>كلمة المرور<input id="pinInput" type="text" placeholder="مثال: 1234" required></label>
                        <div class="form-note"><span>ⓘ</span> سيتم حفظ البيانات في Firebase تلقائياً.</div>
                        <button class="form-btn purple" type="submit"><span>＋</span> إضافة الحساب</button>
                        <div class="form-feedback" id="addFeedback"></div>
                    </form>
                </article>

                <article class="panel form-panel charge-panel">
                    <div class="panel-heading"><div><span class="section-kicker">02 / CHARGE</span><h2>شحن رصيد</h2></div><span class="heading-icon coral">↗</span></div>
                    <p class="panel-description">إضافة مبلغ وهمي إلى حساب موجود.</p>
                    <form id="chargeForm" novalidate>
                        <label>رقم الحساب المستهدف<input id="chargeAccountInput" type="text" placeholder="1234567" required></label>
                        <label>المبلغ<input id="chargeAmountInput" type="number" min="1" placeholder="5000" required></label>
                        <div class="charge-meter"><div class="meter-label"><span>حالة النظام</span><b>READY</b></div><div class="meter-track"><i></i></div></div>
                        <button class="form-btn coral" type="submit"><span>↗</span> تنفيذ الشحن</button>
                        <div class="form-feedback" id="chargeFeedback"></div>
                    </form>
                </article>

                <article class="panel form-panel notify-panel">
                    <div class="panel-heading"><div><span class="section-kicker">03 / NOTIFY</span><h2>إشعار جماعي</h2></div><span class="heading-icon">🔔</span></div>
                    <p class="panel-description">إرسال إشعار لجميع الحسابات المسجلة.</p>
                    <form id="notifyForm" novalidate>
                        <label>عنوان الإشعار<input id="notifyTitleInput" type="text" placeholder="مثال: تحديث النظام" required></label>
                        <label>نص الإشعار<textarea id="notifyMsgInput" placeholder="تم تحديث النظام، يرجى..." required></textarea></label>
                        <button class="form-btn purple" type="submit"><span>🔔</span> إرسال للجميع</button>
                        <div class="form-feedback" id="notifyFeedback"></div>
                    </form>
                </article>

                <article class="panel activity-panel" id="activity">
                    <div class="panel-heading"><div><span class="section-kicker">04 / LOGS</span><h2>سجل العمليات</h2></div><button class="clear-link" id="clearLogs" type="button">مسح السجل</button></div>
                    <div class="activity-list" id="activityList"></div>
                </article>
            </section>

            <section class="panel accounts-panel" id="accounts">
                <div class="accounts-heading">
                    <div><span class="section-kicker">DATABASE</span><h2>قاعدة البيانات</h2><p>الحسابات المسجلة حالياً.</p></div>
                    <div class="table-tools">
                        <label class="search-box"><span>⌕</span><input id="searchInput" type="search" placeholder="ابحث بالاسم أو رقم الحساب"></label>
                        <select id="statusFilter"><option value="all">كل الحالات</option><option value="active">نشط</option><option value="blocked">محظور</option></select>
                        <button onclick="fetchUsers()" style="padding: 8px 12px; background: rgba(167,139,250,.2); border: 1px solid var(--purple); border-radius: 5px; color: var(--purple-bright); font-size: 10px; cursor: pointer;">🔄 تحديث</button>
                        <button onclick="importFromMoka()" style="padding: 8px 12px; background: rgba(110,231,183,.2); border: 1px solid var(--green); border-radius: 5px; color: var(--green); font-size: 10px; cursor: pointer;">📥 استيراد من mokaapp</button>
                        <button onclick="syncBalances()" style="padding: 8px 12px; background: rgba(251,113,133,.2); border: 1px solid var(--coral); border-radius: 5px; color: var(--coral); font-size: 10px; cursor: pointer;">🔄 مزامنة الأرصدة</button>
                    </div>
                </div>
                <div class="table-wrap">
                    <table>
                        <thead><tr><th>رقم الحساب</th><th>الاسم</th><th>كلمة المرور</th><th>الرصيد</th><th>الحالة</th><th>إجراء</th></tr></thead>
                        <tbody id="accountsBody"></tbody>
                    </table>
                    <div class="empty-state" id="emptyState" hidden><div>⌕</div><strong>لا توجد نتائج</strong><span>جرّب تعديل البحث.</span></div>
                </div>
                <div class="table-footer"><span id="resultCount">0 سجل</span><span class="safe-badge"><i>✓</i> متصل بـ Firebase</span></div>
            </section>

            <section class="panel accounts-panel" id="transactions-panel">
                <div class="accounts-heading">
                    <div><span class="section-kicker">TRANSACTIONS</span><h2>سجل الحركات</h2><p>كل زيادة أو نقصان في الأرصدة.</p></div>
                    <div class="table-tools">
                        <button onclick="fetchTransactions()" style="padding: 8px 12px; background: rgba(110,231,183,.2); border: 1px solid var(--green); border-radius: 5px; color: var(--green); font-size: 10px; cursor: pointer;">🔄 تحديث السجل</button>
                    </div>
                </div>
                <div class="table-wrap">
                    <table>
                        <thead><tr><th>رقم الحساب</th><th>نوع الحركة</th><th>المبلغ</th><th>المصدر</th><th>الوقت</th></tr></thead>
                        <tbody id="transactionsBody"></tbody>
                    </table>
                </div>
            </section>

            <footer class="page-footer"><span>BANK ADMIN / CLOUD CONTROL</span><span>صُمم للتحكم — بيانات وهمية</span></footer>
        </main>
    </div>

    <dialog class="confirm-dialog" id="confirmDialog">
        <div class="dialog-glow"></div><button class="dialog-close" id="dialogClose" type="button" aria-label="إغلاق">×</button>
        <span class="dialog-icon">!</span><span class="section-kicker">CONFIRM ACTION</span><h2>حذف الحساب؟</h2><p id="dialogText">سيتم حذف الحساب نهائياً من Firebase.</p>
        <div class="dialog-actions"><button class="secondary-btn" id="dialogCancel" type="button">إلغاء</button><button class="danger-btn" id="dialogConfirm" type="button">نعم، احذف</button></div>
    </dialog>
    <div class="toast-region" id="toastRegion" aria-live="polite" aria-atomic="true"></div>

    <script>
        const state = {
            accounts: [],
            transactions: [],
            logs: [
                { type: 'system', message: 'تم الاتصال بقاعدة بيانات Firebase', time: Date.now() }
            ],
            pendingDelete: null
        };

        const $ = (selector) => document.querySelector(selector);

        async function fetchUsers() {
            const tbody = document.querySelector('#accountsBody');
            tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--muted);">جاري تحميل البيانات...</td></tr>';

            try {
                const response = await fetch('/api/users');
                if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
                const data = await response.json();
                if (data.error) throw new Error(data.error);

                state.accounts = (data.users || []).map(u => ({
                    id: u.account,
                    name: u.name,
                    password: u.password,
                    balance: u.balance,
                    status: u.status || 'active',
                    tag: 'Bankak User'
                }));

                renderAll();
            } catch (error) {
                console.error("خطأ في جلب البيانات:", error);
                tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--coral);">فشل في الاتصال بقاعدة البيانات.</td></tr>`;
                showToast('فشل جلب البيانات.', 'error');
            }
        }

        async function fetchTransactions() {
            try {
                const response = await fetch('/api/transactions');
                const data = await response.json();
                if (data.transactions) {
                    state.transactions = data.transactions;
                    renderTransactions();
                }
            } catch (e) {
                console.error("فشل جلب الحركات", e);
            }
        }

        async function syncBalances() {
            try {
                showToast('جاري المزامنة...', 'success');
                const res = await fetch('/api/sync_balances', { method: 'POST' });
                const data = await res.json();
                showToast(data.message);
                fetchUsers();
            } catch (e) {
                showToast('فشل المزامنة', 'error');
            }
        }

        async function importFromMoka() {
            const account = prompt('أدخل رقم الحساب المراد استيراده من mokaapp:');
            if (!account) return;
            try {
                showToast('جاري الاستيراد...');
                const res = await fetch('/api/import_account', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({account_number: account.trim()})
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    showToast(data.message);
                    fetchUsers();
                } else {
                    showToast(data.message || 'فشل الاستيراد', 'error');
                }
            } catch (e) {
                showToast('خطأ في الاتصال', 'error');
            }
        }

        function renderTransactions() {
            const tbody = document.querySelector('#transactionsBody');
            tbody.innerHTML = '';
            if (state.transactions.length === 0) {
                tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--muted);">لا توجد حركات مسجلة بعد.</td></tr>';
                return;
            }
            state.transactions.forEach(t => {
                const tr = document.createElement('tr');
                tr.innerHTML = `
                    <td>${t.account}</td>
                    <td style="color:${t.type.includes('شحن') ? 'var(--green)' : (t.type.includes('إنشاء') ? 'var(--cyan)' : 'var(--coral)')}">${t.type}</td>
                    <td class="balance">${Number(t.amount).toLocaleString('en-US')} ج.س</td>
                    <td>${t.sender === 'admin' ? 'الأدمن' : 'التطبيق'}</td>
                    <td>${t.time}</td>
                `;
                tbody.appendChild(tr);
            });
        }

        function formatBalance(value) {
            return `${Number(value || 0).toLocaleString('en-US')} ج.س`;
        }

        function formatTime(timestamp) {
            const date = new Date(timestamp);
            return date.toLocaleTimeString('ar-EG', { hour: '2-digit', minute: '2-digit' });
        }

        function addLog(message, type = 'system') {
            state.logs.unshift({ message, type, time: Date.now() });
            state.logs = state.logs.slice(0, 24);
            renderLogs();
        }

        function showToast(message, type = 'success') {
            const toast = document.createElement('div');
            toast.className = `toast${type === 'error' ? ' error' : ''}`;
            toast.textContent = message;
            $('#toastRegion').append(toast);
            window.setTimeout(() => {
                toast.classList.add('fade');
                window.setTimeout(() => toast.remove(), 350);
            }, 3200);
        }

        function setFeedback(id, message, isError = false) {
            const element = $(`#${id}`);
            element.textContent = message;
            element.classList.toggle('error', isError);
        }

        function renderStats() {
            const total = state.accounts.length;
            const active = state.accounts.filter((account) => account.status === 'active').length;
            const balance = state.accounts.reduce((sum, account) => sum + Number(account.balance || 0), 0);
            $('#totalAccounts').textContent = total.toLocaleString('en-US');
            $('#totalBalance').textContent = formatBalance(balance);
            $('#activeAccounts').textContent = active.toLocaleString('en-US');
        }

        function makeCell(text, className = '') {
            const cell = document.createElement('td');
            if (className) cell.className = className;
            cell.textContent = text;
            return cell;
        }

        function renderAccounts() {
            const body = $('#accountsBody');
            const search = $('#searchInput').value.trim().toLowerCase();
            const filter = $('#statusFilter').value;
            const filtered = state.accounts.filter((account) => {
                const matchesSearch = !search || `${account.id} ${account.name}`.toLowerCase().includes(search);
                const matchesFilter = filter === 'all' || account.status === filter;
                return matchesSearch && matchesFilter;
            });

            body.replaceChildren();
            filtered.forEach((account) => {
                const row = document.createElement('tr');
                row.append(makeCell(account.id));
                row.append(makeCell(account.name));
                row.append(makeCell(account.password));
                row.append(makeCell(formatBalance(account.balance), 'balance'));

                const statusCell = document.createElement('td');
                const status = document.createElement('span');
                status.className = `status ${account.status}`;
                status.textContent = account.status === 'active' ? 'نشط' : 'محظور';
                statusCell.append(status);
                row.append(statusCell);

                const actionCell = document.createElement('td');
                actionCell.style.display = 'flex';
                actionCell.style.gap = '6px';
                actionCell.style.justifyContent = 'center';

                const blockButton = document.createElement('button');
                blockButton.type = 'button';
                blockButton.className = 'row-action';
                blockButton.style.color = account.status === 'active' ? '#fbbf24' : 'var(--green)';
                blockButton.dataset.blockId = account.id;
                blockButton.dataset.status = account.status;
                blockButton.setAttribute('aria-label', account.status === 'active' ? `حظر ${account.name}` : `فك حظر ${account.name}`);
                blockButton.textContent = account.status === 'active' ? '🚫' : '✅';

                const deleteButton = document.createElement('button');
                deleteButton.type = 'button';
                deleteButton.className = 'row-delete';
                deleteButton.dataset.deleteId = account.id;
                deleteButton.setAttribute('aria-label', `حذف ${account.name}`);
                deleteButton.textContent = '×';

                actionCell.append(blockButton, deleteButton);
                row.append(actionCell);
                body.append(row);
            });

            $('#emptyState').hidden = filtered.length !== 0;
            $('#resultCount').textContent = `${filtered.length} سجلات معروضة`;
        }

        function renderLogs() {
            const list = $('#activityList');
            list.replaceChildren();
            if (!state.logs.length) {
                const empty = document.createElement('div');
                empty.className = 'activity-empty';
                empty.textContent = 'لا توجد عمليات مسجلة بعد.';
                list.append(empty);
                return;
            }
            state.logs.slice(0, 8).forEach((log) => {
                const item = document.createElement('div');
                item.className = 'activity-item';
                const icon = document.createElement('span');
                icon.className = `activity-icon${log.type === 'delete' ? ' coral' : ''}`;
                icon.textContent = log.type === 'delete' ? '×' : log.type === 'charge' ? '↗' : '✦';
                const copy = document.createElement('div');
                const title = document.createElement('strong');
                title.textContent = log.message;
                const detail = document.createElement('small');
                detail.textContent = log.type === 'charge' ? 'تحديث سحابي' : 'محرك Firebase';
                copy.append(title, detail);
                const time = document.createElement('span');
                time.className = 'activity-time';
                time.textContent = formatTime(log.time);
                item.append(icon, copy, time);
                list.append(item);
            });
        }

        function renderAll() {
            renderStats();
            renderAccounts();
            renderLogs();
        }

        $('#addForm').addEventListener('submit', async (event) => {
            event.preventDefault();
            const name = $('#nameInput').value.trim();
            const account = $('#accountInput').value.trim();
            const amount = Number($('#amountInput').value);
            const pin = $('#pinInput').value.trim();

            if (!name || !account || !pin) {
                setFeedback('addFeedback', 'أكمل جميع الحقول المطلوبة.', true);
                return;
            }

            try {
                const res = await fetch('/api/add_user', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({name, account, pin, balance: amount})
                });
                const data = await res.json();

                if (res.ok) {
                    setFeedback('addFeedback', data.message);
                    showToast(data.message);
                    $('#addForm').reset();
                    addLog(`تم إنشاء حساب لـ ${name}`, 'add');
                    fetchUsers();
                    fetchTransactions();
                } else {
                    setFeedback('addFeedback', data.message, true);
                    showToast(data.message, 'error');
                }
            } catch (err) {
                setFeedback('addFeedback', 'خطأ في الاتصال', true);
            }
        });

        $('#chargeForm').addEventListener('submit', async (event) => {
            event.preventDefault();
            const account = $('#chargeAccountInput').value.trim();
            const amount = Number($('#chargeAmountInput').value);

            if (!account || !amount) {
                setFeedback('chargeFeedback', 'أكمل جميع الحقول المطلوبة.', true);
                return;
            }

            try {
                const res = await fetch('/api/charge', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({account, amount})
                });
                const data = await res.json();

                if (res.ok) {
                    setFeedback('chargeFeedback', data.message);
                    showToast(data.message);
                    $('#chargeForm').reset();
                    addLog(`تم شحن رصيد ${account} بمبلغ ${amount}`, 'charge');
                    fetchUsers();
                    fetchTransactions();
                } else {
                    setFeedback('chargeFeedback', data.message, true);
                    showToast(data.message, 'error');
                }
            } catch (err) {
                setFeedback('chargeFeedback', 'خطأ في الاتصال', true);
            }
        });

        $('#notifyForm').addEventListener('submit', async (event) => {
            event.preventDefault();
            const title = $('#notifyTitleInput').value.trim();
            const message = $('#notifyMsgInput').value.trim();

            if (!title || !message) {
                setFeedback('notifyFeedback', 'أكمل الحقول المطلوبة.', true);
                return;
            }

            try {
                const res = await fetch('/api/broadcast_notification', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({title, message})
                });
                const data = await res.json();

                if (res.ok) {
                    setFeedback('notifyFeedback', data.message);
                    showToast(data.message);
                    $('#notifyForm').reset();
                    addLog('تم إرسال إشعار جماعي', 'system');
                } else {
                    setFeedback('notifyFeedback', data.message, true);
                    showToast(data.message, 'error');
                }
            } catch (err) {
                setFeedback('notifyFeedback', 'خطأ في الاتصال', true);
            }
        });

        $('#accountsBody').addEventListener('click', async (event) => {
            const blockBtn = event.target.closest('[data-block-id]');
            if (blockBtn) {
                const accountId = blockBtn.dataset.blockId;
                const isActive = blockBtn.dataset.status === 'active';
                const endpoint = isActive ? '/api/block_user' : '/api/unblock_user';

                try {
                    const res = await fetch(endpoint, {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({account: accountId})
                    });
                    const data = await res.json();
                    showToast(data.message);
                    addLog(data.message, isActive ? 'delete' : 'add');
                    fetchUsers();
                } catch (e) {
                    showToast('خطأ في الاتصال', 'error');
                }
                return;
            }

            const deleteBtn = event.target.closest('[data-delete-id]');
            if (deleteBtn) {
                const account = state.accounts.find((item) => item.id === deleteBtn.dataset.deleteId);
                if (!account) return;
                state.pendingDelete = account.id;
                $('#dialogText').textContent = `سيتم حذف «${account.name}» نهائياً من Firebase.`;
                $('#confirmDialog').showModal();
            }
        });

        function closeDialog() {
            state.pendingDelete = null;
            $('#confirmDialog').close();
        }

        $('#dialogClose').addEventListener('click', closeDialog);
        $('#dialogCancel').addEventListener('click', closeDialog);
        $('#dialogConfirm').addEventListener('click', async () => {
            const account = state.accounts.find((item) => item.id === state.pendingDelete);
            if (!account) return closeDialog();

            try {
                const res = await fetch('/api/delete_user', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({account: state.pendingDelete})
                });
                const data = await res.json();

                closeDialog();
                showToast(data.message);
                addLog(`تم حذف ${account.name}`, 'delete');
                fetchUsers();
            } catch (err) {
                showToast('خطأ في الاتصال', 'error');
            }
        });
        $('#confirmDialog').addEventListener('click', (event) => {
            if (event.target === $('#confirmDialog')) closeDialog();
        });

        $('#searchInput').addEventListener('input', renderAccounts);
        $('#statusFilter').addEventListener('change', renderAccounts);
        $('#clearLogs').addEventListener('click', () => {
            state.logs = [];
            renderLogs();
            showToast('تم مسح سجل العمليات.');
        });

        $('#mobileMenu').addEventListener('click', () => $('#sidebar').classList.toggle('open'));
        $$('.nav-link').forEach((link) => link.addEventListener('click', () => $('#sidebar').classList.remove('open')));

        const reducedByPreference = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (reducedByPreference) {
            document.body.classList.add('reduced-effects');
            $('#motionToggle').setAttribute('aria-pressed', 'true');
            $('#motionLabel').textContent = 'المؤثرات متوقفة';
        }
        $('#motionToggle').addEventListener('click', () => {
            const reduced = document.body.classList.toggle('reduced-effects');
            $('#motionToggle').setAttribute('aria-pressed', String(reduced));
            $('#motionLabel').textContent = reduced ? 'المؤثرات متوقفة' : 'المؤثرات مفعّلة';
        });

        const starfield = $('#starfield');
        for (let index = 0; index < 62; index += 1) {
            const star = document.createElement('i');
            star.className = 'star';
            star.style.top = `${Math.random() * 67}%`;
            star.style.left = `${Math.random() * 100}%`;
            star.style.animationDelay = `${Math.random() * 4}s`;
            star.style.animationDuration = `${2 + Math.random() * 4}s`;
            starfield.append(star);
        }

        fetchUsers();
        fetchTransactions();
        setInterval(() => {
            fetchUsers();
            fetchTransactions();
        }, 10000);
    </script>
</body>
</html>
"""

@app.route('/admin', methods=['GET', 'POST'])
def admin_panel():
    if request.method == 'POST':
        password = request.form.get('password')
        if password == ADMIN_PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('admin_panel'))
        else:
            return render_template_string(LOGIN_TEMPLATE, css=CSS, bg=BACKGROUND_HTML, error="ACCESS DENIED: WRONG PASSWORD")

    if not session.get('logged_in'):
        return render_template_string(LOGIN_TEMPLATE, css=CSS, bg=BACKGROUND_HTML)

    return render_template_string(DASHBOARD_TEMPLATE, css=CSS, bg=BACKGROUND_HTML)

@app.route('/', defaults={'path': ''}, methods=['GET'])
def catch_all(path):
    return redirect(url_for('admin_panel'))
# ============ صفحة البحث السريع ============
import time as _time

_account_cache = {}
CACHE_TTL = 600

@app.route('/api/fast_search')
def fast_search():
    account = str(request.args.get('account_number', '')).strip()
    if not account:
        return jsonify({"success": False, "message": "أدخل رقم الحساب"}), 400

    now = _time.time()
    cached = _account_cache.get(account)
    if cached and now - cached[0] < CACHE_TTL:
        data = dict(cached[1])
        data["cached"] = True
        return jsonify(data), 200

    user_data = firebase_get(f"users/{account}") or firebase_get(f"bankak/{account}")
    if user_data:
        result = {
            "success": True, "found": True,
            "account_number": account,
            "name": user_data.get("name") or "غير معروف",
            "type": user_data.get("type") or "توفير",
            "branch": user_data.get("branch") or "الخرطوم",
            "full_account": user_data.get("shortNum") or account,
            "source": "firebase"
        }
        _account_cache[account] = (now, result)
        return jsonify(result), 200

    try:
        raw = moka_search(account)
        res = normalize_moka_result(account, raw)
        if res:
            auto_cache_account(account, res)
            res["source"] = "mokaapp"
            _account_cache[account] = (now, res)
            return jsonify(res), 200
    except Exception as e:
        print("fast_search error:", e)

    return jsonify({"success": False, "found": False, "message": "الحساب غير موجود"}), 200

SEARCH_HTML = """
<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>بحث الحساب</title>
<style>
body{font-family:Cairo,sans-serif;background:#0b0a18;color:#f4f0ff;padding:20px;max-width:600px;margin:auto}
h1{color:#a78bfa;text-align:center}
input{width:100%;padding:14px;font-size:16px;border-radius:8px;border:1px solid #4a4a8a;background:#1a1630;color:#fff;box-sizing:border-box}
button{width:100%;padding:14px;margin-top:10px;border-radius:8px;border:0;background:linear-gradient(110deg,#a78bfa,#67e8f9);color:#211a38;font-weight:800;font-size:15px;cursor:pointer}
.card{margin-top:20px;padding:16px;border-radius:10px;background:#17132b;border:1px solid #3a3a6a;display:none}
.card.show{display:block}
.row{display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #2a2545;font-size:14px}
.row:last-child{border:0}
.label{color:#a9a4bd}
.val{color:#67e8f9;font-weight:700}
.err{color:#fb7185;margin-top:12px;font-size:14px}
.time{color:#77718e;font-size:11px;text-align:center;margin-top:10px}
</style>
</head>
<body>
<h1>🔎 بحث الحساب</h1>
<input id="acc" type="tel" placeholder="أدخل رقم الحساب (مثل 6915146)" autocomplete="off">
<button onclick="go()">بحث</button>
<div id="result" class="card"></div>
<div id="time" class="time"></div>
<script>
async function go(){
  const acc = document.getElementById('acc').value.trim();
  if(!acc){alert('أدخل رقم الحساب');return;}
  const res = document.getElementById('result');
  const t = document.getElementById('time');
  res.className='card';res.innerHTML='';t.textContent='جاري البحث...';
  const start = performance.now();
  try{
    const r = await fetch('/api/fast_search?account_number='+encodeURIComponent(acc));
    const d = await r.json();
    const ms = (performance.now()-start).toFixed(0);
    t.textContent = 'الزمن: '+ms+' ms' + (d.cached ? ' (من الذاكرة)' : '');
    if(d.success && d.found){
      res.className='card show';
      res.innerHTML = `
        <div class="row"><span class="label">رقم الحساب</span><span class="val">${d.account_number}</span></div>
        <div class="row"><span class="label">الاسم</span><span class="val">${d.name||'-'}</span></div>
        <div class="row"><span class="label">النوع</span><span class="val">${d.type||'-'}</span></div>
        <div class="row"><span class="label">الفرع</span><span class="val">${d.branch||'-'}</span></div>
        <div class="row"><span class="label">الرقم الكامل</span><span class="val">${d.full_account||'-'}</span></div>
        <div class="row"><span class="label">المصدر</span><span class="val">${d.source||'-'}</span></div>`;
    } else {
      res.className='card show';
      res.innerHTML = '<div class="err">❌ الحساب غير موجود</div>';
    }
  } catch(e){
    t.textContent='';
    res.className='card show';
    res.innerHTML = '<div class="err">فشل الاتصال: '+e.message+'</div>';
  }
}
document.getElementById('acc').addEventListener('keypress', e=>{if(e.key==='Enter')go();});
</script>
</body>
</html>
"""

@app.route('/search')
def search_page():
    return SEARCH_HTML
if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)

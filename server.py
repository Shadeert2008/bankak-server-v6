import os
import requests
import random
from flask import Flask, request, jsonify, render_template_string, session, redirect, url_for

app = Flask(__name__)
app.secret_key = "super_secret_admin_key_1337_shadow"

# --- إعدادات Firebase (بدون مفتاح خدمة) ---
API_KEY = "AIzaSyCaKDbVZ8O7CQ8rWAqPhWBt0lu_aicHB9U"
DATABASE_URL = "https://bok-admin-21318-default-rtdb.firebaseio.com"

# ==========================================
# 1. دوال Firebase REST API
# ==========================================

def db_url(path):
    return f"{DATABASE_URL}/{path}.json"

def create_user_rest(account, password, name, balance):
    """إنشاء مستخدم باستخدام Firebase REST API"""
    email = f"{account}@bankak.app"
    
    # 1. محاولة إنشاء المستخدم في Firebase Auth
    signup_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={API_KEY}"
    payload = {"email": email, "password": password, "returnSecureToken": True}
    
    try:
        response = requests.post(signup_url, json=payload, timeout=10)
        if response.status_code == 200:
            firebase_uid = response.json().get("localId")
        else:
            # المستخدم موجود مسبقاً، حاول تسجيل الدخول
            signin_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={API_KEY}"
            signin_response = requests.post(signin_url, json=payload, timeout=10)
            if signin_response.status_code != 200:
                error_msg = signin_response.json().get('error', {}).get('message', 'خطأ غير معروف')
                raise Exception(f"Authentication failed: {error_msg}")
            firebase_uid = signin_response.json().get("localId")
    except requests.exceptions.RequestException as e:
        raise Exception(f"Network error: {str(e)}")
    
    # 2. توليد رقم الحساب الطويل والآيبان (16 رقم)
    # البداية 4 أرقام عشوائية + رقم الحساب (7 أرقام) + النهاية 10001 (5 أرقام) = 16 رقم
    random_prefix = str(random.randint(1000, 9999))
    fixed_suffix = "10001"
    
    long_account_num = f"{random_prefix}{account}{fixed_suffix}" # مثال: 1163028145310001
    iban_num = f"SD6504{account}{fixed_suffix}"                  # مثال: SD6504028145310001
    
    # الحقل shortNum يحتوي على سطرين: الحساب ثم الآيبان
    short_num_field = f"{long_account_num}\nIBAN - {iban_num}"
    
    # 3. كتابة البيانات في Realtime Database في المسارين بكل الحقول المحتملة
    data = {
        # --- حقول الاسم ---
        "name": name,
        "username": name,
        "full_name": name,
        "account_name": name,
        "owner_name": name,
        "holder_name": name,
        "customer_name": name,
        "display_name": name,
        "user_name": name,
        "name_en": name,             # الحقل الذي يبحث عنه التطبيق للاسم في الشاشة الرئيسية
        "name_ar": name,
        "full_name_en": name,
        "full_name_ar": name,
        
        # --- الحقول الأساسية ---
        "balance": float(balance),
        "password": password,
        "firebaseUid": firebase_uid,
        
        # --- حقول الحساب (رقم الحساب الطويل والآيبان) ---
        "shortNum": short_num_field,    # التطبيق يضع هذا في خانة "الحساب" (سيظهر بسطرين)
        "full_account": long_account_num,
        "account_number": long_account_num,
        "full_account_number": long_account_num,
        "cif": long_account_num,
        "cif_number": long_account_num,
        "account": long_account_num,
        "account_no": long_account_num,
        "full_account_no": long_account_num,
        "iban": iban_num,               # الآيبان
        "account_id": long_account_num,
        
        # --- حقول الحظر (لتعطيل رسالة الحظر) ---
        "status": "active",
        "active": True,
        "is_active": True,
        "isActive": True,
        "blocked": False,
        "is_blocked": False,
        "isBlocked": False,
        "banned": False,
        "is_banned": False,
        "isBanned": False,
        "state": "active",
        "account_status": "active",
        
        # --- حقول النوع والفرع ---
        "type": "توفير",
        "account_type": "توفير",
        "accountType": "توفير",
        "acc_type": "توفير",
        "branch": "الخرطوم",
        "account_branch": "الخرطوم",
        "branch_name": "الخرطوم",
        "acc_branch": "الخرطوم"
    }
    
    # حفظ في مسار users (لعمليات التحويل)
    requests.put(db_url(f"users/{account}"), json=data, timeout=10)
        
    # حفظ في مسار bankak (لتسجيل الدخول)
    requests.put(db_url(f"bankak/{account}"), json=data, timeout=10)
    
    return firebase_uid

# ==========================================
# 2. واجهات لوحة التحكم (API)
# ==========================================

@app.route('/api/users', methods=['GET'])
def get_users():
    try:
        response = requests.get(db_url("users"), timeout=10)
        if response.status_code != 200:
            raise Exception(f"Failed to fetch users: {response.status_code}")
        
        users = response.json() or {}
        user_list = []
        for account, details in users.items():
            if isinstance(details, dict):
                user_list.append({
                    "account": account,
                    "name": details.get('name', details.get('name_en', 'غير معروف')),
                    "balance": details.get('balance', 0),
                    "password": details.get('password', ''),
                    "status": details.get('status', 'active')
                })
        user_list.sort(key=lambda x: x['name'])
        return jsonify({"users": user_list})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/add_user', methods=['POST'])
def add_user():
    try:
        data = request.json
        account = data.get('account')
        name = data.get('name')
        pin = data.get('pin')
        balance = float(data.get('balance', 0))
        
        create_user_rest(account, pin, name, balance)
        return jsonify({"message": f"✅ تم إنشاء الحساب {account} بنجاح"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/charge', methods=['POST'])
def charge():
    try:
        data = request.json
        account = data.get('account')
        amount = float(data.get('amount', 0))
        
        # جلب الرصيد الحالي
        bal_response = requests.get(db_url(f"users/{account}/balance"), timeout=10)
        current = bal_response.json() if bal_response.status_code == 200 else 0
        if current is None:
            current = 0
        
        new_balance = float(current) + amount
        
        # تحديث الرصيد في المسارين
        requests.put(db_url(f"users/{account}/balance"), json=new_balance, timeout=10)
        requests.put(db_url(f"bankak/{account}/balance"), json=new_balance, timeout=10)
        
        return jsonify({"message": f"✅ تم شحن {amount} للحساب {account}. الرصيد الجديد: {new_balance}"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

@app.route('/api/delete_user', methods=['POST'])
def delete_user():
    try:
        data = request.json
        account = data.get('account')
        
        requests.delete(db_url(f"users/{account}"), timeout=10)
        requests.delete(db_url(f"bankak/{account}"), timeout=10)
            
        return jsonify({"message": f"🗑️ تم حذف الحساب {account}"})
    except Exception as e:
        return jsonify({"message": f"❌ خطأ: {str(e)}"}), 500

# ==========================================
# 3. واجهة لوحة التحكم (Frontend)
# ==========================================

LOGIN_TEMPLATE = """
<!DOCTYPE html>
<html dir="rtl">
<head>
    <title>ACCESS DENIED</title>
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Share+Tech+Mono&family=Orbitron:wght@700&display=swap');
        #bg-video { position: fixed; right: 0; bottom: 0; min-width: 100%; min-height: 100%; z-index: -2; object-fit: cover; opacity: 0.45; }
        body { background: #050505; color: #ff003c; font-family: 'Share Tech Mono', monospace; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; overflow: hidden; }
        body::before { content: ""; position: absolute; top: 0; left: 0; width: 100%; height: 100%; background-image: linear-gradient(0deg, transparent 24%, rgba(0, 255, 65, .05) 25%, rgba(0, 255, 65, .05) 26%, transparent 27%, transparent 74%, rgba(0, 255, 65, .05) 75%, rgba(0, 255, 65, .05) 76%, transparent 77%, transparent); background-size: 50px 50px; animation: matrix 10s linear infinite; z-index: -1; }
        @keyframes matrix { 0% { background-position: 0 0; } 100% { background-position: 0 500px; } }
        .login-box { background: rgba(10, 10, 10, 0.85); border: 2px solid #ff003c; padding: 40px; border-radius: 10px; box-shadow: 0 0 30px rgba(255, 0, 60, 0.5), inset 0 0 20px rgba(255, 0, 60, 0.2); text-align: center; position: relative; z-index: 10; backdrop-filter: blur(5px); }
        h2 { font-family: 'Orbitron', sans-serif; color: #00e5ff; text-shadow: 0 0 10px #00e5ff; letter-spacing: 3px; }
        input { background: rgba(0,0,0,0.8); border: 1px solid #00e5ff; color: #00e5ff; padding: 12px; margin: 15px 0; width: 100%; box-sizing: border-box; font-family: 'Share Tech Mono', monospace; text-align: center; outline: none; transition: 0.3s; }
        input:focus { box-shadow: 0 0 15px #00e5ff; border-color: #ff003c; }
        button { background: #ff003c; color: #000; border: none; padding: 12px; width: 100%; cursor: pointer; font-family: 'Orbitron', sans-serif; font-weight: bold; letter-spacing: 2px; transition: 0.3s; }
        button:hover { background: #00e5ff; box-shadow: 0 0 20px #00e5ff; }
        .error { color: #ff003c; margin-top: 15px; font-weight: bold; }
    </style>
</head>
<body>
    <img src="https://i.pinimg.com/736x/3d/a8/11/3da811c93acfc0804b89a8b1b3732a6a.jpg" id="bg-video">
    <div class="login-box">
        <h2>SYSTEM LOCKED</h2>
        <form method="POST">
            <input type="password" name="password" placeholder="ENTER ADMIN PASSWORD" required>
            <button type="submit">UNLOCK ACCESS</button>
        </form>
        {% if error %}<div class="error">{{ error }}</div>{% endif %}
    </div>
</body>
</html>
"""

DASHBOARD_TEMPLATE = """
<!DOCTYPE html><html dir="rtl"><head><title>ROOT ACCESS</title>
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Share+Tech+Mono&family=Orbitron:wght@500;700&display=swap');
        :root { --main-color: #ff003c; --accent-color: #00e5ff; --bg-color: #050505; --panel-bg: rgba(10, 10, 15, 0.8); }
        #bg-video { position: fixed; right: 0; bottom: 0; min-width: 100%; min-height: 100%; z-index: -2; object-fit: cover; opacity: 0.45; }
        body { font-family: 'Share Tech Mono', monospace; background-color: var(--bg-color); color: var(--main-color); margin: 0; padding: 20px; }
        body::before { content: ""; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background-image: linear-gradient(0deg, transparent 24%, rgba(0, 255, 65, .05) 25%, rgba(0, 255, 65, .05) 26%, transparent 27%, transparent 74%, rgba(0, 255, 65, .05) 75%, rgba(0, 255, 65, .05) 76%, transparent 77%, transparent); background-size: 50px 50px; animation: matrix 10s linear infinite; z-index: -1; }
        @keyframes matrix { 0% { background-position: 0 0; } 100% { background-position: 0 500px; } }
        h1 { text-align: center; font-family: 'Orbitron', sans-serif; font-size: 2.5em; color: var(--accent-color); text-shadow: 0 0 10px var(--accent-color), 0 0 20px var(--accent-color), 0 0 40px var(--main-color); letter-spacing: 3px; margin-bottom: 30px; animation: flicker 3s infinite alternate; position: relative; z-index: 10; }
        @keyframes flicker { 0%, 18%, 22%, 25%, 53%, 57%, 100% { text-shadow: 0 0 10px var(--accent-color), 0 0 20px var(--accent-color), 0 0 40px var(--main-color); } 20%, 24%, 55% { text-shadow: none; } }
        .panel { background: var(--panel-bg); border: 1px solid var(--accent-color); box-shadow: 0 0 15px rgba(0, 229, 255, 0.3), inset 0 0 15px rgba(0, 229, 255, 0.1); padding: 20px; margin-bottom: 20px; border-radius: 8px; position: relative; overflow: hidden; z-index: 10; backdrop-filter: blur(4px); }
        .panel::before { content: ''; position: absolute; top: 0; left: 0; width: 100%; height: 2px; background: linear-gradient(90deg, transparent, var(--main-color), transparent); animation: scanline 3s linear infinite; }
        @keyframes scanline { 0% { transform: translateX(-100%); } 100% { transform: translateX(100%); } }
        .panel h3 { margin-top: 0; color: var(--main-color); font-family: 'Orbitron', sans-serif; border-bottom: 1px solid var(--main-color); padding-bottom: 10px; }
        input { width: 100%; background: rgba(0, 0, 0, 0.8); border: 1px solid var(--accent-color); color: var(--accent-color); padding: 12px; margin-bottom: 15px; outline: none; font-family: 'Share Tech Mono', monospace; box-sizing: border-box; transition: 0.3s; }
        input:focus { box-shadow: 0 0 10px var(--accent-color); border-color: var(--main-color); }
        button { width: 100%; background: transparent; color: var(--main-color); border: 1px solid var(--main-color); padding: 12px; cursor: pointer; font-family: 'Orbitron', sans-serif; font-size: 16px; font-weight: bold; text-transform: uppercase; transition: all 0.3s; box-shadow: 0 0 10px rgba(255, 0, 60, 0.2); }
        button:hover { background: var(--main-color); color: #000; box-shadow: 0 0 20px var(--main-color); }
        table { width: 100%; border-collapse: collapse; margin-top: 10px; background: rgba(0,0,0,0.7); }
        th, td { border: 1px solid var(--accent-color); padding: 10px; text-align: center; }
        th { background: rgba(0, 229, 255, 0.2); color: var(--accent-color); }
        .log { height: 100px; overflow-y: auto; border: 1px solid var(--accent-color); padding: 10px; margin-top: 20px; font-size: 14px; background: #000; color: #00ff41; position: relative; z-index: 10; }
        .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; position: relative; z-index: 10; }
        @media (max-width: 768px) { .grid { grid-template-columns: 1fr; } }
        .delete-btn { border-color: var(--main-color); color: var(--main-color); box-shadow: none; padding: 5px 10px; font-size: 12px; }
    </style></head><body>
    <img src="https://i.pinimg.com/736x/3d/a8/11/3da811c93acfc0804b89a8b1b3732a6a.jpg" id="bg-video">
        <h1>ADMIN CONTROL PANEL</h1>
        <div class="grid">
            <div class="panel">
                <h3>إنشاء حساب جديد</h3>
                <input id="name" placeholder="اسم الضحية (بالانجليزي)">
                <input id="account" placeholder="رقم الحساب القصير (7 أرقام)">
                <input id="pin" placeholder="كلمة المرور">
                <input id="amount" type="number" placeholder="الرصيد الابتدائي">
                <button onclick="addUser()">تنفيذ الأمر</button>
            </div>
            <div class="panel">
                <h3>شحن رصيد</h3>
                <input id="c_account" placeholder="رقم الحساب المستهدف">
                <input id="c_amount" type="number" placeholder="المبلغ">
                <button onclick="charge()">حقن الرصيد</button>
            </div>
        </div>
        <div class="panel">
            <h3>قاعدة بيانات الضحايا (Firebase)</h3>
            <div style="display: flex; gap: 10px; margin-bottom: 10px;">
                <button onclick="loadUsers()" style="width: 100%;">تحديث القائمة</button>
            </div>
            <table id="usersTable">
                <thead><tr><th>رقم الحساب</th><th>الاسم</th><th>كلمة المرور</th><th>الرصيد</th><th>إجراء</th></tr></thead>
                <tbody></tbody>
            </table>
        </div>
        <div class="log" id="log">> System initialized... connected to Firebase REST API...</div>
        <script>
            function log(m){document.getElementById('log').innerHTML += '<br>> '+m; document.getElementById('log').scrollTop = document.getElementById('log').scrollHeight;}
            
            function addUser(){
                fetch('/api/add_user',{
                    method:'POST',
                    headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({
                        name:document.getElementById('name').value,
                        account:document.getElementById('account').value,
                        pin:document.getElementById('pin').value,
                        balance:document.getElementById('amount').value
                    })
                }).then(r=>r.json()).then(d=>{log(d.message); loadUsers();});
            }
            
            function charge(){
                fetch('/api/charge',{
                    method:'POST',
                    headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({
                        account:document.getElementById('c_account').value,
                        amount:document.getElementById('c_amount').value
                    })
                }).then(r=>r.json()).then(d=>{log(d.message); loadUsers();});
            }
            
            function deleteUser(account) {
                if(confirm('هل أنت متأكد من حذف الحساب ' + account + '؟')) {
                    fetch('/api/delete_user',{
                        method:'POST',
                        headers:{'Content-Type':'application/json'},
                        body:JSON.stringify({account: account})
                    }).then(r=>r.json()).then(d=>{log(d.message); loadUsers();});
                }
            }
            
            function loadUsers() {
                fetch('/api/users').then(r=>r.json()).then(data=>{
                    const tbody = document.querySelector('#usersTable tbody'); tbody.innerHTML = '';
                    if (data.users) {
                        data.users.forEach(u => {
                            tbody.innerHTML += `<tr>
                                <td>${u.account}</td>
                                <td>${u.name}</td>
                                <td>${u.password}</td>
                                <td>${u.balance}</td>
                                <td><button class="delete-btn" onclick="deleteUser('${u.account}')">[X]</button></td>
                            </tr>`;
                        });
                    }
                    log("تم تحديث قائمة المستخدمين من Firebase.");
                });
            }
            loadUsers();
        </script>
    </body></html>
"""

@app.route('/admin', methods=['GET', 'POST'])
def admin_panel():
    if request.method == 'POST':
        password = request.form.get('password')
        if password == 'shadow@2008':
            session['logged_in'] = True
            return redirect(url_for('admin_panel'))
        else:
            return render_template_string(LOGIN_TEMPLATE, error="ACCESS DENIED: WRONG PASSWORD")

    if not session.get('logged_in'):
        return render_template_string(LOGIN_TEMPLATE)

    return render_template_string(DASHBOARD_TEMPLATE)

@app.route('/', defaults={'path': ''}, methods=['GET'])
def catch_all(path):
    return "Server is running. Go to /admin", 200

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)

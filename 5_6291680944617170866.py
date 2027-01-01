# -*- coding: utf-8 -*-
# Bot Hosting Bot v5.1 - Ultimate Admin Edition (Fully Fixed)
# Author: KD
# Install: pip install pyTelegramBotAPI

import os
import re
import sys
import json
import time
import uuid
import shutil
import zipfile
import threading
import subprocess
from pathlib import Path

import telebot
from telebot import types

# ============== CONFIG ==============
TOKEN = os.getenv("HOST_BOT_TOKEN", "9021826861:AAHSJyatvdBTKDnOVRoKUdQJBfDo7HUitDA").strip()
ADMIN_IDS = {8854690988}  # Apna Telegram ID yahan dalein

FREE_BOTS = 3
PREMIUM_BOTS = 30
FREE_FILE_MB = 20
PREMIUM_FILE_MB = 100
FREE_RUN_HOURS = 12
MAX_RESTARTS = 3
PREMIUM_RESTARTS = 20
MAX_ZIP_FILES = 500
MAX_UNPACKED_MB = 100
MAX_ENV_VARS = 20

ROOT = Path(__file__).resolve().parent
BOTS = ROOT / "hosted"
DB_FILE = ROOT / "hostbot_data.json"
LOG_LIMIT = 2 * 1024 * 1024
RESERVED_ENV = {"HOST_BOT_TOKEN", "BOT_TOKEN", "TOKEN", "PYTHONPATH", "PYTHONHOME"}

BOTS.mkdir(mode=0o700, parents=True, exist_ok=True)

if not TOKEN or TOKEN.startswith("YOUR_"):
    sys.exit("ERROR: HOST_BOT_TOKEN environment variable set karo.")

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")
lock = threading.RLock()
state = {}
processes = {}
restart_counts = {}
restart_after = {}
stopping = set()

# ============== DB FUNCTIONS ==============
def load_db():
    if not DB_FILE.exists():
        data = {}
    else:
        try:
            data = json.loads(DB_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict): raise ValueError("DB Error")
        except Exception:
            data = {}

    defaults = {
        "users": [], "approved": [], "banned": [], "bots": {},
        "premium": {}, "payments": {},
        "settings": {
            "maintenance": False,
            "upi_id": "8240637435@fam",
            "qr_file_id": None,
            "premium_plans": {"7": 49, "30": 149, "90": 349}
        }
    }
    for key, default in defaults.items():
        if key not in data or not isinstance(data[key], type(default)):
            data[key] = default.copy()
    return data

db = load_db()

def save_db():
    with lock:
        tmp = DB_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(db, indent=2), encoding="utf-8")
        os.replace(tmp, DB_FILE)

def admin(uid): return uid in ADMIN_IDS
def approved(uid): return admin(uid) or uid in db["approved"]
def banned(uid): return uid in db["banned"]

def premium(uid):
    if admin(uid): return True
    try: return float(db["premium"].get(str(uid), 0)) > time.time()
    except: return False

def bot_limit(uid): return PREMIUM_BOTS if premium(uid) else FREE_BOTS
def file_limit(uid): return (PREMIUM_FILE_MB if premium(uid) else FREE_FILE_MB) * 1024 * 1024
def my_bots(uid): return {k: v for k, v in db["bots"].items() if v.get("owner") == uid}

def bdir(bid):
    if not re.fullmatch(r"[a-f0-9]{16}", str(bid)): raise ValueError("Invalid ID")
    return BOTS / bid

def log_file(bid): return bdir(bid) / "run.log"
def esc(value): return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
def label(info): return str(info.get("label", "script"))[:64]

def running(bid):
    proc = processes.get(bid)
    return bool(proc and proc.poll() is None)

def send(uid, text, kb=None):
    try: bot.send_message(uid, text, reply_markup=kb)
    except: pass

# ============== UI KEYBOARDS ==============
def main_menu(uid):
    keyboard = types.ReplyKeyboardMarkup(resize_keyboard=True)
    keyboard.row("🚀 Deploy Bot", "📂 My Bots")
    keyboard.row("💎 Premium", "📊 Status")
    keyboard.row("ℹ️ Help")
    if admin(uid): keyboard.row("🛠 Admin Panel")
    return keyboard

def inline(*rows):
    keyboard = types.InlineKeyboardMarkup()
    for row in rows: keyboard.row(*row)
    return keyboard

def button(text, data): return types.InlineKeyboardButton(text, callback_data=data)

def bot_menu(bid):
    return inline(
        [button("▶️ Run", f"run:{bid}"), button("⏹ Stop", f"stop:{bid}")],
        [button("🔄 Restart", f"restart:{bid}"), button("📜 Logs", f"logs:{bid}")],
        [button("🧩 Set ENV", f"env:{bid}"), button("🗑 Delete", f"delete:{bid}")],
        [button("⬅️ Back", "list")],
    )

def get_info(bid, uid):
    info = db["bots"].get(bid)
    if not info: return None
    if info.get("owner") != uid and not admin(uid): return None
    return info

# ============== SYSTEM HELPERS ==============
def child_env(info):
    env = {
        "PATH": os.getenv("PATH", ""), "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1", "HOME": str(bdir(info["id"])),
    }
    for key, value in info.get("env", {}).items():
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) and key not in RESERVED_ENV:
            env[key] = str(value)
    if info.get("token"):
        env["BOT_TOKEN"] = info["token"]
        env["TOKEN"] = info["token"]
    return env

def main_file(info):
    root = bdir(info["id"]).resolve()
    path = (root / info["main"]).resolve()
    if not path.is_file(): raise FileNotFoundError("File missing")
    return path

def command_for(path):
    suffix = path.suffix.lower()
    if suffix == ".py": return [sys.executable, "-I", "-u", str(path)]
    if suffix == ".js": return ["node", str(path)]
    if suffix == ".php": return ["php", str(path)]
    raise ValueError("Unsupported")

def start_bot(bid):
    info = db["bots"].get(bid)
    if not info: return False, "Not found"
    if running(bid): return True, "Already running"
    try:
        path = main_file(info)
        command = command_for(path)
        log_path = log_file(bid)
        
        with log_path.open("ab") as handle:
            proc = subprocess.Popen(
                command, cwd=str(path.parent), stdin=subprocess.DEVNULL,
                stdout=handle, stderr=subprocess.STDOUT, env=child_env(info),
                start_new_session=True,
            )
        processes[bid] = proc
        info["running"] = True
        info["started_at"] = time.time()
        save_db()
        return True, "Started"
    except Exception as exc:
        return False, f"Error: {exc}"

def stop_bot(bid):
    stopping.add(bid)
    proc = processes.get(bid)
    if proc and proc.poll() is None:
        try: proc.terminate(); proc.wait(timeout=3)
        except: proc.kill()
    processes.pop(bid, None)
    if bid in db["bots"]:
        db["bots"][bid]["running"] = False
        save_db()
    stopping.discard(bid)

# ============== USER COMMANDS ==============
@bot.message_handler(commands=["start"])
def start_cmd(message):
    uid = message.from_user.id
    if uid not in db["users"]:
        db["users"].append(uid)
        save_db()
    
    if banned(uid): return bot.reply_to(message, "🚫 Banned")
    
    # Naya user directly approve nahi hoga, admin ko approve karna hoga
    if not approved(uid):
        return bot.send_message(
            message.chat.id, 
            f"🔒 <b>Approval Pending</b>\n\nAapka ID: <code>{uid}</code>\n\nAdmin ko bhejein taaki wo aapko approve kar dein."
        )
        
    bot.send_message(
        message.chat.id, 
        "🛡️ <b>Bot Hosting System</b>\n⚡ Powered by  @h4xcv", 
        reply_markup=main_menu(uid)
    )

@bot.message_handler(func=lambda m: m.text == "🚀 Deploy Bot")
def deploy(message):
    uid = message.from_user.id
    if not approved(uid): return
    if len(my_bots(uid)) >= bot_limit(uid): return bot.reply_to(message, f"❌ Bot limit reached ({bot_limit(uid)}).")
    state[uid] = {"step": "upload"}
    bot.send_message(message.chat.id, "📁 Python (.py), JS (.js), PHP (.php) ya ZIP file bhejo.")

@bot.message_handler(func=lambda m: m.text == "📂 My Bots")
def mybots(message):
    uid = message.from_user.id
    if not approved(uid): return
    entries = my_bots(uid)
    if not entries: return bot.send_message(message.chat.id, "📭 Aapne abhi koi bot deploy nahi kiya.")
    
    rows = []
    for b, i in entries.items():
        status_icon = "🟢" if running(b) else "🔴"
        rows.append([button(f"{status_icon} {label(i)}", "open:" + b)])
        
    bot.send_message(message.chat.id, f"📂 <b>Your Bots:</b> {len(entries)}/{bot_limit(uid)}", reply_markup=inline(*rows))

@bot.message_handler(func=lambda m: m.text == "📊 Status")
def status_cmd(message):
    uid = message.from_user.id
    if not approved(uid): return
    entries = my_bots(uid)
    run_count = sum(1 for b in entries if running(b))
    plan = "💎 Premium" if premium(uid) else "🆓 Free"
    bot.send_message(message.chat.id, f"📊 <b>Status</b>\n\nPlan: {plan}\nBots: {len(entries)}/{bot_limit(uid)}\nRunning: {run_count}")

@bot.message_handler(func=lambda m: m.text == "ℹ️ Help")
def help_cmd(message):
    bot.send_message(message.chat.id, "❓ <b>Help</b>\n\n1. Deploy Bot par click karein.\n2. Apni file bhejein.\n3. Run par click karein.")

# ============== PAYMENT SYSTEM ==============
@bot.message_handler(func=lambda m: m.text == "💎 Premium")
def premium_cmd(message):
    uid = message.from_user.id
    if not approved(uid): return
    
    plans = db["settings"]["premium_plans"]
    kb_buttons = []
    for days, price in plans.items():
        kb_buttons.append([button(f"{days} Days - ₹{price}", f"buypremium:{days}")])
        
    bot.send_message(message.chat.id, "💎 <b>Premium Plans</b>\n\nSelect plan to buy:", reply_markup=inline(*kb_buttons))

@bot.callback_query_handler(func=lambda c: c.data.startswith("buypremium:"))
def cb_buy(call):
    uid = call.from_user.id
    days = call.data.split(":")[1]
    price = db["settings"]["premium_plans"].get(days)
    
    if not price: return bot.answer_callback_query(call.id, "Plan not found.")
    
    upi = db["settings"]["upi_id"]
    if not upi: return bot.answer_callback_query(call.id, "Admin ne UPI set nahi ki hai.", show_alert=True)
        
    payment_id = uuid.uuid4().hex[:10]
    db["payments"][payment_id] = {
        "user": uid, "days": int(days), "amount": price, 
        "status": "waiting_txn", "created": time.time()
    }
    state[uid] = {"step": "payment_txn", "payment_id": payment_id}
    save_db()
    bot.answer_callback_query(call.id)
    
    msg = (f"🧾 <b>Payment Request</b>\nID: <code>{payment_id}</code>\nPlan: {days} Days\nAmount: ₹{price}\n"
           f"UPI: <code>{upi}</code>\n\n"
           "⚠️ <b>Rules:</b>\n"
           "1. UPI se payment karein.\n"
           "2. Apna 12-digit UTR/Transaction ID text me bhejein.\n"
           "3. Uske baad payment ka screenshot PHOTO me bhejein.\n\n"
           "Fake screenshot bhejne par direct ban kar diya jayega.")
           
    bot.send_message(call.message.chat.id, msg)
    
    qr = db["settings"].get("qr_file_id")
    if qr:
        try: bot.send_photo(call.message.chat.id, qr, caption="Scan to pay")
        except: pass

# ============== ADMIN PANEL ==============
@bot.message_handler(func=lambda m: m.text == "🛠 Admin Panel")
def admin_panel(message):
    if not admin(message.from_user.id): return
    keyboard = inline(
        [button("📊 Stats", "adm:stats"), button("👥 Pending Users", "adm:pending")],
        [button("✅ Approve User", "adm:approve"), button("🚫 Ban User", "adm:ban")],
        [button("💳 Pending Payments", "adm:payments")],
        [button("⚙️ Settings (UPI/QR)", "adm:settings")],
        [button("📢 Broadcast", "adm:broadcast")]
    )
    bot.send_message(message.chat.id, "🛠 <b>Admin Controller</b>", reply_markup=keyboard)

@bot.callback_query_handler(func=lambda c: True)
def callbacks(call):
    uid = call.from_user.id
    action, _, arg = (call.data or "").partition(":")
    try: bot.answer_callback_query(call.id)
    except: pass
    
    if banned(uid) and not admin(uid): return
    
    # --- ADMIN PANEL LOGIC ---
    if action == "adm":
        if not admin(uid): return
        
        if arg == "payments":
            pending = [(pid, item) for pid, item in db["payments"].items() if item.get("status") == "proof_received"]
            if not pending: return bot.send_message(call.message.chat.id, "No pending payments.")
            
            for pid, item in pending[-15:]:
                txt = (f"💳 <b>Payment Pending</b>\nID: <code>{pid}</code>\nUser: <code>{item['user']}</code>\n"
                       f"Plan: {item['days']} Days\nAmount: ₹{item['amount']}\n"
                       f"UTR: <code>{item.get('transaction_id', 'N/A')}</code>")
                kb = inline([button("✅ Approve", "payapprove:" + pid), button("❌ Reject", "payreject:" + pid)])
                bot.send_message(call.message.chat.id, txt, reply_markup=kb)
                if item.get("proof_file_id"):
                    try: bot.send_photo(call.message.chat.id, item["proof_file_id"], caption=f"Screenshot for {pid}")
                    except: bot.send_message(call.message.chat.id, "Photo fetch error.")
        
        elif arg == "stats":
            pending_count = len([p for p in db["payments"].values() if p.get('status') == 'proof_received'])
            bot.send_message(call.message.chat.id, f"👥 Users: {len(db['users'])}\n🤖 Bots: {len(db['bots'])}\n💳 Pending Payments: {pending_count}")
        
        elif arg == "pending":
            pending_users = [u for u in db["users"] if not approved(u) and not banned(u)]
            if not pending_users: return bot.send_message(call.message.chat.id, "No pending users.")
            bot.send_message(call.message.chat.id, "👥 <b>Pending Users:</b>\n" + "\n".join(map(str, pending_users)))
            
        elif arg == "settings":
            kb = inline(
                [button("Change UPI ID", "adm:set_upi"), button("Change QR", "adm:set_qr")],
                [button("Change Prices", "adm:set_prices")],
                [button("⬅️ Back", "adm:home")]
            )
            bot.send_message(call.message.chat.id, f"⚙️ <b>Settings</b>\nUPI: <code>{db['settings']['upi_id']}</code>\nQR: {'Set' if db['settings'].get('qr_file_id') else 'Not Set'}\nPrices: {db['settings']['premium_plans']}", reply_markup=kb)
            
        elif arg in ("approve", "ban", "broadcast", "set_upi", "set_prices"):
            state[uid] = {"step": "admin_" + arg}
            prompts = {
                "approve": "User ID bhejein:", 
                "ban": "Ban karne ke liye User ID:", 
                "broadcast": "Broadcast message bhejein:",
                "set_upi": "Naya UPI ID bhejein (e.g. name@bank):",
                "set_prices": "Format: DAYS=PRICE,DAYS=PRICE (e.g. 7=50,30=150)"
            }
            bot.send_message(call.message.chat.id, prompts[arg])
            
        elif arg == "set_qr":
            state[uid] = {"step": "admin_set_qr"}
            bot.send_message(call.message.chat.id, "Payment ka naya QR Code PHOTO bhejein.")
            
        elif arg == "home":
            state.pop(uid, None)
            admin_panel(call.message)

    # --- PAYMENT APPROVAL LOGIC ---
    elif action in ("payapprove", "payreject"):
        if not admin(uid): return
        payment = db["payments"].get(arg)
        if not payment or payment.get("status") != "proof_received": return
        
        target = int(payment["user"])
        if action == "payapprove":
            current_utr = payment.get("transaction_id")
            for p_id, p_data in db["payments"].items():
                if p_id != arg and p_data.get("transaction_id") == current_utr and p_data.get("status") == "approved":
                    return bot.send_message(call.message.chat.id, "⚠️ FAKE ALERT: Ye UTR pehle use ho chuka hai!")
            
            old = float(db["premium"].get(str(target), 0))
            db["premium"][str(target)] = max(time.time(), old) + int(payment["days"]) * 86400
            payment["status"] = "approved"
            save_db()
            send(target, f"✅ Payment Approved! Premium {payment['days']} days activated.")
            bot.send_message(call.message.chat.id, "Approved successfully.")
        else:
            payment["status"] = "rejected"
            save_db()
            send(target, "❌ Payment Rejected. Admin se contact karein.")
            bot.send_message(call.message.chat.id, "Rejected.")

    # --- BOT CONTROLS ---
    elif action == "open":
        info = get_info(arg, uid)
        if info:
            bot.send_message(call.message.chat.id, f"🤖 <b>{esc(label(info))}</b>\nStatus: {'Running' if running(arg) else 'Stopped'}", reply_markup=bot_menu(arg))
    
    elif action == "run":
        info = get_info(arg, uid)
        if info:
            ok, msg = start_bot(arg)
            bot.send_message(call.message.chat.id, f"{'✅' if ok else '❌'} {esc(msg)}")
            
    elif action == "stop":
        info = get_info(arg, uid)
        if info:
            stop_bot(arg)
            bot.send_message(call.message.chat.id, "⏹ Stopped.")
            
    elif action == "delete":
        info = get_info(arg, uid)
        if info:
            stop_bot(arg)
            shutil.rmtree(bdir(arg), ignore_errors=True)
            db["bots"].pop(arg, None)
            save_db()
            bot.send_message(call.message.chat.id, "🗑 Deleted.")
            
    elif action == "list":
        mybots(call.message)

# ============== FILE & TEXT UPLOAD ==============
@bot.message_handler(content_types=["document"])
def upload(message):
    uid = message.from_user.id
    st = state.get(uid, {})
    
    if st.get("step") == "admin_set_qr" and admin(uid):
        return bot.reply_to(message, "⚠️ QR ke liye Document nahi, direct PHOTO bhejein.")
        
    if not approved(uid): return
    if st.get("step") != "upload": return
    
    document = message.document
    if not document.file_name: return bot.reply_to(message, "File name error.")
    
    ext = Path(document.file_name).suffix.lower()
    if ext not in (".py", ".js", ".php", ".zip"): return bot.reply_to(message, "❌ Sirf .py, .js, .php ya .zip allowed hai.")
    
    if document.file_size > file_limit(uid): return bot.reply_to(message, f"❌ File limit exceeded ({file_limit(uid)//1024//1024}MB).")
    
    temp = BOTS / ("upload_" + uuid.uuid4().hex)
    temp.mkdir(mode=0o700)
    
    try:
        raw = bot.download_file(bot.get_file(document.file_id).file_path)
        path = temp / document.file_name
        path.write_bytes(raw)
        
        main_path = path
        if ext == ".zip":
            with zipfile.ZipFile(path) as z:
                z.extractall(temp)
            path.unlink(missing_ok=True)
            # Find main file in zip
            for f in temp.rglob("*"):
                if f.is_file() and f.suffix.lower() in (".py", ".js", ".php"):
                    main_path = f
                    break
            if not main_path.exists(): raise ValueError("No valid script inside ZIP.")
            
        bid = uuid.uuid4().hex[:16]
        target = bdir(bid)
        shutil.copytree(temp, target, dirs_exist_ok=True)
        
        db["bots"][bid] = {
            "id": bid, "owner": uid, "label": document.file_name, 
            "main": main_path.name, "env": {}, "running": False, "started_at": 0
        }
        save_db()
        state.pop(uid, None)
        
        bot.send_message(message.chat.id, "✅ <b>Uploaded Successfully!</b>", reply_markup=inline([button("▶️ Run Now", "run:"+bid), button("📂 Open", "open:"+bid)]))
    except Exception as e:
        bot.reply_to(message, f"❌ Error: {e}")
    finally:
        shutil.rmtree(temp, ignore_errors=True)

@bot.message_handler(content_types=["text"])
def text_flow(message):
    uid = message.from_user.id
    st = state.get(uid)
    if not st: return
    step = st.get("step")
    text = message.text.strip()

    # --- PAYMENT FLOW ---
    if step == "payment_txn":
        pid = st.get("payment_id")
        pay = db["payments"].get(pid)
        if not pay: return state.pop(uid, None)
        if len(text) < 6 or len(text) > 50 or " " in text:
            return bot.reply_to(message, "❌ Invalid UTR. Bina space ke sahi ID bhejein.")
        pay["transaction_id"] = text
        pay["status"] = "waiting_screenshot"
        state[uid] = {"step": "payment_screenshot", "payment_id": pid}
        save_db()
        return bot.reply_to(message, "✅ UTR Saved. Ab payment ka <b>Screenshot (Photo)</b> bhejein.")
        
    elif step == "payment_screenshot":
        return bot.reply_to(message, "⚠️ Sirf Photo (Screenshot) accept hota hai.")

    # --- ADMIN FLOW ---
    elif step == "admin_approve" and admin(uid):
        try:
            target = int(text)
            if target not in db["approved"]: db["approved"].append(target)
            save_db(); send(target, "✅ Access Approved!")
            bot.reply_to(message, "Approved.")
        except: bot.reply_to(message, "Invalid ID.")
        state.pop(uid, None)

    elif step == "admin_ban" and admin(uid):
        try:
            target = int(text)
            if target not in db["banned"]: db["banned"].append(target)
            for b, i in list(db["bots"].items()):
                if i.get("owner") == target: stop_bot(b)
            save_db(); bot.reply_to(message, "Banned.")
        except: bot.reply_to(message, "Invalid ID.")
        state.pop(uid, None)

    elif step == "admin_broadcast" and admin(uid):
        count = 0
        for u in db["users"]:
            if send(u, text): count += 1
        bot.reply_to(message, f"Broadcast sent to {count} users.")
        state.pop(uid, None)
        
    elif step == "admin_set_upi" and admin(uid):
        db["settings"]["upi_id"] = text
        save_db()
        bot.reply_to(message, f"✅ UPI Updated: {text}")
        state.pop(uid, None)
        
    elif step == "admin_set_prices" and admin(uid):
        try:
            new_plans = {}
            for pair in text.split(","):
                d, p = pair.split("=")
                new_plans[d.strip()] = int(p.strip())
            db["settings"]["premium_plans"] = new_plans
            save_db()
            bot.reply_to(message, f"✅ Prices Updated: {new_plans}")
        except:
            bot.reply_to(message, "❌ Wrong format. Use: 7=50,30=150")
        state.pop(uid, None)

# ============== PAYMENT SCREENSHOT LOGIC ==============
@bot.message_handler(content_types=["photo"])
def payment_photo(message):
    uid = message.from_user.id
    st = state.get(uid)
    if not st: return
    
    if st.get("step") == "admin_set_qr" and admin(uid):
        db["settings"]["qr_file_id"] = message.photo[-1].file_id
        save_db()
        state.pop(uid, None)
        return bot.reply_to(message, "✅ QR Code Saved!")
        
    if st.get("step") != "payment_screenshot": return
    pid = st.get("payment_id")
    pay = db["payments"].get(pid)
    if not pay: return state.pop(uid, None)
    
    pay["proof_file_id"] = message.photo[-1].file_id
    pay["status"] = "proof_received"
    save_db()
    state.pop(uid, None)
    
    bot.reply_to(message, "✅ Screenshot Received. Admin check karke approve karega.")
    
    for adm in ADMIN_IDS:
        txt = (f"💰 <b>New Payment Proof</b>\nID: <code>{pid}</code>\nUser: <code>{uid}</code>\n"
               f"Amount: ₹{pay['amount']}\nUTR: <code>{pay.get('transaction_id')}</code>")
        kb = inline([button("✅ Approve", "payapprove:"+pid), button("❌ Reject", "payreject:"+pid)])
        send(adm, txt, kb)
        try: bot.send_photo(adm, pay["proof_file_id"], caption=f"Proof for {pid}")
        except: pass

# ============== MONITORING ==============
def monitor():
    while True:
        time.sleep(3)
        for bid, info in list(db["bots"].items()):
            if not info.get("running"): continue
            proc = processes.get(bid)
            if not proc: 
                info["running"] = False
                save_db()
                continue
            
            if proc.poll() is not None:
                processes.pop(bid, None)
                info["running"] = False
                save_db()
                
                if bid in stopping: continue
                
                rc = restart_counts.get(bid, 0) + 1
                restart_counts[bid] = rc
                
                limit = PREMIUM_RESTARTS if premium(info.get("owner", -1)) else MAX_RESTARTS
                if rc <= limit:
                    time.sleep(2)
                    start_bot(bid)
                    send(info["owner"], f"⚠️ Crash! Auto-restarting ({rc}/{limit})...")
                else:
                    send(info["owner"], "❌ Restart limit reached. Bot stopped.")

if __name__ == "__main__":
    # Reset running status on boot
    for bid, info in db["bots"].items(): 
        info["running"] = False
    save_db()
    
    threading.Thread(target=monitor, daemon=True).start()
    print("🚀 Bot Hosting v5.1 Running Smoothly...")
    bot.infinity_polling(skip_pending=True)

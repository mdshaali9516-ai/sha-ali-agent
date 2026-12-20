"""SHA ALI Agent - GitHub + Railway bot.
মস্তিষ্ক: সবচেয়ে শক্তিশালী ফ্রি API গুলো একসাথে -
 Gemini (main planner), Groq gpt-oss-120b (executor), OpenRouter free (voter/checker)
+ 15-20 backup key rotation, ensemble voting, planner+executor+checker,
memory, self-check retry. API key কখনো কোডে না - শুধু env.
"""
import os, time, json, urllib.request, urllib.parse, collections, re, threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import html as html_lib, ipaddress, socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --- Live activity log (owner page-এ লাইভ দেখা যায়) ---
_ACTIVITY = collections.deque(maxlen=300)
_ACTIVITY_LOCK = threading.Lock()
_ACTIVITY_SEQ = [0]

def log_event(text):
    with _ACTIVITY_LOCK:
        _ACTIVITY_SEQ[0] += 1
        ev = {"id": _ACTIVITY_SEQ[0], "time": time.strftime("%H:%M:%S"), "text": str(text)[:500]}
        _ACTIVITY.append(ev)
    print("activity:", ev["text"])
    return ev

def activity_since(since=0):
    with _ACTIVITY_LOCK:
        return [e for e in _ACTIVITY if e["id"] > since]

PROVIDERS = {
    "gemini": {"base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
               "env": ["GEMINI_API_KEY", "API_KEY_MAIN"] + [f"API_KEY_{i}" for i in range(1, 21)]},
    "gemini_lite": {"base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": os.getenv("GEMINI_LITE_MODEL", "gemini-3.5-flash-lite"),
               "env": ["GEMINI_API_KEY", "API_KEY_MAIN"] + [f"API_KEY_{i}" for i in range(1, 21)]},
    "groq": {"base": "https://api.groq.com/openai/v1",
             "model": os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
             "env": ["GROQ_API_KEY"] + [f"GROQ_API_KEY_{i}" for i in range(1, 21)]},
    "openrouter": {"base": "https://openrouter.ai/api/v1",
             "model": os.getenv("OPENROUTER_MODEL", "openrouter/free"),
             "env": ["OPENROUTER_API_KEY"] + [f"OPENROUTER_API_KEY_{i}" for i in range(1, 21)]},
}

def keys_for(provider):
    seen, out = set(), []
    for name in PROVIDERS[provider]["env"]:
        v = os.getenv(name)
        if v and v not in seen:
            seen.add(v); out.append(v)
    # comma list support: GEMINI_KEYS=k1,k2,...
    for v in os.getenv(provider.upper() + "_KEYS", "").split(","):
        if v.strip() and v.strip() not in seen:
            seen.add(v.strip()); out.append(v.strip())
    return out

def api_keys():
    return keys_for("gemini")

def _call(provider, prompt, system="তুমি SHA ALI Agent. বাংলায় ছোট করে উত্তর দাও।", timeout=12, max_keys=3):
    keys = keys_for(provider)
    if not keys:
        return {"ok": False, "provider": provider, "error": f"{provider} key নাই"}
    cfg = PROVIDERS[provider]; last = None
    log_event(f"🧠 {provider} ({cfg['model']}) কে জিজ্ঞাসা করতেছি...")
    for idx, key in enumerate(keys[:max_keys]):
        try:
            req = urllib.request.Request(cfg["base"].rstrip("/") + "/chat/completions",
                data=json.dumps({"model": cfg["model"], "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
            log_event(f"✅ {provider} উত্তর দিছে")
            return {"ok": True, "provider": provider, "model": cfg["model"],
                    "key_index": idx, "text": data["choices"][0]["message"]["content"]}
        except Exception as e:
            last = str(e); log_event(f"⚠️ {provider} key {idx+1} কাজ করে নাই, পরেরটা চেষ্টা..."); continue
    log_event(f"❌ {provider} সব key শেষ/ভুল")
    return {"ok": False, "provider": provider, "error": f"সব {provider} API শেষ/ভুল: {last}"}

def vision_ask(image_data_url, prompt="এই ছবিতে কি আছে বাংলায় বলো।"):
    """চোখ: ছবি Gemini vision দিয়ে দেখে। image_data_url = data:image/...;base64,..."""
    if not re.match(r"^data:image/(jpeg|jpg|png|webp);base64,[A-Za-z0-9+/=]+$", image_data_url or ""):
        return {"ok": False, "error": "ছবি ঠিক নাই (jpeg/png/webp লাগবে)"}
    if len(image_data_url) > 6_000_000:
        return {"ok": False, "error": "ছবি বেশি বড়, ছোট ছবি দাও"}
    keys = keys_for("gemini")
    if not keys:
        log_event("❌ চোখ: Gemini key নাই, ছবি দেখতে পারলাম না")
        return {"ok": False, "error": "Gemini key নাই - ছবি দেখা যাবে না"}
    cfg = PROVIDERS["gemini"]; last = None
    log_event("👁️ ছবি দেখতেছি (Gemini vision)...")
    for idx, key in enumerate(keys):
        try:
            req = urllib.request.Request(cfg["base"].rstrip("/") + "/chat/completions",
                data=json.dumps({"model": cfg["model"], "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_data_url}}]}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read())
            text = data["choices"][0]["message"]["content"]
            log_event(f"👁️ দেখলাম: {str(text)[:200]}")
            return {"ok": True, "provider": "gemini", "model": cfg["model"], "text": text}
        except Exception as e:
            last = str(e); log_event(f"⚠️ vision key {idx+1} কাজ করে নাই"); continue
    return {"ok": False, "error": f"ছবি দেখা গেল না: {last}"}

def ask_brain(prompt, keys=None):
    """আগের মতো: main আগে, তারপর backup provider গুলো।"""
    for p in ("gemini", "groq", "openrouter", "gemini_lite"):
        r = _call(p, prompt)
        if r["ok"]:
            return r
    return {"ok": False, "error": "কোনো API key নাই/কাজ করে নাই - Railway Variables এ GEMINI_API_KEY বসাও"}

# --- Memory (local file + R2) ---
MEMORY_FILE = os.getenv("MEMORY_FILE", "agent-memory.json")
def memory_load():
    try:
        with open(MEMORY_FILE) as f: return json.load(f)
    except Exception: return []
def memory_save(entry):
    mem = memory_load(); mem.append(entry)
    mem = mem[-200:]
    try:
        with open(MEMORY_FILE, "w") as f: json.dump(mem, f, ensure_ascii=False)
    except Exception as e: print("memory save হয় নাই:", e)
    r2_save("memory.json", json.dumps(mem, ensure_ascii=False))
    return mem
def memory_context(n=5):
    mem = memory_load()[-n:]
    return "\n".join(f"- {m.get('task','')}: {str(m.get('ans',''))[:200]}" for m in mem)

# --- Ensemble: সব মস্তিষ্ক একসাথে (parallel), প্রথম ভালো উত্তর জেতে ---
# আগে একটার পর একটা ডাকায় ৩x60s পর্যন্ত আটকে যেত। এখন: parallel + ছোট timeout,
# প্রথম উত্তর এলে ছোট grace-এ আরেকটা এলে তবেই judge, না হলে প্রথমটাই ফেরত।
def ensemble(prompt, total_timeout=18, grace=1.0):
    providers = [p for p in ("gemini", "groq", "openrouter", "gemini_lite") if keys_for(p)]
    if not providers:
        return {"ok": False, "error": "ensemble: কোনো API key নাই"}
    votes, start = [], time.time()
    ex = ThreadPoolExecutor(max_workers=len(providers))
    futs = {ex.submit(_call, p, prompt, timeout=12, max_keys=2) for p in providers}
    try:
        pending = set(futs)
        while pending:
            remaining = total_timeout - (time.time() - start)
            if votes:
                remaining = min(remaining, grace)
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                break
            for f in done:
                try:
                    r = f.result()
                except Exception:
                    continue
                if r.get("ok") and str(r.get("text", "")).strip():
                    votes.append(r)
            if votes and len(votes) >= 2:
                break
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    if not votes:
        return {"ok": False, "error": "ensemble: কোনো API সময়মতো উত্তর দেয় নাই, আবার চেষ্টা করো"}
    if len(votes) == 1:
        log_event(f"🏆 প্রথম উত্তর জিতলো: {votes[0]['provider']} ({time.time()-start:.1f}s)")
        return {**votes[0], "votes": 1, "voters": [votes[0]["provider"]]}
    # ২+ উত্তর দ্রুত এসেছে - judge শুধু দ্রুত হলেই, না হলে সেরা ভোটটাই
    listing = "\n\n".join(f"[{i+1} {v['provider']}]\n{v['text']}" for i, v in enumerate(votes))
    judge = _call("gemini_lite" if keys_for("gemini_lite") else "gemini",
                  f"নিচের {len(votes)}টা উত্তরের মধ্যে সবচেয়ে সঠিক ও সম্পূর্ণটা বেছে নাও, দরকার হলে মিলিয়ে সেরা উত্তরটা বাংলায় লিখো:\n\n{listing}",
                  system="তুমি বিচারক. সেরা উত্তর বেছে দাও।", timeout=6, max_keys=1)
    if judge.get("ok") and str(judge.get("text", "")).strip():
        return {**judge, "votes": len(votes), "voters": [v["provider"] for v in votes]}
    best = max(votes, key=lambda v: len(v["text"]))
    return {**best, "votes": len(votes), "voters": [v["provider"] for v in votes]}

# --- Planner + Executor + Checker + self-check retry ---
def smart_task(task, max_retry=2):
    ctx = memory_context()
    plan = _call("gemini", f"আগের কাজ:\n{ctx}\n\nকাজ: {task}\nছোট করে ধাপে ধাপে পরিকল্পনা লিখো।",
                 system="তুমি Planner. শুধু পরিকল্পনা লিখো।")
    plan_text = plan.get("text", task)
    result = None
    for attempt in range(max_retry + 1):
        ex_provider = "groq" if keys_for("groq") else "gemini"
        result = _call(ex_provider, f"পরিকল্পনা:\n{plan_text}\n\nকাজটা করে ফলাফল লিখো: {task}",
                       system="তুমি Executor. কাজ করে ফল দাও।")
        if not result["ok"]:
            result = ensemble(task)
            if not result["ok"]: break
        # Checker: অন্য API দিয়ে যাচাই
        checker_provider = "openrouter" if keys_for("openrouter") else ("gemini" if ex_provider != "gemini" else "gemini_lite")
        check = _call(checker_provider,
            f"কাজ: {task}\nফলাফল: {result.get('text','')}\nঠিক আছে? শুধু 'ঠিক' বা 'ভুল: কারণ' লিখো।",
            system="তুমি Checker. কড়াভাবে যাচাই করো।")
        verdict = check.get("text", "ঠিক")
        result["check"] = verdict; result["attempts"] = attempt + 1
        if "ভুল" not in verdict[:20]:
            break
        plan_text += f"\nসংশোধন: {verdict}"
    if result and result.get("ok"):
        memory_save({"task": task, "ans": result.get("text", ""), "time": int(time.time())})
    return result or {"ok": False, "error": "কাজ হয় নাই"}

# --- R2 memory ---
def r2_save(name, text):
    try:
        import boto3
        s3 = boto3.client("s3", endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"])
        s3.put_object(Bucket=os.getenv("R2_BUCKET", "tawzoon-state-private"), Key=f"agent-memory/{name}", Body=text.encode())
        return True
    except Exception as e:
        print("R2 save হয় নাই:", e); return False

def sheet_tasks():
    url = os.getenv("SHEET_CSV_URL")
    if not url: return []
    with urllib.request.urlopen(url, timeout=30) as r:
        rows = r.read().decode("utf-8", "ignore").strip().splitlines()
    return [r for r in rows[1:] if r.strip()]

def _public_url_ok(url):
    """শুধু public http/https - ভিতরের/private ঠিকানা ব্লক (SSRF রক্ষা)।"""
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False, "শুধু http/https লিঙ্ক হবে"
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except Exception:
        return False, "ওয়েবসাইট খুঁজে পাওয়া যায় নাই"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        # 198.18/15 = কিছু network-এর public proxy ঠিকানা, ভিতরের সার্ভিস না
        if ip in ipaddress.ip_network("198.18.0.0/15"):
            continue
        if not ip.is_global:
            return False, "ভিতরের/private ঠিকানা খোলা যাবে না"
    return True, ""

def browser_open(url):
    """Browser tool: URL খুলে title + লেখা এনে live log-এ দেখায়।"""
    url = str(url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    ok, err = _public_url_ok(url)
    if not ok:
        log_event(f"❌ Browser: {err} ({url[:120]})")
        return {"ok": False, "error": err, "url": url}
    log_event(f"🌐 Browser খুলতেছি: {url}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SHA-ALI-Agent"})
        with urllib.request.urlopen(req, timeout=15) as r:
            final_url = r.geturl()
            ok2, err2 = _public_url_ok(final_url)
            if not ok2:
                return {"ok": False, "error": err2, "url": final_url}
            raw = r.read(512_000)
            ctype = r.headers.get_content_charset() or "utf-8"
        page = raw.decode(ctype, "ignore")
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        title = html_lib.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else "(title নাই)"
        body = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
        body = re.sub(r"(?s)<[^>]+>", " ", body)
        text = re.sub(r"\s+", " ", html_lib.unescape(body)).strip()[:2000]
        log_event(f"📄 Title: {title}")
        log_event(f"📝 লেখা: {text[:300]}")
        return {"ok": True, "url": final_url, "title": title, "text": text}
    except Exception as e:
        log_event(f"❌ Browser খুলল না: {e}")
        return {"ok": False, "error": f"Browser খুলল না: {e}", "url": url}

def browser_task(url):
    return browser_open(url)

def call_owner(message):
    if not os.getenv("CALL_API_KEY"):
        return {"ok": False, "error": "CALL_API_KEY নাই - call এখনো চালু না"}
    return {"ok": False, "error": "Call provider বসানো বাকি"}

def run_once():
    for task in sheet_tasks():
        print("কাজ:", task)
        ans = smart_task(task)
        print(ans)

# --- HTTP server: homepage + chat box (ensemble) ---
# raw string জরুরি: না হলে JS-এর '\n' আসল newline হয়ে পুরা <script> syntax error-এ মরে
HOME_HTML = r"""<!DOCTYPE html>
<html lang="bn"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SHA ALI Agent</title>
<style>
body{font-family:sans-serif;margin:0;background:#0f172a;color:#e2e8f0}
main{max-width:820px;margin:0 auto;padding:20px 14px 40px}
h1{margin:0 0 4px}.sub{color:#94a3b8;margin:0 0 16px}
section{background:#111c33;border:1px solid #1e293b;border-radius:14px;padding:14px;margin:14px 0}
h2{margin:0 0 10px;font-size:18px}
#log{display:flex;flex-direction:column;gap:10px;min-height:220px;max-height:420px;overflow:auto}
.msg{padding:10px 14px;border-radius:12px;white-space:pre-wrap;word-break:break-word;max-width:85%}
.me{align-self:flex-end;background:#2563eb;color:#fff}.bot{align-self:flex-start;background:#1e293b}
form,.row{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
input[type=text]{flex:1;min-width:180px;padding:12px;border-radius:10px;border:1px solid #334155;background:#1e293b;color:#e2e8f0;font-size:16px}
button{padding:12px 18px;border:0;border-radius:10px;background:#2563eb;color:#fff;font-size:16px;cursor:pointer}
button.red{background:#dc2626}button.grey{background:#334155}button:disabled{opacity:.5}
#activity{background:#020617;border-radius:10px;padding:10px;height:200px;overflow:auto;font-size:14px;line-height:1.7}
video{width:100%;max-height:320px;background:#000;border-radius:10px}
#preview{max-width:100%;max-height:260px;border-radius:10px;display:none;margin-top:10px}
.tools{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.tool{background:#1e293b;border-radius:10px;padding:12px}
.note{color:#94a3b8;font-size:14px}
</style></head><body><main>
<h1>SHA ALI Agent</h1>
<p class="sub">চোখ 👁️ কান 👂 মুখ 👄 হাত ✋ পা 🦶 — ৩ মস্তিষ্ক: Gemini + Groq + OpenRouter</p>
<section><h2>📞 কল সেকশন (কান + মুখ)</h2>
<div class="row"><button type="button" id="callBtn">📞 কল শুরু করো</button>
<button type="button" id="stopBtn" class="red" disabled>কল শেষ</button>
<button type="button" id="speakTest" class="grey">🔊 স্পিকার টেস্ট</button></div>
<p class="note" id="callStatus">কল শুরু করলে মাইকে কথা বলবা, আমি শুনে মুখে উত্তর দেবো। মাইক শুধু https-এ চলে।</p></section>
<section><h2>👁️ চোখ (ক্যামেরা + ছবি)</h2>
<video id="cam" autoplay playsinline muted></video>
<div class="row"><button type="button" id="camBtn" class="grey">📷 ক্যামেরা চালু</button>
<button type="button" id="shotBtn" disabled>📸 ছবি তুলে দেখাও</button>
<label class="note">ছবি আপলোড: <input type="file" id="file" accept="image/*"></label></div>
<img id="preview" alt="preview">
<form id="visionForm" onsubmit="return false"><input type="text" id="visionQ" placeholder="ছবি নিয়ে কি জানতে চাও? (খালি রাখলেও হবে)">
<button type="button" id="visionBtn">👁️ দেখো</button></form></section>
<section><h2>💬 চ্যাট</h2>
<div id="log"><div class="msg bot">আসসালামু আলাইকুম ভাই! আমি SHA ALI Agent. কি কাজ করতে হবে বলো। লিঙ্ক দিলে খুলে দেখবো।</div></div>
<form id="f" onsubmit="return false"><input type="text" id="q" placeholder="এখানে লিখো... বা লিঙ্ক দাও" autocomplete="off">
<button id="b" type="button">পাঠাও</button></form></section>
<section><h2>🛠️ টুলস (হাত + পা)</h2>
<div class="tools">
<div class="tool">✋ <b>Browser</b><br><span class="note">লিঙ্ক খুলে title+লেখা আনে</span></div>
<div class="tool">👁️ <b>Vision</b><br><span class="note">Gemini দিয়ে ছবি দেখে</span></div>
<div class="tool">👂 <b>কান</b><br><span class="note">মাইকে বাংলা শোনে</span></div>
<div class="tool">👄 <b>মুখ</b><br><span class="note">স্পিকারে বলে</span></div>
<div class="tool">🧠 <b>৩ মস্তিষ্ক</b><br><span class="note">ভোট দিয়ে সেরা উত্তর</span></div>
<div class="tool">🦶 <b>Sheet কাজ</b><br><span class="note">অফলাইনে sheet ধরে কাজ</span></div>
<div class="tool">👃 <b>নাক</b><br><span class="note">এখনো গন্ধের সেন্সর নাই — সত্যি কথা</span></div>
</div>
<form id="browserForm" onsubmit="return false"><input type="text" id="url" placeholder="ওয়েবসাইটের লিঙ্ক দাও, যেমন example.com">
<button type="button" id="browserBtn">🌐 খোলো</button></form></section>
<section><h2>🔴 লাইভ কাজ (সব দেখতে পারবা)</h2><div id="activity">লোড হচ্ছে...</div></section>
<script>
const $=id=>document.getElementById(id);const log=$('log');
window.addEventListener('error',e=>{try{const a=$('activity');if(a)a.textContent='JS ভুল: '+(e.message||e.type);}catch(_){}});
function add(t,c){const d=document.createElement('div');d.className='msg '+c;d.textContent=t;log.appendChild(d);log.scrollTop=log.scrollHeight;return d;}
async function post(path,body){const r=await fetch(path,{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(!r.ok&&r.status>=500)throw new Error('server '+r.status);return r.json();}
function speak(text){try{speechSynthesis.cancel();const u=new SpeechSynthesisUtterance(text);u.lang='bn-BD';u.rate=1.1;
const v=speechSynthesis.getVoices().find(v=>v.lang&&v.lang.startsWith('bn'));if(v)u.voice=v;speechSynthesis.speak(u);}catch(e){}}
$('speakTest').onclick=()=>speak('আসসালামু আলাইকুম ভাই, আমি SHA ALI Agent, শুনতে পাচ্ছো?');
async function ask(m,say){add(m,'me');const wait=add('ভাবতেছি...','bot');
try{const d=await post('/chat',{message:m});const t=d.ok?d.text:('ভুল: '+(d.error||'উত্তর আসে নাই'));wait.textContent=t;if(say&&d.ok)speak(t);return t;}
catch(e){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';return '';}}
let chatBusy=false;async function sendChat(e){if(e)e.preventDefault();if(chatBusy)return;const m=$('q').value.trim();if(!m)return;chatBusy=true;$('q').value='';$('b').disabled=true;try{await ask(m,false);}finally{chatBusy=false;$('b').disabled=false;$('q').focus();}}
$('f').addEventListener('submit',sendChat);$('b').addEventListener('click',sendChat);
let rec=null,calling=false;const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
function listen(){if(!calling)return;rec=new SR();rec.lang='bn-BD';rec.interimResults=false;
rec.onresult=async e=>{const t=e.results[0][0].transcript;$('callStatus').textContent='শুনলাম: '+t;
await ask(t,true);$('callStatus').textContent='উত্তর দিলাম, আবার বলো...';
const wait=setInterval(()=>{if(!speechSynthesis.speaking){clearInterval(wait);listen();}},400);};
rec.onerror=e=>{$('callStatus').textContent='মাইক ভুল: '+e.error+' (https + মাইক অনুমতি লাগবে)';if(calling)setTimeout(listen,1200);};
try{rec.start();$('callStatus').textContent='👂 শুনতেছি... বলো';}catch(e){}}
$('callBtn').onclick=()=>{if(!SR){$('callStatus').textContent='এই ব্রাউজারে মাইক শোনা চলে না — Chrome ব্যবহার করো।';return;}
calling=true;$('callBtn').disabled=true;$('stopBtn').disabled=false;speak('বলো ভাই, শুনতেছি');setTimeout(listen,900);};
$('stopBtn').onclick=()=>{calling=false;try{rec&&rec.stop()}catch(e){}speechSynthesis.cancel();
$('callBtn').disabled=false;$('stopBtn').disabled=true;$('callStatus').textContent='কল শেষ।';};
let imageData='';
$('camBtn').onclick=async()=>{try{const s=await navigator.mediaDevices.getUserMedia({video:true,audio:false});
$('cam').srcObject=s;$('shotBtn').disabled=false;$('camBtn').textContent='📷 ক্যামেরা চালু আছে';}
catch(e){add('ক্যামেরা চালু হয় নাই: '+e.message+' (https + অনুমতি লাগবে)','bot');}};
$('shotBtn').onclick=()=>{const v=$('cam'),c=document.createElement('canvas');
c.width=v.videoWidth||640;c.height=v.videoHeight||480;c.getContext('2d').drawImage(v,0,0,c.width,c.height);
imageData=c.toDataURL('image/jpeg',0.85);$('preview').src=imageData;$('preview').style.display='block';
add('📸 ছবি তোলা হইছে, এখন দেখো চাপ দাও','bot');};
$('file').onchange=e=>{const f=e.target.files[0];if(!f)return;const r=new FileReader();
r.onload=()=>{imageData=r.result;$('preview').src=imageData;$('preview').style.display='block';};r.readAsDataURL(f);};
async function sendVision(e){if(e)e.preventDefault();
if(!imageData){add('আগে ছবি তোলো বা আপলোড করো','bot');return;}
const wait=add('👁️ ছবি দেখতেছি...','bot');
try{const d=await post('/vision',{image:imageData,prompt:$('visionQ').value.trim()});
wait.textContent=d.ok?d.text:('ভুল: '+(d.error||'দেখা গেল না'));if(d.ok)speak(d.text);}
catch(err){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';}}
$('visionForm').addEventListener('submit',sendVision);$('visionBtn').addEventListener('click',sendVision);
async function sendBrowser(e){if(e)e.preventDefault();const u=$('url').value.trim();if(!u)return;
const wait=add('🌐 খুলতেছি: '+u,'bot');
try{const d=await post('/browser',{url:u});
wait.textContent=d.ok?('📄 '+d.title+'\n'+d.url+'\n\n'+d.text.slice(0,800)):('ভুল: '+d.error);}
catch(err){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';}}
$('browserForm').addEventListener('submit',sendBrowser);$('browserBtn').addEventListener('click',sendBrowser);
let since=0,polling=false,pollErr=false;const act=$('activity');act.textContent='';
async function poll(){if(polling)return;polling=true;
try{const r=await fetch('/activity?since='+since+'&_='+Date.now(),{cache:'no-store'});
if(!r.ok)throw new Error('server '+r.status);const d=await r.json();
if(typeof d.seq==='number'&&d.seq<since){since=0;act.textContent='';polling=false;return poll();}
pollErr=false;
for(const ev of (d.events||[])){since=Math.max(since,ev.id);const div=document.createElement('div');
div.textContent=ev.time+'  '+ev.text;act.appendChild(div);}
while(act.children.length>300)act.removeChild(act.firstChild);
act.scrollTop=act.scrollHeight;}
catch(e){if(!pollErr){pollErr=true;const div=document.createElement('div');
div.textContent='⚠️ লাইভ log আসতেছে না, আবার চেষ্টা করতেছি...';act.appendChild(div);}}
finally{polling=false;}}
poll();setInterval(poll,1500);
</script></main></body></html>
"""

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, HOME_HTML, "text/html; charset=utf-8")
        elif path == "/health":
            self._send(200, json.dumps({"ok": True, "agent": "SHA ALI Agent",
                "features": ["call-voice-in-out", "camera", "vision", "browser", "live-activity", "tools"],
                "keys": {p: len(keys_for(p)) for p in ("gemini", "groq", "openrouter")}}))
        elif path == "/activity":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try: since = int(qs.get("since", ["0"])[0])
            except Exception: since = 0
            self._send(200, json.dumps({"ok": True, "seq": _ACTIVITY_SEQ[0], "events": activity_since(since)}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def do_POST(self):
        if self.path not in ("/chat", "/browser", "/vision"):
            return self._send(404, json.dumps({"ok": False, "error": "not found"}))
        limit = 7_000_000 if self.path == "/vision" else 20000
        try:
            length = min(int(self.headers.get("Content-Length") or 0), limit)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"ok": False, "error": "ভুল request"}))
        if self.path == "/browser":
            return self._send(200, json.dumps(browser_open(payload.get("url", "")), ensure_ascii=False))
        if self.path == "/vision":
            prompt = str(payload.get("prompt", "")).strip() or "এই ছবিতে কি আছে বাংলায় বলো।"
            result = vision_ask(str(payload.get("image", "")), prompt)
            if result.get("ok"):
                memory_save({"task": "ছবি: " + prompt, "ans": result.get("text", ""), "time": int(time.time())})
            return self._send(200, json.dumps(result, ensure_ascii=False))
        message = str(payload.get("message", "")).strip()
        if not message:
            return self._send(400, json.dumps({"ok": False, "error": "message খালি"}))
        log_event(f"💬 তুমি বললা: {message[:200]}")
        url_m = re.search(r"https?://\S+|(?:www\.)?[\w-]+\.(?:com|net|org|io|app|bd|ai|co)(?:/\S*)?", message)
        if url_m and (len(message) < 200):
            page = browser_open(url_m.group(0))
            if page.get("ok"):
                result = {"ok": True, "text": f"📄 {page['title']}\n{page['url']}\n\n{page['text'][:1200]}"}
            else:
                result = page
        else:
            result = ensemble(message)
        if result.get("ok"):
            log_event(f"🤖 উত্তর: {str(result.get('text',''))[:200]}")
            memory_save({"task": message, "ans": result.get("text", ""), "time": int(time.time())})
        self._send(200, json.dumps(result, ensure_ascii=False))

    def log_message(self, fmt, *args):
        print(fmt % args)

def poll_loop():
    while True:
        try: run_once()
        except Exception as e: print("ভুল:", e)
        time.sleep(int(os.getenv("POLL_SECONDS", "300")))

def serve():
    port = int(os.getenv("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"SHA ALI Agent ওয়েব চালু: http://0.0.0.0:{port}")
    server.serve_forever()

if __name__ == "__main__":
    print("SHA ALI Agent চালু. Gemini key:", len(keys_for("gemini")),
          "Groq:", len(keys_for("groq")), "OpenRouter:", len(keys_for("openrouter")))
    log_event("🚀 SHA ALI Agent চালু — চোখ কান মুখ হাত সব তৈরি")
    threading.Thread(target=poll_loop, daemon=True).start()
    serve()

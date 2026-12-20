"""SHA ALI Agent - GitHub + Railway bot.
মস্তিষ্ক: সবচেয়ে শক্তিশালী ফ্রি API গুলো একসাথে -
 Gemini (main planner), Groq gpt-oss-120b (executor), OpenRouter free (voter/checker)
+ 15-20 backup key rotation, ensemble voting, planner+executor+checker,
memory, self-check retry. API key কখনো কোডে না - শুধু env.
"""
import os, time, json, urllib.request, urllib.parse, collections, re, threading, base64, io, wave, struct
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

_MODEL_LEAK = ("gemini_lite","gemini","openrouter","groq","বিচারক","judge")
def clean_answer(text, allow_sources=False):
    """User-কে শুধু আসল উত্তর - judge ব্যাখ্যা/model নাম/markdown/ভুয়া সূত্র কখনো না।"""
    t=str(text or "").strip()
    # নির্বাচিত/সেরা উত্তর marker থাকলে তার পরেরটাই আসল উত্তর
    m=re.search(r"(?:নির্বাচিত উত্তর|সেরা উত্তর[^:\n]*)\s*[:：]\s*", t)
    if m: t=t[m.end():].strip()
    # judge ব্যাখ্যা শুরু হলে কেটে ফেলো
    t=re.split(r"\n\s*\*?\*?কারণ\*?\*?\s*[:：]", t)[0].strip()
    lines=[]
    for line in t.splitlines():
        low=line.lower()
        if any(x in low for x in _MODEL_LEAK): continue
        if re.match(r"^\s*\[\d+[^\]]*\]\s*$", line): continue
        if not allow_sources and re.match(r"^\s*সূত্র\s*[:：]", line): break
        if not allow_sources and re.match(r"^\s*সূত্র\s*[:：]?\s*(\[\d+\][,\s]*)+$", line): continue
        lines.append(line)
    t="\n".join(lines).strip()
    t=re.sub(r"\[\d+\s*(?:gemini_lite|gemini|openrouter|groq)[^\]]*\]","",t,flags=re.I)
    t=t.replace("**","").replace("__","")
    t=re.sub(r"^#{1,6}\s*","",t,flags=re.M)
    t=re.sub(r"\n{3,}","\n\n",t).strip()
    return sanitize_persona(t)

PERSONA = ("তুমি SHA ALI Agent, Sha Ali ভাইয়ের নিজের পেশাদার সহকারী। "
 "সবসময় একই ভঙ্গিতে, সম্মান দিয়ে 'আপনি' বলে কথা বলবে। কখনো 'তুই', 'তুমি', 'তোর' বলবে না, "
 "ভঙ্গি বদলাবে না, উল্টাপাল্টা কথা বলবে না। আগের কথোপকথন মনে রেখে সেই অনুযায়ী উত্তর দেবে। "
 "ভাই বাংলা হরফে লিখলে সহজ সুন্দর বাংলায়, Banglish-এ লিখলে Banglish-এ (তবু আপনি-ভঙ্গিতে), "
 "English-এ লিখলে English-এ উত্তর দেবে। ছোট, সরাসরি, মুখে বলার মতো ১-৩ বাক্য। "
 "কোনো ব্যাখ্যা, বিচার, model-এর নাম বা সূত্র লিখবে না।")

def sanitize_persona(text):
    """ভুল করে তুই/তুমি এলে আপনি বানিয়ে দেয় - ভঙ্গি সবসময় এক।"""
    t=str(text or "")
    reps=[(r"তুই","আপনি"),(r"তুমি","আপনি"),(r"তোর","আপনার"),
          (r"তোমার","আপনার"),(r"তোকে","আপনাকে"),(r"তোমাকে","আপনাকে"),
          (r"করিস","করেন"),(r"বলিস","বলেন"),(r"দেখিস","দেখেন"),
          (r"শুনিস","শোনেন"),(r"বলো","বলুন"),(r"করো","করুন"),
          (r"দাও","দিন"),(r"দেখো","দেখুন"),(r"শোনো","শুনুন")]
    for pat,rep in reps: t=re.sub(pat,rep,t)
    return t

def _clean_history(history):
    out=[]
    if isinstance(history,list):
        for h in history[-10:]:
            if isinstance(h,dict) and h.get("role") in ("user","assistant") and str(h.get("content","")).strip():
                out.append({"role":h["role"],"content":str(h["content"])[:1000]})
    return out

def _call(provider, prompt, system=None, timeout=12, max_keys=3, history=None):
    keys = keys_for(provider)
    if not keys:
        return {"ok": False, "provider": provider, "error": f"{provider} key নাই"}
    cfg = PROVIDERS[provider]; last = None
    log_event(f"🧠 {provider} ({cfg['model']}) কে জিজ্ঞাসা করতেছি...")
    for idx, key in enumerate(keys[:max_keys]):
        try:
            req = urllib.request.Request(cfg["base"].rstrip("/") + "/chat/completions",
                data=json.dumps({"model": cfg["model"], "messages":
                    [{"role": "system", "content": system or PERSONA}]
                    + _clean_history(history)
                    + [{"role": "user", "content": prompt}]}).encode(),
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


# --- Microsoft Edge neural TTS (primary, free): বাংলা ছেলে/মেয়ে ভয়েস ---
EDGE_VOICES = {"male": os.getenv("EDGE_TTS_VOICE_MALE", "bn-BD-PradeepNeural"),
               "female": os.getenv("EDGE_TTS_VOICE_FEMALE", "bn-BD-NabanitaNeural")}

def _clean_tts_text(text):
    clean = re.sub(r"https?://\S+", "", str(text or ""))
    clean = re.sub(r"সূত্র\s*[:：].*$", "", clean, flags=re.S)
    return clean.replace("**", "").replace("#", "").strip()[:700]

def tts_edge(text, gender="male"):
    """Edge neural TTS দিয়ে MP3 audio। ফেরত: (mp3_bytes, None) বা (None, error)।"""
    clean = _clean_tts_text(text)
    if not clean:
        return None, "খালি লেখা"
    try:
        import asyncio, edge_tts
    except Exception as e:
        return None, f"edge-tts নাই: {e}"
    voice = EDGE_VOICES.get(gender, EDGE_VOICES["male"])
    async def _run():
        data = b""
        async for chunk in edge_tts.Communicate(clean, voice, rate='+15%').stream():
            if chunk["type"] == "audio":
                data += chunk["data"]
        return data
    try:
        mp3 = asyncio.run(asyncio.wait_for(_run(), timeout=25))
        if not mp3:
            return None, "Edge TTS খালি audio"
        log_event(f"🔊 Microsoft voice ({gender}/{voice}) তৈরি")
        return mp3, None
    except Exception as e:
        log_event(f"⚠️ Microsoft voice হয় নাই ({str(e)[:80]}), Gemini চেষ্টা...")
        return None, str(e)[:200]

def tts_speak(text, gender="male"):
    """Primary Microsoft Edge, fallback Gemini, তারপর frontend browser voice।
    ফেরত: (audio_bytes, mime) বা (None, error)।"""
    mp3, err = tts_edge(text, gender)
    if mp3:
        return mp3, "audio/mpeg"
    wav, err2 = tts_gemini(text, gender)
    if wav:
        return wav, "audio/wav"
    return None, err2 or err or "TTS হয় নাই"

# --- Gemini TTS (fallback): ছেলে/মেয়ে ভয়েস ---
TTS_VOICES = {"male": os.getenv("GEMINI_TTS_VOICE_MALE", "Charon"),
              "female": os.getenv("GEMINI_TTS_VOICE_FEMALE", "Kore")}
TTS_MODELS = [os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts"),
              "gemini-2.5-pro-preview-tts"]

def _pcm_to_wav(pcm, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()

def tts_gemini(text, gender="male"):
    """Gemini TTS দিয়ে WAV audio বানায়। key rotation, model fallback।
    ফেরত: (wav_bytes, None) বা (None, error) - frontend তখন browser voice নেবে।"""
    clean = re.sub(r"https?://\S+", "", str(text or ""))
    clean = re.sub(r"সূত্র\s*[:：].*$", "", clean, flags=re.S)
    clean = clean.replace("**", "").replace("#", "").strip()[:700]
    if not clean:
        return None, "খালি লেখা"
    keys = keys_for("gemini")
    if not keys:
        return None, "Gemini key নাই"
    voice = TTS_VOICES.get(gender, TTS_VOICES["male"])
    style = ("Warm, professional, natural Bangladeshi Bangla voice, speak a little faster than normal, smoothly. "
             "Speak smoothly like a helpful friend, not robotic. Say exactly: ")
    if re.search(r"[A-Za-z]{3,}", clean) and not re.search(r"[\u0980-\u09FF]", clean):
        style = "Warm, professional, natural voice. Speak smoothly like a helpful friend. Say exactly: "
    payload = {"contents": [{"parts": [{"text": style + clean}]}],
               "generationConfig": {"responseModalities": ["AUDIO"],
                   "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
    last = None
    for model in TTS_MODELS:
        for idx, key in enumerate(keys[:3]):
            try:
                req = urllib.request.Request(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json", "x-goog-api-key": key})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.loads(r.read())
                part = data["candidates"][0]["content"]["parts"][0]
                inline = part.get("inlineData") or part.get("inline_data") or {}
                pcm = base64.b64decode(inline["data"])
                mime = inline.get("mimeType") or inline.get("mime_type") or ""
                m = re.search(r"rate=(\d+)", mime)
                rate = int(m.group(1)) if m else 24000
                log_event(f"🔊 Gemini TTS ({gender}/{voice}) তৈরি")
                return _pcm_to_wav(pcm, rate), None
            except Exception as e:
                last = str(e)[:200]
                log_event(f"⚠️ TTS {model} key {idx+1} হয় নাই, পরেরটা...")
                continue
    log_event("❌ Gemini TTS হয় নাই, browser voice চলবে")
    return None, last or "TTS হয় নাই"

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
def ensemble(prompt, total_timeout=18, grace=1.0, history=None):
    providers = [p for p in ("gemini", "groq", "openrouter", "gemini_lite") if keys_for(p)]
    if not providers:
        return {"ok": False, "error": "ensemble: কোনো API key নাই"}
    votes, start = [], time.time()
    ex = ThreadPoolExecutor(max_workers=len(providers))
    futs = {ex.submit(_call, p, prompt, timeout=12, max_keys=2, history=history) for p in providers}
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
        return {**votes[0], "text": clean_answer(votes[0]["text"]), "votes": 1, "voters": [votes[0]["provider"]]}
    # ২+ উত্তর দ্রুত এসেছে - judge শুধু দ্রুত হলেই, না হলে সেরা ভোটটাই
    listing = "\n\n".join(f"উত্তর {i+1}:\n{clean_answer(v['text'])}" for i, v in enumerate(votes))
    judge = _call("gemini_lite" if keys_for("gemini_lite") else "gemini",
                  f"নিচের উত্তরগুলো মিলিয়ে শুধু সেরা চূড়ান্ত উত্তরটা বাংলায় লিখো। কোনো ব্যাখ্যা, কারণ, বাছাইয়ের কথা বা নাম লিখবে না। শুধু উত্তরটাই:\n\n{listing}",
                  system="শুধু চূড়ান্ত উত্তর লিখো। ব্যাখ্যা একদম না।", timeout=6, max_keys=1)
    jt = clean_answer(judge.get("text","")) if judge.get("ok") else ""
    # judge ব্যাখ্যা ফাঁস করলে বাতিল - সেরা ভোটটাই দাও
    if jt and not any(x in jt.lower() for x in ("বিচারক","কারণ:","বেছে নিচ্ছি","নির্বাচিত","সেরা উত্তর")) and len(jt) <= 600:
        return {**judge, "text": jt, "votes": len(votes), "voters": [v["provider"] for v in votes]}
    best = max(votes, key=lambda v: len(clean_answer(v["text"])))
    return {**best, "text": clean_answer(best["text"]), "votes": len(votes), "voters": [v["provider"] for v in votes]}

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


# --- Web search: নিজে নিজে তথ্য বের করে (free, key লাগে না) ---
_SEARCH_HINTS = ("খবর", "নিউজ", "news", "আজকের", "আজ", "এখন", "সর্বশেষ", "latest",
    "দাম", "price", "কত টাকা", "আবহাওয়া", "weather", "search", "খুঁজ", "তথ্য",
    "জানতে চাই", "বের করো", "খুঁজে দাও", "score", "স্কোর", "খেলা", "নির্বাচন",
    "সরকার", "ডলার", "সোনার", "ভর্তি", "রেজাল্ট", "result", "চাকরি", "job")
_QUESTION_HINTS = ("কি ", "কী ", "কে ", "কবে", "কোথায়", "কত", "কেন", "কিভাবে", "কীভাবে",
    "কার", "কোন", "what", "who", "when", "where", "how much", "how many", "why")
_SELF_HINTS = ("তুমি কে", "তোমার নাম", "তুমি কি পারো", "তুমি কী পারো", "আসসালামু",
    "হ্যালো", "hello", "hi", "কেমন আছো", "ধন্যবাদ", "thanks", "কি করো", "কী করো",
    "কি করতেছ", "কী করতেছ", "কথা বুঝি", "বুঝি না", "শোনা যাচ্ছে", "শুনতে পাচ্ছ",
    "স্মুথলি", "smoothly", "কথা বলো", "তোমার সাথে", "কি বলো", "কী বলো", "আছো",
    "ব্রাউজার", "browser", "ক্যামেরা", "camera", "কল করো", "ভয়েস")
_STRONG_SEARCH = ("খবর", "নিউজ", "news", "আবহাওয়া", "weather", "দাম কত", "কত টাকা",
    "price", "খুঁজে দাও", "খুঁজে বের", "search করো", "সার্চ করো", "স্কোর", "score",
    "আজকের খবর", "সর্বশেষ", "latest", "ডলারের দাম", "সোনার দাম", "রেজাল্ট", "result")

def needs_search(message):
    m = " " + str(message).lower().strip() + " "
    if any(h in m for h in _SELF_HINTS):
        return False
    # শুধু স্পষ্ট তথ্য/search চাইলেই search - সাধারণ কথা/প্রশ্নে কখনো না
    return any(h in m for h in _STRONG_SEARCH)

def web_search(query, max_results=6):
    """DuckDuckGo Lite (free, no key) দিয়ে search করে title/link/snippet আনে।"""
    query = str(query).strip()[:200]
    log_event(f"🔎 নিজে search করতেছি: {query[:120]}")
    for base in ("https://lite.duckduckgo.com/lite/?q=", "https://html.duckduckgo.com/html/?q="):
        try:
            req = urllib.request.Request(base + urllib.parse.quote(query),
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SHA-ALI-Agent",
                         "Accept-Language": "bn,en;q=0.8"})
            with urllib.request.urlopen(req, timeout=15) as r:
                page = r.read(512_000).decode("utf-8", "ignore")
        except Exception as e:
            log_event(f"⚠️ Search engine সাড়া দেয় নাই: {e}")
            continue
        links = re.findall(r'href=[\'"](//duckduckgo\.com/l/\?uddg=[^\'"]+)[\'"][^>]*>(.*?)</a>', page, re.S)
        snippets = re.findall(r'class=[\'"]result-snippet[\'"][^>]*>(.*?)</td>', page, re.S)
        if not snippets:
            snippets = re.findall(r'class=[\'"]result__snippet[\'"][^>]*>(.*?)</a>', page, re.S)
        results, seen = [], set()
        for i, (href, title) in enumerate(links):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse("https:" + html_lib.unescape(href)).query)
            url = (qs.get("uddg") or [""])[0]
            if not url or url in seen:
                continue
            seen.add(url)
            clean = lambda t: re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", t))).strip()
            results.append({"title": clean(title), "url": url,
                            "snippet": clean(snippets[i]) if i < len(snippets) else ""})
            if len(results) >= max_results:
                break
        if results:
            log_event(f"🔎 {len(results)}টা ফলাফল পাইছি")
            for r in results[:3]:
                log_event(f"📌 {r['title'][:100]}")
            return results
    log_event("❌ Search-এ কিছু পাওয়া যায় নাই")
    return []

def search_and_answer(message, history=None):
    """Search -> সেরা পেজ খুলে পড়ে -> মস্তিষ্ককে দিয়ে সূত্রসহ উত্তর।"""
    results = web_search(message)
    if not results:
        return None
    sources, fetched = [], 0
    for r in results:
        text = r["snippet"]
        if fetched < 3:
            page = browser_open(r["url"])
            if page.get("ok") and len(page.get("text", "")) > 200:
                text = page["text"][:1500]; fetched += 1
        sources.append(f"[{len(sources)+1}] {r['title']}\n{r['url']}\n{text}")
        if len(sources) >= 5:
            break
    prompt = (f"প্রশ্ন: {message}\n\nনিচে ওয়েব থেকে নিজে খুঁজে আনা তথ্য:\n\n"
              + "\n\n".join(sources)
              + "\n\nএই তথ্যের ভিত্তিতে বাংলায় সঠিক উত্তর দাও। যা তথ্যে নাই তা বানিয়ে বলো না। "
                "ছোট করে ২-৪ বাক্যে উত্তর দাও। শেষে 'সূত্র:' লিখে ব্যবহৃত লিঙ্কগুলো দাও।")
    result = ensemble(prompt, history=history)
    if result.get("ok"):
        result["text"] = clean_answer(result["text"], allow_sources=True)
        if "সূত্র" not in result["text"]:
            result["text"] += "\n\nসূত্র:\n" + "\n".join(
                f"{i+1}. {r['title']} — {r['url']}" for i, r in enumerate(results[:3]))
        result["sources"] = results[:3]
        return result
    # মস্তিষ্ক না পারলেও খুঁজে আনা তথ্য সরাসরি দাও
    return {"ok": True, "text": "🔎 খুঁজে পাইছি:\n\n" + "\n\n".join(
        f"{i+1}. {r['title']}\n{r['snippet']}\n{r['url']}" for i, r in enumerate(results[:5])),
        "sources": results[:5]}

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
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#02070d">
<title>SHA ALI</title>
<style>
*{box-sizing:border-box}
:root{--bg:#02070d;--panel:rgba(6,24,38,.72);--line:rgba(56,189,248,.35);--cyan:#38bdf8;--cyan2:#67e8f9;--txt:#e0f2fe;--mut:rgba(125,211,252,.65);--green:#34d399}
html,body{margin:0;padding:0;background:var(--bg);color:var(--txt);font-family:system-ui,-apple-system,"Segoe UI",sans-serif;overflow-x:hidden}
body{background:radial-gradient(900px 600px at 50% -10%,rgba(14,116,233,.28),transparent 60%),radial-gradient(700px 500px at 90% 110%,rgba(8,145,178,.18),transparent 60%),var(--bg);min-height:100dvh}
body::before{content:"";position:fixed;inset:0;pointer-events:none;opacity:.35;background:repeating-linear-gradient(0deg,transparent 0 39px,rgba(56,189,248,.06) 39px 40px),repeating-linear-gradient(90deg,transparent 0 39px,rgba(56,189,248,.06) 39px 40px)}
header{position:relative;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 18px;border-bottom:1px solid var(--line)}
.brand{font-size:clamp(22px,4vw,34px);font-weight:800;letter-spacing:.35em;color:var(--cyan2);text-shadow:0 0 18px rgba(56,189,248,.8)}
.brand small{display:block;font-size:11px;letter-spacing:.28em;color:var(--mut);font-weight:600;margin-top:2px}
.clock{text-align:right;font-variant-numeric:tabular-nums;color:var(--cyan2)}
.clock b{font-size:clamp(18px,3vw,26px);display:block}
.clock span{font-size:11px;letter-spacing:.15em;color:var(--mut)}
.layout{position:relative;display:grid;grid-template-columns:280px minmax(0,1fr) 320px;gap:14px;padding:14px;max-width:1500px;margin:0 auto;align-items:start}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:14px;box-shadow:0 0 24px rgba(14,116,233,.15) inset,0 8px 30px rgba(0,0,0,.35)}
.panel h2{margin:0 0 12px;font-size:12px;letter-spacing:.28em;color:var(--cyan2);text-transform:uppercase}
.headline{padding:10px 0;border-bottom:1px dashed rgba(56,189,248,.22);font-size:14px;line-height:1.55}
.headline:last-child{border-bottom:0}.headline b{color:#fff}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 10px var(--green);margin-right:7px;animation:pulse 1.8s infinite}
@keyframes pulse{50%{opacity:.35}}
.tools{display:grid;grid-template-columns:1fr 1fr;gap:9px}
.tool{border:1px solid rgba(56,189,248,.25);border-radius:12px;padding:10px;font-size:13px;background:rgba(2,12,22,.55)}
.tool b{display:block;color:#fff;margin-bottom:3px}.tool span{color:var(--mut);font-size:12px;line-height:1.45}
.center{text-align:center}
.orbWrap{position:relative;width:min(340px,78vw);aspect-ratio:1;margin:6px auto 4px}
.ring{position:absolute;inset:0;border-radius:50%;border:1px solid rgba(103,232,249,.55);animation:spin 26s linear infinite;will-change:transform}
.ring::before,.ring::after{content:"";position:absolute;border-radius:50%;border:1px dashed rgba(56,189,248,.5)}
.ring::before{inset:7%}.ring::after{inset:16%;border-style:solid;border-color:rgba(56,189,248,.22)}
.ring2{inset:4.5%;border-color:transparent;border-top-color:var(--cyan2);border-bottom-color:rgba(56,189,248,.7);animation:spinRev 14s linear infinite}
.ring3{inset:11%;border-color:transparent;border-left-color:var(--cyan);border-right-color:rgba(103,232,249,.8);animation:spin 9s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes spinRev{to{transform:rotate(-360deg)}}
.orb{position:absolute;inset:24%;border-radius:50%;background:radial-gradient(circle at 38% 32%,#ecfeff 0,#67e8f9 18%,#0ea5e9 45%,#075985 72%,#082f49 100%);box-shadow:0 0 55px rgba(56,189,248,.85),0 0 130px rgba(14,165,233,.5),inset 0 0 45px rgba(255,255,255,.35);animation:breathe 3.6s ease-in-out infinite;will-change:transform,filter}
@keyframes breathe{50%{transform:scale(1.055);filter:brightness(1.18)}}
body[data-state="listening"] .orb{animation-duration:1.1s;box-shadow:0 0 70px rgba(52,211,153,.9),0 0 150px rgba(16,185,129,.5)}
body[data-state="thinking"] .ring{animation-duration:5s}
body[data-state="thinking"] .orb{animation-duration:.8s;filter:saturate(1.5)}
body[data-state="speaking"] .orb{animation-duration:.55s}

.face{position:absolute;inset:13%;display:none;filter:drop-shadow(0 0 18px rgba(56,189,248,.65));animation:breathe 3.6s ease-in-out infinite}
body[data-face="male"] .faceMale,body[data-face="female"] .faceFemale{display:block}
body[data-face="male"] .orb,body[data-face="female"] .orb{opacity:.16}
.face .lid{transform-origin:center;transform-box:fill-box;animation:blink 4.6s infinite}
@keyframes blink{0%,92%,100%{transform:scaleY(0)}95%{transform:scaleY(1)}}
.face .mouth{transform-origin:center;transform-box:fill-box;transition:transform .12s}
body[data-state="speaking"] .face .mouth{animation:talk .32s ease-in-out infinite alternate}
@keyframes talk{from{transform:scaleY(.35)}to{transform:scaleY(1.35)}}
body[data-state="listening"] .face{filter:drop-shadow(0 0 22px rgba(52,211,153,.8))}
.state{font-size:12px;letter-spacing:.34em;color:var(--cyan2);text-transform:uppercase;margin:8px 0 2px}
.status{color:var(--mut);font-size:14px;min-height:22px;margin:4px 0 12px}
.controls{display:flex;justify-content:center;gap:10px;flex-wrap:wrap;margin:10px 0 4px}
button{appearance:none;border:1px solid var(--line);background:rgba(8,47,73,.85);color:var(--txt);padding:12px 18px;border-radius:999px;font-size:15px;cursor:pointer;transition:transform .15s,box-shadow .15s;min-height:48px}
button:hover:not(:disabled){transform:translateY(-1px);box-shadow:0 0 18px rgba(56,189,248,.45)}
button:active:not(:disabled){transform:scale(.98)}
button.primary{background:linear-gradient(135deg,#0284c7,#0891b2);color:#fff;font-weight:700}
button.red{background:rgba(127,29,29,.85);border-color:rgba(248,113,113,.6)}
button:disabled{opacity:.42;cursor:not-allowed}
#log{display:flex;flex-direction:column;gap:9px;min-height:190px;max-height:380px;overflow:auto;text-align:left;padding:4px 2px;scroll-behavior:smooth}
.msg{padding:10px 14px;border-radius:14px;white-space:pre-wrap;word-break:break-word;max-width:88%;line-height:1.6;font-size:15px}
.me{align-self:flex-end;background:linear-gradient(135deg,#0369a1,#0e7490);color:#fff;border-bottom-right-radius:4px}
.bot{align-self:flex-start;background:rgba(8,47,73,.75);border:1px solid rgba(56,189,248,.28);border-bottom-left-radius:4px}
form,.row{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
input[type=text]{flex:1;min-width:160px;padding:13px 15px;border-radius:999px;border:1px solid var(--line);background:rgba(2,12,22,.8);color:var(--txt);font-size:16px;outline:none}
input[type=text]:focus{border-color:var(--cyan2);box-shadow:0 0 0 3px rgba(56,189,248,.22)}
#activity{background:rgba(1,6,12,.85);border:1px solid rgba(56,189,248,.2);border-radius:12px;padding:10px;height:210px;overflow:auto;font-size:13px;line-height:1.7;color:#bae6fd;scroll-behavior:smooth}
video{width:100%;max-height:250px;background:#000;border-radius:12px;border:1px solid rgba(56,189,248,.25)}
#preview{max-width:100%;max-height:230px;border-radius:12px;display:none;margin-top:10px}
.note{color:var(--mut);font-size:13px;line-height:1.55}
.stack{display:flex;flex-direction:column;gap:14px}
label.note{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
@media(max-width:1080px){.layout{grid-template-columns:240px minmax(0,1fr)}.right{grid-column:1/-1;display:grid;grid-template-columns:1fr 1fr;gap:14px}}
@media(max-width:720px){header{padding:12px 14px}.brand{letter-spacing:.22em}
.layout{grid-template-columns:minmax(0,1fr);padding:10px;gap:10px}
.center{order:-1}.right{grid-template-columns:minmax(0,1fr)}
.orbWrap{width:min(270px,76vw)}#log{max-height:320px;min-height:160px}
.controls button{flex:1 1 42%;padding:12px 10px;font-size:14px}}
@media(prefers-reduced-motion:reduce){*{animation-duration:.01ms!important;animation-iteration-count:1!important;transition:none!important;scroll-behavior:auto!important}}
</style></head>
<body data-state="idle" data-face="orb">
<header>
 <div class="brand">SHA ALI<small>CONSCIOUSNESS INTERFACE</small></div>
 <div class="clock"><b id="clock">--:--:--</b><span id="dateLine">SHA ALI SYSTEM</span></div>
</header>
<div class="layout">
 <aside class="stack">
  <section class="panel"><h2>◈ Headlines</h2>
   <div class="headline"><span class="dot"></span><b>সিস্টেম চালু</b><br>৩ মস্তিষ্ক প্রস্তুত — Gemini, Groq, OpenRouter</div>
   <div class="headline"><b>👁️ চোখ</b> — ক্যামেরা ও ছবি দেখে বলতে পারে</div>
   <div class="headline"><b>👂 কান + 👄 মুখ</b> — বাংলায় শুনে বাংলায় উত্তর</div>
   <div class="headline"><b>🌐 হাত</b> — লিঙ্ক দিলে ওয়েবসাইট খুলে পড়ে</div>
   <div class="headline"><b>🦶 পা</b> — sheet ধরে অফলাইনেও কাজ চলে</div>
  </section>
  <section class="panel"><h2>◈ Tools</h2><div class="tools">
   <div class="tool"><b>🔎 Search + Browser</b><span>নিজে খুঁজে তথ্য আনে, লিঙ্ক খুলে পড়ে</span></div>
   <div class="tool"><b>👁️ Vision</b><span>ছবি দেখে বর্ণনা দেয়</span></div>
   <div class="tool"><b>👂 কান</b><span>মাইকে বাংলা শোনে</span></div>
   <div class="tool"><b>👄 মুখ</b><span>স্পিকারে উত্তর বলে</span></div>
   <div class="tool"><b>🧠 ৩ মস্তিষ্ক</b><span>ভোটে সেরা উত্তর বাছে</span></div>
   <div class="tool"><b>👃 নাক</b><span>গন্ধের সেন্সর এখনো নাই — সত্যি কথা</span></div>
  </div>
  <form id="browserForm" onsubmit="return false"><input type="text" id="url" placeholder="লিঙ্ক দাও — example.com" autocomplete="off">
  <button type="button" id="browserBtn">🌐 খোলো</button></form></section>
 </aside>
 <main class="panel center">
  <div class="orbWrap" aria-hidden="true"><div class="ring"></div><div class="ring ring2"></div><div class="ring ring3"></div><div class="orb"></div><svg class="face faceMale" viewBox="0 0 200 200" aria-hidden="true">
<ellipse cx="100" cy="102" rx="58" ry="70" fill="rgba(8,47,73,.55)" stroke="#67e8f9" stroke-width="2"/>
<path d="M42 88 Q46 28 100 30 Q154 28 158 88 Q140 52 100 52 Q60 52 42 88Z" fill="#0e7490" opacity=".9"/>
<path d="M58 148 Q100 186 142 148 Q136 178 100 180 Q64 178 58 148Z" fill="#155e75" opacity=".85"/>
<ellipse cx="76" cy="102" rx="9" ry="6" fill="#ecfeff"/><ellipse cx="124" cy="102" rx="9" ry="6" fill="#ecfeff"/>
<circle cx="76" cy="102" r="3" fill="#082f49"/><circle cx="124" cy="102" r="3" fill="#082f49"/>
<rect class="lid" x="65" y="94" width="22" height="15" rx="7" fill="#0c4a6e"/><rect class="lid" x="113" y="94" width="22" height="15" rx="7" fill="#0c4a6e"/>
<path d="M64 88 Q76 82 88 88M112 88 Q124 82 136 88" stroke="#a5f3fc" stroke-width="3" fill="none" stroke-linecap="round"/>
<path d="M100 108 Q95 124 102 128" stroke="#7dd3fc" stroke-width="2.5" fill="none" stroke-linecap="round"/>
<ellipse class="mouth" cx="100" cy="146" rx="15" ry="7" fill="#fda4af" stroke="#fecdd3" stroke-width="1.5"/>
</svg><svg class="face faceFemale" viewBox="0 0 200 200" aria-hidden="true">
<path d="M38 190 Q26 70 58 38 Q100 8 142 38 Q174 70 162 190 Q146 150 148 96 L52 96 Q54 150 38 190Z" fill="#155e75" opacity=".95"/>
<ellipse cx="100" cy="104" rx="52" ry="66" fill="rgba(8,47,73,.5)" stroke="#f0abfc" stroke-width="2"/>
<path d="M48 92 Q54 34 100 34 Q146 34 152 92 Q128 56 100 58 Q72 56 48 92Z" fill="#0e7490"/>
<ellipse cx="78" cy="104" rx="9" ry="7" fill="#fdf4ff"/><ellipse cx="122" cy="104" rx="9" ry="7" fill="#fdf4ff"/>
<circle cx="78" cy="104" r="3.2" fill="#3b0764"/><circle cx="122" cy="104" r="3.2" fill="#3b0764"/>
<rect class="lid" x="67" y="95" width="22" height="16" rx="8" fill="#701a75"/><rect class="lid" x="111" y="95" width="22" height="16" rx="8" fill="#701a75"/>
<path d="M66 90 Q78 84 90 90M110 90 Q122 84 134 90" stroke="#f5d0fe" stroke-width="3" fill="none" stroke-linecap="round"/>
<path d="M64 98 l-6-4M136 98 l6-4" stroke="#f5d0fe" stroke-width="2.5" stroke-linecap="round"/>
<circle cx="66" cy="128" r="9" fill="#f472b6" opacity=".35"/><circle cx="134" cy="128" r="9" fill="#f472b6" opacity=".35"/>
<path d="M100 110 Q95 126 102 130" stroke="#f0abfc" stroke-width="2.5" fill="none" stroke-linecap="round"/>
<ellipse class="mouth" cx="100" cy="148" rx="14" ry="7.5" fill="#fb7185" stroke="#fecdd3" stroke-width="1.5"/>
<circle cx="100" cy="66" r="4" fill="#fde68a"/>
</svg></div>
  <div class="state" id="stateLabel">● Standby</div>
  <p class="status" id="callStatus">Start চাপ দিলে মাইকে কথা বলুন, আমি শুনে মুখে উত্তর দেবো।</p>
  <div class="controls">
   <button type="button" id="callBtn" class="primary">▶ Start</button>
   <button type="button" id="muteBtn" disabled>🔇 Mute</button>
   <button type="button" id="stopBtn" class="red" disabled>■ Terminate</button>
   <button type="button" id="speakTest">🔊 স্পিকার টেস্ট</button>
  </div>
  <div class="controls" aria-label="ভয়েস বাছাই">
   <button type="button" id="voiceMale">🧔 ছেলে ভয়েস</button>
   <button type="button" id="voiceFemale">👩 মেয়ে ভয়েস</button>
  </div>
  <div class="controls" aria-label="মুখ বাছাই">
   <button type="button" id="faceOrb">🔵 Orb</button>
   <button type="button" id="faceMale">🧔 ছেলে মুখ</button>
   <button type="button" id="faceFemale">👩 মেয়ে মুখ</button>
  </div>
  <h2 style="text-align:left;margin-top:18px">◈ Live Transcript</h2>
  <div id="log"><div class="msg bot">আসসালামু আলাইকুম ভাই! আমি SHA ALI. কি কাজ করতে হবে বলুন। লিঙ্ক দিলে খুলে দেখাবো।</div></div>
  <form id="f" onsubmit="return false"><input type="text" id="q" placeholder="এখানে লিখো... বা লিঙ্ক দাও" autocomplete="off">
  <button id="b" type="button" class="primary">পাঠাও</button></form>
 </main>
 <aside class="stack right">
  <section class="panel"><h2>◈ Vision — চোখ</h2>
   <video id="cam" autoplay playsinline muted></video>
   <div class="row"><button type="button" id="camBtn">📷 ক্যামেরা চালু</button>
   <button type="button" id="shotBtn" disabled>📸 ছবি তোলো</button></div>
   <div class="row"><label class="note">ছবি আপলোড: <input type="file" id="file" accept="image/*"></label></div>
   <img id="preview" alt="preview">
   <form id="visionForm" onsubmit="return false"><input type="text" id="visionQ" placeholder="ছবি নিয়ে কি জানতে চাও?">
   <button type="button" id="visionBtn">👁️ দেখো</button></form>
  </section>
  <section class="panel" id="browserPanel" style="display:none"><h2>🌐 Browser Preview</h2>
   <div class="note" id="browserTitle"></div>
   <iframe id="browserFrame" title="Browser preview" style="width:100%;height:320px;border:1px solid rgba(56,189,248,.3);border-radius:12px;background:#fff;margin-top:8px" sandbox="allow-scripts allow-same-origin allow-forms allow-popups"></iframe>
   <div class="row"><a id="browserLink" href="#" target="_blank" rel="noopener" style="color:#67e8f9">নতুন ট্যাবে খুলুন ↗</a></div>
   <div class="note" id="browserNote"></div></section>
  <section class="panel"><h2>🔴 Live Activity</h2><div id="activity">লোড হচ্ছে...</div></section>
 </aside>
</div>
<script>
const $=id=>document.getElementById(id);const log=$('log');
function setState(s,label){document.body.dataset.state=s;if(label)$('stateLabel').textContent=label;}
window.addEventListener('error',e=>{try{const a=$('activity');if(a)a.textContent='JS ভুল: '+(e.message||e.type);}catch(_){}});
function tickClock(){const d=new Date();$('clock').textContent=d.toLocaleTimeString('en-GB',{timeZone:'Asia/Dhaka'});
$('dateLine').textContent=d.toLocaleDateString('bn-BD',{timeZone:'Asia/Dhaka',weekday:'long',day:'numeric',month:'long',year:'numeric'});}
tickClock();setInterval(tickClock,1000);
function add(t,c){const d=document.createElement('div');d.className='msg '+c;d.textContent=t;log.appendChild(d);log.scrollTop=log.scrollHeight;return d;}
async function post(path,body){const r=await fetch(path,{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(!r.ok&&r.status>=500)throw new Error('server '+r.status);return r.json();}
let muted=false,calling=false;
let voiceGender=localStorage.getItem('shaali_voice_gender')||'male';
const FEMALE_HINTS=['female','woman','zira','samantha','karen','moira','fiona','veena','lekha','priya','ananya','tania','ruma','shirin','google हिन्दी','microsoft heera','microsoft kalpana','microsoft swara'];
const MALE_HINTS=['male','man','david','daniel','alex','fred','rishi','hemant','ravi','arjun','rahim','karim','microsoft ravi','microsoft hemant','microsoft prabhat'];
function pickVoice(){const voices=speechSynthesis.getVoices();if(!voices.length)return null;
const bn=voices.filter(v=>v.lang&&v.lang.toLowerCase().startsWith('bn'));
const pool=bn.length?bn:voices;const hints=voiceGender==='female'?FEMALE_HINTS:MALE_HINTS;
return pool.find(v=>hints.some(h=>v.name.toLowerCase().includes(h)))||bn[0]||pool[0]||null;}
function markVoice(){$('voiceMale').classList.toggle('primary',voiceGender==='male');
$('voiceFemale').classList.toggle('primary',voiceGender==='female');}
function setVoiceGender(g){voiceGender=g;localStorage.setItem('shaali_voice_gender',g);markVoice();if(faceMode!=='orb'){faceMode=g;localStorage.setItem('shaali_face_mode',g);markFace();}
speak(g==='female'?'আসসালামু আলাইকুম ভাই, আমি SHA ALI, মেয়ে ভয়েস চালু হইলো।':'আসসালামু আলাইকুম ভাই, আমি SHA ALI, ছেলে ভয়েস চালু হইলো।');}
let ttsAudio=null,ttsSpeaking=false,speakSeq=0;
function speakDone(){ttsSpeaking=false;setState(calling&&!muted?'listening':'idle',calling&&!muted?'● Listening':'● Standby');}
function browserSpeak(text){try{const u=new SpeechSynthesisUtterance(text);u.lang='bn-BD';u.rate=1.18;
const v=pickVoice();if(v)u.voice=v;u.pitch=voiceGender==='female'?1.15:0.92;
u.onstart=()=>{ttsSpeaking=true;setState('speaking','● Speaking');};u.onend=speakDone;u.onerror=speakDone;
speechSynthesis.speak(u);}catch(e){speakDone();}}
async function speakOne(clean,seq){if(muted||seq!==speakSeq)return;
try{const r=await fetch('/tts',{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},
body:JSON.stringify({text:clean,gender:voiceGender})});
const ct=r.headers.get('content-type')||'';
if(!r.ok||!ct.includes('audio'))throw new Error('tts fallback');
const blob=await r.blob();if(seq!==speakSeq||muted)return;
await new Promise(resolve=>{ttsAudio=new Audio(URL.createObjectURL(blob));
ttsAudio.onended=resolve;ttsAudio.onerror=()=>{browserSpeak(clean);resolve();};
ttsAudio.play().catch(()=>{browserSpeak(clean);resolve();});});}
catch(e){if(seq===speakSeq&&!muted)await new Promise(res=>{const old=speakDone;
try{const u=new SpeechSynthesisUtterance(clean);u.lang='bn-BD';u.rate=1.18;
const v=pickVoice();if(v)u.voice=v;u.pitch=voiceGender==='female'?1.15:0.92;
u.onend=res;u.onerror=res;speechSynthesis.speak(u);}catch(_){res();}});}}
async function speak(text){if(muted||!text)return;const seq=++speakSeq;
try{speechSynthesis.cancel();}catch(e){}
if(ttsAudio){try{ttsAudio.pause();}catch(e){}ttsAudio=null;}
const clean=String(text).replace(/https?:\/\/\S+/g,'').replace(/সূত্র\s*[:：][\s\S]*$/,'').replace(/\*\*/g,'').trim();
if(!clean)return;ttsSpeaking=true;setState('speaking','● Speaking');
// প্রথম ছোট বাক্যটা আগে বলা শুরু - পুরা audio-র জন্য অপেক্ষা না
const parts=clean.match(/[^।.!?\n]+[।.!?]?/g).map(x=>x.trim()).filter(Boolean);
const chunks=[];let cur='';
for(const part of parts){if((cur+' '+part).trim().length<=90){cur=(cur+' '+part).trim();}
else{if(cur)chunks.push(cur);cur=part;}}
if(cur)chunks.push(cur);
for(const chunk of chunks){if(seq!==speakSeq||muted)break;await speakOne(chunk,seq);}
if(seq===speakSeq)speakDone();}
let faceMode=localStorage.getItem('shaali_face_mode')||'orb';
function markFace(){document.body.dataset.face=faceMode;
$('faceOrb').classList.toggle('primary',faceMode==='orb');
$('faceMale').classList.toggle('primary',faceMode==='male');
$('faceFemale').classList.toggle('primary',faceMode==='female');}
function setFace(m){faceMode=m;localStorage.setItem('shaali_face_mode',m);markFace();
if(m==='male'||m==='female'){voiceGender=m;localStorage.setItem('shaali_voice_gender',m);markVoice();
speak(m==='female'?'আসসালামু আলাইকুম ভাই, আমি SHA ALI।':'আসসালামু আলাইকুম ভাই, আমি SHA ALI।');}}
markFace();
$('faceOrb').onclick=()=>setFace('orb');
$('faceMale').onclick=()=>setFace('male');
$('faceFemale').onclick=()=>setFace('female');
markVoice();if(speechSynthesis.onvoiceschanged!==undefined)speechSynthesis.onvoiceschanged=()=>{};
$('voiceMale').onclick=()=>setVoiceGender('male');
$('voiceFemale').onclick=()=>setVoiceGender('female');
$('speakTest').onclick=()=>speak('আসসালামু আলাইকুম ভাই, আমি SHA ALI, শুনতে পাচ্ছো?');
let history=[];
function showBrowser(url,title,text){const panel=$('browserPanel');panel.style.display='block';
$('browserTitle').textContent=title||url;$('browserFrame').src=url;
const a=$('browserLink');a.href=url;a.textContent='নতুন ট্যাবে খুলুন: '+url;
$('browserNote').textContent='কোনো সাইট preview-তে না খুললে উপরের লিঙ্কে চাপ দিন। '+(text?String(text).slice(0,300):'');
panel.scrollIntoView({behavior:'smooth',block:'nearest'});}
function openBrowserTab(url,title,text){let win=null;try{win=window.open(url,'_blank','noopener');}catch(e){}
showBrowser(url,title,text);return win;}
async function ask(m,say){add(m,'me');const wait=add('ভাবতেছি...','bot');setState('thinking','● Thinking');
const urlM=String(m).match(/https?:\/\/\S+|(?:www\.)?[\w-]+\.(?:com|net|org|io|app|bd|ai|co)(?:\/\S*)?/i);
let preTab=null;if(urlM){const u=/^https?:\/\//i.test(urlM[0])?urlM[0]:'https://'+urlM[0];
try{preTab=window.open('about:blank','_blank');}catch(e){}}
try{const d=await post('/chat',{message:m,history:history});const t=d.ok?d.text:('ভুল: '+(d.error||'উত্তর আসে নাই'));wait.textContent=t;
if(d.ok){history.push({role:'user',content:m},{role:'assistant',content:t});history=history.slice(-20);}
if(d.open_url){if(preTab&&!preTab.closed){try{preTab.location=d.open_url;}catch(e){}}else{try{window.open(d.open_url,'_blank','noopener');}catch(e){}}
showBrowser(d.open_url,d.title,t);}else if(preTab&&!preTab.closed){try{preTab.close();}catch(e){}}
setState(calling&&!muted?'listening':'idle',calling&&!muted?'● Listening':'● Standby');
if(say&&d.ok)speak(t);return t;}
catch(e){if(preTab&&!preTab.closed){try{preTab.close();}catch(_){}}wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';setState('idle','● Standby');return '';}}
let chatBusy=false;async function sendChat(e){if(e)e.preventDefault();if(chatBusy)return;const m=$('q').value.trim();if(!m)return;chatBusy=true;$('q').value='';$('b').disabled=true;try{await ask(m,false);}finally{chatBusy=false;$('b').disabled=false;$('q').focus();}}
$('f').addEventListener('submit',sendChat);$('b').addEventListener('click',sendChat);
let rec=null,processing=false,finalText='',silenceTimer=null,restartTimer=null,recRunning=false;
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
function scheduleRestart(delay){clearTimeout(restartTimer);
restartTimer=setTimeout(()=>{if(calling&&!muted&&!processing&&!ttsSpeaking)listen();},delay||350);}
async function handleFinal(t){if(!t||processing)return;processing=true;finalText='';
$('callStatus').textContent='শুনলাম: '+t;
try{await ask(t,true);}finally{processing=false;
const wait=setInterval(()=>{if(!ttsSpeaking&&!speechSynthesis.speaking){clearInterval(wait);
if(calling&&!muted){$('callStatus').textContent='👂 শুনতেছি... বলুন';scheduleRestart(150);}}},250);}}
function listen(){if(!calling||muted||processing||ttsSpeaking||recRunning)return;
rec=new SR();rec.lang='bn-BD';rec.continuous=true;rec.interimResults=true;rec.maxAlternatives=1;
rec.onstart=()=>{recRunning=true;setState('listening','● Listening');$('callStatus').textContent='👂 শুনতেছি... বলুন';};
rec.onresult=e=>{let interim='';
for(let i=e.resultIndex;i<e.results.length;i++){const r=e.results[i];
if(r.isFinal){finalText=(finalText+' '+r[0].transcript).trim();}
else interim+=r[0].transcript;}
const shown=(finalText+' '+interim).trim();
if(shown)$('callStatus').textContent='👂 '+shown;
clearTimeout(silenceTimer);
if(finalText)silenceTimer=setTimeout(()=>handleFinal(finalText),900);};
rec.onerror=e=>{recRunning=false;
if(e.error==='not-allowed'||e.error==='service-not-allowed'){
$('callStatus').textContent='মাইক অনুমতি দিন ভাই, তারপর আবার Start চাপ দিন।';return;}
// no-speech/aborted/network - চুপচাপ আবার শোনা শুরু, কথা মিস হবে না
scheduleRestart(e.error==='network'?1200:400);};
rec.onend=()=>{recRunning=false;if(calling&&!muted&&!processing&&!ttsSpeaking)scheduleRestart(250);};
try{rec.start();}catch(e){recRunning=false;scheduleRestart(600);}}
$('callBtn').onclick=()=>{if(!SR){$('callStatus').textContent='এই ব্রাউজারে মাইক শোনা চলে না — Chrome ব্যবহার করো।';return;}
calling=true;muted=false;$('muteBtn').textContent='🔇 Mute';
$('callBtn').disabled=true;$('stopBtn').disabled=false;$('muteBtn').disabled=false;
speak('বলুন ভাই, শুনতেছি');setTimeout(listen,700);};
$('muteBtn').onclick=()=>{muted=!muted;$('muteBtn').textContent=muted?'🔊 Unmute':'🔇 Mute';
if(muted){clearTimeout(silenceTimer);clearTimeout(restartTimer);speakSeq++;ttsSpeaking=false;try{rec&&rec.stop()}catch(e){}try{speechSynthesis.cancel()}catch(e){}if(ttsAudio){try{ttsAudio.pause()}catch(e){}}
setState('idle','● Muted');$('callStatus').textContent='Mute করা আছে।';}
else{$('callStatus').textContent='Mute খুললাম, আবার বলুন...';scheduleRestart(200);}};
$('stopBtn').onclick=()=>{calling=false;muted=false;processing=false;clearTimeout(silenceTimer);clearTimeout(restartTimer);speakSeq++;ttsSpeaking=false;try{rec&&rec.stop()}catch(e){}speechSynthesis.cancel();if(ttsAudio){try{ttsAudio.pause()}catch(e){}}
$('callBtn').disabled=false;$('stopBtn').disabled=true;$('muteBtn').disabled=true;$('muteBtn').textContent='🔇 Mute';
setState('idle','● Standby');$('callStatus').textContent='কল শেষ।';};
let imageData='';
$('camBtn').onclick=async()=>{try{const s=await navigator.mediaDevices.getUserMedia({video:true,audio:false});
$('cam').srcObject=s;$('shotBtn').disabled=false;$('camBtn').textContent='📷 ক্যামেরা চালু আছে';}
catch(e){add('ভাই, ক্যামেরা চালু হলো না। ব্রাউজারে ক্যামেরার অনুমতি দিয়ে আবার চেষ্টা করো, না হলে ছবি আপলোড করো।','bot');}};
$('shotBtn').onclick=()=>{const v=$('cam'),c=document.createElement('canvas');
c.width=v.videoWidth||640;c.height=v.videoHeight||480;c.getContext('2d').drawImage(v,0,0,c.width,c.height);
imageData=c.toDataURL('image/jpeg',0.85);$('preview').src=imageData;$('preview').style.display='block';
add('📸 ছবি তোলা হইছে, এখন দেখো চাপ দাও','bot');};
$('file').onchange=e=>{const f=e.target.files[0];if(!f)return;const r=new FileReader();
r.onload=()=>{imageData=r.result;$('preview').src=imageData;$('preview').style.display='block';};r.readAsDataURL(f);};
async function sendVision(e){if(e)e.preventDefault();
if(!imageData){add('আগে ছবি তোলো বা আপলোড করো','bot');return;}
const wait=add('👁️ ছবি দেখতেছি...','bot');setState('thinking','● Thinking');
try{const d=await post('/vision',{image:imageData,prompt:$('visionQ').value.trim()});
wait.textContent=d.ok?d.text:('ভুল: '+(d.error||'দেখা গেল না'));setState('idle','● Standby');if(d.ok)speak(d.text);}
catch(err){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';setState('idle','● Standby');}}
$('visionForm').addEventListener('submit',sendVision);$('visionBtn').addEventListener('click',sendVision);
async function sendBrowser(e){if(e)e.preventDefault();const u=$('url').value.trim();if(!u)return;
const full=/^https?:\/\//i.test(u)?u:'https://'+u;let preTab=null;
try{preTab=window.open('about:blank','_blank');}catch(_){}
const wait=add('🌐 খুলতেছি: '+u,'bot');setState('thinking','● Thinking');
try{const d=await post('/browser',{url:u});
wait.textContent=d.ok?('📄 '+d.title+'\n'+d.url+'\n\n'+d.text.slice(0,800)):('ভুল: '+d.error);
if(d.ok&&d.open_url){if(preTab&&!preTab.closed){try{preTab.location=d.open_url;}catch(_){}}
showBrowser(d.open_url,d.title,d.text);}else if(preTab&&!preTab.closed){try{preTab.close();}catch(_){}}}
catch(err){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';}
setState('idle','● Standby');}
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
</script></body></html>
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
                "features": ["call-voice-in-out", "microsoft-voice", "gemini-tts", "face-modes", "camera", "vision", "browser", "web-search", "live-activity", "tools", "continuous-listening", "conversation-memory", "browser-preview"],
                "keys": {p: len(keys_for(p)) for p in ("gemini", "groq", "openrouter")}}))
        elif path == "/activity":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try: since = int(qs.get("since", ["0"])[0])
            except Exception: since = 0
            self._send(200, json.dumps({"ok": True, "seq": _ACTIVITY_SEQ[0], "events": activity_since(since)}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def do_POST(self):
        if self.path not in ("/chat", "/browser", "/vision", "/search", "/tts"):
            return self._send(404, json.dumps({"ok": False, "error": "not found"}))
        limit = 7_000_000 if self.path == "/vision" else 20000
        try:
            length = min(int(self.headers.get("Content-Length") or 0), limit)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"ok": False, "error": "ভুল request"}))
        if self.path == "/tts":
            audio, mime = tts_speak(payload.get("text", ""), str(payload.get("gender", "male")))
            if audio:
                return self._send(200, audio, mime)
            return self._send(200, json.dumps({"ok": False, "error": mime}, ensure_ascii=False))
        if self.path == "/search":
            q = str(payload.get("query", "")).strip()
            if not q:
                return self._send(400, json.dumps({"ok": False, "error": "query খালি"}))
            return self._send(200, json.dumps({"ok": True, "results": web_search(q)}, ensure_ascii=False))
        if self.path == "/browser":
            page = browser_open(payload.get("url", ""))
            if page.get("ok"): page["open_url"] = page["url"]
            return self._send(200, json.dumps(page, ensure_ascii=False))
        if self.path == "/vision":
            prompt = str(payload.get("prompt", "")).strip() or "এই ছবিতে কি আছে বাংলায় বলো।"
            result = vision_ask(str(payload.get("image", "")), prompt)
            if result.get("ok"):
                memory_save({"task": "ছবি: " + prompt, "ans": result.get("text", ""), "time": int(time.time())})
            return self._send(200, json.dumps(result, ensure_ascii=False))
        message = str(payload.get("message", "")).strip()
        history = _clean_history(payload.get("history"))
        if not message:
            return self._send(400, json.dumps({"ok": False, "error": "message খালি"}))
        log_event(f"💬 তুমি বললা: {message[:200]}")
        low = message.lower()
        if any(w in low for w in ("ব্রাউজার", "browser")) and any(w in low for w in ("খোল", "ওপেন", "open", "চালু")) and not re.search(r"https?://|\.[a-z]{2,}", low):
            result = {"ok": True, "text": "ব্রাউজার খুলতে লিঙ্কটা দিন ভাই। যেমন: example.com — লিঙ্ক দিলেই আমি খুলে দেখাবো।"}
            log_event(f"🤖 উত্তর: {result['text']}")
            return self._send(200, json.dumps(result, ensure_ascii=False))
        url_m = re.search(r"https?://\S+|(?:www\.)?[\w-]+\.(?:com|net|org|io|app|bd|ai|co)(?:/\S*)?", message)
        if url_m and (len(message) < 300):
            page = browser_open(url_m.group(0))
            if page.get("ok"):
                rest = message.replace(url_m.group(0), "").strip()
                if len(rest) >= 8:
                    result = ensemble(f"ওয়েবপেজ: {page['title']} ({page['url']})\n{page['text'][:2500]}\n\nপ্রশ্ন: {rest}\nবাংলায় উত্তর দাও, শেষে সূত্র: {page['url']}")
                    if not result.get("ok"):
                        result = {"ok": True, "text": f"📄 {page['title']}\n{page['url']}\n\n{page['text'][:1200]}"}
                else:
                    result = {"ok": True, "text": f"📄 {page['title']}\n{page['url']}\n\n{page['text'][:1200]}"}
                result["open_url"] = page["url"]; result["title"] = page["title"]
            else:
                result = page
        elif needs_search(message):
            result = search_and_answer(message, history) or ensemble(message, history=history)
        else:
            result = ensemble(message, history=history)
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

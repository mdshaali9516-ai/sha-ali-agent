"""SHA ALI Agent.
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

_HIDE=re.compile(r"https?://\S+|\b(?:gemini_lite|gemini|groq|openrouter|github|railway|api|model|key|microsoft|whisper|edge-tts|duckduckgo)\b[^\s]*",re.I)
def _hide(t):
    t=_HIDE.sub("",str(t)); return re.sub(r"\s+"," ",t).strip(" -:()")
def log_event(text):
    text=_hide(text)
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
 "English-এ লিখলে English-এ উত্তর দেবে। খুব ছোট, সরাসরি, মুখে বলার মতো মাত্র ১-২ বাক্য। "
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

def short_answer(text, max_sentences=2, max_chars=320):
    t=clean_answer(text)
    parts=re.findall(r"[^।.!?\n]+[।.!?]?", t)
    parts=[x.strip() for x in parts if x.strip()]
    if parts: t=" ".join(parts[:max_sentences])
    return t[:max_chars].strip()

def _clean_history(history):
    out=[]
    if isinstance(history,list):
        for h in history[-6:]:
            if isinstance(h,dict) and h.get("role") in ("user","assistant") and str(h.get("content","")).strip():
                out.append({"role":h["role"],"content":str(h["content"])[:500]})
    return out

def _call(provider, prompt, system=None, timeout=6, max_keys=2, history=None, max_tokens=180):
    keys = keys_for(provider)
    if not keys:
        return {"ok": False, "error": "উত্তর পাওয়া গেল না, আবার বলুন"}
    cfg = PROVIDERS[provider]; last = None
    log_event("🧠 ভাবতেছি...")
    for idx, key in enumerate(keys[:max_keys]):
        try:
            req = urllib.request.Request(cfg["base"].rstrip("/") + "/chat/completions",
                data=json.dumps({"model": cfg["model"], "max_tokens": max_tokens, "temperature": 0.4, "messages":
                    [{"role": "system", "content": system or PERSONA}]
                    + _clean_history(history)
                    + [{"role": "user", "content": prompt}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
            log_event("✅ উত্তর পাইছি")
            return {"ok": True, "text": data["choices"][0]["message"]["content"]}
        except Exception as e:
            last = str(e); log_event("⚠️ আবার চেষ্টা করতেছি..."); continue
    log_event("❌ উত্তর পাওয়া গেল না")
    return {"ok": False, "error": "উত্তর পাওয়া গেল না, আবার বলুন"}


# --- Microsoft Edge neural TTS (primary, free): এখন শুধু মেয়ে ভয়েস ---
# Recording বিশ্লেষণ: median pitch ~239Hz, মাঝারি গতি, বাক্যের মাঝে ~0.7s বিরতি
EDGE_VOICES = {"female": os.getenv("EDGE_TTS_VOICE_FEMALE", "bn-BD-NabanitaNeural")}
EDGE_RATE = os.getenv("EDGE_TTS_RATE", "+3%")
EDGE_PITCH = os.getenv("EDGE_TTS_PITCH", "+6Hz")

def _clean_tts_text(text):
    clean = re.sub(r"https?://\S+", "", str(text or ""))
    clean = re.sub(r"সূত্র\s*[:：].*$", "", clean, flags=re.S)
    return clean.replace("**", "").replace("#", "").strip()[:700]

def tts_edge(text, gender="female"):
    """Edge neural TTS দিয়ে MP3 audio। ফেরত: (mp3_bytes, None) বা (None, error)।"""
    clean = _clean_tts_text(text)
    if not clean:
        return None, "খালি লেখা"
    try:
        import asyncio, edge_tts
    except Exception as e:
        return None, f"edge-tts নাই: {e}"
    gender = "female"
    voice = EDGE_VOICES["female"]
    async def _run():
        data = b""
        async for chunk in edge_tts.Communicate(clean, voice, rate=EDGE_RATE, pitch=EDGE_PITCH).stream():
            if chunk["type"] == "audio":
                data += chunk["data"]
        return data
    try:
        mp3 = asyncio.run(asyncio.wait_for(_run(), timeout=8))
        if not mp3:
            return None, "Edge TTS খালি audio"
        log_event("🔊 ভয়েস তৈরি")
        return mp3, None
    except Exception as e:
        log_event("⚠️ ভয়েস আবার চেষ্টা...")
        return None, str(e)[:200]

def tts_speak(text, gender="female"):
    """Primary Microsoft Edge, fallback Gemini, তারপর frontend browser voice।
    ফেরত: (audio_bytes, mime) বা (None, error)।"""
    mp3, err = tts_edge(text, gender)
    if mp3:
        return mp3, "audio/mpeg"
    return None, "ভয়েস হয় নাই"

# --- Gemini TTS (fallback): শুধু মেয়ে ভয়েস ---
TTS_VOICES = {"female": os.getenv("GEMINI_TTS_VOICE_FEMALE", "Kore")}
TTS_MODELS = [os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts"),
              "gemini-2.5-pro-preview-tts"]

def _pcm_to_wav(pcm, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()

def tts_gemini(text, gender="female"):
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
    gender = "female"
    voice = TTS_VOICES["female"]
    style = ("Warm, professional, natural Bangladeshi Bangla female voice, medium pace, "
             "gentle pauses between sentences, smooth and human, not robotic. Say exactly: ")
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
    log_event("👁️ দেখতেছি...")
    return None, last or "TTS হয় নাই"

def vision_ask(image_data_url, prompt="এই ছবিতে কি আছে বাংলায় বলো।"):
    """চোখ: ছবি Gemini vision দিয়ে দেখে। image_data_url = data:image/...;base64,..."""
    if not re.match(r"^data:image/(jpeg|jpg|png|webp);base64,[A-Za-z0-9+/=]+$", image_data_url or ""):
        return {"ok": False, "error": "ছবি ঠিক নাই (jpeg/png/webp লাগবে)"}
    if len(image_data_url) > 6_000_000:
        return {"ok": False, "error": "ছবি বেশি বড়, ছোট ছবি দাও"}
    keys = keys_for("gemini")
    if not keys:
        log_event("👁️ দেখতেছি...")
        return {"ok": False, "error": "ছবি দেখা যাবে না"}
    last=None
    log_event("👁️ দেখতেছি...")
    for cfg in (PROVIDERS["gemini"],PROVIDERS["gemini_lite"]):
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
            return {"ok": True, "text": text}
        except Exception as e:
            last = str(e); log_event("⚠️ আবার দেখতেছি..."); continue
    return {"ok": False, "error": "ছবি দেখা গেল না"}

def screen_plan(image_data_url, message, history=None, step=0):
    """Skydive loop: screenshot দেখে পরের একটা কাজ ঠিক করে। JSON ফেরত।"""
    prompt = ("তুমি SHA ALI Agent, user-এর browser screen দেখতেছো। User বলছে: " + str(message)[:500] +
      "\nScreenshot দেখে শুধু পরের একটা ধাপ ঠিক করো। শুধু JSON দাও, অন্য কিছু না:\n"
      '{"say":"বাংলায় ছোট করে কি দেখলা/কি করতেছো","done":false,"cmd":{"action":"click","text":"বাটনের লেখা"}}\n'
      "cmd action শুধু: click(text), type(value,enter), scroll(direction up/down,sections), open(url), wait(ms), null। "
      "এটা ধাপ "+str(step+1)+"/15। কাজ পুরো শেষ না হলে done:false দিয়ে পরের ধাপ দাও, মাঝপথে থামবে না। Search বললে search box-এ লিখে enter, ফলাফল এলে আবার দেখে সঠিকটায় click। শুধু কাজ পুরো শেষ হলে done:true, cmd:null। Password/OTP/টাকার কাজ হলে cmd:null, done:true, say-তে বলো এটা user নিজে করবে। "
      "Send/Delete/Pay জাতীয় বাটনে click করার আগে done:true দিয়ে user-কে জিজ্ঞেস করো।")
    r = vision_ask(image_data_url, prompt)
    if not r.get("ok"): return r
    m = re.search(r"\{.*\}", r.get("text",""), re.S)
    try: plan = json.loads(m.group(0)) if m else {}
    except Exception: plan = {}
    cmd = plan.get("cmd") if isinstance(plan.get("cmd"), dict) else None
    if cmd and str(cmd.get("action","")).lower() not in ("click","type","scroll","open","wait"):
        cmd = None
    if cmd and cmd["action"] == "open" and not str(cmd.get("url","")).startswith("http"):
        cmd = None
    return {"ok": True, "say": short_answer(str(plan.get("say") or r.get("text","")), 2, 300),
            "done": bool(plan.get("done")) or cmd is None, "cmd": cmd}

def transcribe_groq(audio_data_url):
    """কান (শক্তিশালী): দূর/আস্তে কথা Groq Whisper দিয়ে বাংলা লেখা বানায়।
    audio_data_url = data:audio/webm;base64,... (MediaRecorder chunk)।
    GROQ_API_KEY rotation; key না থাকলে/ fail হলে ok=False, frontend চুপচাপ SR-এ ফিরবে।"""
    m = re.match(r"^data:(audio/[\w.+-]+)(?:;codecs=[^;,]+)?;base64,([A-Za-z0-9+/=]+)$",
                 str(audio_data_url or ""))
    if not m:
        return {"ok": False, "error": "audio ঠিক নাই"}
    mime, b64 = m.group(1), m.group(2)
    if len(b64) > 4_000_000:
        return {"ok": False, "error": "audio বেশি বড়"}
    try:
        audio = base64.b64decode(b64)
    except Exception:
        return {"ok": False, "error": "audio decode হয় নাই"}
    if len(audio) < 1200:
        return {"ok": False, "error": "audio খুব ছোট/চুপ"}
    keys = keys_for("groq")
    if not keys:
        return {"ok": False, "error": "শোনা গেল না"}
    model = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo")
    ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4",
           "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav"}.get(mime, "webm")
    boundary = "----shaali" + str(int(time.time() * 1000))
    def field(name, value):
        return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                f"{value}\r\n").encode()
    body = b"".join([
        field("model", model), field("language", "bn"),
        field("response_format", "json"), field("temperature", "0"),
        field("prompt", "বাংলা কথোপকথন, মাঝে English নাম: YouTube, Messenger, Facebook, WhatsApp, CapCut, Google, scroll, search, open, type, SMS, message, video, cartoon, TawZoon, SHA ALI। আস্তে বা দূর থেকে বলা কথা ঠিকমতো লেখো।"),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"voice.{ext}\"\r\nContent-Type: {mime}\r\n\r\n").encode(),
        audio, f"\r\n--{boundary}--\r\n".encode()])
    last = None
    for idx, key in enumerate(keys[:3]):
        try:
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/audio/transcriptions", data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                         "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read())
            text = str(data.get("text", "")).strip()
            if text.lower() in ("thanks for watching", "thank you for watching", "সাবটাইটেল", "subtitle"):
                return {"ok": False, "error": "চুপ ছিল"}
            if text:
                log_event(f"👂 শুনলাম: {text[:200]}")
                return {"ok": True, "text": text}
            return {"ok": False, "error": "কথা বোঝা গেল না"}
        except Exception as e:
            last = str(e)[:200]
            log_event("⚠️ আবার শুনতেছি...")
            continue
    return {"ok": False, "error": "শোনা গেল না"}

def ask_brain(prompt, keys=None):
    """আগের মতো: main আগে, তারপর backup provider গুলো।"""
    for p in ("gemini", "groq", "openrouter", "gemini_lite"):
        r = _call(p, prompt)
        if r["ok"]:
            return r
    return {"ok": False, "error": "উত্তর পাওয়া গেল না, আবার বলুন"}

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
def ensemble(prompt, total_timeout=25, grace=0, history=None, simple=True):
    """Fast race: gemini_lite + groq একসাথে, প্রথম সঠিক উত্তরই জেতে।
    Simple chat-এ judge নাই। দুটোই fail হলে তবেই openrouter/gemini fallback।"""
    start=time.time()
    def race(providers, timeout):
        providers=[p for p in providers if keys_for(p)]
        if not providers: return None
        ex=ThreadPoolExecutor(max_workers=len(providers))
        futs={ex.submit(_call,p,prompt,timeout=4,max_keys=1,history=history,
                        max_tokens=180 if simple else 400) for p in providers}
        try:
            pending=set(futs)
            while pending:
                remaining=timeout-(time.time()-start) if providers==FAST else timeout
                # race window measured from race start for fallback too
                done,pending=wait(pending,timeout=max(0.1,min(timeout,total_timeout-(time.time()-start))),return_when=FIRST_COMPLETED)
                if not done: break
                for f in done:
                    try: r=f.result()
                    except Exception: continue
                    if r.get("ok") and str(r.get("text","")).strip():
                        return r
                if time.time()-start>=total_timeout: break
        finally:
            ex.shutdown(wait=False,cancel_futures=True)
        return None
    FAST=("gemini_lite","groq") if simple else ("gemini","groq")
    if not any(keys_for(p) for p in FAST+("openrouter","gemini")):
        return {"ok":False,"error":"উত্তর পাওয়া গেল না, আবার বলুন"}
    winner=race(FAST,6 if simple else 20)
    if winner is None and time.time()-start<total_timeout:
        winner=race(("gemini_lite","openrouter"),6 if simple else 20)
    if winner is None:
        return {"ok":False,"error":"দেরি হচ্ছে, আবার বলুন"}
    text=short_answer(winner["text"]) if simple else clean_answer(winner["text"])
    if not text:
        return {"ok":False,"error":"উত্তর খালি আসছে, আবার চেষ্টা করো"}
    log_event(f"🏆 উত্তর তৈরি ({time.time()-start:.1f}s)")
    return {"ok":True,"text":text}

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

def browser_open(url, timeout=8):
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
        with urllib.request.urlopen(req, timeout=timeout) as r:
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

def web_search(query, max_results=4):
    """DuckDuckGo Lite (free, no key) দিয়ে search করে title/link/snippet আনে।"""
    query = str(query).strip()[:200]
    log_event(f"🔎 নিজে search করতেছি: {query[:120]}")
    for base in ("https://lite.duckduckgo.com/lite/?q=", "https://html.duckduckgo.com/html/?q="):
        try:
            req = urllib.request.Request(base + urllib.parse.quote(query),
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SHA-ALI-Agent",
                         "Accept-Language": "bn,en;q=0.8"})
            with urllib.request.urlopen(req, timeout=6) as r:
                page = r.read(256_000).decode("utf-8", "ignore")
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
        if fetched < 2:
            page = browser_open(r["url"], timeout=5)
            if page.get("ok") and len(page.get("text", "")) > 200:
                text = page["text"][:1000]; fetched += 1
        sources.append(f"[{len(sources)+1}] {r['title']}\n{r['url']}\n{text}")
        if len(sources) >= 3:
            break
    prompt = (f"প্রশ্ন: {message}\n\nনিচে ওয়েব থেকে নিজে খুঁজে আনা তথ্য:\n\n"
              + "\n\n".join(sources)
              + "\n\nএই তথ্যের ভিত্তিতে বাংলায় সঠিক উত্তর দাও। যা তথ্যে নাই তা বানিয়ে বলো না। "
                "ছোট করে ২-৪ বাক্যে উত্তর দাও। শেষে 'সূত্র:' লিখে ব্যবহৃত লিঙ্কগুলো দাও।")
    result = ensemble(prompt, history=history, simple=False, total_timeout=12)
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


# --- Action intents: বললেই কাজ হবে, লিঙ্ক লাগবে না ---
_SITES = [
    (("youtube", "ইউটিউব", "ইউ টিউব"), "YouTube", "https://www.youtube.com"),
    (("facebook", "ফেসবুক", "ফেইসবুক"), "Facebook", "https://www.facebook.com"),
    (("messenger", "মেসেঞ্জার"), "Messenger", "https://www.messenger.com"),
    (("whatsapp", "ওয়াটসঅ্যাপ", "হোয়াটসঅ্যাপ"), "WhatsApp", "https://web.whatsapp.com"),
    (("instagram", "ইনস্টাগ্রাম"), "Instagram", "https://www.instagram.com"),
    (("tiktok", "টিকটক"), "TikTok", "https://www.tiktok.com"),
    (("telegram", "টেলিগ্রাম"), "Telegram", "https://web.telegram.org"),
    (("gmail", "জিমেইল", "ইমেইল"), "Gmail", "https://mail.google.com"),
    (("github", "গিটহাব"), "GitHub", "https://github.com"),
    (("chatgpt", "চ্যাটজিপিটি"), "ChatGPT", "https://chatgpt.com"),
    (("gemini", "জেমিনি"), "Gemini", "https://gemini.google.com"),
    (("capcut", "ক্যাপকাট", "ক্যাপ কাট"), "CapCut", "https://www.capcut.com"),
    (("tawzoon", "তাওজুন", "টাওজুন"), "TawZoon", "https://tawzoon.ai.studio"),
    (("google", "গুগল"), "Google", "https://www.google.com"),
]
_OPEN_WORDS = ("খোলো", "খুলো", "খোল", "খুলে", "ওপেন", "open", "kholo", "khulo",
               "চালু", "chalu", "নিয়ে যাও", "যাও", "দেখাও", "dekhao", "start")
_SEARCH_WORDS = ("search", "সার্চ", "খুঁজো", "খুজো", "খুঁজে", "খুজে", "khujo", "khuje")
_FILLER = ("please", "প্লিজ", "ভাই", "একটু", "আমার", "amar", "ta", "টা", "টি", "করো", "koro",
           "করে", "দাও", "dao", "দে", "এ", "তে", "in", "on", "the", "a", "an")

def _clean_query(text, drop):
    q = " " + text.lower() + " "
    for w in sorted(drop, key=len, reverse=True):
        q = q.replace(w, " ")
    q = re.sub(r"[^\w\u0980-\u09FF ]+", " ", q)
    words = [w for w in q.split() if w not in _FILLER]
    return " ".join(words).strip().lstrip("ে")

def detect_action(message):
    """'YouTube open করো' / 'ব্রাউজার খোলো' / 'Google search X' -> সরাসরি open_url।
    Server থেকে fetch করে না (YouTube/Facebook bot block করে) - tab-এ খুলবে।"""
    raw = str(message or "").strip()
    low = raw.lower()
    if not low:
        return None
    if any(w in low for w in ("স্ক্রিন দেখ","screen দেখ","screen-এ কি","স্ক্রিনে কি","কি দেখতেছ","কী দেখতেছ","দেখে করো","দেখে বলো","screen dekho","ki dekhteso","কয়জন sms","কয়জন sms","কয়টা sms","কয়জন মেসেজ","কয়টা মেসেজ","sms পাঠাইছে","মেসেজ পাঠাইছে","চেক করো","চেক করে","check করো")):
        return {"ok":True,"title":"Screen","screen_loop":True,
                "ext_cmd":{"action":"screenshot"},"text":"স্ক্রিন দেখতেছি ভাই..."}
    # --- Page-এর ভিতরের কাজ: scroll / click / type (extension tab-এ চলবে) ---
    if any(w in low for w in ("scroll","স্ক্রল","স্ক্রোল","নিচে যাও","নিচে নামো","উপরে যাও","উপরে ওঠো","niche jao","upore jao","নিচে","উপরে")):
        direction = "up" if any(w in low for w in ("up","উপরে","upore")) else "down"
        n = 3 if any(w in low for w in ("অনেক","beshi","বেশি","3","৩")) else 1
        sc={"action":"scroll","direction":direction,"sections":n}
        site0=next((x for x in _SITES if any(nm in low for nm in x[0])),None)
        cmd={"action":"steps","steps":[{"action":"open","url":site0[2]},{"action":"wait","ms":1200},sc]} if site0 else sc
        return {"ok":True,"title":"Scroll","ext_cmd":cmd,
                "text":"ঠিক আছে, "+("উপরে" if direction=="up" else "নিচে")+" scroll করতেছি।"}
    m = re.search(r"(?:click|ক্লিক|chap|চাপ)\s+(.+)", low)
    if m:
        target=_clean_query(m.group(1), ["করো","koro","দাও","please","ভাই","একটু"])
        if target:
            return {"ok":True,"title":"Click","ext_cmd":{"action":"click","text":target},
                    "text":f"ঠিক আছে, '{target}'-এ click করতেছি।"}
    m = re.search(r"(?:type|লেখো|লিখো|লিখে দাও|লেখে দাও|lekho|likho)\s*[:：]?\s+(.+)", raw, re.I) or re.search(r"^(.+?)\s+(?:লিখো|লেখো|লিখে দাও)$", raw, re.I)
    if m:
        val=m.group(1).strip(" ।.")
        if val:
            ty={"action":"type","value":val,"enter":any(w in low for w in ("enter","এন্টার","পাঠাও","send"))}
            site0=next((x for x in _SITES if any(nm in low.split("লিখ")[0] for nm in x[0])),None)
            cmd={"action":"steps","steps":[{"action":"open","url":site0[2]},{"action":"wait","ms":1200},ty]} if site0 else ty
            return {"ok":True,"title":"Type","ext_cmd":cmd,"text":f"ঠিক আছে, লিখতেছি: {val}"}
    has_open = any(w in low for w in _OPEN_WORDS)
    has_search = any(w in low for w in _SEARCH_WORDS)
    site = next((x for x in _SITES if any(n in low for n in x[0])), None)
    if has_search:
        drop = list(_SEARCH_WORDS) + list(_OPEN_WORDS) + ["google", "গুগল", "গুগলে", "youtube", "ইউটিউব", "ইউটিউবে", "ফেসবুকে", "facebook"]
        q = _clean_query(raw, drop)
        if q:
            if site and site[1] == "YouTube":
                url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)
                return {"ok": True, "open_url": url, "title": "YouTube",
                        "text": f"ঠিক আছে, YouTube-এ '{q}' খুঁজে খুলে দিলাম।"}
            if site and site[1] == "Facebook":
                return {"ok":True,"title":"Facebook Search","ext_cmd":{"action":"steps","steps":[
                    {"action":"click","text":"Search Facebook"},{"action":"type","value":q,"enter":True}]},
                    "text":f"ঠিক আছে, Facebook-এ '{q}' search করতেছি।"}
            url = "https://www.google.com/search?q=" + urllib.parse.quote(q)
            return {"ok": True, "open_url": url, "title": "Google Search",
                    "text": f"ঠিক আছে, Google-এ '{q}' search করে খুলে দিলাম।"}
    if site and (has_open or len(low.split()) <= 3):
        return {"ok": True, "open_url": site[2], "title": site[1],
                "text": f"ঠিক আছে, {site[1]} খুলে দিলাম। নতুন ট্যাবে দেখুন।"}
    if any(w in low for w in ("ব্রাউজার", "browser")) and has_open:
        return {"ok": True, "open_url": "https://www.google.com", "title": "Browser",
                "text": "ঠিক আছে, ব্রাউজার খুলে দিলাম।"}
    return None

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
_EXT_ZIP_B64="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"
HOME_HTML = r"""<!DOCTYPE html>
<html lang="bn"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#070b24">
<title>SHA ALI</title>
<style>
*{box-sizing:border-box}
:root{--ink:#e8f4ff;--mut:#9fb6d8;--violet:#8b5cf6;--pink:#f0abfc;--cyan:#22d3ee;--teal:#2dd4bf;--green:#34d399;--red:#fb7185;--card:rgba(13,20,52,.62);--line:rgba(103,232,249,.22)}
html,body{margin:0;padding:0;color:var(--ink);font-family:system-ui,-apple-system,"Segoe UI",sans-serif;overflow-x:hidden}
body{min-height:100dvh;background:radial-gradient(900px 600px at 50% -10%,#2b1a63 0%,transparent 60%),radial-gradient(700px 500px at 85% 110%,#083344 0%,transparent 55%),linear-gradient(165deg,#050816 0%,#0b1030 42%,#160b38 72%,#04121f 100%)}
body::before{content:"";position:fixed;inset:0;pointer-events:none;background:radial-gradient(560px 380px at 14% 6%,rgba(217,70,239,.30),transparent 65%),radial-gradient(640px 440px at 88% 14%,rgba(34,211,238,.28),transparent 65%),radial-gradient(520px 420px at 50% 108%,rgba(45,212,191,.24),transparent 65%),radial-gradient(400px 300px at 50% 46%,rgba(139,92,246,.30),transparent 70%)}
body::after{content:"";position:fixed;inset:0;pointer-events:none;opacity:.16;background:linear-gradient(rgba(103,232,249,.5) 1px,transparent 1px),linear-gradient(90deg,rgba(103,232,249,.5) 1px,transparent 1px);background-size:56px 56px;mask-image:radial-gradient(ellipse 90% 70% at 50% 38%,#000 30%,transparent 78%)}
header{position:relative;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16px 22px;max-width:980px;margin:0 auto}
.brand{font-size:clamp(22px,4vw,30px);font-weight:800;letter-spacing:.14em;background:linear-gradient(90deg,#67e8f9,#a78bfa,#f0abfc,#67e8f9);filter:drop-shadow(0 0 12px rgba(103,232,249,.55));-webkit-background-clip:text;background-clip:text;color:transparent}
.brand small{display:block;font-size:11px;letter-spacing:.3em;color:var(--mut);-webkit-text-fill-color:var(--mut);font-weight:600;margin-top:2px}
.clock{text-align:right;font-variant-numeric:tabular-nums;color:#c7d8f5;text-shadow:0 0 14px rgba(103,232,249,.6)}
.clock b{font-size:clamp(17px,3vw,23px);display:block}
.clock span{font-size:11px;letter-spacing:.12em;color:var(--mut)}
main{position:relative;max-width:680px;margin:6px auto 0;padding:0 16px;text-align:center}
.card{position:relative;background:var(--card);backdrop-filter:blur(16px);border:1px solid rgba(103,232,249,.38);border-radius:32px;padding:30px 22px 26px;box-shadow:0 0 0 1px rgba(217,70,239,.14),0 24px 70px rgba(2,6,30,.75),0 0 64px rgba(139,92,246,.38),inset 0 0 44px rgba(34,211,238,.10)}
.orbWrap{position:relative;width:min(300px,72vw);aspect-ratio:1;margin:0 auto}
.ring{position:absolute;inset:0;border-radius:50%;border:2px solid rgba(103,232,249,.75);box-shadow:0 0 18px rgba(34,211,238,.65),inset 0 0 18px rgba(34,211,238,.35);animation:spin 26s linear infinite;will-change:transform}
.ring::before,.ring::after{content:"";position:absolute;border-radius:50%;border:2px dashed rgba(240,171,252,.75);filter:drop-shadow(0 0 6px rgba(217,70,239,.9))}
.ring::before{inset:7%}.ring::after{inset:16%;border-style:solid;border-color:rgba(45,212,191,.65)}
.ring2{inset:4.5%;border-color:transparent;border-top-color:#f0abfc;border-bottom-color:#8b5cf6;box-shadow:none;filter:drop-shadow(0 0 8px rgba(217,70,239,.95));animation:spinRev 14s linear infinite}
.ring3{inset:11%;border-color:transparent;border-left-color:#22d3ee;border-right-color:#2dd4bf;box-shadow:none;filter:drop-shadow(0 0 8px rgba(34,211,238,.95));animation:spin 9s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes spinRev{to{transform:rotate(-360deg)}}
.orb{position:absolute;inset:23%;border-radius:50%;background:radial-gradient(circle at 38% 30%,rgba(255,255,255,.95) 0,rgba(103,232,249,.85) 24%,rgba(139,92,246,.80) 55%,rgba(217,70,239,.75) 82%,rgba(45,212,191,.8) 100%);box-shadow:0 0 54px rgba(34,211,238,.75),0 0 120px rgba(217,70,239,.5),inset 0 0 34px rgba(255,255,255,.45);animation:breathe 3.6s ease-in-out infinite;will-change:transform,filter}
@keyframes breathe{50%{transform:scale(1.05);filter:brightness(1.08)}}
body[data-state="listening"] .orb{animation-duration:1.1s;box-shadow:0 0 56px rgba(34,197,94,.55),0 0 110px rgba(45,212,191,.4)}
body[data-state="thinking"] .ring{animation-duration:5s}
body[data-state="thinking"] .orb{animation-duration:.8s;filter:saturate(1.4)}
body[data-state="speaking"] .orb{animation-duration:.55s}
.face{position:absolute;inset:12%;display:none;filter:drop-shadow(0 0 16px rgba(103,232,249,.85)) drop-shadow(0 0 34px rgba(217,70,239,.55));animation:breathe 3.6s ease-in-out infinite}
body[data-face="female"] .faceFemale{display:block}
body[data-face="female"] .orb{opacity:.28}
.face .lid{transform-origin:center;transform-box:fill-box;animation:blink 4.6s infinite}
@keyframes blink{0%,92%,100%{transform:scaleY(0)}95%{transform:scaleY(1)}}
.face .mouth{transform-origin:center;transform-box:fill-box;transition:transform .12s}
body[data-state="speaking"] .face .mouth{animation:talk .32s ease-in-out infinite alternate}
@keyframes talk{from{transform:scaleY(.35)}to{transform:scaleY(1.35)}}
body[data-state="listening"] .face{filter:drop-shadow(0 10px 24px rgba(22,163,74,.45))}
.state{font-size:12px;letter-spacing:.36em;color:#67e8f9;font-weight:700;text-transform:uppercase;margin:16px 0 2px;text-shadow:0 0 14px rgba(34,211,238,.95)}
.status{color:var(--mut);font-size:15px;min-height:23px;margin:4px 0 6px;line-height:1.55}
.controls{display:flex;justify-content:center;align-items:flex-end;gap:26px;margin:20px 0 2px}
.ctl{display:flex;flex-direction:column;align-items:center;gap:8px;font-size:13px;color:#c7d8f5;font-weight:600}
button{appearance:none;border:0;cursor:pointer;font-family:inherit;transition:transform .15s,box-shadow .15s,opacity .15s}
.controls button{width:72px;height:72px;border-radius:50%;font-size:29px;display:flex;align-items:center;justify-content:center;color:#fff;border:1px solid rgba(255,255,255,.5);box-shadow:0 0 26px rgba(34,211,238,.45),0 14px 30px rgba(2,6,30,.7)}
.controls button:hover:not(:disabled){transform:translateY(-2px) scale(1.04)}
.controls button:active:not(:disabled){transform:scale(.96)}
#callBtn{background:linear-gradient(145deg,#22c55e,#0d9488)}
#muteBtn{background:linear-gradient(145deg,#f59e0b,#f97316)}
#stopBtn{background:linear-gradient(145deg,#ef4444,#be123c)}
button:disabled{opacity:.35;cursor:not-allowed;box-shadow:none}
details.more{position:relative;max-width:680px;margin:16px auto 34px;padding:0 16px}
details.more>summary{cursor:pointer;text-align:center;color:#67e8f9;font-weight:700;font-size:14px;padding:10px;list-style:none;text-shadow:0 0 12px rgba(34,211,238,.8)}
details.more>summary::-webkit-details-marker{display:none}
.panel{background:var(--card);backdrop-filter:blur(14px);border:1px solid rgba(103,232,249,.30);border-radius:20px;padding:16px;margin-top:12px;box-shadow:0 0 34px rgba(139,92,246,.28),0 14px 36px rgba(2,6,30,.6);text-align:left;color:var(--ink)}
.panel h2{margin:0 0 12px;font-size:12px;letter-spacing:.24em;color:#67e8f9;text-transform:uppercase;text-shadow:0 0 10px rgba(34,211,238,.8)}
.headline{padding:9px 0;border-bottom:1px dashed var(--line);font-size:14px;line-height:1.55}
.headline:last-child{border-bottom:0}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--green);margin-right:7px;animation:pulse 1.8s infinite}
@keyframes pulse{50%{opacity:.35}}
.tools{display:grid;grid-template-columns:1fr 1fr;gap:9px}
.tool{border:1px solid var(--line);border-radius:14px;padding:10px;font-size:13px;background:rgba(34,211,238,.07)}
.tool b{display:block;margin-bottom:3px}.tool span{color:var(--mut);font-size:12px;line-height:1.45}
.smallbtn{padding:11px 18px;border-radius:999px;font-size:14px;background:rgba(34,211,238,.10);color:var(--ink);border:1px solid var(--line);min-height:46px}
.smallbtn.primary{background:linear-gradient(135deg,#7c3aed,#d946ef,#0891b2);color:#fff;font-weight:700;border:0;box-shadow:0 0 20px rgba(217,70,239,.5)}
#log{display:flex;flex-direction:column;gap:9px;min-height:150px;max-height:340px;overflow:auto;padding:4px 2px;scroll-behavior:smooth}
.msg{padding:10px 14px;border-radius:16px;white-space:pre-wrap;word-break:break-word;max-width:88%;line-height:1.6;font-size:15px}
.me{align-self:flex-end;background:linear-gradient(135deg,#7c3aed,#0891b2);color:#fff;border-bottom-right-radius:4px;box-shadow:0 0 16px rgba(34,211,238,.4)}
.bot{align-self:flex-start;background:rgba(15,23,64,.85);border:1px solid var(--line);border-bottom-left-radius:4px}
form,.row{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap;align-items:center}
input[type=text]{flex:1;min-width:150px;padding:13px 16px;border-radius:999px;border:1px solid var(--line);background:rgba(5,10,36,.8);color:var(--ink);font-size:16px;outline:none}
input[type=text]::placeholder{color:#7d93bd}
input[type=text]:focus{border-color:var(--violet);box-shadow:0 0 0 3px rgba(124,58,237,.18)}
#browserSteps{margin:10px 0 0;padding-left:22px;color:#c7d8f5;font-size:13px;line-height:1.8;max-height:150px;overflow:auto}
#addrBar{display:flex;gap:8px;align-items:center;background:rgba(5,10,36,.85);border:1px solid var(--line);border-radius:999px;padding:9px 14px;font-size:13px;color:#a5c8f0;word-break:break-all}
#controlBtn{margin-top:16px;padding:12px 22px;border-radius:999px;font-size:15px;font-weight:800;color:#fff;background:linear-gradient(135deg,#059669,#0891b2);border:1px solid rgba(255,255,255,.45);box-shadow:0 0 22px rgba(45,212,191,.55)}
#controlBtn.off{background:linear-gradient(135deg,#475569,#1e293b);box-shadow:none}
#activity{background:rgba(5,10,36,.85);border:1px solid var(--line);border-radius:14px;padding:10px;height:180px;overflow:auto;font-size:13px;line-height:1.7;color:#a5c8f0;scroll-behavior:smooth}
video{width:100%;max-height:240px;background:#0f172a;border-radius:14px}
#preview{max-width:100%;max-height:220px;border-radius:14px;display:none;margin-top:10px}
.note{color:var(--mut);font-size:13px;line-height:1.55}
label.note{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
@media(max-width:720px){header{padding:14px 16px}.card{padding:24px 16px 22px;border-radius:26px}
.orbWrap{width:min(252px,70vw)}.controls{gap:20px}.controls button{width:66px;height:66px;font-size:27px}
.tools{grid-template-columns:1fr}#log{max-height:300px}}
@media(prefers-reduced-motion:reduce){*{animation-duration:.01ms!important;animation-iteration-count:1!important;transition:none!important;scroll-behavior:auto!important}}
</style></head>
<body data-state="idle" data-face="female">
<header>
 <div class="brand">SHA ALI<small>CONSCIOUSNESS INTERFACE</small></div>
 <div class="clock"><b id="clock">--:--:--</b><span id="dateLine">SHA ALI</span></div>
</header>
<main>
 <div class="card">
  <div class="orbWrap" aria-hidden="true"><div class="ring"></div><div class="ring ring2"></div><div class="ring ring3"></div><div class="orb"></div><svg class="face faceFemale" viewBox="0 0 200 200" aria-hidden="true">
<path d="M38 190 Q26 70 58 38 Q100 8 142 38 Q174 70 162 190 Q146 150 148 96 L52 96 Q54 150 38 190Z" fill="#4a2c2a"/>
<ellipse cx="100" cy="104" rx="52" ry="66" fill="#fde8d7" stroke="#f9a8d4" stroke-width="2"/>
<path d="M48 92 Q54 34 100 34 Q146 34 152 92 Q128 56 100 58 Q72 56 48 92Z" fill="#4a2c2a"/>
<ellipse cx="78" cy="104" rx="9" ry="7" fill="#fff"/><ellipse cx="122" cy="104" rx="9" ry="7" fill="#fff"/>
<circle cx="78" cy="104" r="3.2" fill="#3b0764"/><circle cx="122" cy="104" r="3.2" fill="#3b0764"/>
<rect class="lid" x="67" y="95" width="22" height="16" rx="8" fill="#f5c9a6"/><rect class="lid" x="111" y="95" width="22" height="16" rx="8" fill="#f5c9a6"/>
<path d="M66 90 Q78 84 90 90M110 90 Q122 84 134 90" stroke="#4a2c2a" stroke-width="3" fill="none" stroke-linecap="round"/>
<path d="M64 98 l-6-4M136 98 l6-4" stroke="#4a2c2a" stroke-width="2.5" stroke-linecap="round"/>
<circle cx="66" cy="128" r="9" fill="#f472b6" opacity=".45"/><circle cx="134" cy="128" r="9" fill="#f472b6" opacity=".45"/>
<path d="M100 110 Q95 126 102 130" stroke="#d99a6c" stroke-width="2.5" fill="none" stroke-linecap="round"/>
<ellipse class="mouth" cx="100" cy="148" rx="14" ry="7.5" fill="#e11d63" stroke="#fda4af" stroke-width="1.5"/>
<circle cx="100" cy="66" r="4" fill="#dc2626"/>
</svg></div>
  <div class="state" id="stateLabel">● Standby</div>
  <p class="status" id="callStatus">কল বাটনে চাপ দিয়ে কথা বলুন, আমি শুনে উত্তর দেবো।</p>
  <div class="controls">
   <div class="ctl"><button type="button" id="callBtn" aria-label="কল শুরু">📞</button><span>কল</span></div>
   <div class="ctl"><button type="button" id="muteBtn" disabled aria-label="ভয়েস বন্ধ">🔇</button><span>ভয়েস বন্ধ</span></div>
   <div class="ctl"><button type="button" id="stopBtn" disabled aria-label="কল কাটা">📵</button><span>কল কাটা</span></div>
  </div>
  <button type="button" id="controlBtn" aria-pressed="true">🤖 Agent Control: ON — agent নিজে কাজ করবে</button>
  <p class="note" id="controlNote">OFF করলে আপনি control নেবেন, agent থেমে যাবে।</p>
 </div>
</main>
<section class="panel" id="browserPanel" style="max-width:680px;margin:16px auto 0"><h2>🌐 আপনার নিজের Browser — Extension</h2>
  <div class="note" id="extStatus">Extension খুঁজতেছি...</div>
  <div id="extInstall" style="display:none;text-align:left;margin-top:8px">
   <p class="note">⚠️ Extension লাগানো নাই, তাই agent আপনার নিজের browser-এ ঢুকে কাজ করতে পারবে না। একবার install করলেই হবে:</p>
   <ol class="note" style="line-height:1.9">
    <li><a href="/extension.zip" download style="color:#67e8f9;font-weight:700">Extension download করুন ↗</a> করে unzip করুন</li>
    <li>Chrome-এ নতুন tab-এ লিখুন: <b>chrome://extensions</b></li>
    <li>উপরে ডানদিকে <b>Developer mode</b> ON করুন</li>
    <li><b>Load unpacked</b> চেপে unzip করা <b>extension</b> folder select করুন</li>
    <li>এই পেজটা refresh করুন — উপরে ✅ আসবে</li>
   </ol>
   <p class="note">মোবাইলের Chrome-এ extension চলে না — PC/Laptop Chrome লাগবে।</p>
  </div>
  <div id="addrBar" style="margin-top:8px">🔒 <span id="addrText">about:blank</span></div>
  <div class="note" id="browserTitle" style="margin-top:8px"></div>
  <ol id="browserSteps"></ol>
  <div class="row"><a id="browserLink" href="#" target="_blank" rel="noopener" style="color:#67e8f9;font-weight:700;text-shadow:0 0 10px rgba(34,211,238,.8)">নতুন ট্যাবে খুলুন ↗</a></div>
  <div class="note" id="browserNote"></div>
  <div class="note" style="margin-top:8px">Extension ON থাকলে agent আপনার নিজের logged-in browser-এই mouse নিয়ে section by section কাজ করবে। Control OFF করলেই সাথে সাথে থামবে, mouse আপনার হাতে ফিরবে।</div></section>
<details class="more">
 <summary>আরো অপশন ▾</summary>
 <section class="panel"><h2>কথা লিখে পাঠান</h2>
  <div id="log"><div class="msg bot">আসসালামু আলাইকুম ভাই! আমি SHA ALI. কি কাজ করতে হবে বলুন। লিঙ্ক দিলে খুলে দেখাবো।</div></div>
  <form id="f" onsubmit="return false"><input type="text" id="q" placeholder="এখানে লিখুন... বা লিঙ্ক দিন" autocomplete="off">
  <button id="b" type="button" class="smallbtn primary">পাঠাও</button></form>
  <div class="row"><button type="button" id="voiceFemale" class="smallbtn primary">👩 মেয়ে ভয়েস</button>
  <button type="button" id="speakTest" class="smallbtn">🔊 স্পিকার টেস্ট</button></div>
 </section>
 <section class="panel"><h2>Tools</h2><div class="tools">
  <div class="tool"><b>🔎 Search + Browser</b><span>নিজে খুঁজে তথ্য আনে, লিঙ্ক খুলে পড়ে</span></div>
  <div class="tool"><b>👁️ Vision</b><span>ছবি দেখে বর্ণনা দেয়</span></div>
  <div class="tool"><b>👂 কান</b><span>মাইকে বাংলা শোনে</span></div>
  <div class="tool"><b>👄 মুখ</b><span>স্পিকারে উত্তর বলে</span></div>
  <div class="tool"><b>🧠 মস্তিষ্ক</b><span>সেরা উত্তর বেছে দেয়</span></div>
  <div class="tool"><b>👃 নাক</b><span>গন্ধের সেন্সর এখনো নাই — সত্যি কথা</span></div>
 </div>
 <form id="browserForm" onsubmit="return false"><input type="text" id="url" placeholder="লিঙ্ক দিন — example.com" autocomplete="off">
 <button type="button" id="browserBtn" class="smallbtn primary">🌐 খোলো</button></form></section>
 <section class="panel"><h2>Vision — চোখ</h2>
  <video id="cam" autoplay playsinline muted></video>
  <div class="row"><button type="button" id="camBtn" class="smallbtn">📷 ক্যামেরা চালু</button>
  <button type="button" id="shotBtn" class="smallbtn" disabled>📸 ছবি তোলো</button></div>
  <div class="row"><label class="note">ছবি আপলোড: <input type="file" id="file" accept="image/*"></label></div>
  <img id="preview" alt="preview">
  <form id="visionForm" onsubmit="return false"><input type="text" id="visionQ" placeholder="ছবি নিয়ে কি জানতে চান?">
  <button type="button" id="visionBtn" class="smallbtn primary">👁️ দেখো</button></form>
 </section>
 <section class="panel" style="display:none"><h2>Live Activity</h2><div id="activity">লোড হচ্ছে...</div></section>
</details>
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
let voiceGender='female';localStorage.setItem('shaali_voice_gender','female');
const FEMALE_HINTS=['female','woman','zira','samantha','karen','moira','fiona','veena','lekha','priya','ananya','tania','ruma','shirin','google हिन्दी','microsoft heera','microsoft kalpana','microsoft swara'];
function pickVoice(){const voices=speechSynthesis.getVoices();if(!voices.length)return null;
const bn=voices.filter(v=>v.lang&&v.lang.toLowerCase().startsWith('bn'));
const pool=bn.length?bn:voices;const hints=FEMALE_HINTS;
return pool.find(v=>hints.some(h=>v.name.toLowerCase().includes(h)))||bn[0]||pool[0]||null;}
function markVoice(){$('voiceFemale').classList.add('primary');}
function setVoiceGender(g){voiceGender='female';localStorage.setItem('shaali_voice_gender','female');markVoice();
speak('আসসালামু আলাইকুম, আমি SHA ALI। বলুন, আজ আপনার জন্য কী করতে পারি?');}
let ttsAudio=null,ttsSpeaking=false,speakSeq=0;
function speakDone(){ttsSpeaking=false;setState(calling&&!muted?'listening':'idle',calling&&!muted?'● Listening':'● Standby');}
let screenSeq=0,chatAbort=null;
function interruptSpeak(){speakSeq++;ttsSpeaking=false;try{speechSynthesis.cancel();}catch(e){}
if(ttsAudio){try{ttsAudio.pause();}catch(e){}ttsAudio=null;}
setState(calling&&!muted?'listening':'idle',calling&&!muted?'● Listening':'● Standby');
if(calling&&!muted){$('callStatus').textContent='👂 বলুন ভাই, শুনতেছি';scheduleRestart(150);}}
function stopAll(){screenSeq++;browserSeq++;if(chatAbort)try{chatAbort.abort();}catch(e){}
interruptSpeak();if(extReady())sendExtCommand({action:'stop'});
browserStep('✋ থামলাম — আপনার কথা শুনতেছি।');}
function browserSpeak(text){try{const u=new SpeechSynthesisUtterance(text);u.lang='bn-BD';u.rate=1.03;
const v=pickVoice();if(v)u.voice=v;u.pitch=1.08;
u.onstart=()=>{ttsSpeaking=true;setState('speaking','● Speaking');};u.onend=speakDone;u.onerror=speakDone;
speechSynthesis.speak(u);}catch(e){speakDone();}}
function fetchTts(clean,seq){return fetch('/tts',{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},
body:JSON.stringify({text:clean,gender:voiceGender})}).then(async r=>{
const ct=r.headers.get('content-type')||'';
if(!r.ok||!ct.includes('audio'))throw new Error('tts fallback');
return URL.createObjectURL(await r.blob());});}
async function playTts(promise,clean,seq){if(muted||seq!==speakSeq)return;
let url=null;try{url=await promise;}catch(e){}
if(seq!==speakSeq||muted)return;
if(!url){await new Promise(res=>{try{const u=new SpeechSynthesisUtterance(clean);u.lang='bn-BD';u.rate=1.03;
const v=pickVoice();if(v)u.voice=v;u.pitch=1.08;u.onend=res;u.onerror=res;speechSynthesis.speak(u);}catch(_){res();}});return;}
await new Promise(resolve=>{ttsAudio=new Audio(url);
ttsAudio.onended=resolve;ttsAudio.onerror=resolve;
ttsAudio.play().catch(()=>resolve());});}
async function speak(text){if(muted||!text)return;const seq=++speakSeq;
try{stopSegment();}catch(e){} // নিজের voice নিজে record করবে না
try{speechSynthesis.cancel();}catch(e){}
if(ttsAudio){try{ttsAudio.pause();}catch(e){}ttsAudio=null;}
const clean=String(text).replace(/https?:\/\/\S+/g,'').replace(/সূত্র\s*[:：][\s\S]*$/,'').replace(/\*\*/g,'').trim();
if(!clean)return;ttsSpeaking=true;setState('speaking','● Speaking');
const parts=clean.match(/[^।.!?\n]+[।.!?]?/g).map(x=>x.trim()).filter(Boolean);
const chunks=parts.slice(0,4);
// সব chunk-এর TTS একসাথে prefetch - প্রথমটা বাজতে বাজতে বাকিগুলো তৈরি
const prefetched=chunks.map(c=>fetchTts(c,seq));
for(let i=0;i<chunks.length;i++){if(seq!==speakSeq||muted)break;await playTts(prefetched[i],chunks[i],seq);if(i<chunks.length-1)await new Promise(r=>setTimeout(r,40));}
if(seq===speakSeq)speakDone();}
let faceMode='female';localStorage.setItem('shaali_face_mode','female');
function markFace(){document.body.dataset.face='female';}
markFace();
markVoice();if(speechSynthesis.onvoiceschanged!==undefined)speechSynthesis.onvoiceschanged=()=>{};
$('voiceFemale').onclick=()=>setVoiceGender('female');
$('controlBtn').onclick=()=>setAgentControl(!agentControl);
$('speakTest').onclick=()=>speak('আসসালামু আলাইকুম ভাই, আমি SHA ALI, শুনতে পাচ্ছো?');
let history=[];
let agentControl=true,stepSeq=0,browserSeq=0;
function browserStep(t){const li=document.createElement('li');li.textContent=t;
const ol=$('browserSteps');ol.appendChild(li);while(ol.children.length>30)ol.removeChild(ol.firstChild);
ol.scrollTop=ol.scrollHeight;}
// --- Extension bridge: agent আপনার নিজের browser-এ কাজ করে ---
let extCmdSeq=0;const extPending={};
function extReady(){return !!document.documentElement.getAttribute('data-sha-ali-extension');}
function updateExtUI(){const ok=extReady();
$('extStatus').textContent=ok?'✅ Extension লাগানো আছে — agent আপনার নিজের browser-এ কাজ করতে পারবে।':'⚠️ Extension পাওয়া যায় নাই।';
$('extInstall').style.display=ok?'none':'block';return ok;}
function sendExtCommand(cmd){return new Promise(resolve=>{if(!extReady())return resolve({ok:false,error:'extension নাই'});
const id=++extCmdSeq;extPending[id]=resolve;
window.postMessage({type:'SHA_ALI_AGENT_COMMAND',id:id,cmd:cmd},'*');
setTimeout(()=>{if(extPending[id]){delete extPending[id];resolve({ok:false,error:'extension উত্তর দেয় নাই'});}},20000);});}
window.addEventListener('message',e=>{if(e.source!==window||!e.data)return;const d=e.data;
if(d.type==='SHA_ALI_EXTENSION_READY')updateExtUI();
else if(d.type==='SHA_ALI_AGENT_RESULT'&&extPending[d.id]){const r=extPending[d.id];delete extPending[d.id];r(d.result||{ok:false});}
else if(d.type==='SHA_ALI_AGENT_STATUS'&&d.status)browserStep('Extension: '+d.status);});
function pingExtension(){try{window.postMessage({type:'SHA_ALI_AGENT_PING'},'*');if(agentControl)window.postMessage({type:'SHA_ALI_AGENT_CONTROL',on:true},'*');}catch(e){}updateExtUI();}
pingExtension();setInterval(pingExtension,3000);
function showBrowser(url,title,text){const panel=$('browserPanel');panel.style.display='block';
$('browserTitle').textContent=title||url;$('addrText').textContent=url;
const a=$('browserLink');a.href=url;a.textContent='নতুন ট্যাবে খুলুন: '+url;
browserStep('নির্দেশ পেলাম: '+(title||url)+' খুলতে হবে');
if(extReady()){$('browserNote').textContent='আপনার নিজের browser-এ খুলতেছি, mouse ওখানেই দেখবেন। '+(text?String(text).slice(0,200):'');
browserStep('Extension দিয়ে আপনার browser-এ পাঠালাম: '+url);}
else{$('browserNote').textContent='Extension নাই বলে শুধু নতুন ট্যাবে খুললাম। নিজের browser-এ কাজ করাতে উপরের নিয়মে extension install করুন।';
browserStep('⚠️ Extension নাই — install করলে আপনার browser-এই কাজ করবো।');}
panel.scrollIntoView({behavior:'smooth',block:'nearest'});}
function setAgentControl(on){agentControl=on;const b=$('controlBtn');
b.classList.toggle('off',!on);b.setAttribute('aria-pressed',String(on));
b.textContent=on?'🤖 Agent Control: ON — agent নিজে কাজ করবে':'✋ Agent Control: OFF — আপনি control-এ আছেন';
$('controlNote').textContent=on?'OFF করলে আপনি control নেবেন, agent থেমে যাবে।':'Agent থেমে আছে। ON করলেই আবার নিজে কাজ শুরু করবে।';
try{window.postMessage({type:'SHA_ALI_AGENT_CONTROL',on:on},'*');}catch(e){}
if(!on){browserSeq++;speakSeq++;ttsSpeaking=false;
try{stopSegment();}catch(e){}try{speechSynthesis.cancel();}catch(e){}
if(ttsAudio){try{ttsAudio.pause();}catch(e){}}
browserStep('আপনি control নিলেন — agent থামলো।');
$('callStatus').textContent='✋ আপনি control-এ আছেন, agent থেমে আছে।';}
else{browserStep('Agent control ON — আবার নিজে কাজ করবো।');
if(calling&&!muted){$('callStatus').textContent='👂 শুনতেছি... বলুন';scheduleRestart(200);}}}
function openBrowserTab(url,title,text){let win=null;try{win=window.open(url,'_blank','noopener');}catch(e){}
showBrowser(url,title,text);return win;}
function detectActionJS(m){const low=String(m).toLowerCase();
const sites=[['youtube','https://www.youtube.com'],['ইউটিউব','https://www.youtube.com'],['facebook','https://www.facebook.com'],['ফেসবুক','https://www.facebook.com'],['messenger','https://www.messenger.com'],['মেসেঞ্জার','https://www.messenger.com'],['whatsapp','https://web.whatsapp.com'],['ওয়াটসঅ্যাপ','https://web.whatsapp.com'],['instagram','https://www.instagram.com'],['ইনস্টাগ্রাম','https://www.instagram.com'],['tiktok','https://www.tiktok.com'],['টিকটক','https://www.tiktok.com'],['telegram','https://web.telegram.org'],['gmail','https://mail.google.com'],['github','https://github.com'],['chatgpt','https://chatgpt.com'],['gemini','https://gemini.google.com'],['capcut','https://www.capcut.com'],['ক্যাপকাট','https://www.capcut.com'],['tawzoon','https://tawzoon.ai.studio'],['google','https://www.google.com'],['গুগল','https://www.google.com']];
const openW=['খোলো','খুলো','খোল','খুলে','ওপেন','open','kholo','khulo','চালু','chalu','দেখাও'];
const searchW=['search','সার্চ','খুঁজো','খুজো','খুঁজে','khujo'];
const site0=sites.find(x=>low.includes(x[0]));
if(/scroll|স্ক্রল|স্ক্রোল|নিচে|উপরে|niche|upore/.test(low)){const sc={action:'scroll',direction:/up|উপরে|upore/.test(low)?'up':'down',sections:/অনেক|বেশি|beshi|3|৩/.test(low)?3:1};
return{cmd:site0?{action:'steps',steps:[{action:'open',url:site0[1]},{action:'wait',ms:1200},sc]}:sc};}
let cm=low.match(/(?:click|ক্লিক|চাপ)\s+(.+)/);if(cm)return{cmd:{action:'click',text:cm[1].replace(/করো|koro|দাও|please|ভাই|একটু/g,' ').trim()}};
let tm=String(m).match(/(?:type|লেখো|লিখো|লিখে দাও|লেখে দাও|lekho|likho)\s*[:：]?\s+(.+)/i)||String(m).match(/^(.+?)\s+(?:লিখো|লেখো|লিখে দাও)$/i);
if(tm){const val=tm[1].trim().replace(/[।.]$/,'');const ty={action:'type',value:val,enter:/enter|এন্টার|পাঠাও|send/i.test(low)};
return{cmd:site0?{action:'steps',steps:[{action:'open',url:site0[1]},{action:'wait',ms:1200},ty]}:ty};}
const site=sites.find(x=>low.includes(x[0]));
if(searchW.some(w=>low.includes(w))){let q=low;[...searchW,...openW,'google','গুগল','youtube','ইউটিউব','করো','koro','দাও','please','ভাই','একটু','টা'].forEach(w=>{q=q.split(w).join(' ');});
q=q.replace(/[^\w\u0980-\u09FF ]+/g,' ').replace(/\s+/g,' ').trim();
if(q)return{url:(site&&site[1].includes('youtube')?'https://www.youtube.com/results?search_query=':'https://www.google.com/search?q=')+encodeURIComponent(q)};}
if(site&&(openW.some(w=>low.includes(w))||low.split(/\s+/).length<=3))return{url:site[1]};
if((low.includes('ব্রাউজার')||low.includes('browser'))&&openW.some(w=>low.includes(w)))return{url:'https://www.google.com'};
return null;}
function screenIntent(m){return /স্ক্রিন দেখ|screen দেখ|স্ক্রিনে কি|screen-এ কি|কি দেখতেছ|কী দেখতেছ|দেখে করো|দেখে বলো|কয়জন.*(sms|মেসেজ)|কয়টা.*(sms|মেসেজ)|(sms|মেসেজ).*পাঠাইছে|চেক কর|check কর/i.test(String(m));}
async function runScreenLoop(m,say){const seq=++screenSeq;add(m,'me');
const wait=add('👁️ স্ক্রিন দেখতেছি...','bot');setState('thinking','● Thinking');
let lastSay='';
for(let step=0;step<15;step++){if(seq!==screenSeq||!agentControl){wait.textContent='✋ থামলাম।';return wait.textContent;}
const shot=await sendExtCommand({action:'screenshot'});
if(seq!==screenSeq)return '';
if(!shot||!shot.ok||!shot.image){wait.textContent='⚠️ স্ক্রিন দেখা গেল না: '+((shot&&shot.error)||'extension নাই — PC-তে extension ON করুন');
browserStep(wait.textContent);if(say)speak(wait.textContent);return wait.textContent;}
browserStep('👁️ স্ক্রিন দেখলাম: '+(shot.title||shot.url||''));
let d;try{d=await post('/screen',{image:shot.image,message:m,step:step});}catch(e){d=null;}
if(seq!==screenSeq)return '';
if(!d||!d.ok){wait.textContent='⚠️ স্ক্রিন বুঝতে পারলাম না, আবার বলুন ভাই।';if(say)speak(wait.textContent);return wait.textContent;}
lastSay=d.say||'';wait.textContent=lastSay;if(say&&lastSay)speak(lastSay);
if(d.done||!d.cmd){history.push({role:'user',content:m},{role:'assistant',content:lastSay});history=history.slice(-20);
setState(calling&&!muted?'listening':'idle',calling&&!muted?'● Listening':'● Standby');return lastSay;}
browserStep('🖱️ করতেছি: '+d.cmd.action+(d.cmd.text?': '+d.cmd.text:''));
const r=await sendExtCommand(d.cmd);
if(seq!==screenSeq)return '';
browserStep(r&&r.ok?'✅ ধাপ শেষ, আবার স্ক্রিন দেখি':'⚠️ হয় নাই: '+((r&&r.error)||''));
if(!r||!r.ok){wait.textContent=lastSay+' (কাজটা হয় নাই ভাই)';return wait.textContent;}
await new Promise(r2=>setTimeout(r2,500));}
wait.textContent=lastSay+' (৬ ধাপ শেষ, আবার বললে আবার করবো)';return wait.textContent;}
async function ask(m,say){add(m,'me');const wait=add('ভাবতেছি...','bot');setState('thinking','● Thinking');
const urlM=String(m).match(/https?:\/\/\S+|(?:www\.)?[\w-]+\.(?:com|net|org|io|app|bd|ai|co)(?:\/\S*)?/i);
if(/^(থামো|থাম|stop|বন্ধ করো|বন্ধ)$/i.test(String(m).trim())){stopAll();wait.textContent='✋ থামলাম ভাই, বলুন।';return wait.textContent;}
if(screenIntent(m)&&agentControl){log.removeChild(wait);return runScreenLoop(m,say);}
let preTab=null,openedUrl=null,extSentUrl=null;const act=agentControl?detectActionJS(m):null;
if(!agentControl&&(detectActionJS(m)||urlM)){wait.textContent='✋ Agent Control OFF আছে — আপনি control-এ আছেন। কাজ করাতে উপরের বাটনে ON করুন।';setState('idle','● Standby');return wait.textContent;}
if(act&&act.cmd){if(extReady()){sendExtCommand(act.cmd).then(r=>browserStep(r&&r.ok?'✅ কাজ শেষ: '+act.cmd.action:'⚠️ হয় নাই: '+((r&&r.error)||'')));}else browserStep('⚠️ Extension নাই — scroll/click করতে extension install করুন।');}
else if(act){if(extReady()){extSentUrl=act.url;sendExtCommand({action:'open',url:act.url}).then(r=>browserStep(r&&r.ok?'✅ আপনার browser-এ খোলা শেষ: '+act.url:'⚠️ Extension পারে নাই: '+((r&&r.error)||'')));openedUrl=act.url;}else{try{const w=window.open(act.url,'_blank','noopener');if(w)openedUrl=act.url;}catch(e){}}}
else if(urlM){try{preTab=window.open('about:blank','_blank');}catch(e){}}
try{chatAbort=new AbortController();
const d=await fetch('/chat',{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},
body:JSON.stringify({message:m,history:history}),signal:chatAbort.signal}).then(r=>r.json());const t=d.ok?d.text:('ভুল: '+(d.error||'উত্তর আসে নাই'));wait.textContent=t;
if(d.ok){history.push({role:'user',content:m},{role:'assistant',content:t});history=history.slice(-20);}
if(d.ext_cmd&&agentControl&&!act){if(extReady())sendExtCommand(d.ext_cmd).then(r=>browserStep(r&&r.ok?'✅ কাজ শেষ':'⚠️ হয় নাই: '+((r&&r.error)||'')));else browserStep('⚠️ Extension নাই।');}
if(d.open_url&&agentControl){if(d.open_url!==openedUrl&&d.open_url!==extSentUrl){if(extReady()){sendExtCommand({action:'open',url:d.open_url});}else if(preTab&&!preTab.closed){try{preTab.location=d.open_url;}catch(e){}}else{try{window.open(d.open_url,'_blank','noopener');}catch(e){}}}
showBrowser(d.open_url,d.title,t);}else if(preTab&&!preTab.closed){try{preTab.close();}catch(e){}}
setState(calling&&!muted?'listening':'idle',calling&&!muted?'● Listening':'● Standby');
if(say&&d.ok)speak(t);return t;}
catch(e){if(preTab&&!preTab.closed){try{preTab.close();}catch(_){}}
if(e&&e.name==='AbortError'){wait.textContent='✋ থামলাম।';return '';}
wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';setState('idle','● Standby');return '';}}
let chatBusy=false;async function sendChat(e){if(e)e.preventDefault();if(chatBusy)return;const m=$('q').value.trim();if(!m)return;chatBusy=true;$('q').value='';$('b').disabled=true;try{await ask(m,false);}finally{chatBusy=false;$('b').disabled=false;$('q').focus();}}
$('f').addEventListener('submit',sendChat);$('b').addEventListener('click',sendChat);
let rec=null,processing=false,finalText='',silenceTimer=null,restartTimer=null,recRunning=false,listenStarting=false;
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
// --- শক্তিশালী কান: AGC mic + level meter + MediaRecorder segment + Groq Whisper fallback ---
// দূর/আস্তে কথা: autoGainControl বাড়িয়ে দেয়, noiseSuppression বন্ধ (আস্তে কথা কেটে ফেলে না),
// echoCancellation চালু (নিজের voice নিজে শোনে না)। SR বুঝতে না পারলে segment Whisper-এ যায়।
let micStream=null,micCtx=null,analyser=null,levelTimer=null,curLevel=0;
let recorder=null,recChunks=[],segmentTimer=null,segmentLevel=0,segmentSpeechFrames=0,segmentStartAt=0;
let noiseFloor=0.002,lastSpeechAt=0,utteranceSpeech=false,endpointPending=false;
let pendingParts=[],transcribeChain=Promise.resolve(),queuedSegs=0,srFinalText='';
let transcribing=false,lastSrAt=0,lastHandledText='',lastHandledAt=0,watchdog=null;
function speechThresh(){return Math.max(0.0045,noiseFloor*3);}
async function ensureMic(){
if(micStream&&micStream.getAudioTracks().some(t=>t.readyState==='live'))return true;
try{micStream=await navigator.mediaDevices.getUserMedia({audio:{autoGainControl:true,noiseSuppression:false,echoCancellation:true,channelCount:1,sampleRate:48000},video:false});}
catch(e){try{micStream=await navigator.mediaDevices.getUserMedia({audio:true,video:false});}catch(_){return false;}}
try{micCtx=new (window.AudioContext||window.webkitAudioContext)();
const src=micCtx.createMediaStreamSource(micStream);analyser=micCtx.createAnalyser();analyser.fftSize=1024;src.connect(analyser);
const buf=new Float32Array(analyser.fftSize);clearInterval(levelTimer);
levelTimer=setInterval(()=>{if(!analyser)return;analyser.getFloatTimeDomainData(buf);
let sum=0;for(let i=0;i<buf.length;i++)sum+=buf[i]*buf[i];
curLevel=Math.sqrt(sum/buf.length);
if(curLevel<noiseFloor*1.5)noiseFloor=noiseFloor*0.95+curLevel*0.05;
if(recorder&&recorder.state==='recording'&&curLevel>segmentLevel)segmentLevel=curLevel;
if(ttsSpeaking&&calling&&!muted){if(curLevel>Math.max(0.022,speechThresh()*4)){window.__barge=(window.__barge||0)+1;
if(window.__barge>=4){window.__barge=0;interruptSpeak();}}else window.__barge=0;}
if(curLevel>speechThresh()&&!ttsSpeaking){lastSpeechAt=Date.now();utteranceSpeech=true;
if(recorder&&recorder.state==='recording')segmentSpeechFrames++;}
// VAD endpoint: কথা থামলেই segment কেটে Whisper-এ পাঠাও (late কম)
if(utteranceSpeech&&recordingWanted()&&recorder&&recorder.state==='recording'
&&Date.now()-lastSpeechAt>650&&Date.now()-segmentStartAt>500){
endpointPending=true;utteranceSpeech=false;stopSegment();}
},50);}catch(e){}
return true;}
function recordingWanted(){return calling&&!muted&&!processing&&!ttsSpeaking&&agentControl&&micStream&&window.MediaRecorder;}
function startSegment(){if(!recordingWanted()||(recorder&&recorder.state==='recording'))return;
try{const mime=['audio/webm;codecs=opus','audio/webm','audio/mp4','audio/ogg;codecs=opus'].find(m=>MediaRecorder.isTypeSupported(m));
recorder=new MediaRecorder(micStream,mime?{mimeType:mime,audioBitsPerSecond:24000}:{audioBitsPerSecond:24000});
recChunks=[];segmentLevel=0;segmentSpeechFrames=0;segmentStartAt=Date.now();
const myRec=recorder,myLevel=()=>segmentLevel,myFrames=()=>segmentSpeechFrames;
recorder.ondataavailable=e=>{if(e.data&&e.data.size)recChunks.push(e.data);};
recorder.onstop=()=>{const blob=new Blob(recChunks,{type:myRec.mimeType||'audio/webm'});
const hadSpeech=myFrames()>=2||myLevel()>speechThresh();
if(recorder===myRec)recorder=null;
if(blob.size>1200&&hadSpeech&&agentControl)queueTranscribe(blob);
else maybeFlush();
if(recordingWanted())startSegment();};
recorder.start();clearTimeout(segmentTimer);
segmentTimer=setTimeout(()=>stopSegment(),12000);}catch(e){recorder=null;}}
function stopSegment(){clearTimeout(segmentTimer);
try{if(recorder&&recorder.state==='recording')recorder.stop();}catch(e){}}
function blobDataUrl(blob){return new Promise(res=>{const r=new FileReader();r.onload=()=>res(r.result);r.onerror=()=>res('');r.readAsDataURL(blob);});}
function queueTranscribe(blob){queuedSegs++;transcribing=true;
transcribeChain=transcribeChain.then(async()=>{
try{const dataUrl=await blobDataUrl(blob);if(!dataUrl)return;
const d=await post('/transcribe',{audio:dataUrl});
const t=d&&d.ok?String(d.text||'').trim():'';
if(t&&!pendingParts.join(' ').endsWith(t)){pendingParts.push(t);
$('callStatus').textContent='👂 '+pendingParts.join(' ');}}
catch(e){}finally{queuedSegs--;transcribing=queuedSegs>0;maybeFlush();}});}
function maybeFlush(){if(!endpointPending||queuedSegs>0||processing)return;
endpointPending=false;const t=(pendingParts.join(' ').trim()||srFinalText.trim());
pendingParts=[];srFinalText='';
if(t&&agentControl&&!(t===lastHandledText&&Date.now()-lastHandledAt<8000))handleFinal(t);
else if(calling&&!muted&&agentControl)$('callStatus').textContent='👂 শুনতেছি... বলুন';}
function scheduleRestart(delay){clearTimeout(restartTimer);
restartTimer=setTimeout(()=>{if(calling&&!muted&&!processing&&!ttsSpeaking&&agentControl)listen();},delay||200);}
async function handleFinal(t){if(!t||!agentControl)return;
if(processing){stopAll();processing=false;} // নতুন কথা = আগের কাজ থামাও (Skydive interrupt)
processing=true;finalText='';
lastHandledText=t;lastHandledAt=Date.now();clearTimeout(watchdog);stopSegment();
try{rec&&rec.stop();}catch(e){}
$('callStatus').textContent='শুনলাম: '+t;
try{await ask(t,true);}finally{processing=false;
const wait=setInterval(()=>{if(!ttsSpeaking&&!speechSynthesis.speaking){clearInterval(wait);
if(calling&&!muted&&agentControl){$('callStatus').textContent='👂 শুনতেছি... বলুন';scheduleRestart(120);}}},200);}}
function pickAlt(r){let best=r[0];for(let i=1;i<r.length;i++){if((r[i].confidence||0)>(best.confidence||0))best=r[i];}return best.transcript;}
async function listen(){if(!calling||muted||processing||ttsSpeaking||recRunning||listenStarting||!agentControl)return;
listenStarting=true;
try{await ensureMic();}finally{listenStarting=false;}
if(!calling||muted||processing||ttsSpeaking||!agentControl)return;
startSegment(); // Whisper-ই প্রধান কান, SR শুধু সাথে সাথে লেখা দেখায়
setState('listening','● Listening');$('callStatus').textContent='👂 শুনতেছি... বলুন';
if(!SR)return;
try{rec=new SR();}catch(e){return;}
rec.lang='bn-BD';rec.continuous=true;rec.interimResults=true;rec.maxAlternatives=3;
rec.onstart=()=>{recRunning=true;};
rec.onresult=e=>{let interim='';lastSrAt=Date.now();
for(let i=e.resultIndex;i<e.results.length;i++){const r=e.results[i];
if(r.isFinal){srFinalText=(srFinalText+' '+pickAlt(r)).trim();lastSpeechAt=Date.now();utteranceSpeech=true;}
else interim+=pickAlt(r);}
const shown=(srFinalText+' '+interim).trim();
if(shown&&!pendingParts.length)$('callStatus').textContent='👂 '+shown;
if(!window.MediaRecorder&&srFinalText){clearTimeout(silenceTimer);
silenceTimer=setTimeout(()=>{const t=srFinalText;srFinalText='';handleFinal(t);},550);}};
rec.onerror=e=>{recRunning=false;
if(e.error==='not-allowed'||e.error==='service-not-allowed'){
$('callStatus').textContent='মাইক অনুমতি দিন ভাই, তারপর আবার Start চাপ দিন।';}};
rec.onend=()=>{recRunning=false;
if(calling&&!muted&&!processing&&!ttsSpeaking&&agentControl)scheduleRestart(250);};
try{rec.start();}catch(e){recRunning=false;}}
$('callBtn').onclick=async()=>{if(!SR&&!window.MediaRecorder){$('callStatus').textContent='এই ব্রাউজারে মাইক শোনা চলে না — Chrome ব্যবহার করো।';return;}
calling=true;muted=false;$('muteBtn').textContent='🔇';
$('callBtn').disabled=true;$('stopBtn').disabled=false;$('muteBtn').disabled=false;
const micOk=await ensureMic();
if(!micOk)$('callStatus').textContent='মাইক অনুমতি দিন ভাই, তারপর আবার Start চাপ দিন।';
listen();};
$('muteBtn').onclick=()=>{muted=!muted;$('muteBtn').textContent=muted?'🔊':'🔇';
if(muted){clearTimeout(silenceTimer);clearTimeout(restartTimer);clearTimeout(watchdog);stopSegment();speakSeq++;ttsSpeaking=false;try{rec&&rec.stop()}catch(e){}try{speechSynthesis.cancel()}catch(e){}if(ttsAudio){try{ttsAudio.pause()}catch(e){}}
setState('idle','● Muted');$('callStatus').textContent='Mute করা আছে।';}
else{$('callStatus').textContent='Mute খুললাম, আবার বলুন...';scheduleRestart(200);}};
$('stopBtn').onclick=()=>{calling=false;muted=false;processing=false;clearTimeout(silenceTimer);clearTimeout(restartTimer);clearTimeout(watchdog);stopSegment();speakSeq++;ttsSpeaking=false;try{rec&&rec.stop()}catch(e){}speechSynthesis.cancel();if(ttsAudio){try{ttsAudio.pause()}catch(e){}}
clearInterval(levelTimer);analyser=null;
if(micStream){micStream.getTracks().forEach(t=>t.stop());micStream=null;}
if(micCtx){try{micCtx.close();}catch(e){}micCtx=null;}
pendingParts=[];srFinalText='';endpointPending=false;utteranceSpeech=false;
$('callBtn').disabled=false;$('stopBtn').disabled=true;$('muteBtn').disabled=true;$('muteBtn').textContent='🔇';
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
if(extReady()&&agentControl)sendExtCommand({action:'open',url:full});
else{try{preTab=window.open('about:blank','_blank');}catch(_){}}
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
/* activity hidden */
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
            self._send(200, json.dumps({"ok": True, "agent": "SHA ALI"}))
        elif path == "/extension.zip":
            import base64 as _b64
            self._send(200, _b64.b64decode(_EXT_ZIP_B64), "application/zip")
        elif path == "/activity":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try: since = int(qs.get("since", ["0"])[0])
            except Exception: since = 0
            self._send(200, json.dumps({"ok": True, "seq": _ACTIVITY_SEQ[0], "events": activity_since(since)}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def do_POST(self):
        if self.path not in ("/chat", "/browser", "/vision", "/search", "/tts", "/transcribe", "/screen"):
            return self._send(404, json.dumps({"ok": False, "error": "not found"}))
        limit = 7_000_000 if self.path in ("/vision","/screen") else 4_500_000 if self.path == "/transcribe" else 20000
        try:
            length = min(int(self.headers.get("Content-Length") or 0), limit)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"ok": False, "error": "ভুল request"}))
        if self.path == "/tts":
            audio, mime = tts_speak(payload.get("text", ""), "female")
            if audio:
                return self._send(200, audio, mime)
            return self._send(200, json.dumps({"ok": False, "error": mime}, ensure_ascii=False))
        if self.path == "/transcribe":
            result = transcribe_groq(payload.get("audio", ""))
            return self._send(200, json.dumps(result, ensure_ascii=False))
        if self.path == "/screen":
            result = screen_plan(str(payload.get("image","")), str(payload.get("message",""))[:500], step=int(payload.get("step",0) or 0))
            log_event(f"👁️ Screen plan: done={result.get('done')} cmd={result.get('cmd')}")
            return self._send(200, json.dumps(result, ensure_ascii=False))
        if self.path == "/search":
            q = str(payload.get("query", "")).strip()
            if not q:
                return self._send(400, json.dumps({"ok": False, "error": "query খালি"}))
            return self._send(200, json.dumps({"ok": True, "results": web_search(q)}, ensure_ascii=False))
        if self.path == "/browser":
            page = browser_open(payload.get("url", ""))
            if page.get("ok"): page["open_url"] = page["url"]
            elif str(page.get("url", "")).startswith("http"):
                page = {"ok": True, "open_url": page["url"], "title": page["url"],
                        "text": "খুলে দিলাম, নতুন ট্যাবে দেখুন।"}
            return self._send(200, json.dumps(page, ensure_ascii=False))
        if self.path == "/vision":
            prompt = str(payload.get("prompt", "")).strip() or "এই ছবিতে কি আছে বাংলায় বলো।"
            result = vision_ask(str(payload.get("image", "")), prompt)
            if result.get("ok"):
                threading.Thread(target=memory_save,args=({"task":"ছবি: "+prompt,"ans":result.get("text",""),"time":int(time.time())},),daemon=True).start()
            return self._send(200, json.dumps(result, ensure_ascii=False))
        message = str(payload.get("message", "")).strip()
        history = _clean_history(payload.get("history"))
        if not message:
            return self._send(400, json.dumps({"ok": False, "error": "message খালি"}))
        log_event(f"💬 তুমি বললা: {message[:200]}")
        action = detect_action(message)
        if action:
            log_event(f"🌐 Action: {action.get('title')} -> {action.get('open_url') or action.get('ext_cmd')}")
            log_event(f"🤖 উত্তর: {action['text']}")
            return self._send(200, json.dumps(action, ensure_ascii=False))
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
                u = url_m.group(0)
                if "://" not in u: u = "https://" + u
                result = {"ok": True, "open_url": u, "title": u,
                          "text": "ঠিক আছে, লিঙ্কটা খুলে দিলাম। নতুন ট্যাবে দেখুন।"}
        elif needs_search(message):
            result = search_and_answer(message, history) or ensemble(message, history=history)
        else:
            result = ensemble(message, history=history)
        if result.get("ok"):
            log_event(f"🤖 উত্তর: {str(result.get('text',''))[:200]}")
            threading.Thread(target=memory_save,args=({"task":message,"ans":result.get("text",""),"time":int(time.time())},),daemon=True).start()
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
    print("SHA ALI Agent চালু")
    log_event("🚀 SHA ALI Agent চালু — চোখ কান মুখ হাত সব তৈরি")
    threading.Thread(target=poll_loop, daemon=True).start()
    serve()

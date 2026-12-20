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


# --- Web search: নিজে নিজে তথ্য বের করে (free, key লাগে না) ---
_SEARCH_HINTS = ("খবর", "নিউজ", "news", "আজকের", "আজ", "এখন", "সর্বশেষ", "latest",
    "দাম", "price", "কত টাকা", "আবহাওয়া", "weather", "search", "খুঁজ", "তথ্য",
    "জানতে চাই", "বের করো", "খুঁজে দাও", "score", "স্কোর", "খেলা", "নির্বাচন",
    "সরকার", "ডলার", "সোনার", "ভর্তি", "রেজাল্ট", "result", "চাকরি", "job")
_QUESTION_HINTS = ("কি ", "কী ", "কে ", "কবে", "কোথায়", "কত", "কেন", "কিভাবে", "কীভাবে",
    "কার", "কোন", "what", "who", "when", "where", "how much", "how many", "why")
_SELF_HINTS = ("তুমি কে", "তোমার নাম", "তুমি কি পারো", "তুমি কী পারো", "আসসালামু",
    "হ্যালো", "hello", "hi ", "কেমন আছো", "ধন্যবাদ", "thanks")

def needs_search(message):
    m = " " + str(message).lower().strip() + " "
    if any(h in m for h in _SELF_HINTS):
        return False
    if any(h in m for h in _SEARCH_HINTS):
        return True
    return any(h in m for h in _QUESTION_HINTS) and len(m.strip()) >= 12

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

def search_and_answer(message):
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
                "শেষে 'সূত্র:' লিখে ব্যবহৃত লিঙ্কগুলো দাও।")
    result = ensemble(prompt)
    if result.get("ok"):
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
<body data-state="idle">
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
  <div class="orbWrap" aria-hidden="true"><div class="ring"></div><div class="ring ring2"></div><div class="ring ring3"></div><div class="orb"></div></div>
  <div class="state" id="stateLabel">● Standby</div>
  <p class="status" id="callStatus">Start চাপ দিলে মাইকে কথা বলবা, আমি শুনে মুখে উত্তর দেবো।</p>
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
  <h2 style="text-align:left;margin-top:18px">◈ Live Transcript</h2>
  <div id="log"><div class="msg bot">আসসালামু আলাইকুম ভাই! আমি SHA ALI. কি কাজ করতে হবে বলো। লিঙ্ক দিলে খুলে দেখবো।</div></div>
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
function setVoiceGender(g){voiceGender=g;localStorage.setItem('shaali_voice_gender',g);markVoice();
speak(g==='female'?'আসসালামু আলাইকুম ভাই, আমি SHA ALI, মেয়ে ভয়েস চালু হইলো।':'আসসালামু আলাইকুম ভাই, আমি SHA ALI, ছেলে ভয়েস চালু হইলো।');}
function speak(text){if(muted)return;try{speechSynthesis.cancel();const u=new SpeechSynthesisUtterance(text);u.lang='bn-BD';u.rate=1.1;
const v=pickVoice();if(v)u.voice=v;
u.pitch=voiceGender==='female'?1.25:0.85;
u.onstart=()=>setState('speaking','● Speaking');u.onend=()=>setState(calling?'listening':'idle',calling?'● Listening':'● Standby');
speechSynthesis.speak(u);}catch(e){}}
markVoice();if(speechSynthesis.onvoiceschanged!==undefined)speechSynthesis.onvoiceschanged=()=>{};
$('voiceMale').onclick=()=>setVoiceGender('male');
$('voiceFemale').onclick=()=>setVoiceGender('female');
$('speakTest').onclick=()=>speak('আসসালামু আলাইকুম ভাই, আমি SHA ALI, শুনতে পাচ্ছো?');
async function ask(m,say){add(m,'me');const wait=add('ভাবতেছি...','bot');setState('thinking','● Thinking');
try{const d=await post('/chat',{message:m});const t=d.ok?d.text:('ভুল: '+(d.error||'উত্তর আসে নাই'));wait.textContent=t;
setState('idle','● Standby');if(say&&d.ok)speak(t);return t;}
catch(e){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';setState('idle','● Standby');return '';}}
let chatBusy=false;async function sendChat(e){if(e)e.preventDefault();if(chatBusy)return;const m=$('q').value.trim();if(!m)return;chatBusy=true;$('q').value='';$('b').disabled=true;try{await ask(m,false);}finally{chatBusy=false;$('b').disabled=false;$('q').focus();}}
$('f').addEventListener('submit',sendChat);$('b').addEventListener('click',sendChat);
let rec=null;const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
function listen(){if(!calling||muted)return;rec=new SR();rec.lang='bn-BD';rec.interimResults=false;
rec.onresult=async e=>{const t=e.results[0][0].transcript;$('callStatus').textContent='শুনলাম: '+t;
await ask(t,true);$('callStatus').textContent='উত্তর দিলাম, আবার বলো...';
const wait=setInterval(()=>{if(!speechSynthesis.speaking){clearInterval(wait);listen();}},400);};
rec.onerror=e=>{$('callStatus').textContent='মাইক ভুল: '+e.error+' (https + মাইক অনুমতি লাগবে)';if(calling&&!muted)setTimeout(listen,1200);};
try{rec.start();setState('listening','● Listening');$('callStatus').textContent='👂 শুনতেছি... বলো';}catch(e){}}
$('callBtn').onclick=()=>{if(!SR){$('callStatus').textContent='এই ব্রাউজারে মাইক শোনা চলে না — Chrome ব্যবহার করো।';return;}
calling=true;muted=false;$('muteBtn').textContent='🔇 Mute';
$('callBtn').disabled=true;$('stopBtn').disabled=false;$('muteBtn').disabled=false;
speak('বলো ভাই, শুনতেছি');setTimeout(listen,900);};
$('muteBtn').onclick=()=>{muted=!muted;$('muteBtn').textContent=muted?'🔊 Unmute':'🔇 Mute';
if(muted){try{rec&&rec.stop()}catch(e){}try{speechSynthesis.cancel()}catch(e){}
setState('idle','● Muted');$('callStatus').textContent='Mute করা আছে।';}
else{$('callStatus').textContent='Mute খুললাম, আবার বলো...';listen();}};
$('stopBtn').onclick=()=>{calling=false;muted=false;try{rec&&rec.stop()}catch(e){}speechSynthesis.cancel();
$('callBtn').disabled=false;$('stopBtn').disabled=true;$('muteBtn').disabled=true;$('muteBtn').textContent='🔇 Mute';
setState('idle','● Standby');$('callStatus').textContent='কল শেষ।';};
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
const wait=add('👁️ ছবি দেখতেছি...','bot');setState('thinking','● Thinking');
try{const d=await post('/vision',{image:imageData,prompt:$('visionQ').value.trim()});
wait.textContent=d.ok?d.text:('ভুল: '+(d.error||'দেখা গেল না'));setState('idle','● Standby');if(d.ok)speak(d.text);}
catch(err){wait.textContent='ভুল: সার্ভারে পৌঁছানো যায় নাই';setState('idle','● Standby');}}
$('visionForm').addEventListener('submit',sendVision);$('visionBtn').addEventListener('click',sendVision);
async function sendBrowser(e){if(e)e.preventDefault();const u=$('url').value.trim();if(!u)return;
const wait=add('🌐 খুলতেছি: '+u,'bot');setState('thinking','● Thinking');
try{const d=await post('/browser',{url:u});
wait.textContent=d.ok?('📄 '+d.title+'\n'+d.url+'\n\n'+d.text.slice(0,800)):('ভুল: '+d.error);}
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
                "features": ["call-voice-in-out", "camera", "vision", "browser", "web-search", "live-activity", "tools"],
                "keys": {p: len(keys_for(p)) for p in ("gemini", "groq", "openrouter")}}))
        elif path == "/activity":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try: since = int(qs.get("since", ["0"])[0])
            except Exception: since = 0
            self._send(200, json.dumps({"ok": True, "seq": _ACTIVITY_SEQ[0], "events": activity_since(since)}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def do_POST(self):
        if self.path not in ("/chat", "/browser", "/vision", "/search"):
            return self._send(404, json.dumps({"ok": False, "error": "not found"}))
        limit = 7_000_000 if self.path == "/vision" else 20000
        try:
            length = min(int(self.headers.get("Content-Length") or 0), limit)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"ok": False, "error": "ভুল request"}))
        if self.path == "/search":
            q = str(payload.get("query", "")).strip()
            if not q:
                return self._send(400, json.dumps({"ok": False, "error": "query খালি"}))
            return self._send(200, json.dumps({"ok": True, "results": web_search(q)}, ensure_ascii=False))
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
            else:
                result = page
        elif needs_search(message):
            result = search_and_answer(message) or ensemble(message)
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

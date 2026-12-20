"""SHA ALI Agent - GitHub + Railway bot.
মস্তিষ্ক: সবচেয়ে শক্তিশালী ফ্রি API গুলো একসাথে -
 Gemini (main planner), Groq gpt-oss-120b (executor), OpenRouter free (voter/checker)
+ 15-20 backup key rotation, ensemble voting, planner+executor+checker,
memory, self-check retry. API key কখনো কোডে না - শুধু env.
"""
import os, time, json, urllib.request, collections, re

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

def _call(provider, prompt, system="তুমি SHA ALI Agent. বাংলায় ছোট করে উত্তর দাও।"):
    keys = keys_for(provider)
    if not keys:
        return {"ok": False, "provider": provider, "error": f"{provider} key নাই"}
    cfg = PROVIDERS[provider]; last = None
    for idx, key in enumerate(keys):
        try:
            req = urllib.request.Request(cfg["base"].rstrip("/") + "/chat/completions",
                data=json.dumps({"model": cfg["model"], "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read())
            return {"ok": True, "provider": provider, "model": cfg["model"],
                    "key_index": idx, "text": data["choices"][0]["message"]["content"]}
        except Exception as e:
            last = str(e); continue
    return {"ok": False, "provider": provider, "error": f"সব {provider} API শেষ/ভুল: {last}"}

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

# --- Ensemble voting: ৩ মস্তিষ্ক, মিলিয়ে সেরা উত্তর ---
def ensemble(prompt):
    votes = []
    for p in ("gemini", "groq", "openrouter"):
        r = _call(p, prompt)
        if r["ok"]: votes.append(r)
    if not votes:
        return {"ok": False, "error": "ensemble: কোনো API উত্তর দেয় নাই"}
    if len(votes) == 1:
        return {**votes[0], "votes": 1}
    # ভোট: সবচেয়ে লম্বা/সম্পূর্ণ উত্তর + অন্যদের মিল দেখে judge
    listing = "\n\n".join(f"[{i+1} {v['provider']}]\n{v['text']}" for i, v in enumerate(votes))
    judge = _call("gemini", f"নিচের {len(votes)}টা উত্তরের মধ্যে সবচেয়ে সঠিক ও সম্পূর্ণটা বেছে নাও, দরকার হলে মিলিয়ে সেরা উত্তরটা বাংলায় লিখো:\n\n{listing}",
                  system="তুমি বিচারক. সেরা উত্তর বেছে দাও।")
    if judge["ok"]:
        return {**judge, "votes": len(votes), "voters": [v["provider"] for v in votes]}
    best = max(votes, key=lambda v: len(v["text"]))
    return {**best, "votes": len(votes)}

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

def browser_task(url):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(); page = b.new_page(); page.goto(url, timeout=30000)
            title = page.title(); b.close(); return {"ok": True, "title": title}
    except Exception as e:
        return {"ok": False, "error": f"Browser চলল না: {e}"}

def call_owner(message):
    if not os.getenv("CALL_API_KEY"):
        return {"ok": False, "error": "CALL_API_KEY নাই - call এখনো চালু না"}
    return {"ok": False, "error": "Call provider বসানো বাকি"}

def run_once():
    for task in sheet_tasks():
        print("কাজ:", task)
        ans = smart_task(task)
        print(ans)

if __name__ == "__main__":
    print("SHA ALI Agent চালু. Gemini key:", len(keys_for("gemini")),
          "Groq:", len(keys_for("groq")), "OpenRouter:", len(keys_for("openrouter")))
    while True:
        try: run_once()
        except Exception as e: print("ভুল:", e)
        time.sleep(int(os.getenv("POLL_SECONDS", "300")))

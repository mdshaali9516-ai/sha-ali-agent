"""SHA ALI Agent - GitHub + Railway bot.
Brain: 1 main API + 15-20 backup API rotation (limit এলে পরেরটা).
Sheet-driven offline tasks, browser tasks, call placeholder, R2 memory.
API key কখনো কোডে না - শুধু environment variable.
"""
import os, time, json, urllib.request

# --- Brain: API rotation ---
def api_keys():
    keys = []
    if os.getenv("API_KEY_MAIN"): keys.append(os.getenv("API_KEY_MAIN"))
    for i in range(1, 21):
        k = os.getenv(f"API_KEY_{i}")
        if k: keys.append(k)
    return keys

def ask_brain(prompt, keys=None):
    """Main API আগে, limit/error হলে backup একে একে।"""
    keys = keys if keys is not None else api_keys()
    if not keys:
        return {"ok": False, "error": "API key নাই - Railway Variables এ API_KEY_MAIN বসাও"}
    base = os.getenv("API_BASE", "https://generativelanguage.googleapis.com/v1beta/openai")
    model = os.getenv("API_MODEL", "gemini-2.0-flash")
    last = None
    for idx, key in enumerate(keys):
        try:
            req = urllib.request.Request(
                base.rstrip("/") + "/chat/completions",
                data=json.dumps({"model": model, "messages": [
                    {"role": "system", "content": "তুমি SHA ALI Agent. বাংলায় ছোট করে উত্তর দাও।"},
                    {"role": "user", "content": prompt}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read())
            return {"ok": True, "key_index": idx, "text": data["choices"][0]["message"]["content"]}
        except Exception as e:
            last = str(e); continue  # পরের backup API
    return {"ok": False, "error": f"সব API শেষ/ভুল: {last}"}

# --- R2 memory (S3-compatible, boto3 থাকলে) ---
def r2_save(name, text):
    try:
        import boto3
        s3 = boto3.client("s3", endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"])
        s3.put_object(Bucket=os.getenv("R2_BUCKET", "tawzoon-state-private"), Key=f"agent-memory/{name}", Body=text.encode())
        return True
    except Exception as e:
        print("R2 save হয় নাই:", e); return False

# --- Sheet-driven offline tasks ---
def sheet_tasks():
    """Google Sheet CSV link থেকে কাজ পড়ে (SHEET_CSV_URL env)."""
    url = os.getenv("SHEET_CSV_URL")
    if not url: return []
    with urllib.request.urlopen(url, timeout=30) as r:
        rows = r.read().decode("utf-8", "ignore").strip().splitlines()
    return [r for r in rows[1:] if r.strip()]  # header বাদ

# --- Browser task (placeholder: Playwright থাকলে চলবে) ---
def browser_task(url):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(); page = b.new_page(); page.goto(url, timeout=30000)
            title = page.title(); b.close(); return {"ok": True, "title": title}
    except Exception as e:
        return {"ok": False, "error": f"Browser চলল না: {e}"}

# --- Call option (placeholder) ---
def call_owner(message):
    """Call API (Twilio/Vapi ইত্যাদি) key বসালে এখানে call যাবে। এখন placeholder."""
    if not os.getenv("CALL_API_KEY"):
        return {"ok": False, "error": "CALL_API_KEY নাই - call এখনো চালু না"}
    return {"ok": False, "error": "Call provider বসানো বাকি"}

def run_once():
    for task in sheet_tasks():
        print("কাজ:", task)
        ans = ask_brain(f"এই কাজটা করো: {task}")
        print(ans)
        r2_save(f"{int(time.time())}.txt", json.dumps({"task": task, "ans": ans}, ensure_ascii=False))

if __name__ == "__main__":
    print("SHA ALI Agent চালু. API আছে:", len(api_keys()), "টা")
    while True:
        try: run_once()
        except Exception as e: print("ভুল:", e)
        time.sleep(int(os.getenv("POLL_SECONDS", "300")))

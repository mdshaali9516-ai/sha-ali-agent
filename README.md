# SHA ALI Agent

GitHub + Railway bot. মস্তিষ্ক: সবচেয়ে শক্তিশালী ফ্রি API গুলো একসাথে কাজ করে —
- **Gemini 3.8 Flash** (Planner / বিচারক) + Gemini 3.5 Flash-Lite (বেশি কাজের জন্য)
- **Groq openai/gpt-oss-120b** (Executor, দ্রুত)
- **OpenRouter free** (Checker / ভোটার)
- প্রতিটায় ১৫-২০টা backup key rotation, ensemble voting (৩ মস্তিষ্ক মিলিয়ে সেরা উত্তর),
  planner+executor+checker, memory (local + R2), self-check retry (ভুল হলে নিজে আবার করে)।
Sheet অনুযায়ী offline-এও কাজ, browser কাজ, call option (placeholder)।

## চালু করা
1. এই folder GitHub repo-তে push করো।
2. Railway-তে repo connect করো (Procfile নিজে চলবে)।
3. Railway Variables-এ বসাও (কোডে কখনো key না):
   - `GEMINI_API_KEY` (+ backup `API_KEY_1` ... `API_KEY_20`)
   - `GROQ_API_KEY`, `OPENROUTER_API_KEY` (থাকলে বুদ্ধি আরও বাড়বে)
   - `SHEET_CSV_URL` (Google Sheet CSV export link)
   - `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`
   - `CALL_API_KEY` (call চালু করতে)
4. Deploy দাও। Sheet-এ কাজ লিখলেই agent ৫ মিনিট পরপর পড়ে কাজ করবে।

## ফাইল
- `agent.py` — মূল bot
- `requirements.txt`, `Procfile` — Railway-র জন্য

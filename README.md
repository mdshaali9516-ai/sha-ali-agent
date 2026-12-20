# SHA ALI Agent

GitHub + Railway bot. মস্তিষ্ক: ১টা main API + ১৫-২০টা backup API (limit এলে নিজে পরেরটায় যায়)।
Sheet অনুযায়ী offline-এও কাজ, browser কাজ, call option (placeholder), R2-তে memory।

## সত্যি কথা
- API বেশি থাকলে limit কমে, বুদ্ধি বাড়ে না।
- Unlimited call free-তে হয় না; call provider-এর টাকা লাগে।
- Railway free না (Hobby মাসে $5 থেকে)।

## চালু করা
1. এই folder GitHub repo-তে push করো।
2. Railway-তে repo connect করো (Procfile নিজে চলবে)।
3. Railway Variables-এ বসাও (কোডে কখনো key না):
   - `API_KEY_MAIN`, `API_KEY_1` ... `API_KEY_20`
   - `API_BASE`, `API_MODEL` (দরকার হলে)
   - `SHEET_CSV_URL` (Google Sheet CSV export link)
   - `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`
   - `CALL_API_KEY` (call চালু করতে)
4. Deploy দাও। Sheet-এ কাজ লিখলেই agent ৫ মিনিট পরপর পড়ে কাজ করবে।

## ফাইল
- `agent.py` — মূল bot
- `requirements.txt`, `Procfile` — Railway-র জন্য

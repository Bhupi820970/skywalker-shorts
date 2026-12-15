"""Tiny helpers for the Skywalker Telegram source. Public repo: logs stay coded, no titles/bot names."""
import re, random, asyncio, unicodedata
NOTES = []
def log(code): print(code, flush=True)
def note(**kw): NOTES.append(kw)
def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()
async def nap(lo=20, hi=60): await asyncio.sleep(random.uniform(lo, hi))
async def flood(fn, tries=3):
    from telethon.errors import FloodWaitError
    for _ in range(tries):
        try: return await fn()
        except FloodWaitError as e:
            log(f"W:{e.seconds}"); await asyncio.sleep(e.seconds + 3)
    raise RuntimeError("flood")

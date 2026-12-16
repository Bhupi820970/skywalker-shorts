"""Send a short note to the account's own Saved Messages (owner only)."""
import sys, os, asyncio
sys.path.insert(0, os.path.dirname(__file__))
from common import tg_client, log
async def main():
    c = await tg_client(); await c.send_message("me", sys.argv[1][:300]); await c.disconnect(); log("N:ok")
try: asyncio.run(main())
except Exception: log("N:x")

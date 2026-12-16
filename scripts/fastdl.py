"""Fast Telegram download: many separate MTProto connections to the file's DC, each pulling 1 MB blocks in parallel.
(One Telethon client serialises requests on one connection -> 70-85 min for a movie; this uses N connections.)
Falls back to the old single-connection path on any error, so a run never breaks because of the downloader."""
import asyncio, os, time
CH = 1024 * 1024

async def _sender(c, dc_id):
    from telethon.network import MTProtoSender
    from telethon.tl.functions import InvokeWithLayerRequest
    from telethon.tl.functions.auth import ExportAuthorizationRequest, ImportAuthorizationRequest
    from telethon.tl.alltlobjects import LAYER
    dc = await c._get_dc(dc_id)
    same = dc_id == c.session.dc_id
    s = MTProtoSender(c.session.auth_key if same else None, loggers=c._log)
    await s.connect(c._connection(dc.ip_address, dc.port, dc.id, loggers=c._log, proxy=c._proxy, local_addr=getattr(c, "_local_addr", None)))
    if not same:
        auth = await c(ExportAuthorizationRequest(dc_id))
        c._init_request.query = ImportAuthorizationRequest(id=auth.id, bytes=auth.bytes)
        await s.send(InvokeWithLayerRequest(LAYER, c._init_request))
    return s

async def _multi(c, msg, path, conns, max_bytes=None):
    from telethon import utils
    from telethon.tl.functions.upload import GetFileRequest
    size = msg.file.size if not max_bytes else min(msg.file.size, max_bytes)
    dc_id, loc = utils.get_input_location(msg.media)
    n_ch = (size + CH - 1) // CH
    senders = []
    for _ in range(conns):
        try: senders.append(await asyncio.wait_for(_sender(c, dc_id), 30))
        except Exception as e: print(f"D:snd {type(e).__name__}: {str(e)[:100]}", flush=True); break
    print(f"D:conns {len(senders)} dc{dc_id} same={dc_id == c.session.dc_id}", flush=True)
    if not senders: raise RuntimeError("no senders")
    with open(path, "wb") as f: f.truncate(size)
    q = asyncio.Queue()
    for k in range(n_ch): q.put_nowait(k)
    fd = os.open(path, os.O_WRONLY); done = [0]; t0 = time.time()
    async def work(s):
        while True:
            try: k = q.get_nowait()
            except asyncio.QueueEmpty: return
            a = 0
            while a < 6:
                try:
                    r = await asyncio.wait_for(s.send(GetFileRequest(loc, offset=k * CH, limit=CH)), 60)
                    os.pwrite(fd, r.bytes[:max(0, size - k * CH)], k * CH); done[0] += 1
                    if done[0] % 200 == 0: print(f"D:{done[0]}/{n_ch} {done[0] / max(1, time.time() - t0):.1f}MB/s", flush=True)
                    break
                except Exception as e:
                    if type(e).__name__.startswith("Flood") and getattr(e, "seconds", None) is not None:
                        await asyncio.sleep(e.seconds + 1); continue     # Telegram non-Premium speed limit: wait, never fail
                    if a == 0: print(f"D:retry {type(e).__name__}: {str(e)[:80]}", flush=True)
                    if a == 5: raise
                    await asyncio.sleep(2 + a * 3); a += 1
    try:
        await asyncio.gather(*(work(s) for s in senders))
    finally:
        os.close(fd)
        for s in senders:
            try: await s.disconnect()
            except Exception: pass
    if os.path.getsize(path) != size: raise RuntimeError("size")
    return len(senders)

async def fast_download(c, msg, path, parts=4):
    size = getattr(getattr(msg, "file", None), "size", 0) or 0
    t0 = time.time()
    if size < 32 * CH:
        await msg.download_media(file=path); return path
    try:
        n = await _multi(c, msg, path, parts)
        dt = max(1, time.time() - t0); print(f"D:multi {n}c {size // CH}MB {int(dt)}s {size / CH / dt:.1f}MB/s", flush=True)
        return path
    except Exception as e:
        print(f"D:multix {type(e).__name__}: {str(e)[:120]}", flush=True)
        if os.path.exists(path): os.remove(path)
        await msg.download_media(file=path); return path

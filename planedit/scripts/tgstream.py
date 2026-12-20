"""Cut only the needed seconds of a Telegram video WITHOUT downloading the whole file.
A tiny local HTTP server (same event loop as the Telethon client) serves byte ranges straight from Telegram;
ffmpeg seeks over HTTP, so only the container index + the few MB around each timestamp are fetched.
Telegram limits non-Premium download speed (~1 MB/s), so this is what makes a 3-4 GB movie usable in minutes."""
import asyncio, os, time
CH = 1024 * 1024
STATS = {"bytes": 0}

async def _serve(c, msg, size):
    """BiBi Dec 18: every 1 MB piece downloaded from Telegram is kept on local disk for this run.
    Later reads of the same piece (repeated seeks, audio checks, montage probes) come from disk,
    so the same data is not downloaded from Telegram again."""
    import tempfile, hashlib
    doc = getattr(getattr(msg, "document", None), "id", "") or getattr(msg, "id", "")
    cdir = os.path.join(tempfile.gettempdir(), "tgs_" + hashlib.sha1(f"{doc}|{size}".encode()).hexdigest()[:16])
    os.makedirs(cdir, exist_ok=True)
    locks = {}

    async def get_chunk(ci):
        fp = os.path.join(cdir, f"{ci}.bin")
        off = ci * CH
        want = min(CH, size - off)
        if want <= 0: return b""
        if os.path.exists(fp) and os.path.getsize(fp) == want:
            with open(fp, "rb") as f: return f.read()
        lk = locks.setdefault(ci, asyncio.Lock())
        async with lk:
            if os.path.exists(fp) and os.path.getsize(fp) == want:
                with open(fp, "rb") as f: return f.read()
            buf = bytearray()
            async for chunk in c.iter_download(msg.media, offset=off, limit=(want + CH - 1) // CH, request_size=CH, file_size=size):
                buf += bytes(chunk)
                if len(buf) >= want: break
            data = bytes(buf[:want])
            STATS["bytes"] += len(data)
            if len(data) == want:
                tmp = fp + f".{id(asyncio.current_task())}.tmp"
                with open(tmp, "wb") as f: f.write(data)
                os.replace(tmp, fp)
            return data

    async def handle(r, w):
        try:
            head = (await r.readuntil(b"\r\n\r\n")).decode("latin1")
            meth = head.split(" ", 1)[0]; a, b = 0, size - 1
            for ln in head.split("\r\n"):
                if ln.lower().startswith("range:") and "bytes=" in ln:
                    x, _, y = ln.split("=", 1)[1].strip().partition("-")
                    a = int(x or 0); b = min(int(y), size - 1) if y else size - 1
            ranged = any(l.lower().startswith("range:") for l in head.split("\r\n"))
            n = max(0, b - a + 1)
            hdr = ("HTTP/1.1 206 Partial Content\r\n" if ranged else "HTTP/1.1 200 OK\r\n") + \
                  f"Content-Type: application/octet-stream\r\nAccept-Ranges: bytes\r\nContent-Length: {n}\r\n" + \
                  (f"Content-Range: bytes {a}-{b}/{size}\r\n" if ranged else "") + "Connection: close\r\n\r\n"
            w.write(hdr.encode()); await w.drain()
            if meth == "HEAD" or n == 0: return
            pos = a; end = a + n
            while pos < end:
                ci = pos // CH
                data = await get_chunk(ci)
                base = ci * CH
                if not data: break
                part = data[pos - base: min(len(data), end - base)]
                if not part: break
                w.write(part); await w.drain()
                pos += len(part)
        except (ConnectionError, asyncio.IncompleteReadError, BrokenPipeError):
            pass
        finally:
            try: w.close()
            except Exception: pass
    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]

async def cut_many(c, msg, jobs, ext=".mkv"):
    """jobs: list of (t_start_seconds, duration, out_path). Returns list of out paths that were made."""
    size = msg.file.size; srv, port = await _serve(c, msg, size); url = f"http://127.0.0.1:{port}/src{ext}"
    made, t0 = [], time.time()
    try:
        for (t, d, out) in jobs:
            cmd = ["ffmpeg", "-y", "-v", "error", "-seekable", "1", "-ss", f"{max(0.0, t):.3f}", "-i", url, "-t", f"{d:.3f}",
                   "-map", "0:v:0", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", out]
            for a in range(3):
                p = await asyncio.create_subprocess_exec(*cmd); rc = await p.wait()
                if rc == 0 and os.path.exists(out) and os.path.getsize(out) > 1000: made.append(out); break
                await asyncio.sleep(3)
    finally:
        srv.close()
    print(f"S:cut {len(made)}/{len(jobs)} {STATS['bytes'] // CH}MB of {size // CH}MB in {int(time.time() - t0)}s", flush=True)
    return made

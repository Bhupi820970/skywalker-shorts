"""Cut only the needed seconds of a Telegram video WITHOUT downloading the whole file.
A tiny local HTTP server (same event loop as the Telethon client) serves byte ranges straight from Telegram;
ffmpeg seeks over HTTP, so only the container index + the few MB around each timestamp are fetched.
Telegram limits non-Premium download speed (~1 MB/s), so this is what makes a 3-4 GB movie usable in minutes."""
import asyncio, os, time
CH = 1024 * 1024
STATS = {"bytes": 0}

async def _serve(c, msg, size):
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
            start = a - a % CH; skip = a - start; left = n
            async for chunk in c.iter_download(msg.media, offset=start, request_size=CH, file_size=size):
                chunk = bytes(chunk)[skip:]; skip = 0
                if len(chunk) > left: chunk = chunk[:left]
                w.write(chunk); await w.drain(); left -= len(chunk); STATS["bytes"] += len(chunk)
                if left <= 0: break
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

import os, shutil, tempfile, threading, time
from collections import defaultdict, deque
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_file
from werkzeug.middleware.proxy_fix import ProxyFix
import yt_dlp

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app)
SITE = os.getenv("SITE_NAME", "VidTube Downloader")
DOMAINS = ("youtube.com", "youtu.be", "tiktok.com", "facebook.com", "fb.watch",
           "instagram.com", "pinterest.com", "pin.it", "dailymotion.com", "dai.ly",
           "twitter.com", "x.com", "vimeo.com", "reddit.com", "soundcloud.com", "twitch.tv")
SLOTS = threading.Semaphore(3)   # ek waqt mein 3 downloads
HITS = defaultdict(deque)

def valid(url):
    p = urlparse(url)
    h = (p.hostname or "").lower()
    return p.scheme in ("http", "https") and any(h == d or h.endswith("." + d) for d in DOMAINS)

def limited():
    q, now = HITS[request.remote_addr], time.time()
    while q and now - q[0] > 60: q.popleft()
    q.append(now)
    return len(q) > 15

def options(**extra):
    o = {"noplaylist": True, "quiet": True, "socket_timeout": 20,
         "allowed_extractors": ["default", "-generic"],
         "max_filesize": 500 * 1024 * 1024}
    if os.getenv("COOKIE_FILE"): o["cookiefile"] = os.getenv("COOKIE_FILE")
    return {**o, **extra}

@app.after_request
def cors(r):
    r.headers["Access-Control-Allow-Origin"] = os.getenv("SITE_ORIGIN", "*")
    r.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return r

@app.get("/")
def home(): return "VidTube server is running"

@app.post("/api/info")
def info():
    if limited(): return jsonify(error="Too many requests. Wait a minute."), 429
    url = (request.get_json(silent=True) or {}).get("url", "").strip()
    if not valid(url): return jsonify(error="Paste a link from a supported platform."), 400
    try:
        with yt_dlp.YoutubeDL(options()) as y:
            d = y.extract_info(url, download=False)
    except Exception:
        app.logger.exception("info")
        return jsonify(error="Could not read this video. It may be private or blocked."), 422
    sizes = {min(f["width"], f["height"]) for f in d.get("formats", [])
             if f.get("width") and f.get("height") and f.get("vcodec") != "none"}
    qualities = [q for q in (1080, 720, 480, 360) if any(s >= q for s in sizes)]
    def mb(f): return f.get("filesize") or f.get("filesize_approx") or 0
    fs = d.get("formats", [])
    audio = max((mb(f) for f in fs if f.get("vcodec") == "none"), default=0)
    sizes = {}
    for q in qualities:
        if q == "best": continue
        v = max((mb(f) + (audio if f.get("acodec") == "none" else 0) for f in fs
                 if f.get("width") and f.get("height") and min(f["width"], f["height"]) == q), default=0)
        if v: sizes[q] = round(v / 1048576, 1)
    return jsonify(sizes=sizes, title=d.get("title", "Video"), thumb=d.get("thumbnail"),
                   seconds=d.get("duration"), qualities=qualities or ["best"])

@app.get("/api/download")
def download():
    url, q = request.args.get("url", ""), request.args.get("q", "best")
    if limited() or not valid(url) or q not in ("1080", "720", "480", "360", "best", "mp3"):
        return "Invalid request or too many tries.", 400
    if not SLOTS.acquire(blocking=False): return "Server busy. Try again in a minute.", 503
    folder = tempfile.mkdtemp()
    try:
        o = options(outtmpl=f"{folder}/%(title).80B.%(ext)s", restrictfilenames=True)
        if q == "mp3":
            o.update(format="ba/b", postprocessors=[{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}])
        else:
            res = "res" if q == "best" else f"res:{q}"
            o.update(format="bv*+ba/b", merge_output_format="mp4",
                     format_sort=[res, "vcodec:h264", "ext:mp4:m4a"])
        with yt_dlp.YoutubeDL(o) as y: y.download([url])
        files = [f for f in os.listdir(folder) if not f.endswith(".part")]
        if not files: raise RuntimeError("no file (too large?)")
        path = os.path.join(folder, max(files, key=lambda f: os.path.getsize(os.path.join(folder, f))))
        res = send_file(path, as_attachment=True)
        res.call_on_close(lambda: shutil.rmtree(folder, ignore_errors=True))
        return res
    except Exception:
        app.logger.exception("download")
        shutil.rmtree(folder, ignore_errors=True)
        return "Download failed. The video may be private, too large or blocked.", 422
    finally:
        SLOTS.release()

if __name__ == "__main__":
    app.run(port=5000)

#!/usr/bin/env python3
"""Multi-strategy fetch of a YouTube video from a datacenter IP.

Stages:
  1. cobalt instances (several payload shapes)
  2. live Invidious instances (fetched dynamically)
  3. live Piped instances (fetched dynamically)
  4. yt-dlp through free public HTTP proxies (probe first, then download)

Success = a file at media/source.mp4 bigger than MIN_BYTES.
"""

import concurrent.futures
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

VIDEO_ID = os.environ.get("VIDEO_ID", "VhU8FDwmXJE")
OUT = os.environ.get("OUT", "media/source.mp4")
MIN_BYTES = 2_000_000
LOG = os.environ.get("LOG", "media/fetch.log")
DEADLINE = float(os.environ.get("DEADLINE_SECONDS", "4200"))
START = time.time()

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

logf = open(LOG, "a", buffering=1)


def log(*parts):
    line = " ".join(str(p) for p in parts)
    print(line)
    logf.write(line + "\n")


def time_left():
    return DEADLINE - (time.time() - START)


def http(url, data=None, headers=None, timeout=30):
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    body = json.dumps(data).encode() if data is not None else None
    if body:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs)
    return urllib.request.urlopen(req, timeout=timeout, context=CTX)


def fetch_bytes(url, headers=None, timeout=30, data=None):
    with http(url, data=data, headers=headers, timeout=timeout) as resp:
        return resp.read()


def fetch_json(url, data=None, headers=None, timeout=30):
    return json.loads(fetch_bytes(url, headers=headers, timeout=timeout, data=data).decode("utf-8", "replace"))


def duration_of(path):
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=120,
        )
        return float(res.stdout.strip() or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def valid(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    if size < MIN_BYTES:
        return False
    with open(path, "rb") as fh:
        head = fh.read(300).lstrip().lower()
    if head.startswith(b"<!doctype") or head.startswith(b"<html") or head.startswith(b"{"):
        return False
    return True


def download(url, headers=None, timeout=900):
    tmp = OUT + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    with http(url, headers=headers, timeout=timeout) as resp, open(tmp, "wb") as fh:
        shutil.copyfileobj(resp, fh, 1024 * 256)
    if not valid(tmp):
        raise RuntimeError(f"invalid payload ({os.path.getsize(tmp)} bytes)")
    os.replace(tmp, OUT)
    return os.path.getsize(OUT)


# ---------------------------------------------------------------- cobalt
COBALT_PAYLOADS = [
    {"url": "https://www.youtube.com/watch?v=" + VIDEO_ID},
    {"url": "https://www.youtube.com/watch?v=" + VIDEO_ID, "videoQuality": "480"},
    {"url": "https://www.youtube.com/watch?v=" + VIDEO_ID, "vQuality": "480", "isAudioOnly": False},
    {"url": "https://www.youtube.com/watch?v=" + VIDEO_ID, "downloadMode": "auto", "videoQuality": "480"},
]

COBALT_HOSTS = [
    "https://cobalt-backend.canine.tools",
    "https://api.cobalt.tools",
    "https://cobalt.api.timelessnesses.me",
    "https://api.cobalt.best",
    "https://co.eepy.today",
    "https://cobalt.meowing.de",
    "https://cobalt.255x.ru",
    "https://cobalt-api.ayo.tf",
    "https://api.dl.eov2.com",
]


def stage_cobalt():
    for host in COBALT_HOSTS:
        for payload in COBALT_PAYLOADS:
            if time_left() < 300:
                return False
            try:
                data = fetch_json(
                    host + "/",
                    data=payload,
                    headers={"Accept": "application/json", "Accept-Language": "en"},
                    timeout=30,
                )
            except urllib.error.HTTPError as exc:
                body = exc.read()[:200].decode("utf-8", "replace")
                log(f"  {host} -> HTTP {exc.code} {body}")
                if exc.code in (400, 401, 403):
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                log(f"  {host} -> {type(exc).__name__}: {exc}")
                break
            status, url = data.get("status"), data.get("url")
            if status in ("tunnel", "redirect") and url:
                log(f"  {host} -> {status}, downloading")
                try:
                    size = download(url, headers={"Accept": "*/*", "Referer": host + "/"}, timeout=900)
                    log(f"  COBALT OK {size} bytes")
                    return True
                except Exception as exc:  # noqa: BLE001
                    log("  download failed:", exc)
            else:
                log(f"  {host} -> {status} {str(data)[:150]}")
                break
    return False


# ------------------------------------------------------------- invidious
def invidious_hosts():
    hosts = []
    try:
        data = fetch_json("https://api.invidious.io/instances.json?sort_by=type,users", timeout=25)
        for entry in data:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            info = entry[1] or {}
            if info.get("type") == "https" and info.get("api") is not False:
                uri = info.get("uri")
                if uri:
                    hosts.append(uri.rstrip("/"))
    except Exception as exc:  # noqa: BLE001
        log("  instance list failed:", exc)
    for extra in ("https://inv.nadeko.net", "https://yewtu.be", "https://invidious.nerdvpn.de"):
        if extra not in hosts:
            hosts.append(extra)
    log("  instances:", len(hosts))
    return hosts


def stage_invidious():
    for host in invidious_hosts():
        if time_left() < 300:
            return False
        try:
            info = fetch_json(host + f"/api/v1/videos/{VIDEO_ID}?fields=formatStreams", timeout=25)
        except Exception as exc:  # noqa: BLE001
            log(f"  {host} -> {type(exc).__name__}: {str(exc)[:90]}")
            continue
        streams = [s for s in (info.get("formatStreams") or []) if s.get("url")]
        log(f"  {host} -> {len(streams)} muxed streams")
        for stream in sorted(streams, key=lambda s: int(s.get("itag", 0) != 18)):
            try:
                size = download(stream["url"], headers={"Referer": host + "/"}, timeout=900)
                log(f"  INVIDIOUS OK {size} bytes via {host} itag={stream.get('itag')}")
                return True
            except Exception as exc:  # noqa: BLE001
                log("   direct stream failed:", str(exc)[:100])
        for itag in (18, 22):
            try:
                size = download(f"{host}/latest_version?id={VIDEO_ID}&itag={itag}", timeout=900)
                log(f"  INVIDIOUS OK {size} bytes via {host} proxy itag={itag}")
                return True
            except Exception as exc:  # noqa: BLE001
                log(f"   latest_version itag={itag} failed:", str(exc)[:90])
    return False


# ----------------------------------------------------------------- piped
def piped_hosts():
    hosts = []
    try:
        data = fetch_json("https://piped-instances.kavin.rocks/", timeout=25)
        for inst in data:
            api = inst.get("api_url")
            if api:
                hosts.append(api.rstrip("/"))
    except Exception as exc:  # noqa: BLE001
        log("  instance list failed:", exc)
    for extra in ("https://pipedapi.kavin.rocks", "https://pipedapi.adminforge.de"):
        if extra not in hosts:
            hosts.append(extra)
    log("  instances:", len(hosts))
    return hosts


def stage_piped():
    for host in piped_hosts():
        if time_left() < 300:
            return False
        try:
            data = fetch_json(host + f"/streams/{VIDEO_ID}", timeout=25)
        except Exception as exc:  # noqa: BLE001
            log(f"  {host} -> {type(exc).__name__}: {str(exc)[:90]}")
            continue
        streams = [s for s in (data.get("videoStreams") or []) if s.get("url") and not s.get("videoOnly")]
        log(f"  {host} -> {len(streams)} muxed streams")
        for stream in sorted(streams, key=lambda s: s.get("height") or 0):
            try:
                size = download(stream["url"], timeout=900)
                log(f"  PIPED OK {size} bytes via {host}")
                return True
            except Exception as exc:  # noqa: BLE001
                log("   stream failed:", str(exc)[:100])
    return False


# ------------------------------------------------------ yt-dlp + proxies
PROXY_SOURCES = [
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=5000&country=all&ssl=yes&anonymity=all",
]


def proxy_list(limit=140):
    found = []
    for src in PROXY_SOURCES:
        try:
            text = fetch_bytes(src, timeout=35).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            log(f"  proxy source failed {src[:60]}: {exc}")
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})", line)
            if m:
                item = f"http://{m.group(1)}:{m.group(2)}"
                if item not in found:
                    found.append(item)
    log("  proxies collected:", len(found))
    return found[:limit]


def probe(proxy):
    """Return the proxy if yt-dlp can extract the video through it."""
    cmd = [
        "yt-dlp",
        "--no-playlist", "--no-warnings", "--simulate",
        "--socket-timeout", "8", "--retries", "0", "--fragment-retries", "0",
        "--proxy", proxy,
        "--print", "%(format_id)s %(title)s",
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
    except subprocess.TimeoutExpired:
        return None
    if res.returncode == 0 and res.stdout.strip():
        return proxy
    return None


def stream_url_via_proxy(proxy):
    """Use the proxy only for extraction, returning a direct googlevideo URL."""
    cmd = [
        "yt-dlp", "--no-playlist", "--no-warnings", "-g",
        "-f", "b[height<=480]/b[height<=720]/b", "--proxy", proxy,
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        log("   extraction timeout")
        return None
    if res.returncode == 0:
        urls = [u.strip() for u in res.stdout.splitlines() if u.strip().startswith("http")]
        return urls[0] if urls else None
    log("   extraction failed:", (res.stderr.strip().splitlines() or [""])[-1][:180])
    return None


def curl_download(url, proxy):
    tmp = OUT + ".part"
    cmd = [
        "curl", "-sSL", "--proxy", proxy,
        "--retry", "10", "--retry-all-errors", "--retry-delay", "2",
        "--connect-timeout", "20", "--max-time", "1500",
        "-C", "-", "-o", tmp, url,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1600)
    except subprocess.TimeoutExpired:
        return 0
    if res.returncode != 0:
        log("   curl exit", res.returncode, (res.stderr or "").strip()[-150:])
        return 0
    dur = duration_of(tmp)
    size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    log(f"   curl got {size} bytes, {dur:.1f}s")
    if valid(tmp) and dur >= 1500:
        os.replace(tmp, OUT)
        return size
    return 0


def stage_proxies():
    proxies = proxy_list(limit=260)
    if not proxies:
        return False
    log("  probing proxies in parallel ...")
    good = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        futures = {pool.submit(probe, p): p for p in proxies}
        for fut in concurrent.futures.as_completed(futures):
            try:
                res = fut.result()
            except Exception:  # noqa: BLE001
                res = None
            if res:
                good.append(res)
                log(f"  working proxy: {res}")
                if len(good) >= 10:
                    break
    log("  usable proxies:", len(good))
    if not good:
        return False

    for proxy in good:
        if time_left() < 200:
            log("  out of time budget")
            break
        log(f"  --- trying {proxy}")
        url = stream_url_via_proxy(proxy)
        if not url:
            continue
        log("   got direct url, downloading")
        size = curl_download(url, proxy)
        if size:
            log(f"  PROXY OK via {proxy} ({size} bytes)")
            return True
        for stale in os.listdir("media"):
            if stale.startswith("source.mp4"):
                try:
                    os.remove(os.path.join("media", stale))
                except OSError:
                    pass
    return False


def main():
    log(f"=== multi-strategy fetch start {time.strftime('%H:%M:%S')} ===")
    stages = (
        ("invidious", stage_invidious),
        ("piped", stage_piped),
        ("cobalt", stage_cobalt),
        ("yt-dlp+proxies", stage_proxies),
    )
    for name, fn in stages:
        if os.path.exists(OUT) and valid(OUT):
            break
        log(f"### stage: {name} (time left {int(time_left())}s)")
        try:
            if fn():
                log(f"### SUCCESS via {name}")
                log("final size:", os.path.getsize(OUT))
                return 0
        except Exception as exc:  # noqa: BLE001
            log(f"### stage {name} crashed: {exc}")
    if os.path.exists(OUT) and valid(OUT):
        return 0
    log("### ALL STRATEGIES FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())

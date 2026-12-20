#!/usr/bin/env python3
"""Try several public mirrors/proxies to obtain a copy of the source video.

The GitHub runner IP range is hard-blocked by YouTube, so direct yt-dlp fails
with "Sign in to confirm you're not a bot". This script walks a list of public
front-ends (cobalt, Piped, Invidious) and downloads the first usable file.
"""

import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

VIDEO_ID = os.environ.get("VIDEO_ID", "VhU8FDwmXJE")
OUT = os.environ.get("OUT", "media/source.mp4")
MIN_BYTES = 2_000_000
LOG = os.environ.get("LOG", "media/fetch.log")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

logf = open(LOG, "a", buffering=1)


def log(*parts):
    line = " ".join(str(p) for p in parts)
    print(line)
    logf.write(line + "\n")


def http(url, data=None, headers=None, timeout=60, method=None):
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    return urllib.request.urlopen(req, timeout=timeout)


def download(url, headers=None, timeout=1200):
    tmp = OUT + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    with http(url, headers=headers, timeout=timeout) as resp, open(tmp, "wb") as fh:
        shutil.copyfileobj(resp, fh, 1024 * 256)
    size = os.path.getsize(tmp)
    if size < MIN_BYTES:
        os.remove(tmp)
        raise RuntimeError(f"too small ({size} bytes)")
    os.replace(tmp, OUT)
    return size


def looks_html(path):
    try:
        with open(path, "rb") as fh:
            head = fh.read(200).lstrip().lower()
        return head.startswith(b"<!doctype") or head.startswith(b"<html")
    except OSError:
        return False


COBALT = [
    "https://cobalt-api.kwiatekmiki.com",
    "https://cobalt-backend.canine.tools",
    "https://cobalt.api.timelessnesses.me",
    "https://api.cobalt.best",
    "https://co.eepy.today",
    "https://cobalt.aeong.dev",
    "https://api.cobalt.tools",
]

PIPED = [
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://api.piped.private.coffee",
    "https://piped-api.lunar.icu",
    "https://pipedapi.ducks.party",
    "https://pipedapi.reallyaweso.me",
]

INVIDIOUS = [
    "https://inv.nadeko.net",
    "https://invidious.jing.rocks",
    "https://iv.datura.network",
    "https://invidious.privacyredirect.com",
    "https://inv.tux.pizza",
    "https://yewtu.be",
]


def try_cobalt():
    payload = {
        "url": f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "videoQuality": "480",
        "downloadMode": "auto",
        "filenameStyle": "basic",
    }
    for base in COBALT:
        try:
            log(f"--- cobalt {base}")
            with http(
                base + "/",
                data=payload,
                headers={"Accept": "application/json", "Accept-Language": "en"},
                timeout=45,
            ) as resp:
                raw = resp.read().decode("utf-8", "replace")
            log("    response:", raw[:300])
            data = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            log("    failed:", exc)
            continue
        status = data.get("status")
        url = data.get("url")
        if status not in ("tunnel", "redirect") or not url:
            log("    no url:", status, data.get("error", {}).get("code") if isinstance(data.get("error"), dict) else "")
            continue
        try:
            if status == "redirect":
                size = download(url)
            else:
                size = download(
                    url,
                    headers={"Accept": "*/*", "Referer": base + "/"},
                )
            if looks_html(OUT):
                raise RuntimeError("got html instead of video")
            log(f"    OK {size} bytes from {base}")
            return True
        except Exception as exc:  # noqa: BLE001
            log("    download failed:", exc)
    return False


def try_piped():
    for host in PIPED:
        try:
            log(f"--- piped {host}")
            with http(host + f"/streams/{VIDEO_ID}", timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            streams = [
                s
                for s in (data.get("videoStreams") or [])
                if s.get("url") and not s.get("videoOnly")
            ]
            streams.sort(key=lambda s: s.get("height") or 0)
            if not streams:
                log("    no muxed stream")
                continue
            pick = streams[0]
            log("    pick:", pick.get("quality"), pick.get("mimeType"))
            size = download(pick["url"])
            if looks_html(OUT):
                raise RuntimeError("got html instead of video")
            log(f"    OK {size} bytes from {host}")
            return True
        except Exception as exc:  # noqa: BLE001
            log("    failed:", exc)
    return False


def try_invidious():
    for host in INVIDIOUS:
        for itag in (18, 22):
            try:
                log(f"--- invidious {host} itag={itag}")
                url = f"{host}/latest_version?id={VIDEO_ID}&itag={itag}"
                size = download(url, timeout=1200)
                if looks_html(OUT):
                    raise RuntimeError("got html instead of video")
                log(f"    OK {size} bytes from {host}")
                return True
            except Exception as exc:  # noqa: BLE001
                log("    failed:", exc)
    return False


def main():
    log("=== multi-provider fetch ===", time.strftime("%H:%M:%S"))
    for name, fn in (("cobalt", try_cobalt), ("piped", try_piped), ("invidious", try_invidious)):
        log(f"### provider: {name}")
        try:
            if fn():
                log(f"### SUCCESS via {name}")
                return 0
        except Exception as exc:  # noqa: BLE001
            log("provider crashed:", exc)
    log("### ALL PROVIDERS FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())

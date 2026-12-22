import json
import os
import time
import requests
from flask import Flask, request, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

AUDIUS_BASE = "https://discoveryprovider.audius.co/v1"
APP_NAME = "EdelweissAPIv3"
YT_API_KEY = os.environ.get("YT_API_KEY", "").strip()
REMOTE_CATALOG_URL = os.environ.get("CATALOG_URL", "").strip()
CACHE_TTL = int(os.environ.get("CACHE_TTL", "300"))

_CACHE = {}


def cache_get(key):
    entry = _CACHE.get(key)
    if not entry:
        return None
    exp, val = entry
    if time.time() > exp:
        _CACHE.pop(key, None)
        return None
    return val


def cache_set(key, val, ttl=CACHE_TTL):
    _CACHE[key] = (time.time() + ttl, val)


def load_catalog():
    cached = cache_get("catalog_items")
    if cached is not None:
        return cached

    items = []
    try:
        with open("songs.json", "r", encoding="utf-8") as f:
            local = json.load(f)
            if isinstance(local, list):
                items.extend(local)
    except Exception:
        pass

    if REMOTE_CATALOG_URL:
        try:
            r = requests.get(REMOTE_CATALOG_URL, timeout=10)
            r.raise_for_status()
            remote = r.json()
            if isinstance(remote, list):
                items = remote + items
        except Exception:
            pass

    cleaned = []
    for t in items:
        url = (t.get("url") or "").strip()
        if not url or "example.com" in url:
            continue
        cleaned.append({
            "id": str(t.get("id") or f"cat_{len(cleaned)+1}"),
            "title": t.get("title") or "Untitled",
            "artist": t.get("artist") or "Edelweiss Catalog",
            "duration": t.get("duration") or 0,
            "artwork": t.get("artwork") or "",
            "url": url,
            "tags": t.get("tags") or [],
            "source": "catalog",
        })

    cache_set("catalog_items", cleaned, ttl=120)
    return cleaned


def search_catalog(q):
    ql = q.lower().strip()
    out = []
    for t in load_catalog():
        hay = " ".join([t["title"], t["artist"], " ".join(str(x) for x in t["tags"])]).lower()
        if not ql or ql in hay:
            out.append({k: v for k, v in t.items() if k != "tags"})
    return out


def search_audius(q):
    base_q = (q or "sinhala").strip()
    terms = [base_q]
    if "sinhala" not in base_q.lower():
        terms.append(f"{base_q} sinhala")
    terms.extend(["sri lanka", "sinhala"])

    seen = set()
    out = []
    for term in terms:
        try:
            r = requests.get(
                f"{AUDIUS_BASE}/tracks/search",
                params={"query": term, "app_name": APP_NAME},
                timeout=12,
            )
            r.raise_for_status()
            data = r.json().get("data", [])
        except Exception:
            continue

        for t in data:
            tid = str(t.get("id") or "")
            if not tid or tid in seen:
                continue
            seen.add(tid)
            art = t.get("artwork") or {}
            out.append({
                "id": f"aud_{tid}",
                "title": t.get("title") or "Untitled",
                "artist": (t.get("user") or {}).get("name") or "Audius",
                "duration": t.get("duration") or 0,
                "artwork": art.get("480x480") or art.get("150x150") or "",
                "url": f"{AUDIUS_BASE}/tracks/{tid}/stream?app_name={APP_NAME}",
                "source": "audius",
            })
            if len(out) >= 25:
                return out
    return out


@app.route("/")
def home():
    return jsonify({
        "status": "ok",
        "service": "Edelweiss API v3",
        "catalog_count": len(load_catalog()),
        "yt_enabled": bool(YT_API_KEY),
        "endpoints": ["/search?q=", "/stream?id=", "/yt-search?q=", "/yt-video?id="],
    })


@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    ck = f"search:{q.lower()}"
    cached = cache_get(ck)
    if cached is not None:
        return jsonify({"query": q, "cached": True, "results": cached})

    merged = []
    seen = set()
    for item in search_catalog(q) + search_audius(q):
        key = f"{item['title'].lower().strip()}|{item['artist'].lower().strip()}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)

    results = merged[:35]
    cache_set(ck, results)
    return jsonify({"query": q, "cached": False, "results": results})


@app.route("/stream")
def stream():
    track_id = (request.args.get("id") or "").strip()
    if not track_id:
        return jsonify({"error": "Missing id"}), 400
    for item in load_catalog():
        if item["id"] == track_id:
            return jsonify({"id": track_id, "url": item["url"], "source": "catalog"})
    clean_id = track_id.replace("aud_", "")
    return jsonify({
        "id": track_id,
        "url": f"{AUDIUS_BASE}/tracks/{clean_id}/stream?app_name={APP_NAME}",
        "source": "audius",
    })


@app.route("/yt-search")
def yt_search():
    q = (request.args.get("q") or "sinhala songs").strip()
    if not YT_API_KEY:
        return jsonify({"query": q, "results": [], "error": "YT_API_KEY not configured"})

    ck = f"yt:{q.lower()}"
    cached = cache_get(ck)
    if cached is not None:
        return jsonify({"query": q, "cached": True, "results": cached})

    try:
        r = requests.get(
            "https://www.googleapis.com/youtube/v3/search",
            params={
                "part": "snippet",
                "type": "video",
                "videoEmbeddable": "true",
                "maxResults": 15,
                "q": q,
                "key": YT_API_KEY,
            },
            timeout=12,
        )
        r.raise_for_status()
        results = []
        for it in r.json().get("items", []):
            vid = (it.get("id") or {}).get("videoId") or ""
            if not vid:
                continue
            sn = it.get("snippet") or {}
            thumbs = sn.get("thumbnails") or {}
            art = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
            results.append({
                "id": vid,
                "title": sn.get("title") or "Untitled",
                "channel": sn.get("channelTitle") or "YouTube",
                "artwork": art,
                "embedUrl": f"https://www.youtube.com/embed/{vid}?autoplay=1",
                "watchUrl": f"https://www.youtube.com/watch?v={vid}",
            })
        cache_set(ck, results, ttl=600)
        return jsonify({"query": q, "cached": False, "results": results})
    except Exception as e:
        return jsonify({"query": q, "results": [], "error": str(e)}), 500


@app.route("/yt-video")
def yt_video():
    vid = (request.args.get("id") or "").strip()
    if not vid:
        return jsonify({"error": "Missing id"}), 400
    return jsonify({
        "id": vid,
        "embedUrl": f"https://www.youtube.com/embed/{vid}?autoplay=1",
        "watchUrl": f"https://www.youtube.com/watch?v={vid}",
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)

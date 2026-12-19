#!/usr/bin/env python3
"""
YouTube -> Discord értesítő.

Figyeli a channels.json-ban megadott YouTube csatornákat, és Discord webhookon
keresztül szól az új tartalmakról:
  - hosszú videó  -> @everyone
  - shorts        -> ping nélkül
  - élő adás      -> @everyone (akkor, amikor ténylegesen elindul)

Csak a Python standard könyvtárát használja, nincs mit telepíteni.

Futtatás:
  python bot.py                egyszeri ellenőrzés (GitHub Actions ezt hívja)
  python bot.py --loop 300     folyamatos futás saját gépen, 300 mp-enként
  python bot.py --dry-run      semmit nem küld Discordra, csak kiírja, mit küldene
  python bot.py --test         próbaüzenet a webhookra

Környezeti változók:
  DISCORD_WEBHOOK_URL   kötelező (vagy a config.local.json "webhook_url" mezője)
  YOUTUBE_API_KEY       nem kötelező; ha megvan, az élő/premier felismerés
                        a hivatalos API-val megy (megbízhatóbb)
"""
import argparse
import datetime as dt
import http.client
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "channels.json")
LOCAL_CONFIG_PATH = os.path.join(ROOT, "config.local.json")
STATE_PATH = os.path.join(ROOT, "state.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    # EU-s cookie-beleegyezési oldal kikerülése
    "Cookie": "CONSENT=YES+1; SOCS=CAI",
}
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

SEEN_PER_CHANNEL = 200          # ennyi videóazonosítót jegyez meg csatornánként
PENDING_MAX_DAYS = 14           # ennyi napig várunk egy beütemezett élőre / premierre
MAX_AGE_HOURS = 48              # ennél régebbi "új" videóról már nem szól (pl. visszaállított videó)
KEEPALIVE_DAYS = 30             # GitHub 60 nap inaktivitás után leállítja az ütemezést

DEFAULT_MESSAGES = {
    "video": "@everyone **{channel}** új videót töltött fel! 🎬\n**{title}**\n{url}",
    "short": "**{channel}** új shortsot posztolt! 📱\n**{title}**\n{url}",
    "live": "@everyone 🔴 **{channel}** élőzik!\n**{title}**\n{url}",
}


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------- biztonság
#
# Minden külső adat (YouTube-cím, Discord-üzenet, konfig, state.json) megbízhatatlan:
# formátumellenőrzés, méretkorlát, tiltott Discord-mentionök és markdown-linkek,
# a titkok soha nem kerülnek a naplóba.

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
HANDLE_RE = re.compile(r"^@[A-Za-z0-9._\-]{1,100}$")
SNOWFLAKE_RE = re.compile(r"^[0-9]{15,21}$")
WEBHOOK_RE = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/[0-9]{15,21}/[A-Za-z0-9_-]{30,100}$")
BOT_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{20,40}\.[A-Za-z0-9_\-]{4,10}\.[A-Za-z0-9_\-]{20,60}$")
API_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{30,60}$")
ALLOWED_HOSTS = {"www.youtube.com", "youtube.com", "www.googleapis.com", "discord.com"}

MAX_RESPONSE_BYTES = 8 * 1024 * 1024   # 8 MB fölötti választ nem olvasunk be
MAX_TITLE_LEN = 150
MAX_MESSAGE_LEN = 1900                 # Discord korlát: 2000
MAX_TEST_ARG_LEN = 60

_SECRETS = set()


def register_secret(value):
    if value and len(value) >= 8:
        _SECRETS.add(value)


_REDACT_PATTERNS = [
    re.compile(r"discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[A-Za-z0-9_-]+"),
    re.compile(r"[A-Za-z0-9_\-]{20,40}\.[A-Za-z0-9_\-]{4,10}\.[A-Za-z0-9_\-]{20,60}"),
    re.compile(r"([?&]key=)[A-Za-z0-9_\-]+"),
    re.compile(r"AIza[A-Za-z0-9_\-]{30,}"),
]


def redact(text):
    text = str(text)
    for s in _SECRETS:
        text = text.replace(s, "***")
    for p in _REDACT_PATTERNS:
        text = p.sub(lambda m: (m.group(1) if m.groups() else "") + "***", text)
    return text


def log(*a):
    msg = " ".join(str(x) for x in a)
    # sortörés/vezérlőkarakter nélkül: egy videócím ne tudjon GitHub "::workflow-parancsot" csempészni a naplóba
    msg = re.sub(r"[\x00-\x1f\x7f  ]", " ", msg)
    print(dt.datetime.now().strftime("%H:%M:%S"), redact(msg), flush=True)


def aware_iso(value):
    """Időbélyeg ellenőrzése: csak időzónás ISO-dátumot fogadunk el (különben a kivonás összeomlana)."""
    try:
        d = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.isoformat(timespec="seconds")


_MD_SPECIAL = re.compile(r"([\\`*_~|>\[\]<])")


def safe_text(s, max_len=MAX_TITLE_LEN):
    """Külső szöveg (videócím, csatornanév, Discord-név) biztonságos beillesztése:
    - nem tud senkit/semmit pingelni (@everyone, @here, <@id>, <@&szerep>)
    - nem tud markdown-linket, kódblokkot, formázást vagy emlegetést becsempészni
    - nem lehet túl hosszú, és nincs benne vezérlőkarakter / láthatatlan irányváltó"""
    s = str(s or "")
    s = re.sub(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩﻿]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[:max_len - 1] + "…"
    s = _MD_SPECIAL.sub(r"\\\1", s)
    s = s.replace("@", "@​")            # @everyone / @here / @felhasználó semlegesítése
    s = re.sub(r"(https?)://", r"\1:​//", s)  # linkek ne legyenek kattinthatók / beágyazódók
    s = re.sub(r"(discord(?:app)?\.(?:gg|com/invite))", lambda m: m.group(1).replace(".", ".​"), s,
               flags=re.I)
    return s


def valid_video_id(v):
    return isinstance(v, str) and bool(VIDEO_ID_RE.match(v))


def check_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or p.hostname not in ALLOWED_HOSTS:
        raise ValueError(f"tiltott cím: {p.scheme}://{p.hostname}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Átirányítást csak https-re és az engedélyezett hostokra követünk."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirect())  # TLS-tanúsítványellenőrzés alapból be


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "átirányítás tiltva", headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect())


def read_limited(r):
    data = r.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("túl nagy válasz")
    return data


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


# --------------------------------------------------------------------------- HTTP

def http_get(url, timeout=20):
    check_url(url)
    req = urllib.request.Request(url, headers=HEADERS)
    with _OPENER.open(req, timeout=timeout) as r:
        return read_limited(r).decode("utf-8", "replace")


def http_get_retry(url, tries=3):
    last = None
    for i in range(tries):
        try:
            return http_get(url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            last = e
        except Exception as e:  # hálózati hiba, időtúllépés
            last = e
        time.sleep(2 * (i + 1))
    raise last


# --------------------------------------------------------------------------- YouTube

def resolve_channel_id(entry, state):
    """A channels.json bejegyzésből csatornaazonosítót (UC...) ad."""
    cid = str(entry.get("id") or "").strip()
    if cid:
        if not CHANNEL_ID_RE.match(cid):
            raise ValueError("hibás csatornaazonosító (UC + 22 karakter kell)")
        return cid
    handle = str(entry.get("handle") or entry.get("url") or "").strip()[:200]
    if not handle:
        raise ValueError("hiányzik az 'id' vagy a 'handle'")
    if handle.lower().startswith(("http://", "https://", "www.", "youtube.com", "m.youtube.com")):
        p = urllib.parse.urlsplit(handle if "://" in handle else "https://" + handle)
        if p.hostname not in ("youtube.com", "www.youtube.com", "m.youtube.com"):
            raise ValueError("csak youtube.com link adható meg")
        path = p.path.rstrip("/")
        m = re.fullmatch(r"/channel/(UC[A-Za-z0-9_-]{22})(?:/[A-Za-z]+)?", path)
        if m:
            return m.group(1)
        m = re.fullmatch(r"/(@[A-Za-z0-9._\-]{1,100})(?:/[A-Za-z]+)?", path)
        if not m:
            raise ValueError("a link nem csatornalink (youtube.com/@név vagy /channel/UC...)")
        key = m.group(1)
    else:
        key = "@" + handle.lstrip("@")
    if not HANDLE_RE.fullmatch(key):
        raise ValueError("hibás @név (csak betű, szám, pont, kötőjel, aláhúzás)")
    cache = state.setdefault("handles", {})
    cached = cache.get(key.lower())
    if isinstance(cached, str) and CHANNEL_ID_RE.match(cached):
        return cached
    html = http_get_retry("https://www.youtube.com/" + urllib.parse.quote(key, safe="@"))
    m = (re.search(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"', html)
         or re.search(r'"externalId":"(UC[\w-]{22})"', html)
         or re.search(r'"channelId":"(UC[\w-]{22})"', html))
    if not m:
        raise ValueError(f"nem találom a csatornát: {key}")
    cache[key.lower()] = m.group(1)
    log(f"  {key} -> {m.group(1)}")
    return m.group(1)


def fetch_feed(channel_id):
    """Az RSS-ből a legutóbbi ~15 tartalom: [{id, title, published, author}]"""
    if not CHANNEL_ID_RE.match(channel_id):
        raise ValueError("hibás csatornaazonosító")
    xml = http_get_retry(f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}")
    # XML-bomba / külső entitás elleni védelem: DTD-t és entitásdefiníciót nem fogadunk el
    if re.search(r"<!(DOCTYPE|ENTITY)", xml, re.I):
        raise ValueError("gyanús XML (DOCTYPE/ENTITY), eldobva")
    root = ET.fromstring(xml)
    author = (root.findtext("a:author/a:name", default="", namespaces=NS) or "")[:100]
    items = []
    for e in root.findall("a:entry", NS)[:50]:
        vid = e.findtext("yt:videoId", namespaces=NS)
        if not valid_video_id(vid):
            continue
        items.append({
            "id": vid,
            "title": (e.findtext("a:title", default="", namespaces=NS) or "")[:500],
            "published": (e.findtext("a:published", default="", namespaces=NS) or "")[:40],
            "author": author,
        })
    return author, items


def is_short(video_id):
    """A /shorts/ID cím shortsnál 200-at ad, sima videónál átirányít (303)."""
    if not valid_video_id(video_id):
        return None
    for i in range(3):
        try:
            c = http.client.HTTPSConnection("www.youtube.com", timeout=20)
            c.request("HEAD", f"/shorts/{video_id}", headers=HEADERS)
            r = c.getresponse()
            c.close()
            if r.status == 200:
                return True
            if r.status in (301, 302, 303, 307, 308):
                return "/shorts/" in (r.getheader("Location") or "")
        except Exception:
            pass
        time.sleep(2 * (i + 1))
    return None  # nem sikerült eldönteni


def live_status_api(video_id, api_key):
    """'live' | 'upcoming' | 'ended' | 'none' | 'premiere_upcoming' | None"""
    if not valid_video_id(video_id):
        return None
    url = ("https://www.googleapis.com/youtube/v3/videos?part=snippet,contentDetails,liveStreamingDetails"
           f"&id={video_id}&key={urllib.parse.quote(api_key, safe='')}")
    data = json.loads(http_get_retry(url))
    if not isinstance(data, dict) or not data.get("items"):
        return None
    it = data["items"][0]
    lbc = (it.get("snippet") or {}).get("liveBroadcastContent", "none")
    duration = it.get("contentDetails", {}).get("duration", "P0D")
    lsd = it.get("liveStreamingDetails")
    # a premier (előre felvett videó) hossza nem nulla, az élő adásé P0D
    premiere = lsd is not None and duration not in ("P0D", "PT0S")
    if lbc == "upcoming":
        return "premiere_upcoming" if premiere else "upcoming"
    if lbc == "live":
        return "premiere_live" if premiere else "live"
    if lsd and not premiere:
        return "ended"
    return "none"


def live_status_scrape(video_id):
    if not valid_video_id(video_id):
        return None
    html = http_get_retry(f"https://www.youtube.com/watch?v={video_id}")
    if '"videoDetails"' not in html and '"playabilityStatus"' not in html:
        return None  # pl. bot-ellenőrző oldal
    live_content = re.search(r'"isLiveContent":true', html) is not None
    upcoming = re.search(r'"isUpcoming":true', html) is not None
    lbd = re.search(r'"liveBroadcastDetails":\{([^}]*)\}', html)
    live_now = lbd is not None and '"isLiveNow":true' in lbd.group(1)
    ended = lbd is not None and '"endTimestamp"' in lbd.group(1)
    if not live_content:
        # premier: nem élő tartalom, de be van ütemezve / most megy
        if upcoming:
            return "premiere_upcoming"
        if live_now:
            return "premiere_live"
        return "none"
    if upcoming:
        return "upcoming"
    if live_now:
        return "live"
    if ended or lbd:
        return "ended"
    return "live"


def live_status(video_id, api_key):
    if api_key:
        try:
            s = live_status_api(video_id, api_key)
            if s is not None:
                return s
        except Exception as e:
            log(f"  API hiba ({video_id}): {e} – weboldalról próbálom")
    try:
        return live_status_scrape(video_id)
    except Exception as e:
        log(f"  watch oldal hiba ({video_id}): {e}")
        return None


# --------------------------------------------------------------------------- Discord

def safe_username(name):
    name = re.sub(r"[\x00-\x1f\x7f@#:`]", "", str(name or "")).strip()[:80]
    # a Discord elutasítja a "discord" / "clyde" szót tartalmazó webhook-neveket
    if not name or re.search(r"discord|clyde|everyone|here", name, re.I):
        return None
    return name


def safe_avatar(url):
    url = str(url or "").strip()
    if not url or len(url) > 500:
        return None
    p = urllib.parse.urlsplit(url)
    return url if p.scheme == "https" and p.hostname else None


def send_discord(webhook, content, ping, username=None, avatar_url=None, dry_run=False):
    content = str(content)
    if len(content) > MAX_MESSAGE_LEN:
        content = content[:MAX_MESSAGE_LEN - 1] + "…"
    payload = {
        "content": content,
        # csak az @everyone engedélyezett, és csak ha kérjük; szerep-/felhasználó-ping soha
        "allowed_mentions": {"parse": ["everyone"] if ping else []},
        "flags": 0,
    }
    username, avatar_url = safe_username(username), safe_avatar(avatar_url)
    if username:
        payload["username"] = username
    if avatar_url:
        payload["avatar_url"] = avatar_url
    if dry_run:
        log("  [DRY-RUN] " + content.replace("\n", " | ") + ("  (PING)" if ping else ""))
        return True
    if not WEBHOOK_RE.match(webhook or ""):
        log("  HIBA: a webhook cím formátuma nem Discord-webhook, nem küldök rá semmit")
        return False
    body = json.dumps(payload).encode()
    for i in range(5):
        req = urllib.request.Request(webhook, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "yt-discord-notifier/1.0"})
        try:
            with _OPENER.open(req, timeout=20):
                return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = float(json.loads(read_limited(e).decode()).get("retry_after", 2))
                except Exception:
                    wait = 2
                time.sleep(min(max(wait, 0), 60) + 0.5)
                continue
            if e.code in (401, 403, 404):
                log(f"  Discord hiba: HTTP {e.code} – a webhookot törölték vagy érvénytelen. "
                    "Ha kiszivárgott, csinálj újat (lásd SECURITY.md).")
                return False
            log(f"  Discord hiba: HTTP {e.code}")
            return False
        except Exception as e:
            log(f"  Discord hiba: {e}")
            time.sleep(2)
    return False


# --------------------------------------------------------------------------- állapot / konfig

MAX_JSON_BYTES = 2 * 1024 * 1024


def load_json(path, default, strict=False):
    """strict=True: hiba esetén leáll (konfig). strict=False: sérült fájl helyett üres állapot (state)."""
    if not os.path.exists(path):
        return default
    try:
        if os.path.getsize(path) > MAX_JSON_BYTES:
            raise ValueError("túl nagy fájl")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("a fájl gyökere nem objektum")
        return data
    except Exception as e:
        if strict:
            raise SystemExit(f"HIBA: {os.path.basename(path)} nem olvasható: {e}")
        log(f"FIGYELEM: {os.path.basename(path)} sérült ({e}), üres állapottal folytatom")
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def load_state():
    """A state.json minden mezőjét ellenőrizzük – ha valaki belenyúlt, a hibás részt eldobjuk."""
    st = load_json(STATE_PATH, {})
    clean = {}
    seen = st.get("seen")
    if isinstance(seen, dict):
        clean["seen"] = {k: [v for v in vals if valid_video_id(v)][:SEEN_PER_CHANNEL]
                         for k, vals in seen.items()
                         if isinstance(k, str) and CHANNEL_ID_RE.match(k) and isinstance(vals, list)}
    handles = st.get("handles")
    if isinstance(handles, dict):
        clean["handles"] = {k: v for k, v in handles.items()
                            if isinstance(k, str) and HANDLE_RE.match(k)
                            and isinstance(v, str) and CHANNEL_ID_RE.match(v)}
    pending = st.get("pending")
    if isinstance(pending, dict):
        clean["pending"] = {}
        for vid, p in list(pending.items())[:200]:
            if not (valid_video_id(vid) and isinstance(p, dict)):
                continue
            added = aware_iso(p.get("added"))
            if not added:
                continue
            if not CHANNEL_ID_RE.match(str(p.get("channel_key", ""))):
                continue
            clean["pending"][vid] = {
                "id": vid, "title": str(p.get("title", ""))[:500],
                "published": str(p.get("published", ""))[:40], "author": str(p.get("author", ""))[:100],
                "channel_name": str(p.get("channel_name", ""))[:100], "channel_key": p["channel_key"],
                "added": added, "premiere": bool(p.get("premiere")),
            }
    for key in ("keepalive", "last_test"):
        v = aware_iso(st.get(key)) if key in st else None
        if v:
            clean[key] = v
    lc = str(st.get("last_command_id", ""))
    if lc == "0" or SNOWFLAKE_RE.match(lc):
        clean["last_command_id"] = lc
    return clean


def in_ci():
    return os.environ.get("GITHUB_ACTIONS") == "true"


def load_config():
    cfg = load_json(CONFIG_PATH, {}, strict=True)
    if in_ci() and os.path.exists(LOCAL_CONFIG_PATH):
        raise SystemExit("HIBA: a config.local.json fel van töltve a repóba! Ebben titkok vannak. "
                         "Töröld a repóból, és cseréld le az összes benne lévő kulcsot (SECURITY.md).")
    local = {} if in_ci() else load_json(LOCAL_CONFIG_PATH, {}, strict=True)
    webhook = str(os.environ.get("DISCORD_WEBHOOK_URL") or local.get("webhook_url") or "").strip()
    api_key = str(os.environ.get("YOUTUBE_API_KEY") or local.get("youtube_api_key") or "").strip()
    register_secret(webhook)
    register_secret(api_key)
    if webhook and not WEBHOOK_RE.match(webhook):
        log("HIBA: a DISCORD_WEBHOOK_URL nem érvényes Discord-webhook cím – nem használom.")
        webhook = ""
    if api_key and not API_KEY_RE.match(api_key):
        log("FIGYELEM: a YOUTUBE_API_KEY formátuma hibás – kulcs nélkül folytatom.")
        api_key = ""
    messages = dict(DEFAULT_MESSAGES)
    for k, v in (cfg.get("messages") or {}).items():
        if k in DEFAULT_MESSAGES and isinstance(v, str) and len(v) <= 1000:
            messages[k] = v
    if not isinstance(cfg.get("channels", []), list):
        raise SystemExit("HIBA: a channels.json 'channels' mezője nem lista")
    cfg["channels"] = [e for e in cfg.get("channels", []) if isinstance(e, dict)][:100]
    return cfg, webhook, api_key, messages


# --------------------------------------------------------------------------- fő logika

def strip_pings(text):
    return re.sub(r"\s*@(everyone|here)\s*", " ", text).strip()


def fill_template(template, **values):
    """Egyszerű csere – NEM str.format, így a sablonból nem lehet Python-objektumokhoz férni."""
    out = template
    for k, v in values.items():
        out = out.replace("{" + k + "}", v)
    return out


def _pick_template(value):
    """Egy sablon (szöveg) vagy több közül véletlenszerűen egy (lista)."""
    if isinstance(value, str) and 0 < len(value) <= 1000:
        return value
    if isinstance(value, list):
        opts = [v for v in value[:50] if isinstance(v, str) and 0 < len(v) <= 1000]
        if opts:
            return random.choice(opts)
    return None


def choose_template(kind, item, entry, messages):
    """Sorrend: 1) a csatorna címszabályai (pl. 'Broken Script' a címben),
    2) a csatorna saját szövegei, 3) az általános szöveg."""
    title = str(item.get("title") or "").lower()
    for rule in (entry.get("title_rules") or [])[:20]:
        if not isinstance(rule, dict):
            continue
        words = rule.get("contains")
        words = [words] if isinstance(words, str) else (words or [])
        if any(isinstance(w, str) and w and w.lower() in title for w in words[:20]):
            t = _pick_template(rule.get(kind))
            if t:
                return t
    t = _pick_template((entry.get("messages") or {}).get(kind)) if isinstance(entry.get("messages"), dict) else None
    return t or messages[kind]


def format_message(kind, item, channel_name, entry, messages):
    """(szöveg, pingeljen-e) – csatornánként felülírható: ping_videos / ping_shorts / ping_live"""
    ping_default = kind in ("video", "live")
    ping = entry.get({"video": "ping_videos", "short": "ping_shorts", "live": "ping_live"}[kind], ping_default)
    ping = ping is True
    vid = item["id"] if valid_video_id(item.get("id")) else ""
    url = (f"https://youtube.com/shorts/{vid}" if kind == "short"
           else f"https://www.youtube.com/watch?v={vid}")
    template = strip_pings(choose_template(kind, item, entry, messages))
    text = fill_template(template, channel=safe_text(channel_name, 100),
                         title=safe_text(item.get("title")), url=url)
    # a pinget mindig a beállítás dönti el, nem az, hogy a szövegbe beírták-e
    if ping:
        text = "@everyone " + text
    return text, ping


def notify(kind, item, channel_name, entry, cfg, messages, webhook, dry_run):
    # csatornánként felülírható: "ping_videos", "ping_live", "post_shorts", "post_videos", "post_live"
    post = entry.get({"video": "post_videos", "short": "post_shorts", "live": "post_live"}[kind], True)
    if not post:
        log(f"  kihagyva ({kind} kikapcsolva): {item['title']}")
        return True
    text, ping = format_message(kind, item, channel_name, entry, messages)
    log(f"  -> {kind.upper()}{' @everyone' if ping else ''}: {item['title']}")
    return send_discord(webhook, text, ping, username=cfg.get("bot_name"),
                        avatar_url=cfg.get("bot_avatar_url"), dry_run=dry_run)


def handle_new_video(item, channel_name, entry, cfg, messages, webhook, api_key, state, dry_run):
    """True, ha a videóval végeztünk (elküldtük vagy szándékosan kihagytuk)."""
    status = live_status(item["id"], api_key)
    if status in ("upcoming", "premiere_upcoming"):
        log(f"  beütemezve ({status}), figyelem: {item['title']}")
        state.setdefault("pending", {})[item["id"]] = {
            **item, "channel_name": channel_name, "channel_key": entry["_key"],
            "added": now_utc().isoformat(), "premiere": status.startswith("premiere"),
        }
        return True
    if status == "live":
        return notify("live", item, channel_name, entry, cfg, messages, webhook, dry_run)
    if status == "ended":
        # olyan élő, ami már lement, mire észrevettük – ping nélkül sem érdemes szólni
        log(f"  már véget ért élő, kihagyom: {item['title']}")
        return True

    # sima videó vagy éppen induló premier
    short = is_short(item["id"])
    if short is None:
        log(f"  nem tudom eldönteni, shorts-e – a következő körben újra próbálom: {item['title']}")
        return False
    return notify("short" if short else "video", item, channel_name, entry, cfg, messages,
                  webhook, dry_run)


def check_pending(cfg, entries_by_key, messages, webhook, api_key, state, dry_run):
    pending = state.get("pending", {})
    for vid, p in list(pending.items()):
        entry = entries_by_key.get(p.get("channel_key"))
        if entry is None:  # a csatornát közben törölték a listából
            pending.pop(vid)
            continue
        status = live_status(vid, api_key)
        item = {k: p[k] for k in ("id", "title", "published", "author")}
        done = False
        if status == "live":
            done = notify("live", item, p["channel_name"], entry, cfg, messages, webhook, dry_run)
        elif status in ("premiere_live", "none") and p.get("premiere"):
            short = is_short(vid)
            if short is not None:
                done = notify("short" if short else "video", item, p["channel_name"], entry, cfg,
                              messages, webhook, dry_run)
        elif status in ("ended", "none"):
            log(f"  élő lement / lemondva, mielőtt elkaptuk: {p['title']}")
            done = True
        # status is None: átmeneti hiba vagy törölt videó – újrapróbáljuk, a határidő elengedi
        added = dt.datetime.fromisoformat(p["added"])
        if not done and now_utc() - added > dt.timedelta(days=PENDING_MAX_DAYS):
            log(f"  túl régóta beütemezett, elengedem: {p['title']}")
            done = True
        if done:
            pending.pop(vid)


def run_once(dry_run=False):
    cfg, webhook, api_key, messages = load_config()
    if not webhook and not dry_run:
        log("HIBA: nincs DISCORD_WEBHOOK_URL beállítva.")
        return 2
    state = load_state()
    before = json.dumps(state, sort_keys=True)
    seen_all = state.setdefault("seen", {})

    entries = [e for e in cfg.get("channels", []) if e.get("enabled", True)]
    entries_by_key = {}
    errors = 0
    for entry in entries:
        label = entry.get("name") or entry.get("handle") or entry.get("id")
        try:
            cid = resolve_channel_id(entry, state)
        except Exception as e:
            log(f"[{label}] HIBA: {e}")
            errors += 1
            continue
        entry["_key"] = cid
        entries_by_key[cid] = entry
        try:
            author, items = fetch_feed(cid)
        except Exception as e:
            log(f"[{label}] RSS hiba: {e}")
            errors += 1
            continue
        name = entry.get("name") or author or label
        seen = seen_all.get(cid)
        if seen is None:
            # első alkalom: a meglévő videókat csak megjegyezzük, nem spamelünk
            seen_all[cid] = [i["id"] for i in items]
            log(f"[{name}] új csatorna felvéve, {len(items)} meglévő videó megjegyezve")
            continue
        new = [i for i in items if i["id"] not in seen]
        log(f"[{name}] {len(new)} új")
        for item in reversed(new):  # régebbitől az újabb felé
            try:
                pub = dt.datetime.fromisoformat(item["published"].replace("Z", "+00:00"))
                too_old = now_utc() - pub > dt.timedelta(hours=MAX_AGE_HOURS)
            except Exception:
                too_old = False
            if too_old and item["id"] not in state.get("pending", {}):
                # lehet régi, csak most nyilvánossá tett videó vagy rég beütemezett élő –
                # az élőket azért megnézzük
                st = live_status(item["id"], api_key)
                if st not in ("live", "upcoming", "premiere_upcoming", "premiere_live"):
                    log(f"  régi videó ({item['published'][:10]}), kihagyom: {item['title']}")
                    seen.insert(0, item["id"])
                    continue
            try:
                ok = handle_new_video(item, name, entry, cfg, messages, webhook, api_key, state, dry_run)
            except Exception as e:
                log(f"  hiba ({item['id']}): {e}")
                ok = False
            if ok:
                seen.insert(0, item["id"])
            else:
                errors += 1
        del seen[SEEN_PER_CHANNEL:]

    check_pending(cfg, entries_by_key, messages, webhook, api_key, state, dry_run)

    # a listából törölt csatornák állapotát kidobjuk
    for cid in list(seen_all):
        if cid not in entries_by_key and not any(
                e.get("id") == cid or state.get("handles", {}).get(
                    ("@" + (e.get("handle") or "").lstrip("@")).lower()) == cid
                for e in cfg.get("channels", [])):
            seen_all.pop(cid)

    # GitHub Actions: 60 nap commit nélkül leállna az ütemezés, ezért havonta frissítünk egy dátumot
    last = state.get("keepalive")
    if not last or now_utc() - dt.datetime.fromisoformat(last) > dt.timedelta(days=KEEPALIVE_DAYS):
        state["keepalive"] = now_utc().isoformat(timespec="seconds")

    if not dry_run and json.dumps(state, sort_keys=True) != before:
        save_json(STATE_PATH, state)
    return 1 if errors and errors >= len(entries) else 0


# --------------------------------------------------------------------------- teszt

KIND_LABEL = {"video": "hosszú videó", "short": "shorts", "live": "élő adás"}


def classify(item, api_key):
    """'video' | 'short' | 'live' | None – a teszthez (régi élőt is élőnek vesz)."""
    status = live_status(item["id"], api_key)
    if status in ("live", "upcoming", "ended"):
        return "live"
    short = is_short(item["id"])
    if short is None:
        return None
    return "short" if short else "video"


def run_test(count=None, filt=None, requester=None, dry_run=False):
    """Bekül csatornánként egy-egy legutóbbi videót / shortsot / élőt (vagy az utolsó `count` darabot),
    TESZT jelöléssel és ping nélkül, hogy látszódjon, élesben hogyan nézne ki."""
    cfg, webhook, api_key, messages = load_config()
    if not webhook and not dry_run:
        log("HIBA: nincs érvényes DISCORD_WEBHOOK_URL beállítva.")
        return 2
    state = load_state()
    entries = [e for e in cfg.get("channels", []) if e.get("enabled", True) is not False]
    if filt:
        f = filt.lower().lstrip("@")
        entries = [e for e in entries if f in str(e.get("name") or "").lower()
                   or f in str(e.get("handle") or "").lower() or f == str(e.get("id") or "").lower()]
    say = lambda t: send_discord(webhook, t, False, username=cfg.get("bot_name"),
                                 avatar_url=cfg.get("bot_avatar_url"), dry_run=dry_run)
    if not entries:
        say("🧪 **Teszt:** nincs egyező, bekapcsolt csatorna.")
        return 1
    # egyetlen tartalom egy csatornáról: csak az az egy üzenet megy ki, keret nélkül
    single = count == 1 and len(entries) == 1
    who = f" ({safe_text(requester, 40)} kérésére)" if requester else ""
    what = f"az utolsó {count} tartalom" if count else "a legutóbbi videó, shorts és élő"
    if not single:
        say(f"🧪 **Teszt indul{who}** – csatornánként {what}. Ping nem lesz, "
            f"de jelzem, hol pingelne élesben mindenkit.")

    for entry in entries[:25]:
        label = safe_text(entry.get("name") or entry.get("handle") or entry.get("id"), 100)
        try:
            cid = resolve_channel_id(entry, state)
            author, items = fetch_feed(cid)
        except Exception as e:
            log(f"[{label}] teszt hiba: {e}")
            say(f"🧪 **{label}**: nem sikerült lekérni a csatornát.")  # a hiba részletei csak a naplóba
            continue
        name = entry.get("name") or author or label
        picked = []  # (kind, item)
        missing = []
        if count:
            for item in items[:count]:
                picked.append((classify(item, api_key), item))
        else:
            found = {}
            for item in items:
                kind = classify(item, api_key)
                if kind and kind not in found:
                    found[kind] = item
                if len(found) == 3:
                    break
            picked = [(k, found[k]) for k in ("video", "short", "live") if k in found]
            missing = [KIND_LABEL[k] for k in ("video", "short", "live") if k not in found]
        log(f"[{name}] teszt: {len(picked)} tartalom")
        for kind, item in picked:
            if kind is None:
                say(f"🧪 **{safe_text(name, 100)}**: nem tudtam eldönteni a típusát: "
                    f"{safe_text(item['title'])}\nhttps://www.youtube.com/watch?v={item['id']}")
                continue
            text, ping = format_message(kind, item, name, entry, messages)
            note = "élesben mindenkit pingelne" if ping else "élesben ping nélkül"
            say(f"🧪 **TESZT – {KIND_LABEL[kind]}** ({note})\n{strip_pings(text)}")
            time.sleep(1)
        if missing:
            say(f"🧪 **{safe_text(name, 100)}**: az utolsó {len(items)} tartalomban nem volt: "
                f"{', '.join(missing)}")
    if not single:
        say("🧪 **Teszt vége.**")
    # a csatornanév-feloldást elmentjük, hogy legközelebb ne kelljen újra
    if not dry_run:
        full = load_state()
        if full.get("handles") != state.get("handles"):
            full["handles"] = state.get("handles", {})
            save_json(STATE_PATH, full)
    return 0


# --------------------------------------------------------------------------- Discord parancsok

DISCORD_EPOCH_MS = 1420070400000


def snowflake_time(sid):
    return dt.datetime.fromtimestamp(((int(sid) >> 22) + DISCORD_EPOCH_MS) / 1000, dt.timezone.utc)


def discord_get(path, token):
    url = "https://discord.com/api/v10" + path
    check_url(url)
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bot {token}",
        "User-Agent": "DiscordBot (https://github.com, 1.0)",
    })
    # átirányítást itt egyáltalán nem követünk, így a bot token nem juthat el más szerverre
    with _NO_REDIRECT_OPENER.open(req, timeout=20) as r:
        data = json.loads(read_limited(r).decode())
    if not isinstance(data, list):
        raise ValueError("váratlan Discord-válasz")
    return data


def load_command_settings():
    """A parancsfigyelés beállításai, szigorú ellenőrzéssel. None = ki van kapcsolva."""
    cfg = load_json(CONFIG_PATH, {}, strict=True)
    if in_ci() and os.path.exists(LOCAL_CONFIG_PATH):
        raise SystemExit("HIBA: a config.local.json fel van töltve a repóba! (SECURITY.md)")
    local = {} if in_ci() else load_json(LOCAL_CONFIG_PATH, {}, strict=True)
    token = str(os.environ.get("DISCORD_BOT_TOKEN") or local.get("discord_bot_token") or "").strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    register_secret(token)
    channel_id = str(cfg.get("command_channel_id") or "").strip()
    if not token or not channel_id:
        return None
    if not BOT_TOKEN_RE.match(token):
        log("HIBA: a DISCORD_BOT_TOKEN formátuma hibás – a !teszt parancs ki van kapcsolva.")
        return None
    if not SNOWFLAKE_RE.match(channel_id):
        log("HIBA: a command_channel_id csak számjegy lehet – a !teszt parancs ki van kapcsolva.")
        return None
    users = {str(u).strip() for u in (cfg.get("command_users") or []) if SNOWFLAKE_RE.match(str(u).strip())}
    if not users:
        # alapból tiltva: amíg nincs megadva, ki indíthatja, senki sem indíthatja
        log("!teszt: a command_users lista üres, ezért a parancsot senki nem indíthatja (biztonsági alapbeállítás).")
        return None
    prefix = str(cfg.get("test_command") or "!teszt").strip().lower()[:20] or "!teszt"
    try:
        cooldown = min(max(int(cfg.get("test_cooldown_seconds", 120)), 30), 86400)
    except (TypeError, ValueError):
        cooldown = 120
    return {"token": token, "channel_id": channel_id, "users": users, "prefix": prefix, "cooldown": cooldown}


def poll_commands(dry_run=False):
    """Megnézi a parancscsatorna új üzeneteit, és lefuttatja a `!teszt` parancsokat.
    Kell hozzá: DISCORD_BOT_TOKEN, a channels.json "command_channel_id" és "command_users" mezője."""
    s = load_command_settings()
    if s is None:
        return 0
    state = load_state()
    last = state.get("last_command_id")
    try:
        # mindig a legfrissebb 50 üzenetet kérjük (nem a régebbieket), így spammel nem lehet
        # "eltolni" egy valódi parancsot; a már feldolgozottakat az azonosító alapján szűrjük ki
        msgs = discord_get(f"/channels/{s['channel_id']}/messages?limit=50", s["token"])
    except urllib.error.HTTPError as e:
        log(f"Discord parancsok: HTTP {e.code} – jó a bot token és a csatorna ID, és a bot látja a csatornát?")
        return 1
    except Exception as e:
        log(f"Discord parancsok: {e}")
        return 1
    msgs = [m for m in msgs if isinstance(m, dict) and SNOWFLAKE_RE.match(str(m.get("id", "")))
            and isinstance(m.get("author"), dict)]
    if not msgs:
        if not last:
            state["last_command_id"] = "0"
            save_json(STATE_PATH, state)
        return 0
    msgs.sort(key=lambda m: int(m["id"]))
    newest = msgs[-1]["id"]
    if last and last != "0":
        msgs = [m for m in msgs if int(m["id"]) > int(last)]
    # első indulásnál, vagy ha sokáig nem futott: csak a 15 percen belüli üzeneteket nézzük
    msgs = [m for m in msgs if now_utc() - snowflake_time(m["id"]) < dt.timedelta(minutes=15)]

    commands = []
    for m in msgs:
        author = m["author"]
        if author.get("bot") or author.get("system") or m.get("webhook_id"):
            continue
        if m.get("type", 0) not in (0, 19):  # csak sima üzenet és válasz
            continue
        content = str(m.get("content") or "").strip()
        low = content.lower()
        if not (low == s["prefix"] or low.startswith(s["prefix"] + " ")):
            continue
        if str(author.get("id")) not in s["users"]:
            # a nyilvános naplóba nem írunk Discord-azonosítót
            log("!teszt elutasítva: a felhasználó nincs a command_users listában")
            continue
        commands.append((m, content[len(s["prefix"]):].strip()[:MAX_TEST_ARG_LEN]))

    state["last_command_id"] = newest
    save_json(STATE_PATH, state)

    if not commands and msgs and not any(m.get("content") for m in msgs if not m["author"].get("bot")):
        log("Figyelem: az üzenetek tartalma üres – kapcsold be a Message Content Intentet a Developer Portalon.")

    for m, rest in commands[-1:]:  # egyszerre csak a legutolsó parancs fut
        state = load_state()
        lt = state.get("last_test")
        if lt and now_utc() - dt.datetime.fromisoformat(lt) < dt.timedelta(seconds=s["cooldown"]):
            log("!teszt: még tart a várakozási idő, kihagyom")
            continue
        state["last_test"] = now_utc().isoformat(timespec="seconds")
        save_json(STATE_PATH, state)
        count, filt = parse_test_args(rest)
        user = m["author"].get("global_name") or m["author"].get("username") or "?"
        log(f"!teszt parancs (jogosult felhasználó): darab={count} csatorna={filt}")
        run_test(count=count, filt=filt, requester=user, dry_run=dry_run)
    return 0


_TEST_WORD_RE = re.compile(r"^@?[A-Za-z0-9áéíóöőúüűÁÉÍÓÖŐÚÜŰ._\-]{1,40}$")


def parse_test_args(rest):
    """'!teszt', '!teszt 5', '!teszt gabi', '!teszt 3 @gabi' – egy szám és egy név, minden mást eldobunk."""
    count, name = None, None
    for w in str(rest or "")[:MAX_TEST_ARG_LEN].split()[:5]:
        if w.isdigit() and len(w) <= 3 and count is None:
            count = max(1, min(15, int(w)))
        elif name is None and _TEST_WORD_RE.fullmatch(w):
            name = w
    return count, name


def send_custom_message(text, dry_run=False):
    """Saját szöveg a webhookra. Senkit nem pingel (az @everyone sima szövegként látszik),
    a vezérlőkaraktereket kiszűri, a hosszát korlátozza. A markdown (félkövér, emoji) megmarad."""
    cfg, webhook, _, _ = load_config()
    if not webhook and not dry_run:
        log("HIBA: nincs érvényes DISCORD_WEBHOOK_URL beállítva.")
        return 2
    text = str(text or "").replace("\\n", "\n")
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", text).strip()
    if not text:
        log("HIBA: üres üzenet, nem küldök semmit.")
        return 1
    ok = send_discord(webhook, text[:MAX_MESSAGE_LEN], False, username=cfg.get("bot_name"),
                      avatar_url=cfg.get("bot_avatar_url"), dry_run=dry_run)
    log("üzenet elküldve" if ok else "az üzenetet nem sikerült elküldeni")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="YouTube -> Discord értesítő")
    ap.add_argument("--loop", type=int, metavar="MP", help="folyamatos futás, ennyi másodpercenként")
    ap.add_argument("--dry-run", action="store_true", help="nem küld semmit, csak kiírja")
    ap.add_argument("--test", action="store_true", help="próbaüzenet küldése a webhookra")
    ap.add_argument("--teszt", nargs="*", metavar="ARG",
                    help="a legutóbbi videók beküldése tesztként, pl. --teszt | --teszt 5 | --teszt gabi")
    ap.add_argument("--parancsok", action="store_true",
                    help="csak a Discordon beírt !teszt parancsokat nézi meg")
    ap.add_argument("--uzenet", metavar="SZÖVEG",
                    help="saját szöveg beküldése Gabi Robi néven (ping nélkül); sortörés: \\n")
    args = ap.parse_args()

    if args.uzenet is not None:
        return send_custom_message(args.uzenet, dry_run=args.dry_run)

    if args.teszt is not None:
        count, filt = parse_test_args(" ".join(args.teszt))
        return run_test(count=count, filt=filt, dry_run=args.dry_run)
    if args.parancsok:
        return poll_commands(args.dry_run)

    if args.test:
        cfg, webhook, _, _ = load_config()
        if not webhook:
            log("HIBA: nincs DISCORD_WEBHOOK_URL beállítva.")
            return 2
        ok = send_discord(webhook, "✅ A YouTube értesítő működik! (próbaüzenet, ping nélkül)", False,
                          username=cfg.get("bot_name"), avatar_url=cfg.get("bot_avatar_url"))
        log("elküldve" if ok else "nem sikerült")
        return 0 if ok else 1

    if args.loop:
        log(f"folyamatos mód, {args.loop} mp-enként (Ctrl+C a leállításhoz); "
            "a !teszt parancsot 10 mp-enként nézi")
        next_check = 0
        while True:
            if time.time() >= next_check:
                try:
                    run_once(args.dry_run)
                except Exception as e:
                    log(f"váratlan hiba: {e}")
                next_check = time.time() + max(60, args.loop)
            try:
                poll_commands(args.dry_run)
            except Exception as e:
                log(f"parancs hiba: {e}")
            time.sleep(10)
    rc = run_once(args.dry_run)
    try:
        poll_commands(args.dry_run)
    except Exception as e:
        log(f"parancs hiba: {e}")
    return rc


if __name__ == "__main__":
    sys.exit(main())

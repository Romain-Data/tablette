#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tablette — petit serveur pour le tableau de bord « papier ».

Sert la page (static/index.html) et une seule route JSON : /api/data
  - météo  : Open-Meteo (sans clé), interrogée par le serveur et mise en cache
  - usage  : 1) jauges réelles de l'abonnement via l'endpoint (non officiel) que
               Claude Code utilise pour /usage, avec le jeton déjà stocké
               localement par Claude Code ;
             2) à défaut, estimation à partir des journaux locaux de Claude Code
               (~/.claude/projects/**/*.jsonl), comme le fait ccusage.
  - agenda : (facultatif) flux ICS en lecture seule, par exemple le lien de
             partage d'un calendrier Nextcloud ; événements d'aujourd'hui et de demain.

Python 3 uniquement, aucune dépendance. Lancer :  python3 server.py
"""
import calendar
import datetime as dt
import glob
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")

DEFAULT_CONFIG = {
    "port": 8080,
    "ville": "Toulouse",       # utilisée si latitude/longitude ne sont pas fournies
    "latitude": None,
    "longitude": None,
    "source_usage": "auto",    # auto | oauth | logs | aucune
    "meteo_cache_min": 15,
    "usage_cache_min": 3,
    # Raspberry Pi / Linux : identifiants Claude Code dans un fichier.
    "fichier_identifiants": None,   # défaut : ~/.claude/.credentials.json
    "renouveler_jeton": True,       # renouvelle le jeton expiré (fichier uniquement, jamais le trousseau macOS)
    "oauth_token_url": "https://console.anthropic.com/v1/oauth/token",
    "oauth_client_id": "9d1c250a-e61b-44d9-88ed-5944d1962f5e",
    "oauth_usage_url": "https://api.anthropic.com/api/oauth/usage",
    # Agenda : lien ICS secret (il donne accès aux événements) ; null = pas d'agenda.
    "agenda_ics_url": None,
    "menus_port": None,      # port de la page des menus sur la même machine ; vide = pas de bouton
    "agenda_cache_min": 10,
    # Événements masqués : titre contenant un de ces textes (sans tenir compte
    # des majuscules ni des accents), par exemple ["🎾 Débrief"].
    "agenda_exclure": [],
    "fuseau": "Europe/Paris",       # fuseau des événements sans fuseau et des journées entières
    # Mode nuit : écran noir avec l'heure seule entre ces deux heures (null = désactivé).
    "nuit_debut": "21:00",
    "nuit_fin": "09:00",
    "nuit_luminosite": 5,           # rétroéclairage la nuit, 0-255 (Fully Kiosk + interface JavaScript)
    "jour_luminosite": None,        # le jour : null = celle d'avant la nuit, sinon 0-255
    # Rappel mensuel : bandeau à partir de ce jour du mois (1SA = 1er samedi, -1FR = dernier
    # vendredi…) jusqu'à ce qu'on le touche deux fois sur la tablette. null = désactivé.
    "rappel_texte": "Rituel mensuel des mises à jour du Pi",
    "rappel_jour": "1SA",
    # Alertes de la machine (Raspberry Pi) : bandeau si problème, voyant dans le pied de page.
    "alertes_actives": True,
    "alertes_cache_min": 2,
    "alerte_disques": ["/", "/media/nextclouddrive"],   # chemin absent ou non monté = alerte
    "alerte_disque_pct": 90,
    "alerte_temp_c": 75,
    "alerte_sauvegarde_service": "restic-backup.service",   # null = pas de vérification
    "alerte_sauvegarde_max_h": 26,
    # healthchecks.io : clé API **en lecture seule** du projet (null = non utilisé)
    "healthchecks_api_key": None,
    "healthchecks_api_url": "https://healthchecks.io/api/v3/checks/",
    # checks rouges « normaux » (signalés discrètement, sans bandeau) : morceaux de leur nom
    "alerte_info": ["nouvelles images"],
    # Livraison : le téléphone envoie les notifications de l'appli de livraison sur /api/livraison,
    # avec ce jeton dans l'en-tête X-Jeton. null = route désactivée.
    "livraison_jeton": None,
    "livraison_libelle": "Uber Eats",
    "livraison_marge_min": 30,      # encadré masqué 30 min après l'heure prévue, faute de « livrée »
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    path = os.path.join(HERE, "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update({k: v for k, v in json.load(f).items() if not k.startswith("_")})
    return cfg


CFG = load_config()
UA = "tablette-dashboard/1.0"


def http_json(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class Cache(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {}

    def get(self, key, ttl, fn):
        with self.lock:
            hit = self.data.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        try:
            val = fn()
        except Exception as e:  # garder l'ancienne valeur si l'appel échoue
            sys.stderr.write("[%s] %s\n" % (key, e))
            if hit:
                return hit[1]
            val = {"erreur": str(e)}
        with self.lock:
            self.data[key] = (time.time(), val)
        return val


CACHE = Cache()

# ---------------------------------------------------------------- météo

WMO = {
    0: ("Ciel dégagé", "soleil"), 1: ("Plutôt dégagé", "soleil"),
    2: ("Partiellement nuageux", "eclaircie"), 3: ("Couvert", "nuage"),
    45: ("Brouillard", "brouillard"), 48: ("Brouillard givrant", "brouillard"),
    51: ("Bruine légère", "pluie"), 53: ("Bruine", "pluie"), 55: ("Bruine dense", "pluie"),
    56: ("Bruine verglaçante", "pluie"), 57: ("Bruine verglaçante", "pluie"),
    61: ("Pluie faible", "pluie"), 63: ("Pluie", "pluie"), 65: ("Forte pluie", "pluie"),
    66: ("Pluie verglaçante", "pluie"), 67: ("Pluie verglaçante", "pluie"),
    71: ("Neige faible", "neige"), 73: ("Neige", "neige"), 75: ("Forte neige", "neige"),
    77: ("Grains de neige", "neige"),
    80: ("Averses", "pluie"), 81: ("Averses", "pluie"), 82: ("Fortes averses", "pluie"),
    85: ("Averses de neige", "neige"), 86: ("Averses de neige", "neige"),
    95: ("Orage", "orage"), 96: ("Orage et grêle", "orage"), 99: ("Orage et grêle", "orage"),
}
JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


def location():
    if CFG.get("latitude") is not None and CFG.get("longitude") is not None:
        return {"nom": CFG.get("ville") or "", "lat": CFG["latitude"], "lon": CFG["longitude"]}
    q = urllib.parse.urlencode({"name": CFG["ville"], "count": 1, "language": "fr", "format": "json"})
    res = http_json("https://geocoding-api.open-meteo.com/v1/search?" + q).get("results") or []
    if not res:
        raise ValueError("ville introuvable : %s" % CFG["ville"])
    return {"nom": res[0]["name"], "lat": res[0]["latitude"], "lon": res[0]["longitude"]}


def fetch_weather():
    loc = CACHE.get("geo", 7 * 86400, location)
    if "erreur" in loc:
        return loc
    q = urllib.parse.urlencode({
        "latitude": loc["lat"], "longitude": loc["lon"], "timezone": "auto", "forecast_days": 4,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
    })
    d = http_json("https://api.open-meteo.com/v1/forecast?" + q)
    c, dl = d["current"], d["daily"]
    lib, ico = WMO.get(c["weather_code"], ("—", "nuage"))
    if ico == "soleil" and not c.get("is_day", 1):
        ico = "lune"
    jours = []
    for i in range(1, len(dl["time"])):
        day = dt.date.fromisoformat(dl["time"][i])
        l2, i2 = WMO.get(dl["weather_code"][i], ("—", "nuage"))
        jours.append({"jour": JOURS[day.weekday()], "icone": i2, "libelle": l2,
                      "max": round(dl["temperature_2m_max"][i]), "min": round(dl["temperature_2m_min"][i]),
                      "pluie": dl["precipitation_probability_max"][i]})
    return {
        "ville": loc["nom"], "temp": round(c["temperature_2m"]), "ressenti": round(c["apparent_temperature"]),
        "humidite": c["relative_humidity_2m"], "vent": round(c["wind_speed_10m"]),
        "libelle": lib, "icone": ico,
        "max": round(dl["temperature_2m_max"][0]), "min": round(dl["temperature_2m_min"][0]),
        "pluie": dl["precipitation_probability_max"][0],
        "lever": dl["sunrise"][0][-5:], "coucher": dl["sunset"][0][-5:],
        "jours": jours,
    }

# ---------------------------------------------------------------- usage : jauges de l'abonnement


def claude_dirs():
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        return [p for p in env.split(",") if p]
    home = os.path.expanduser("~")
    return [os.path.join(home, ".claude"), os.path.join(home, ".config", "claude")]


TOKEN_LOCK = threading.Lock()


def credentials_file():
    if CFG.get("fichier_identifiants"):
        return os.path.expanduser(CFG["fichier_identifiants"])
    for d in claude_dirs():
        p = os.path.join(d, ".credentials.json")
        if os.path.exists(p):
            return p
    return None


def refresh_token(path, data):
    """Renouvelle le jeton avec le refresh token et réécrit le fichier (Linux / Pi).

    Mécanisme non documenté, identique à celui de Claude Code. Le refresh token
    change à chaque renouvellement : ce fichier ne doit pas être partagé avec
    une autre machine (sinon l'autre copie est déconnectée).
    """
    o = data["claudeAiOauth"]
    if not o.get("refreshToken"):
        raise RuntimeError("jeton expiré et aucun refresh token")
    body = json.dumps({"grant_type": "refresh_token", "refresh_token": o["refreshToken"],
                       "client_id": CFG["oauth_client_id"]}).encode("utf-8")
    req = urllib.request.Request(CFG["oauth_token_url"], data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        t = json.loads(r.read().decode("utf-8"))
    o["accessToken"] = t["access_token"]
    if t.get("refresh_token"):
        o["refreshToken"] = t["refresh_token"]
    if t.get("expires_in"):
        o["expiresAt"] = int((time.time() + int(t["expires_in"])) * 1000)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)
    sys.stderr.write("[usage] jeton renouvelé\n")
    return o


def read_oauth_token(force_refresh=False):
    """Jeton OAuth de Claude Code : trousseau macOS (lecture seule) ou fichier."""
    if sys.platform == "darwin" and not CFG.get("fichier_identifiants"):
        try:
            raw = subprocess.check_output(
                ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                stderr=subprocess.DEVNULL, timeout=10).decode("utf-8")
            o = json.loads(raw).get("claudeAiOauth") or {}
            if o.get("accessToken"):
                if o.get("expiresAt") and o["expiresAt"] / 1000.0 < time.time():
                    raise RuntimeError("jeton expiré (il se renouvelle dès que Claude Code est utilisé)")
                return o["accessToken"], o.get("subscriptionType")
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
    path = credentials_file()
    if not path or not os.path.exists(path):
        raise RuntimeError("aucun identifiant Claude Code trouvé (lancez « claude » puis /login)")
    with TOKEN_LOCK:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        o = data.get("claudeAiOauth") or {}
        if not o.get("accessToken"):
            raise RuntimeError("jeton OAuth absent")
        # renouvelle 5 min avant l'échéance
        expired = o.get("expiresAt") and o["expiresAt"] / 1000.0 < time.time() + 300
        if expired or force_refresh:
            if not CFG.get("renouveler_jeton"):
                raise RuntimeError("jeton expiré (renouvellement désactivé)")
            o = refresh_token(path, data)
        return o["accessToken"], o.get("subscriptionType")


LIBELLES = {"five_hour": "Session · 5 h", "seven_day": "Semaine · tous modèles",
            "seven_day_opus": "Semaine · Opus", "seven_day_sonnet": "Semaine · Sonnet"}


def iso_to_ms(s):
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        return int(dt.datetime.fromisoformat(s).timestamp() * 1000)
    except ValueError:
        return None


def fetch_oauth_usage():
    token, plan = read_oauth_token()

    def call(tok):
        return http_json(CFG["oauth_usage_url"], headers={
            "Authorization": "Bearer " + tok,
            "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json",
        })
    try:
        d = call(token)
    except urllib.error.HTTPError as e:
        if e.code != 401 or (sys.platform == "darwin" and not CFG.get("fichier_identifiants")):
            raise
        token, plan = read_oauth_token(force_refresh=True)  # jeton révoqué avant l'échéance
        d = call(token)
    jauges = []
    order = ["five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet"]
    keys = order + sorted(k for k in d if k not in order)
    for k in keys:
        v = d.get(k)
        if isinstance(v, dict) and v.get("utilization") is not None:
            jauges.append({"cle": k, "libelle": LIBELLES.get(k, k.replace("_", " ")),
                           "pct": max(0.0, min(100.0, float(v["utilization"]))),
                           "reset": iso_to_ms(v.get("resets_at"))})
    if not jauges:
        raise RuntimeError("réponse inattendue de l'endpoint d'usage")
    return {"source": "oauth", "plan": plan, "jauges": jauges}

# ---------------------------------------------------------------- usage : journaux locaux

BLOCK_MS = 5 * 3600 * 1000


def read_log_entries(since_ms):
    seen, out = set(), []
    for d in claude_dirs():
        for path in glob.glob(os.path.join(d, "projects", "**", "*.jsonl"), recursive=True):
            try:
                if os.path.getmtime(path) * 1000 < since_ms:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if '"usage"' not in line:
                            continue
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        msg = e.get("message") or {}
                        u = msg.get("usage")
                        ts = iso_to_ms(e.get("timestamp"))
                        if not u or ts is None or ts < since_ms:
                            continue
                        key = (msg.get("id"), e.get("requestId"))
                        if key != (None, None):
                            if key in seen:
                                continue
                            seen.add(key)
                        out.append((ts, u, msg.get("model") or ""))
            except OSError:
                continue
    out.sort(key=lambda x: x[0])
    return out


def tokens(u):
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens",
                                            "cache_creation_input_tokens", "cache_read_input_tokens"))


def fetch_log_usage():
    if not any(os.path.isdir(os.path.join(d, "projects")) for d in claude_dirs()):
        raise RuntimeError("aucun journal Claude Code sur cette machine")
    now = int(time.time() * 1000)
    entries = read_log_entries(now - 7 * 86400 * 1000)
    # Blocs de 5 h façon ccusage : début arrondi à l'heure, nouveau bloc après 5 h.
    block = None
    for ts, u, model in entries:
        if block is None or ts >= block["fin"]:
            start = ts - ts % 3600000
            block = {"debut": start, "fin": start + BLOCK_MS, "tokens": 0, "sortie": 0, "messages": 0}
        block["tokens"] += tokens(u)
        block["sortie"] += int(u.get("output_tokens") or 0)
        block["messages"] += 1
    actif = block if block and block["fin"] > now else None
    total7 = sum(tokens(u) for _, u, _ in entries)
    return {"source": "logs", "jauges": [], "local": {
        "bloc_actif": actif, "tokens_7j": total7, "messages_7j": len(entries)}}


def fetch_usage():
    mode = CFG.get("source_usage", "auto")
    if mode == "aucune":
        return {"source": "aucune", "jauges": []}
    if mode in ("auto", "oauth"):
        try:
            res = fetch_oauth_usage()
            if mode == "auto":
                try:
                    res["local"] = fetch_log_usage()["local"]
                except Exception:
                    pass
            return res
        except Exception as e:
            if mode == "oauth":
                raise
            sys.stderr.write("[usage] jauges indisponibles, repli sur les journaux : %s\n" % e)
            try:
                res = fetch_log_usage()
            except Exception as e2:
                raise RuntimeError("%s ; %s" % (e, e2))
            res["avertissement"] = str(e)
            return res
    return fetch_log_usage()

# ---------------------------------------------------------------- agenda (flux ICS)
#
# Lecteur ICS minimal (RFC 5545), sans dépendance. Gère : lignes repliées, fuseaux
# (TZID IANA, UTC, journées entières), DTEND/DURATION, RRULE courantes (DAILY,
# WEEKLY, MONTHLY, YEARLY avec INTERVAL, COUNT, UNTIL, BYDAY, BYMONTHDAY, BYMONTH),
# EXDATE, occurrences modifiées (RECURRENCE-ID) et événements annulés.
# Non géré (rare dans un agenda perso) : BYSETPOS, BYWEEKNO, BYYEARDAY, RDATE.

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python < 3.9 : heure locale à décalage fixe
    ZoneInfo = None


def get_tz(name):
    if name and ZoneInfo:
        try:
            return ZoneInfo(name.lstrip("/"))
        except Exception:
            pass
    if ZoneInfo and name != CFG.get("fuseau"):
        return get_tz(CFG.get("fuseau"))
    return dt.datetime.now().astimezone().tzinfo


WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
DURATION = re.compile(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")
MAX_TOURS = 50000   # garde-fou contre une règle de récurrence qui ne finirait jamais


def ics_unescape(v):
    out, i = [], 0
    while i < len(v):
        if v[i] == "\\" and i + 1 < len(v):
            out.append("\n" if v[i + 1] in "nN" else v[i + 1])
            i += 2
        else:
            out.append(v[i])
            i += 1
    return "".join(out)


def ics_lines(text):
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]          # ligne repliée
        elif raw:
            lines.append(raw)
    return lines


def ics_prop(line):
    """« NOM;PARAM=val:valeur » → (NOM, {PARAM: val}, valeur). Les « : » entre guillemets ne coupent pas."""
    quoted = False
    for i, c in enumerate(line):
        if c == '"':
            quoted = not quoted
        elif c == ":" and not quoted:
            head, value = line[:i], line[i + 1:]
            break
    else:
        return None
    parts = head.split(";")
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return parts[0].upper(), params, value


def parse_ics(text):
    """Liste des VEVENT : {NOM: (params, valeur)}, EXDATE en liste. Sous-blocs (VALARM…) ignorés."""
    events, cur, depth = [], None, 0
    for line in ics_lines(text):
        p = ics_prop(line)
        if not p:
            continue
        name, params, value = p
        if name == "BEGIN":
            if cur is None and value.upper() == "VEVENT":
                cur, depth = {"EXDATE": []}, 0
            elif cur is not None:
                depth += 1
        elif name == "END":
            if cur is not None:
                if depth:
                    depth -= 1
                elif value.upper() == "VEVENT":
                    events.append(cur)
                    cur = None
        elif cur is not None and not depth:
            if name == "EXDATE":
                cur["EXDATE"].append((params, value))
            elif name not in cur:
                cur[name] = (params, value)
    return events


def ics_time(params, value):
    """→ (datetime avec fuseau, journée entière ?). Une date seule = minuit dans le fuseau local."""
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or len(v) == 8:
        d = dt.datetime.strptime(v[:8], "%Y%m%d")
        return d.replace(tzinfo=get_tz(None)), True
    d = dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        return d.replace(tzinfo=dt.timezone.utc), False
    return d.replace(tzinfo=get_tz(params.get("TZID"))), False


def parse_duration(v):
    m = DURATION.match(v.strip())
    if not m:
        return dt.timedelta(0)
    sign, w, d, h, mi, s = m.groups()
    td = dt.timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0),
                      minutes=int(mi or 0), seconds=int(s or 0))
    return -td if sign == "-" else td


def parse_rrule(v):
    r = {}
    for part in v.split(";"):
        if "=" in part:
            k, x = part.split("=", 1)
            r[k.strip().upper()] = x.strip()
    return r


def byday_list(r):
    """BYDAY=2MO,-1FR,TU → [(2, 0), (-1, 4), (0, 1)] (0 = tous les mardis de la période)."""
    out = []
    for x in r.get("BYDAY", "").split(","):
        x = x.strip().upper()
        if len(x) >= 2 and x[-2:] in WD:
            n = x[:-2]
            out.append((int(n) if n not in ("", "+") else 0, WD[x[-2:]]))
    return out


def month_days(y, m, r, start):
    """Jours d'occurrence dans le mois (y, m) pour une règle MONTHLY / YEARLY."""
    last = calendar.monthrange(y, m)[1]
    days = set()
    if r.get("BYMONTHDAY"):
        for x in r["BYMONTHDAY"].split(","):
            n = int(x)
            d = n if n > 0 else last + 1 + n
            if 1 <= d <= last:
                days.add(d)
    elif r.get("BYDAY"):
        for n, wd in byday_list(r):
            first = (wd - dt.date(y, m, 1).weekday()) % 7 + 1
            all_days = list(range(first, last + 1, 7))
            if n == 0:
                days.update(all_days)
            elif 0 < n <= len(all_days):
                days.add(all_days[n - 1])
            elif 0 < -n <= len(all_days):
                days.add(all_days[n])
    elif start.day <= last:          # le 31 n'existe pas tous les mois : mois sauté (RFC 5545)
        days.add(start.day)
    return [dt.date(y, m, d) for d in sorted(days)]


def rrule_dates(r, start):
    """Dates candidates d'une règle, dans l'ordre, à partir de la semaine/du mois/de l'année de start."""
    freq = r.get("FREQ", "").upper()
    step = max(1, int(r.get("INTERVAL") or 1))
    sd = start.date()
    bymonth = sorted(int(x) for x in r["BYMONTH"].split(",")) if r.get("BYMONTH") else None
    for k in range(MAX_TOURS):
        if freq == "DAILY":
            d = sd + dt.timedelta(days=k * step)
            wds = {wd for _, wd in byday_list(r)}
            if (not wds or d.weekday() in wds) and (not bymonth or d.month in bymonth):
                yield d
        elif freq == "WEEKLY":
            wkst = WD.get(r.get("WKST", "MO").upper(), 0)
            base = sd - dt.timedelta(days=(sd.weekday() - wkst) % 7) + dt.timedelta(weeks=k * step)
            wds = sorted({wd for _, wd in byday_list(r)}) or [sd.weekday()]
            for d in sorted(base + dt.timedelta(days=(wd - wkst) % 7) for wd in wds):
                if not bymonth or d.month in bymonth:
                    yield d
        elif freq == "MONTHLY":
            mi = sd.month - 1 + k * step
            y, m = sd.year + mi // 12, mi % 12 + 1
            if not bymonth or m in bymonth:
                for d in month_days(y, m, r, sd):
                    yield d
        elif freq == "YEARLY":
            for m in bymonth or [sd.month]:
                for d in month_days(sd.year + k * step, m, r, sd):
                    yield d
        else:
            yield sd
            return


def occurrences(ev, win_start, win_end):
    """Occurrences [(début, fin, journée)] de l'événement qui touchent [win_start, win_end)."""
    if "DTSTART" not in ev:
        return []
    start, allday = ics_time(*ev["DTSTART"])
    if allday:
        if "DTEND" in ev:
            ndays = (ics_time(*ev["DTEND"])[0].date() - start.date()).days
        elif "DURATION" in ev:
            ndays = parse_duration(ev["DURATION"][1]).days
        else:
            ndays = 1
        ndays = max(1, ndays)
    elif "DTEND" in ev:
        dur = ics_time(*ev["DTEND"])[0] - start
    elif "DURATION" in ev:
        dur = parse_duration(ev["DURATION"][1])
    else:
        dur = dt.timedelta(0)

    def make(d):
        if allday:
            tz = get_tz(None)
            return (dt.datetime(d.year, d.month, d.day, tzinfo=tz),
                    dt.datetime.combine(d + dt.timedelta(days=ndays), dt.time(0), tzinfo=tz))
        s = dt.datetime.combine(d, start.timetz())   # même heure locale, même quand l'heure d'été change
        return s, s + dur

    exdates = set()
    for p, v in ev["EXDATE"]:
        for x in v.split(","):
            if x.strip():
                exdates.add(ics_time(p, x)[0].timestamp())

    r = parse_rrule(ev["RRULE"][1]) if "RRULE" in ev else None
    count = int(r["COUNT"]) if r and r.get("COUNT") else None
    until = None
    if r and r.get("UNTIL"):
        u, u_day = ics_time({}, r["UNTIL"])
        until = (u + dt.timedelta(days=1)).timestamp() - 1 if u_day else u.timestamp()

    t0, ws, we = start.timestamp(), win_start.timestamp(), win_end.timestamp()
    out, n = [], 0
    for d in (rrule_dates(r, start) if r else [start.date()]):
        s, e = make(d)
        ts = s.timestamp()
        if ts < t0:
            continue
        n += 1
        if (count and n > count) or (until is not None and ts > until) or ts >= we:
            break
        if ts in exdates:
            continue
        if e.timestamp() > ws or (e == s and ts >= ws):
            out.append((s, e, allday))
    return out


def sans_accents(texte):
    """Minuscules sans accents : « Débrief » → « debrief »."""
    decompose = unicodedata.normalize("NFKD", texte.casefold())
    return "".join(c for c in decompose if not unicodedata.combining(c))


def titre_exclu(titre, motifs):
    t = sans_accents(titre)
    return any(m and sans_accents(m) in t for m in motifs)


def agenda_items(text, now, exclure=()):
    """Événements d'aujourd'hui et de demain (heure locale), triés.
    exclure : textes dont la présence dans le titre masque l'événement."""
    tz = get_tz(None)
    now = now.astimezone(tz)
    debut = dt.datetime(now.year, now.month, now.day, tzinfo=tz)
    lendemain = debut.date() + dt.timedelta(days=2)
    fin = dt.datetime(lendemain.year, lendemain.month, lendemain.day, tzinfo=tz)
    events = parse_ics(text)
    modifiees = set()        # occurrences remplacées par une version modifiée (RECURRENCE-ID)
    for ev in events:
        if "RECURRENCE-ID" in ev and "UID" in ev:
            modifiees.add((ev["UID"][1], ics_time(*ev["RECURRENCE-ID"])[0].timestamp()))
    items = []
    for ev in events:
        if ev.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED":
            continue
        titre = ics_unescape(ev.get("SUMMARY", ({}, ""))[1]).strip() or "(sans titre)"
        if titre_exclu(titre, exclure):
            continue
        try:
            occ = occurrences(ev, debut, fin)
        except Exception as e:   # un événement mal formé ne doit pas vider tout l'agenda
            sys.stderr.write("[agenda] événement ignoré : %s\n" % e)
            continue
        uid = ev.get("UID", ({}, None))[1]
        for s, e, journee in occ:
            if "RECURRENCE-ID" not in ev and (uid, s.timestamp()) in modifiees:
                continue
            items.append({
                "titre": titre,
                "lieu": ics_unescape(ev.get("LOCATION", ({}, ""))[1]).strip(),
                "debut": int(s.timestamp() * 1000), "fin": int(e.timestamp() * 1000),
                "journee": journee,
            })
    items.sort(key=lambda x: (x["debut"], not x["journee"], x["titre"]))
    return items


def fetch_agenda():
    url = (CFG.get("agenda_ics_url") or "").strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError("agenda_ics_url doit être un lien https://")   # sans recopier le lien (secret)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        text = r.read().decode("utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in text[:4096]:
        raise ValueError("le lien ne renvoie pas un calendrier ICS")
    exclure = CFG.get("agenda_exclure") or []
    if isinstance(exclure, str):     # tolère "texte" au lieu de ["texte"]
        exclure = [exclure]
    items = agenda_items(text, dt.datetime.now(dt.timezone.utc), exclure)
    log_agenda_stats(text, items)
    return {"evenements": items, "recu": int(time.time() * 1000)}


AGENDA_STATS = {"dernier": None}


def log_agenda_stats(text, items):
    """Résumé chiffré du flux dans le journal, pour le dépannage : jamais de titre, de lieu ni de date.

    Écrit seulement quand le résumé change (une lecture toutes les 10 min ne doit pas user la carte SD).
    """
    events = parse_ics(text)
    formes = {}
    for ev in events:
        p, v = ev.get("DTSTART", ({}, ""))
        f = ("journée" if p.get("VALUE", "").upper() == "DATE" or len(v.strip()) == 8 else
             "UTC" if v.strip().endswith("Z") else "TZID" if p.get("TZID") else "flottante")
        formes[f] = formes.get(f, 0) + 1
    resume = "%d événement(s) dans le flux (%d récurrent(s), %d modifié(s) ; dates : %s) → %d aujourd'hui/demain" % (
        len(events), sum(1 for e in events if "RRULE" in e), sum(1 for e in events if "RECURRENCE-ID" in e),
        ", ".join("%s %d" % kv for kv in sorted(formes.items())) or "aucune", len(items))
    if resume != AGENDA_STATS["dernier"]:
        AGENDA_STATS["dernier"] = resume
        sys.stderr.write("[agenda] %s\n" % resume)

# ---------------------------------------------------------------- alertes de la machine
#
# Deux sources : des vérifications locales (sans clé ni Internet) et, si une clé en lecture
# seule est configurée, l'état des checks healthchecks.io. Chaque alerte a un niveau :
# « alerte » (bandeau) ou « info » (seulement dans le pied de page).


def alerte(niveau, texte):
    return {"niveau": niveau, "texte": texte}


def local_alerts():
    out = []
    seuil = CFG.get("alerte_disque_pct") or 90
    for path in CFG.get("alerte_disques") or []:
        if not os.path.exists(path):
            out.append(alerte("alerte", "%s introuvable" % path))
            continue
        if path != "/" and not os.path.ismount(path):
            out.append(alerte("alerte", "%s non monté" % path))
            continue
        st = os.statvfs(path)
        used = st.f_blocks - st.f_bfree
        if used + st.f_bavail:
            # même calcul que « df » (l'espace réservé à root ne compte pas comme disponible)
            pct = 100.0 * used / (used + st.f_bavail)
            if pct >= seuil:
                out.append(alerte("alerte", "disque %s plein à %d %%" % (path, round(pct))))
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            temp = int(f.read().strip()) / 1000.0
        if temp >= (CFG.get("alerte_temp_c") or 75):
            out.append(alerte("alerte", "température %d °C" % round(temp)))
    except (OSError, ValueError):
        pass                                    # pas de capteur (Mac…)
    svc = CFG.get("alerte_sauvegarde_service")
    if svc:
        out.extend(backup_alerts(svc))
    return out


def backup_alerts(svc):
    try:
        raw = subprocess.check_output(
            ["systemctl", "show", svc, "-p", "Result", "-p", "ActiveState", "-p", "LoadState",
             "-p", "ExecMainExitTimestamp", "--timestamp=unix"],
            stderr=subprocess.DEVNULL, timeout=10).decode("utf-8")
    except (OSError, subprocess.SubprocessError):
        return []                               # pas de systemd (Mac…)
    p = dict(l.split("=", 1) for l in raw.splitlines() if "=" in l)
    if p.get("LoadState") == "not-found":
        return [alerte("alerte", "service de sauvegarde %s introuvable" % svc)]
    if p.get("ActiveState") in ("activating", "active"):
        return []                               # sauvegarde en cours
    if p.get("Result", "success") != "success":
        return [alerte("alerte", "dernière sauvegarde en échec")]
    ts = p.get("ExecMainExitTimestamp", "").lstrip("@")
    max_h = CFG.get("alerte_sauvegarde_max_h") or 26
    # Après un redémarrage, systemd ne connaît plus la dernière exécution (ts vide) : pas d'alerte,
    # healthchecks « sauvegarde nocturne » couvre ce cas.
    if ts.isdigit() and time.time() - int(ts) > max_h * 3600:
        return [alerte("alerte", "pas de sauvegarde depuis %d h" % ((time.time() - int(ts)) // 3600))]
    return []


HC_ETATS = {"down": "en panne", "grace": "en retard"}
HC_DERNIERE_ERREUR = [None]


def healthchecks_alerts():
    key = CFG.get("healthchecks_api_key")
    if not key:
        return []
    try:
        d = http_json(CFG["healthchecks_api_url"], headers={"X-Api-Key": key})
    except Exception as e:   # sans recopier la clé ; Internet coupé = info, pas alerte
        cause = ("HTTP %d" % e.code) if isinstance(e, urllib.error.HTTPError) else e.__class__.__name__
        if cause != HC_DERNIERE_ERREUR[0]:      # une ligne par changement, pas toutes les 2 min
            HC_DERNIERE_ERREUR[0] = cause
            sys.stderr.write("[alertes] healthchecks injoignable : %s%s\n" % (
                cause, " (clé API refusée ?)" if cause in ("HTTP 401", "HTTP 403") else ""))
        return [alerte("info", "healthchecks injoignable (%s)" % cause)]
    HC_DERNIERE_ERREUR[0] = None
    info = [s.lower() for s in CFG.get("alerte_info") or []]
    out = []
    for c in d.get("checks", []):
        etat = HC_ETATS.get(c.get("status"))
        if not etat:
            continue                            # up, new, paused, started
        nom = c.get("name") or "check sans nom"
        niveau = "info" if any(s in nom.lower() for s in info) or c.get("status") == "grace" else "alerte"
        out.append(alerte(niveau, "%s : %s" % (nom, etat)))
    return out


def fetch_alerts():
    items = local_alerts() + healthchecks_alerts()
    items.sort(key=lambda a: a["niveau"] != "alerte")       # alertes d'abord
    return {"alertes": items, "verifie": int(time.time() * 1000),
            "healthchecks": bool(CFG.get("healthchecks_api_key"))}

# ---------------------------------------------------------------- livraison (notifications du téléphone)
#
# Aucune appli de livraison n'offre d'API client : le téléphone (MacroDroid) envoie le texte de
# chaque notification de l'appli en POST sur /api/livraison, avec le jeton de config.json dans
# l'en-tête X-Jeton. Le serveur en tire l'étape et l'heure prévue ; la tablette affiche un encadré
# tant que la commande est en cours. Tout reste en mémoire : rien n'est écrit sur la carte SD, et un
# redémarrage du service oublie la commande en cours. Les textes reçus (30 derniers) se relisent
# avec GET /api/livraison et le même jeton, pour ajuster les motifs ci-dessous.

LIVRAISON_LOCK = threading.Lock()
LIVRAISON = {"etat": None, "recues": []}
LIVRAISON_MAX_RECUES = 30
LIVRAISON_SILENCE_H = 2          # sans heure prévue ni notification depuis 2 h : commande oubliée
LIVRAISON_LIVREE_MIN = 10        # « Livrée à 20:17 » reste affiché 10 min

# Étapes reconnues, dans l'ordre de priorité (la première qui correspond l'emporte).
# Attention aux faux amis : « Arrivée prévue à 20:15 », « sera livrée vers… », « livraison ».
ETAPES = [
    ("annulee", r"\bannul[ée]e?s?\b|\bcancell?ed\b"),
    ("livree", r"(?:a [ée]t[ée]|est|commande) livr[ée]e?s?\b|bon app[ée]tit|\bdelivered\b|\benjoy\b"),
    ("arrive", r"\best (?:bient[ôo]t )?(?:arriv[ée]e?|l[àa])\b|vous attend|\bis here\b|\bhas arrived\b"
               r"|\barriving now\b"),
    ("en_route", r"en route|en chemin|en cours de livraison|out for delivery|r[ée]cup[ée]r|est parti|\barrive\b|on (?:its|the|their) way"
                 r"|picked up|\bheading\b"),
    ("preparation", r"pr[ée]par|en cuisine|preparing"),
    ("confirmee", r"confirm|accept[ée]|\bre[çc]ue\b|\bplaced\b|\breceived\b"),
]
ETAPES_RE = [(k, re.compile(m, re.I)) for k, m in ETAPES]
LIBELLES_ETAPE = {"confirmee": "Commande confirmée", "preparation": "En préparation", "en_route": "En route",
                  "arrive": "Le livreur est là", "livree": "Livrée", "annulee": "Annulée", None: "Commande en cours"}

# 20:15, 20h15, 20 h 15, 20h, 8:15 PM
HEURE_RE = re.compile(r"(?<![\d:])([01]?\d|2[0-3])(?:\s*:\s*([0-5]\d)|\s*h\s*([0-5]\d)?(?![a-z]))"
                      r"(?:\s*([ap])\.?\s?m\b\.?)?", re.I)
# 12 min, 12-17 min, 12 à 17 minutes
MINUTES_RE = re.compile(r"(?<!\d)(\d{1,3})(?:\s*(?:-|–|à|to)\s*(\d{1,3}))?\s*min", re.I)


def heure_proche(h, m, now):
    """Heure h:m la plus proche de maintenant (une commande de 23:50 peut arriver à 00:15)."""
    d = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if d < now - dt.timedelta(hours=12):
        d += dt.timedelta(days=1)
    elif d > now + dt.timedelta(hours=12):
        d -= dt.timedelta(days=1)
    return d


def analyse_livraison(texte, now):
    """→ (étape ou None, début prévu, fin prévue) ; heures en datetime ou None."""
    etape = next((k for k, rx in ETAPES_RE if rx.search(texte)), None)
    heures = []
    for mt in HEURE_RE.finditer(texte):
        h, m = int(mt.group(1)), int(mt.group(2) or mt.group(3) or 0)
        ampm = (mt.group(4) or "").lower()
        if ampm and h > 12:
            continue
        if ampm == "p" and h < 12:
            h += 12
        elif ampm == "a" and h == 12:
            h = 0
        heures.append(heure_proche(h, m, now))
    if heures:
        debut, fin = heures[0], heures[0]
        # fourchette « 20:10 – 20:25 » : deux heures proches, dans l'ordre
        if len(heures) > 1 and dt.timedelta(0) < heures[1] - heures[0] <= dt.timedelta(minutes=90):
            fin = heures[1]
        return etape, debut, fin
    mt = MINUTES_RE.search(texte)
    if mt:
        a = int(mt.group(1))
        b = int(mt.group(2)) if mt.group(2) else a
        if 0 <= a <= b <= 180:
            return etape, now + dt.timedelta(minutes=a), now + dt.timedelta(minutes=b)
    return etape, None, None


def livraison_finie(e, now_ms):
    if e["etape"] == "annulee":
        return True
    if e["etape"] == "livree":
        return now_ms > e["maj"] + LIVRAISON_LIVREE_MIN * 60000
    if e.get("prevue_fin"):
        return now_ms > e["prevue_fin"] + (CFG.get("livraison_marge_min") or 30) * 60000
    return now_ms > e["maj"] + LIVRAISON_SILENCE_H * 3600000


def livraison_recue(texte, now=None):
    """Enregistre une notification → (ce qui a été reconnu, état de la commande ou None)."""
    now = now or dt.datetime.now(get_tz(None))
    now_ms = int(now.timestamp() * 1000)
    etape, debut, fin = analyse_livraison(texte, now)
    ms = (lambda d: int(d.timestamp() * 1000) if d else None)
    with LIVRAISON_LOCK:
        entree = {"recu": now_ms, "texte": texte[:1000], "etape": etape,
                  "prevue": debut.strftime("%H:%M") if debut else None}
        LIVRAISON["recues"].append(entree)
        del LIVRAISON["recues"][:-LIVRAISON_MAX_RECUES]
        e = LIVRAISON["etat"]
        if e is None or e["etape"] in ("livree", "annulee") or livraison_finie(e, now_ms):
            # Nouvelle commande seulement sur une étape reconnue : une notification publicitaire
            # (« -30 % jusqu'à 23h ») ne doit pas faire apparaître d'encadré.
            if etape not in ("confirmee", "preparation", "en_route", "arrive"):
                LIVRAISON["etat"] = None
                return entree, None
            e = LIVRAISON["etat"] = {"commande": now_ms, "etape": None, "prevue_debut": None, "prevue_fin": None}
        if etape:
            e["etape"] = etape
        if debut:
            e["prevue_debut"], e["prevue_fin"] = ms(debut), ms(fin)
        e["maj"] = now_ms
        e["libelle"] = LIBELLES_ETAPE.get(e["etape"], LIBELLES_ETAPE[None])
        return entree, dict(e)


def livraison_courante():
    with LIVRAISON_LOCK:
        e = LIVRAISON["etat"]
        if e and livraison_finie(e, int(time.time() * 1000)):
            e = LIVRAISON["etat"] = None
        if not e:
            return None
        return dict(e, appli=CFG.get("livraison_libelle") or "Livraison")


def livraison_texte(raw, ctype):
    """Texte de la notification, quelle que soit la forme du corps (JSON, formulaire, texte brut).

    MacroDroid n'échappe pas les guillemets du texte inséré dans un JSON : si le JSON est invalide,
    le corps entier est analysé tel quel, ce qui suffit pour y trouver l'heure et l'étape.
    """
    s = raw.decode("utf-8", errors="replace").strip()
    if s.startswith("{"):
        try:
            d = json.loads(s)
            if isinstance(d, dict):
                return " · ".join(str(v).strip() for v in d.values() if str(v).strip())
        except ValueError:
            pass
    elif "x-www-form-urlencoded" in ctype:
        champs = " · ".join(v.strip() for _, v in urllib.parse.parse_qsl(s) if v.strip())
        if champs:
            return champs
    return s

# ---------------------------------------------------------------- HTTP

DEMARRAGE = int(time.time())


NUIT_ERREUR = []


def hhmm_to_min(s):
    h, m = str(s).strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(s)
    return h * 60 + m


def night_config():
    """Plage de nuit en minutes depuis minuit, ou None si désactivée ou mal écrite."""
    if not CFG.get("nuit_debut") or not CFG.get("nuit_fin"):
        return None
    try:
        debut, fin = hhmm_to_min(CFG["nuit_debut"]), hhmm_to_min(CFG["nuit_fin"])
    except (ValueError, TypeError):
        if not NUIT_ERREUR:   # une seule fois, pas à chaque requête de la tablette
            NUIT_ERREUR.append(1)
            sys.stderr.write("[nuit] nuit_debut / nuit_fin doivent s'écrire « HH:MM » : mode nuit désactivé\n")
        return None

    def lum(v):
        return None if v is None else max(0, min(255, int(v)))
    return {"debut": debut, "fin": fin,
            "luminosite": lum(CFG.get("nuit_luminosite")), "luminosite_jour": lum(CFG.get("jour_luminosite"))}


def reminder_config():
    """Rappel du mois en cours : {texte, debut (ms), cle « AAAA-MM »}, ou None.

    La tablette l'affiche à partir de « debut » et mémorise « cle » quand on le marque fait :
    le mois suivant, nouvelle clé, nouveau rappel.
    """
    texte, code = CFG.get("rappel_texte"), CFG.get("rappel_jour")
    if not texte or not code:
        return None
    tz = get_tz(None)
    now = dt.datetime.now(tz)
    jours = month_days(now.year, now.month, {"BYDAY": str(code)}, now.date())
    if not byday_list({"BYDAY": str(code)}) or not jours:
        return None                       # code mal écrit (attendu : 1SA, 2MO, -1FR…)
    d = jours[0]
    debut = dt.datetime(d.year, d.month, d.day, tzinfo=tz)
    return {"texte": texte, "debut": int(debut.timestamp() * 1000), "cle": now.strftime("%Y-%m")}


def page_version():
    """Change quand la page (git pull) ou le serveur (redémarrage) change : la tablette se recharge alors."""
    try:
        st = os.stat(os.path.join(STATIC, "index.html"))
        return "%d-%d-%d" % (DEMARRAGE, st.st_mtime_ns, st.st_size)
    except OSError:
        return str(DEMARRAGE)



class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/data":
            payload = {
                "maintenant": int(time.time() * 1000),
                "version": page_version(),
                "nuit": night_config(),
                "rappel": reminder_config(),
                "machine": (CACHE.get("alertes", CFG["alertes_cache_min"] * 60, fetch_alerts)
                            if CFG.get("alertes_actives") else None),
                "meteo": CACHE.get("meteo", CFG["meteo_cache_min"] * 60, fetch_weather),
                "usage": CACHE.get("usage", CFG["usage_cache_min"] * 60, fetch_usage),
            }
            if CFG.get("menus_port"):
                payload["menus_port"] = int(CFG["menus_port"])
            if CFG.get("agenda_ics_url"):
                payload["agenda"] = CACHE.get("agenda", CFG["agenda_cache_min"] * 60, fetch_agenda)
            if CFG.get("livraison_jeton"):
                payload["livraison"] = livraison_courante()
            return self.send_json(200, payload)
        if path == "/api/livraison" and self.livraison_autorisee():
            # dépannage : les derniers textes reçus, tels quels (jeton exigé : ils peuvent contenir un prénom)
            with LIVRAISON_LOCK:
                recues = list(LIVRAISON["recues"])
            return self.send_json(200, {"etat": livraison_courante(), "recues": recues})
        if path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        self.send(404, b"introuvable", "text/plain; charset=utf-8")

    def send_json(self, code, obj):
        self.send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def livraison_autorisee(self):
        """Jeton de l'en-tête X-Jeton ; répond 404 (route désactivée) ou 403, et renvoie False, sinon True."""
        jeton = CFG.get("livraison_jeton")
        if not jeton:
            self.send(404, b"introuvable", "text/plain; charset=utf-8")
            return False
        if not hmac.compare_digest(self.headers.get("X-Jeton", "").strip().encode("utf-8"),
                                   str(jeton).encode("utf-8")):
            sys.stderr.write("[livraison] requête refusée : jeton absent ou faux (%s)\n" % self.client_address[0])
            self.send(403, b"jeton refuse", "text/plain; charset=utf-8")
            return False
        return True

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path != "/api/livraison":
            return self.send(404, b"introuvable", "text/plain; charset=utf-8")
        if not self.livraison_autorisee():
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= 16384:
            return self.send(413 if n > 0 else 400, b"corps vide ou trop long", "text/plain; charset=utf-8")
        texte = livraison_texte(self.rfile.read(n), self.headers.get("Content-Type", ""))
        last, etat = livraison_recue(texte)
        # le journal ne garde que le résultat, jamais le texte (prénom du livreur, adresse…)
        sys.stderr.write("[livraison] notification de %d caractères → étape %s, heure %s%s\n" % (
            len(texte), last["etape"] or "non reconnue", last["prevue"] or "non reconnue",
            "" if etat else " (aucune commande en cours)"))
        self.send_json(200, {"ok": True, "reconnu": {"etape": last["etape"], "prevue": last["prevue"]},
                             "commande": etat})


def main():
    port = int(os.environ.get("PORT") or CFG["port"])
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("Tableau de bord sur http://<ip-de-cette-machine>:%d  (Ctrl+C pour arrêter)" % port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

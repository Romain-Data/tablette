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

Python 3 uniquement, aucune dépendance. Lancer :  python3 server.py
"""
import datetime as dt
import glob
import json
import os
import subprocess
import sys
import threading
import time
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

# ---------------------------------------------------------------- HTTP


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
                "meteo": CACHE.get("meteo", CFG["meteo_cache_min"] * 60, fetch_weather),
                "usage": CACHE.get("usage", CFG["usage_cache_min"] * 60, fetch_usage),
            }
            return self.send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                             "application/json; charset=utf-8")
        if path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        self.send(404, b"introuvable", "text/plain; charset=utf-8")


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

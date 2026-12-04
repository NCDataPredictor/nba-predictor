"""Modelo 1.8.2 (3-dic, aprobado por Nicolas): asistencias y rebotes con datos de tracking de nba.com.

Las asistencias potenciales (pases que terminan en tiro) y las oportunidades de rebote se repiten mucho más de un
partido a otro que las asistencias y los rebotes finales. La tasa por minuto de cada jugador en asistencias y rebotes
pasa a ser TRACK_W × (tasa del modelo) + (1 − TRACK_W) × (potenciales u oportunidades por minuto en sus últimos 10 ×
su conversión de la temporada, encogida hacia la de la liga).

Backtest 1-30 nov (2.303 props con línea, scratchpad del hilo de recalibración): error medio asistencias 1,78 -> 1,73,
rebotes 2,11/2,21 -> 2,07/2,16; contra la casa mejora en asistencias en las dos quincenas.

Datos: tracking/<fecha>.csv (player_id,player,team,g10,min10,ast10,pa10,reb10,rc10,g,min,ast,pa,reb,rc), uno por día,
con los partidos hasta la noche anterior. Se bajan de stats.nba.com/stats/leaguedashptstats (Passing y Rebounding,
PerMode=Totals, LastNGames=10 y 0) desde el PC. Se usa el archivo más reciente con fecha <= la del partido; si no hay
ninguno o el jugador no sale, el modelo sigue como antes.
"""
import csv
import glob
import os

from model import name_key

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raíz del repo
TRACK_FROM = "2026-12-04"  # jornadas anteriores se re-simulan sin tracking (siguen como se publicaron)
TRACK_W = 0.5  # peso de la tasa del modelo; el resto es tracking
MIN_G10 = 5  # partidos jugados mínimos en los últimos 10
CONV_K = {"ast": 30.0, "reb": 60.0}  # encogimiento de la conversión del jugador hacia la de la liga
_cache = {}


def load(date):
    files = sorted(f for f in glob.glob(os.path.join(HERE, "datos", "tracking", "20*.csv"))
                   if os.path.basename(f)[:10] <= date)
    if not files:
        return None
    f = files[-1]
    if f not in _cache:
        rows = list(csv.DictReader(open(f, encoding="utf-8")))
        for r in rows:
            for k in ("g10", "min10", "ast10", "pa10", "reb10", "rc10", "g", "min", "ast", "pa", "reb", "rc"):
                r[k] = float(r[k] or 0)
        lg = {"ast": sum(r["ast"] for r in rows) / max(sum(r["pa"] for r in rows), 1),
              "reb": sum(r["reb"] for r in rows) / max(sum(r["rc"] for r in rows), 1)}
        by = {}
        for r in rows:
            by.setdefault((name_key(r["player"]), r["team"]), r)
            by.setdefault((name_key(r["player"]), None), r)
        _cache[f] = (by, lg, os.path.basename(f)[:10])
    return _cache[f]


def rates(r, lg):
    """Tasas por minuto de tracking (asistencias, rebotes) de una fila, o None si hay pocos partidos."""
    if r["g10"] < MIN_G10 or r["min10"] <= 0:
        return None
    out = {}
    for st, (made, tot, made10, tot10) in {"ast": ("ast", "pa", "ast10", "pa10"),
                                          "reb": ("reb", "rc", "reb10", "rc10")}.items():
        conv = (r[made] + CONV_K[st] * lg[st]) / (r[tot] + CONV_K[st])
        out[st] = r[tot10] / r["min10"] * conv
    return out


def apply_tracking(cfg, date):
    if date < TRACK_FROM:
        return cfg
    data = load(date)
    if not data:
        return cfg
    by, lg, fdate = data
    n = 0
    for p in cfg.get("players", []):
        r = by.get((name_key(p["name"]), p.get("team"))) or by.get((name_key(p["name"]), None))
        tr = rates(r, lg) if r else None
        if not tr:
            continue
        # model.simulate mezcla al final (después de DvP y H2H): rate = w × modelo + (1 − w) × tracking
        p["tracking"] = {"file": fdate, "w": TRACK_W, "ast": round(tr["ast"], 4), "reb": round(tr["reb"], 4)}
        n += 1
    cfg["tracking"] = {"file": fdate, "players": n}
    return cfg

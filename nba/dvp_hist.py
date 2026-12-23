"""
"¿Qué le han hecho a esa posición?" (pedido de Nicolas, 15-dic): para el ranking de lo que concede cada equipo por
posición (DvP), los últimos partidos de ese equipo con lo que hicieron los rivales que cubrieron esa posición, frente
a la línea de la casa y la proyección del modelo de ese día. Ejemplo: NOP es 30.º en puntos a los PG → en sus últimos
5 partidos, cuántos puntos metieron los PG rivales y si pasaron su línea.

La posición es la misma que usa la DvP de la web: el puesto en el quinteto para los titulares proyectados (slot de
build_slate) y la posición listada para los suplentes. Solo usa lo ya publicado (docs/data/<id>.json con resultado y
datos/games/ para el slot): no baja nada ni toca el modelo.

Salida: docs/data/dvp_hist.json = {"date": D, "teams": {EQUIPO: {POS: [partido, ...]}}}, partido =
{"d": fecha, "opp": rival que atacó, "gid": id, "rows": [[jugador, min, {stat: [hizo, línea o null, proyección]}], ...]}
Uso: python nba/dvp_hist.py [FECHA]   (build_site.py lo llama al final, sin fecha)
"""
import glob, json, os, sys

from db_link import _positions

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(HERE, "docs", "data")
STATS = ("pts", "reb", "ast", "fg3m")   # las de la tabla "cuánto concede"
N_GAMES = 10                            # la web enseña 5 y deja ver hasta 10
MIN_MIN = 12                            # minutos jugados para contar como "jugó esa posición"
PER_GAME = 2                            # como mucho 2 jugadores por partido y posición (los de más minutos)


def _slots(date, away, home):
    p = os.path.join(HERE, "datos", "games", f"{date}_{away}@{home}.json")
    if not os.path.exists(p):
        return {}
    try:
        return {q["name"]: q.get("slot") for q in json.load(open(p)).get("players", [])}
    except (ValueError, KeyError):
        return {}


def table(date=None, n_games=N_GAMES):
    """{equipo: {posición: [últimos n_games partidos]}}; n_games=None = todos."""
    files = sorted(glob.glob(os.path.join(DOCS, "20??-??-??-*-at-*.json")), reverse=True)
    out = {}  # date = solo partidos anteriores a esa fecha (para backtests); sin fecha, todos los ya jugados
    for f in files:
        d = os.path.basename(f)[:10]
        if date and d >= date:
            continue
        try:
            r = json.load(open(f))
        except ValueError:
            continue
        if not r.get("result"):
            continue
        g = r["game"]
        slot = _slots(d, g["away"], g["home"])
        line = {}
        for b in r.get("bets", []):
            if b.get("kind") == "prop" and not b.get("alt") and b.get("stat") in STATS and b.get("line") is not None:
                line.setdefault((b["player"], b["stat"]), b["line"])
        by = {}  # (equipo que defiende, posición) -> filas
        for P in r["summary"]["players"]:
            a = P.get("actual") or {}
            if not a or (a.get("min") or 0) < MIN_MIN:
                continue
            pos = (_positions(slot.get(P["name"]) or P.get("pos") or "") or [None])[0]
            if not pos:
                continue
            dfn = g["home"] if P["team"] == g["away"] else g["away"]
            st = {s: [a.get(s), line.get((P["name"], s)), round(P[s]["mean"], 1) if isinstance(P.get(s), dict) else None]
                  for s in STATS if a.get(s) is not None}
            by.setdefault((dfn, pos), []).append([P["name"], round(a["min"]), st])
        for (t, pos), rows in by.items():
            L = out.setdefault(t, {}).setdefault(pos, [])
            if n_games is None or len(L) < n_games:
                rows.sort(key=lambda x: -x[1])
                L.append(dict(d=d, opp=g["away"] if t == g["home"] else g["home"], gid=r["id"], rows=rows[:PER_GAME]))
    return out


def build(date=None):
    out = table(date)
    json.dump(dict(date=date or max((x["d"] for t in out.values() for L in t.values() for x in L), default=None), teams=out), open(os.path.join(DOCS, "dvp_hist.json"), "w"), ensure_ascii=False,
              separators=(",", ":"))
    return out


if __name__ == "__main__":
    o = build(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f"dvp_hist: {len(o)} equipos")

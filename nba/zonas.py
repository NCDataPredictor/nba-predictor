"""
Mapa de zonas con/sin un compañero (pedido de Nicolas, 15-dic: Dyson Daniels sin Jalen Johnson, Dosunmu con LaMelo).

Entrada: datos/zonas/<temporada>.json (tiros por partido, jugador y zona; lo baja pc/tarea_pc.py zonas desde el PC) y
datos/results/<fecha>.json (box scores, para saber quién jugó y sus pts/reb/ast/min).
Salida: docs/data/zonas.json = {"zones": [...], "players": {jugador: {"t": equipo, "n": partidos, "z": [[int, anot] x 5],
         "b": [min, pts, reb, ast], "sp": [{"m": compañero, "con": {...}, "sin": {...}}]}}}, cada lado con n, z y b.
Compañeros: los de su equipo con 20+ min de media que faltaron al menos SP_MIN partidos de los que jugó él (y jugaron al
menos SP_MIN con él), los SP_MAX de más minutos. Rebotes y asistencias no tienen zona en nba.com: van como promedio
con/sin. Solo web: no toca el modelo.
Uso: python nba/zonas.py   (build_site.py lo llama al final si existe datos/zonas/)
"""
import glob, json, os

from evaluate import norm

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SP_MIN, SP_MAX, MATE_MPG, MIN_GAMES = 2, 4, 20.0, 3


def _box(date):
    p = os.path.join(HERE, "datos", "results", f"{date}.json")
    if not os.path.exists(p):
        return None
    try:
        R = json.load(open(p))
    except ValueError:
        return None
    out = {}
    for k, g in R.get("games", {}).items():
        for t in k.split("@"):
            out[t] = {norm(n): v for n, v in (g.get("players") or {}).items()}
    return out


def _agg(games, Z, B):
    z = [[0, 0] for _ in range(5)]
    b = [0.0, 0.0, 0.0, 0.0]
    nb = 0
    for k in games:
        for i, (a, m) in enumerate(Z[k]):
            z[i][0] += a
            z[i][1] += m
        if B.get(k):
            v = B[k]
            for i, j in enumerate((0, 1, 2, 3)):
                b[i] += v[j] or 0
            nb += 1
    return dict(n=len(games), z=z, b=[round(x / nb, 1) for x in b] if nb else None)


def build():
    files = sorted(glob.glob(os.path.join(HERE, "datos", "zonas", "*.json")))
    if not files:
        return None
    S = json.load(open(files[-1]))
    games = S["games"]
    boxes = {}
    team_of, Z, B, played = {}, {}, {}, {}   # jugador -> último equipo; (jugador, clave) -> zonas / box
    for key in sorted(games):
        d, t = key.split("|")
        if d not in boxes:
            boxes[d] = _box(d)
        bx = (boxes[d] or {}).get(t)
        for n, z in games[key].items():
            team_of[n] = t
            Z[(n, key)] = z
            v = bx.get(norm(n)) if bx else None
            if v and (v[0] or 0) > 0:
                B[(n, key)] = v
            played.setdefault(n, []).append(key)
    roster = {}
    for n, t in team_of.items():
        roster.setdefault(t, []).append(n)
    mpg = {n: sum(B[(n, k)][0] for k in ks if (n, k) in B) / max(sum(1 for k in ks if (n, k) in B), 1) for n, ks in played.items()}
    out = {}
    for n, t in team_of.items():
        ks = [k for k in played[n] if k.endswith("|" + t)]
        if len(ks) < MIN_GAMES:
            continue
        Zn = {k: Z[(n, k)] for k in ks}
        Bn = {k: B.get((n, k)) for k in ks}
        P = dict(t=t, **_agg(ks, Zn, Bn))
        sp = []
        for m in roster.get(t, []):
            if m == n or mpg.get(m, 0) < MATE_MPG:
                continue
            def jugo(k):  # con box score manda el box (por si no tiró); sin box, que haya tirado
                bx = (boxes.get(k.split("|")[0]) or {}).get(t)
                v = bx.get(norm(m)) if bx else None
                return bool(v and (v[0] or 0) > 0) if bx else (m, k) in Z
            con = [k for k in ks if jugo(k)]
            sin = [k for k in ks if not jugo(k) and (boxes.get(k.split("|")[0]) or {}).get(t)]
            if len(con) >= SP_MIN and len(sin) >= SP_MIN:
                sp.append((mpg[m], dict(m=m, con=_agg(con, Zn, Bn), sin=_agg(sin, Zn, Bn))))
        if sp:
            P["sp"] = [x for _, x in sorted(sp, key=lambda y: -y[0])[:SP_MAX]]
        out[n] = P
    os.makedirs(os.path.join(HERE, "docs", "data"), exist_ok=True)
    json.dump(dict(season=S.get("season"), fetched=S.get("fetched"), zones=S["zones"], players=out),
              open(os.path.join(HERE, "docs", "data", "zonas.json"), "w"), ensure_ascii=False, separators=(",", ":"))
    return out


if __name__ == "__main__":
    o = build()
    print(f"zonas: {len(o or {})} jugadores")

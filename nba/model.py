"""
NBA-Predictor 1.6.2 — simulador Monte Carlo de partido + player props, conectado a la BD de rankings.

Uso:
    python nba/model.py datos/games/2026-10-26_IND@MIL.json [n_sims]          # usa la BD si el JSON trae "db": {"use": true}
    python nba/model.py datos/games/2026-10-26_IND@MIL.json 20000 --db         # fuerza la BD
    python nba/model.py datos/games/2026-10-26_IND@MIL.json 20000 --no-db      # solo valores manuales del JSON
    python nba/model.py datos/games/2026-10-28_GSW@MIN.json 20000 --no-h2h     # sin el peso de los H2H de la temporada pasada

Flujo:
 1. Rating por equipo = mezcla (shrinkage) de la temporada actual con un prior
    ajustado por roster:  w = gp / (gp + shrink_games).
    Con BD: la temporada actual (gp, ORtg, DRtg, pace) y la media de liga salen de db/rankings_latest.json;
    el prior ajustado por roster y los ajustes de contexto siguen siendo del JSON del partido.
 2. Ajustes de contexto (lesiones, back-to-back, localía) en puntos por 100 pos.
    Con BD se suma el ajuste de estilo (play types de un equipo vs defensa del otro), ver db_link.py.
 3. Puntos esperados = (lg + (ORtg_A - lg) + (DRtg_B - lg) + estilo) * posesiones / 100.
 4. Simulación: puntos con componente común (pace/ritmo arbitral) + independiente,
    calibrado a DE ~12 por equipo y ~13.7 de margen. Trayectoria del marcador con
    puente browniano (48 min) para medir ventaja máxima -> blowouts.
 5. Jugadores: minutos aleatorios (DE 5.5-6, 4% de salidas tempranas, bajas de última hora con
    "p_play"; los minutos libres se reparten para que el equipo sume 240; recorte si hay blowout),
    tasas por minuto mezcladas cur/prior con w = g / (g + PLAYER_K); los puntos son la parte del
    jugador en el marcador simulado de su equipo; rebotes, asistencias y triples se escalan por los multiplicadores
    de enfrentamiento (rebote, asistencias, triples concedidos) y por la defensa vs posición del rival,
    y dibujadas con Poisson-gamma (sobre-dispersión).
 6. H2H (1.3): si el jugador enfrentó al rival de hoy la temporada pasada con su equipo actual, sus tasas por
    minuto se mezclan con las de esos partidos (peso n / (n + H2H_K), n contado en partidos completos según sus
    minutos) y sus minutos con el mismo peso si su rol (titular / suplente) es el mismo que hoy, un tercio si no.
"""
import csv, glob, json, os, re, sys, unicodedata
import numpy as np

STAT_R = {"pts": 7.0, "reb": 12.0, "ast": 14.0, "fg3m": 8.0}  # dispersión NB
# 1.6 (12-nov): puntos 20 -> 7. Con 20, el 17% de las anotaciones reales caía por debajo del percentil 10 simulado y el
# 12% por encima del 90 (debían ser 10 y 10); con 7 quedan 13% y 9,5% y el log loss en las líneas de la casa mejora.
# 1.3.4: props secundarias si el JSON trae FG, FGA, 3PA, STL, BLK, TOV y PF del jugador (ver build_slate.EXTRA_COL).
# Los tiros salen de los puntos simulados: lo que no son triples (pts - 3 x triples) se reparte entre dobles y
# tiros libres con la proporción del jugador, y los fallos se dibujan aparte; robos, tapones, pérdidas y faltas
# van por minutos (robos y pérdidas también por el ritmo). Las faltas se cortan en 6.
# 1.3.5: con FT y FTA, los libres metidos son lo que queda (pts - 2 x dobles - 3 x triples) y los fallados van
# en proporción a los metidos.
EXTRA = ("fgm", "fga", "fg3a", "stl", "blk", "tov", "pf")
EXTRA_R = {"stl": 8.0, "blk": 4.0, "tov": 10.0, "pf": 30.0, "miss": 10.0}
COMBOS = {"pra": ("pts", "reb", "ast"), "pr": ("pts", "reb"), "pa": ("pts", "ast"), "ra": ("reb", "ast"),
          "stocks": ("stl", "blk")}
DD_STATS = ("pts", "reb", "ast", "stl", "blk")  # categorías que cuentan para doble-doble y triple-doble
BINARY = ("dd", "td")  # props de sí / no: media = probabilidad, línea 0.5
TEAM_SD, RHO, MARGIN_SD = 12.0, 0.35, 13.7
# Calibración 1.2 (resultados del 26-oct, ver results/2026-10-26_eval.json):
MIN_SD = {True: 5.5, False: 6.0}  # DE de minutos titular / suplente (antes 3.5 / 4.0; el error real fue ~7)
EXIT_P, EXIT_FRAC = 0.04, (0.15, 0.6)  # prob. de salir pronto (lesión, faltas) y fracción de minutos que juega
PLAYER_K = 6  # partidos de encogimiento de las tasas por minuto hacia la temporada anterior (antes 3)
# 1.3 (pedido de Nicolas, 29-oct): más peso a los enfrentamientos H2H de la temporada pasada contra el mismo
# rival. Peso de las tasas H2H = n / (n + H2H_K) (1 partido 0.25, 2 -> 0.40, 4 -> 0.57). Solo cuentan
# partidos en que jugó >= H2H_MIN_MIN con su equipo actual. Minutos (1.3.1): mismo peso si su rol no cambió
# (titular entonces y ahora, o suplente entonces y ahora).
# 1.3.2: cada H2H cuenta según los minutos que jugó frente a los que se le proyectan hoy (15 de 34 min = 0.44
# partidos), así un H2H corto (lesión, faltas, paliza) pesa poco. Para los minutos solo cuentan los H2H en que jugó
# >= H2H_FULL de sus minutos de hoy, y si cambió de rol pesan un tercio (H2H_ROLE_W) en vez de nada.
H2H_K, H2H_MIN_MIN, H2H_FULL, H2H_ROLE_W = 3, 10, 0.5, 1 / 3
MAX_MIN = 44
# 1.6.1 (12-nov, pedido de Nicolas tras ver a Cooper Flagg en 16 pts proyectados con 25.9 de media): el modelo
# comprimía hacia la media (estrellas -1.9 pts y -2 min, suplentes +0.9 pts frente a lo real desde el 1-nov).
# GARBAGE_CUT = fracción de minutos que conservan los titulares en una paliza (antes 0.86);
# PTS_GAMMA = concentración del reparto de puntos del equipo (parte de cada uno ∝ (tasa × minutos) ** PTS_GAMMA).
# MIN_BETA = concentración de los minutos del equipo en los que más juegan (minutos ∝ minutos ** MIN_BETA, el total
# del equipo no cambia): el reparto a 240 recortaba igual a todos y dejaba a los titulares cortos.
# 1.7 (20-nov): MIN_BETA 1.15 -> 1.3 junto con minutes.py. Backtest 1-19 nov (6.228 líneas, 2.697 jugadores):
# P(over) 0.471 -> 0.488 (real 0.492), log loss 0.7154 -> 0.7122; titulares de 30+ min con +0.8 min de más.
GARBAGE_CUT, PTS_GAMMA, MIN_BETA = 0.93, 1.1, 1.3
MIN_L10_W = 0.5  # 1.8.1 (backtest 1-30 nov: log loss props 0.7124 -> 0.7087, MAE min 4.98 -> 4.88): peso de la media de minutos de sus últimos partidos jugados (titulares sanos)
# 1.7, contexto del jugador (context.py): forma reciente (últimos 5) y partidos con la misma situación de compañeros
# clave que hoy. RECENT_W / RECENT_MW = peso de las tasas por minuto / minutos recientes; el contexto pesa n / (n + CTX_K)
# 1.7.1 (re-prueba 25-nov, 1-24 nov, 7.668 líneas): solo los minutos según los compañeros clave (CTX_RK sin uso);
# log loss 0.7180 -> 0.7165, mejora en 1-11 y en 12-24 nov. Ajustar también las tasas por minuto empeora.
USE_CTX, RECENT_W, RECENT_MW, CTX_K, CTX_RK = True, 0.0, 0.0, 4.0, 1e9
# USE_MIN2: proyección de minutos 1.7 (minutes.py: últimos partidos del equipo, fuera de rotación, cambios de rol)
USE_MIN2 = True
# USE_TRACK (1.8.2, 3-dic): tracking.py mezcla las tasas de asistencias y rebotes con las de tracking de nba.com
USE_TRACK = True
# 1.6.2 (13-nov, props de tiros, pérdidas y faltas): puntos y triples se simulan por separado, y en las simulaciones
# con 3 x triples > puntos lo que queda para dobles y libres se cortaba en 0, así que en promedio dobles + libres
# sumaban más puntos que los proyectados (+3,6% de los puntos desde el 8-nov): dobles anotados real/simulado 0.89,
# libres 0.88. SHOT_THIN adelgaza (binomial) lo que queda para que su media sea puntos − 3 x triples. SHOT_KFT
# multiplica la parte de esos puntos que llega en libres (el resto va a dobles), ver bt_shots.py.
SHOT_THIN, SHOT_KFT = True, 0.95
EXTRA_K = {"stl": 0.93, "tov": 0.95}  # corrección de nivel de robos y pérdidas (ver bt_shots.py)
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raíz del repo


def american_to_prob(odds):
    return 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)


def prob_to_american(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return round(-100 * p / (1 - p)) if p >= 0.5 else round(100 * (1 - p) / p)


def team_ratings(cfg):
    lg, k = cfg["league"], cfg["shrink_games"]
    out = {}
    for t, d in cfg["teams"].items():
        w = d["cur"]["gp"] / (d["cur"]["gp"] + k)
        o = w * d["cur"]["ortg"] + (1 - w) * d["prior"]["ortg"] + d["adj"]["o"]
        de = w * d["cur"]["drtg"] + (1 - w) * d["prior"]["drtg"] + d["adj"]["d"]
        pace = w * d["cur"]["pace"] + (1 - w) * d["prior"]["pace"] + d["adj"].get("pace", 0)
        out[t] = dict(o=o, d=de, pace=pace, w=w)
    return out


def expected_scores(cfg, r):
    lg = cfg["league"]
    h, a = cfg["game"]["home"], cfg["game"]["away"]
    ha = lg["home_adv_per100"]
    pace = (r[h]["pace"] + r[a]["pace"]) / 2  # ritmo combinado
    st_h = cfg["matchup"][h].get("style_per100", 0)
    st_a = cfg["matchup"][a].get("style_per100", 0)
    ppp_h = lg["ortg"] + (r[h]["o"] - lg["ortg"]) + (r[a]["d"] - lg["ortg"]) + ha + st_h
    ppp_a = lg["ortg"] + (r[a]["o"] - lg["ortg"]) + (r[h]["d"] - lg["ortg"]) - ha + st_a
    k = lg.get("pts_scale", 1.0)  # 1.6: nivel de anotación de la liga esta temporada (db_link)
    mh = k * ppp_h * pace / 100 + cfg["matchup"][h].get("ft_bonus_pts", 0)
    ma = k * ppp_a * pace / 100 + cfg["matchup"][a].get("ft_bonus_pts", 0)
    return mh, ma, pace, ppp_h, ppp_a


def player_weight(p):
    """Peso de la temporada actual en las tasas por minuto: g / (g + PLAYER_K).
    g = partidos jugados esta temporada ("g_cur"); los JSON viejos solo traen w_cur = g / (g + 3)."""
    if "g_cur" in p:
        g = p["g_cur"]
    else:
        w = p.get("w_cur", 1.0)
        if w >= 1:
            return 1.0  # sin temporada anterior
        g = 3 * w / (1 - w)
    return g / (g + PLAYER_K)


def _norm(name):
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n.replace("-", " "))
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def name_key(name):  # apellido + 3 primeras letras del nombre: "Ron Holland" = "Ronald Holland II"
    w = _norm(name).split()
    return f"{w[-1]} {w[0][:3]}" if len(w) > 1 else " ".join(w)


def prior_season(date):
    y = int(date[:4]) if int(date[5:7]) >= 8 else int(date[:4]) - 1  # la temporada y/y+1 empieza en octubre
    return f"{y - 1}-{str(y)[2:]}"


def season_of(date):
    y = int(date[:4]) if int(date[5:7]) >= 8 else int(date[:4]) - 1
    return f"{y}-{str(y + 1)[2:]}"


def current_h2h_games(date, pair):
    """Partidos de esta temporada entre los dos equipos jugados antes de `date`, sacados de results/<fecha>.json
    (los resultados que carga la rutina diaria), en el mismo formato que h2h/<temporada>.json. El equipo de cada
    jugador sale del JSON del partido (games/) o, si no estaba proyectado, de raw/<fecha>/cur.csv (o de otra fecha); los titulares
    del JSON del partido van primero (como en los box scores de ESPN)."""
    season, out = season_of(date), []
    for rp in sorted(glob.glob(os.path.join(HERE, "datos", "results", "20??-??-??.json"))):
        R = json.load(open(rp))
        d = R["date"]
        if d >= date or season_of(d) != season:
            continue
        for key, x in R["games"].items():
            away, home = key.split("@")
            if {away, home} != pair:
                continue
            team, start = {}, set()
            gp = os.path.join(HERE, "datos", "games", f"{d}_{key}.json")
            if os.path.exists(gp):
                for p in json.load(open(gp))["players"]:
                    team[name_key(p["name"])] = p["team"]
                    if p.get("starter"):
                        start.add(name_key(p["name"]))
            for cp in [os.path.join(HERE, "datos", "raw", d, "cur.csv")] + sorted(
                    glob.glob(os.path.join(HERE, "datos", "raw", "*", "cur.csv")), reverse=True):
                if os.path.exists(cp):
                    for r in csv.DictReader(open(cp, encoding="utf-8")):
                        if r["Team"] in pair:
                            team.setdefault(name_key(r["Player"]), r["Team"])
            players = {away: [], home: []}
            for n, line in x["players"].items():
                t = team.get(name_key(n))
                if t in players and line[0] > 0:
                    players[t].append([n, *line[:5]])  # [min, pts, reb, ast, 3pm] (results/ trae 14 columnas desde 1-nov)
            for t in players:
                players[t].sort(key=lambda r: name_key(r[0]) not in start)
            out.append(dict(date=d, away=away, home=home, score={away: x["away"], home: x["home"]},
                            ot=x.get("ot", 0), largest_lead=x.get("largest_lead", {}), players=players,
                            season=season))
    return out


def h2h_same_role(p):
    """True si su rol en los H2H (titular en la mayoría o no) es el mismo que hoy."""
    hh = p["h2h"]
    return (hh.get("gs", 0) * 2 >= hh["g"]) == bool(p["starter"])


def h2h_weights(p):
    """(peso de las tasas H2H, peso de los minutos H2H, minutos medios de los H2H completos)."""
    hh, today = p["h2h"], max(p["min"], 1)
    n_eff = sum(min(m / today, 1.0) for m in hh["mins"])
    full = [m for m in hh["mins"] if m >= H2H_FULL * today]
    wm = len(full) / (len(full) + H2H_K) * (1.0 if h2h_same_role(p) else H2H_ROLE_W)
    return n_eff / (n_eff + H2H_K), wm, (np.mean(full) if full else 0.0)


def apply_h2h(cfg):
    """Añade a cada jugador sus partidos de la temporada pasada contra el rival de hoy (h2h/<temporada>.json),
    jugando con su equipo actual: p["h2h"] = {g, min, pts, reb, ast, fg3m} (sumas). Lo usa simulate()."""
    g = cfg["game"]
    path = os.path.join(HERE, "datos", "h2h", f"{prior_season(g['date'])}.json")
    if cfg.get("h2h", {}).get("use", True) is False or not os.path.exists(path):
        return cfg
    pair = {g["home"], g["away"]}
    games = [x for x in json.load(open(path))["games"] if {x["home"], x["away"]} == pair]
    games += current_h2h_games(g["date"], pair)  # 1.3.3: también los cruces de esta temporada (results/)
    lines = {}
    for x in games:
        for team, ps in x["players"].items():
            for i, (n, mi, pts, reb, ast, f3) in enumerate(ps):
                if mi >= H2H_MIN_MIN:  # los box scores de ESPN listan primero a los 5 titulares
                    lines.setdefault((team, name_key(n)), []).append((mi, pts, reb, ast, f3, int(i < 5)))
    rep = {"season": prior_season(g["date"]), "games": len(games), "players": {},
           "seasons": sorted({x.get("season", prior_season(g["date"])) for x in games})}
    for p in cfg["players"]:
        rows = lines.get((p["team"], name_key(p["name"])))
        if rows:
            tot = np.sum(rows, axis=0)
            p["h2h"] = dict(g=len(rows), mins=[r[0] for r in rows],
                            **{k: float(v) for k, v in zip(("min", "pts", "reb", "ast", "fg3m", "gs"), tot)})
            rep["players"][p["name"]] = dict(g=len(rows), w=round(h2h_weights(p)[0], 2),
                                             min=round(tot[0] / len(rows), 1), pts=round(tot[1] / len(rows), 1),
                                             same_role=h2h_same_role(p))
    cfg["_h2h_report"] = rep
    return cfg


SHOT_COLS = ("fgm", "fga", "fg3a", "ftm", "fta")


def shot_prior(p):
    """Temporada anterior con los tiros coherentes con los puntos (1.3.6). En prior.csv las columnas de tiros a veces
    salen de otra fila (traspasos, otra escala) y no cuadran con PTS: Davion Mitchell 9.3 pts con 5.4 tiros de campo
    anotados. Si 2 x FGM + 3PM + FTM se aleja más de un 10% de PTS, las columnas de tiros se escalan para que cuadre;
    si no hay datos válidos se usa la temporada actual."""
    pr = p.get("prior") or {}
    if not pr.get("min") or any(pr.get(k) is None for k in ("fgm", "fga", "fg3a")):
        return p["cur"]
    made = 2 * pr["fgm"] + pr.get("fg3m", 0) + (pr.get("ftm") or 0)
    if made <= 0 or pr.get("pts", 0) <= 0:
        return pr
    k = pr["pts"] / made
    if abs(k - 1) <= 0.1:
        return pr
    return {**pr, **{c: pr[c] * k for c in SHOT_COLS if pr.get(c) is not None}}


def nb_draw(rng, mean, r):
    lam = rng.gamma(shape=r, scale=np.maximum(mean, 1e-6) / r)
    return rng.poisson(lam)


def simulate(cfg, n=20000, seed=7):
    rng = np.random.default_rng(seed)
    r = team_ratings(cfg)
    mh, ma, pace, ppp_h, ppp_a = expected_scores(cfg, r)
    h, a = cfg["game"]["home"], cfg["game"]["away"]

    common = rng.normal(0, TEAM_SD * np.sqrt(RHO), n)
    sh = mh + common + rng.normal(0, TEAM_SD * np.sqrt(1 - RHO), n)
    sa = ma + common + rng.normal(0, TEAM_SD * np.sqrt(1 - RHO), n)
    sh, sa = np.round(sh), np.round(sa)
    ot = np.zeros(n, dtype=int)
    tie = sh == sa
    while tie.any():  # prórrogas de 5 min
        ot[tie] += 1
        k = tie.sum()
        sh[tie] += np.round(rng.normal(10.5, 3.5, k))
        sa[tie] += np.round(rng.normal(10.5, 3.5, k))
        tie = sh == sa

    # trayectoria del margen (local - visitante): puente browniano, 48 pasos
    steps = 48
    final_m = sh - sa
    incr = rng.normal(0, MARGIN_SD / np.sqrt(steps), (n, steps))
    walk = np.cumsum(incr, axis=1)
    tgrid = np.arange(1, steps + 1) / steps
    bridge = walk - tgrid * walk[:, -1:] + tgrid * final_m[:, None]
    max_lead_h = np.maximum(bridge.max(axis=1), 0)
    max_lead_a = np.maximum(-bridge.min(axis=1), 0)
    blowout_any = (max_lead_h >= 20) | (max_lead_a >= 20)
    garbage = np.abs(final_m) >= 15  # minutos recortados a titulares

    # ---------- jugadores ----------
    players = cfg["players"]
    team_mean = {h: mh, a: ma}
    team_sim = {h: sh, a: sa}
    opp = {h: a, a: h}
    dvp = lambda p, s: p.get("dvp", {}).get(s, 1.0)  # multiplicador defensa vs posición (1 si no hay BD)
    base_min = {}
    for p in players:
        w = player_weight(p)
        # la DvP va dentro de la tasa; la parte H2H ya trae al rival de hoy, así que no se le aplica
        p["rate"] = {s: (w * p["cur"][s] / max(p["cur"]["min"], 1) +
                         (1 - w) * p["prior"][s] / max(p["prior"]["min"], 1)) for s in STAT_R}
        base_min[p["name"]] = p["min"]
        rc, cx = p.get("recent"), p.get("ctx")
        if rc and rc["min"] > 0:  # forma reciente
            p["rate"] = {s: (1 - RECENT_W) * p["rate"][s] + RECENT_W * rc[s] / rc["min"] for s in STAT_R}
            base_min[p["name"]] = (1 - RECENT_MW) * base_min[p["name"]] + RECENT_MW * rc["min"]
        if cx and cx["min"] > 0:  # rol con los mismos compañeros clave dentro/fuera que hoy
            wc, wr = cx["g"] / (cx["g"] + CTX_K), cx["g"] / (cx["g"] + CTX_RK)
            p["rate"] = {s: (1 - wr) * p["rate"][s] + wr * cx[s] / cx["min"] for s in STAT_R}
            base_min[p["name"]] = (1 - wc) * base_min[p["name"]] + wc * cx["min"]
        p["rate"] = {s: p["rate"][s] * dvp(p, s) for s in STAT_R}
        hh = p.get("h2h")
        if hh and hh["g"] > 0 and hh["min"] > 0:
            wh, wm, mh2h = h2h_weights(p)
            p["rate"] = {s: (1 - wh) * p["rate"][s] + wh * hh[s] / hh["min"] for s in STAT_R}
            if wm > 0:  # con otro rol (suplente que ahora es titular...) sus minutos H2H pesan un tercio
                base_min[p["name"]] = (1 - wm) * p["min"] + wm * mh2h
        tk = p.get("tracking")
        if tk:  # 1.8.2 (tracking.py): asistencias y rebotes, mitad modelo y mitad tracking de nba.com
            p["rate"] = {s: (tk["w"] * v + (1 - tk["w"]) * tk[s]) if s in ("ast", "reb") else v
                         for s, v in p["rate"].items()}
    for p in players:  # tasas por minuto de las props secundarias (sin DvP ni H2H: no hay datos por rival)
        if all(k in p["cur"] for k in EXTRA):
            w = player_weight(p)
            pr = p["prior"] if all(k in p["prior"] for k in EXTRA) and p["prior"]["min"] > 0 else p["cur"]
            if pr is p["prior"]:
                pr = shot_prior(p)
            x = {k: w * p["cur"][k] / max(p["cur"]["min"], 1) + (1 - w) * pr[k] / max(pr["min"], 1)
                 for k in EXTRA + ("pts", "fg3m")}
            fg2m, fg2a = x["fgm"] - x["fg3m"], x["fga"] - x["fg3a"]
            p["xrate"] = dict(stl=x["stl"], blk=x["blk"], tov=x["tov"], pf=x["pf"],
                              miss2=max(fg2a - fg2m, 0), miss3=max(x["fg3a"] - x["fg3m"], 0),
                              # parte de los puntos que no son triples que llega en dobles (el resto, tiros libres)
                              s2=float(np.clip(2 * fg2m / max(x["pts"] - 3 * x["fg3m"], 1e-6), 0.05, 1)))
            if "ftm" in p["cur"] and "fta" in p["cur"]:
                pf_ = shot_prior(p) if p["prior"].get("fta") is not None and p["prior"]["min"] > 0 else p["cur"]
                ft = {k: w * p["cur"][k] / max(p["cur"]["min"], 1) + (1 - w) * pf_[k] / max(pf_["min"], 1)
                      for k in ("ftm", "fta")}
                # fallos por cada libre metido: más viajes a la línea, más fallos
                p["xrate"]["missft"] = float(np.clip((ft["fta"] - ft["ftm"]) / max(ft["ftm"], 1e-6), 0, 1.5))
                # parte de los puntos que no son triples que llega desde la línea
                p["xrate"]["qft"] = float(np.clip(ft["ftm"] / max(x["pts"] - 3 * x["fg3m"], 1e-6), 0, 0.6))
    for t in (h, a):  # los minutos H2H cambian el reparto, no el total del equipo
        tp = [p for p in players if p["team"] == t]
        k = sum(p["min"] for p in tp) / max(sum(base_min[p["name"]] for p in tp), 1e-6)
        for p in tp:
            base_min[p["name"]] = min(base_min[p["name"]] * k, MAX_MIN)
        if MIN_BETA != 1:
            tot = sum(base_min[p["name"]] for p in tp)
            pw = {p["name"]: base_min[p["name"]] ** MIN_BETA for p in tp}
            k2 = tot / max(sum(pw.values()), 1e-6)
            for p in tp:
                base_min[p["name"]] = min(pw[p["name"]] * k2, MAX_MIN)
        if MIN_L10_W:  # 1.8.1 (propuesta 1-dic): titulares sanos hacia la media de sus últimos partidos jugados
            tot = sum(base_min[p["name"]] for p in tp)
            adj = {}
            for p in tp:
                pl = [m for m in (p.get("min_seq") or []) if m > 0]
                if p["starter"] and p.get("p_play", 1.0) >= 0.9 and len(pl) >= 3:
                    adj[p["name"]] = min((1 - MIN_L10_W) * base_min[p["name"]] + MIN_L10_W * sum(pl) / len(pl), MAX_MIN)
            rest = [p for p in tp if p["name"] not in adj]
            free = tot - sum(adj.values())
            have = sum(base_min[p["name"]] for p in rest)
            if adj and rest and free > 0 and have > 0:
                for p in rest:
                    base_min[p["name"]] = min(base_min[p["name"]] * free / have, MAX_MIN)
                base_min.update(adj)

    # minutos: ruido + salidas tempranas + bajas de última hora (p_play); los minutos que faltan
    # se reparten entre los que juegan para que el equipo siga sumando sus 240
    mins = {}
    for t in (h, a):
        tp = [p for p in players if p["team"] == t]
        base = np.array([base_min[p["name"]] for p in tp])[:, None]
        m_ = np.clip(base + rng.normal(0, 1, (len(tp), n)) * np.array([[MIN_SD[p["starter"]]] for p in tp]), 0, MAX_MIN)
        early = rng.random((len(tp), n)) < EXIT_P
        m_ = np.where(early, m_ * rng.uniform(*EXIT_FRAC, (len(tp), n)), m_)
        plays = rng.random((len(tp), n)) < np.array([[p.get("p_play", 1.0)] for p in tp])
        m_ = np.where(plays, m_, 0.0)
        flex = plays & ~early
        fixed = np.where(flex, 0.0, m_).sum(axis=0)
        scale = np.maximum(base.sum() - fixed, 0) / np.maximum(np.where(flex, m_, 0.0).sum(axis=0), 1)
        m_ = np.where(flex, np.minimum(m_ * scale, MAX_MIN), m_)
        for p, x in zip(tp, m_):
            x = np.where(garbage, x * (GARBAGE_CUT if p["starter"] else 1.18), x)
            mins[p["name"]] = x + ot * (4.0 if p["starter"] else 1.0) * (x > 0)

    # puntos: cada jugador se lleva su parte (tasa x minutos x DvP) del marcador simulado de su equipo,
    # así una baja o una salida temprana pasa sus tiros a los compañeros
    pts_w = {p["name"]: (p["rate"]["pts"] * mins[p["name"]] * cfg["matchup"][p["team"]].get("pts_mult", 1)) ** PTS_GAMMA
             for p in players}
    pts_sum = {t: sum(pts_w[p["name"]] for p in players if p["team"] == t) for t in (h, a)}

    res = {}
    for p in players:
        t = p["team"]
        mn = mins[p["name"]]
        tf = team_sim[t] / team_mean[t]
        of = team_mean[opp[t]] / np.maximum(team_sim[opp[t]], 60)
        mm = cfg["matchup"][t]
        means = {
            "pts": team_sim[t] * pts_w[p["name"]] / np.maximum(pts_sum[t], 1e-6),
            "reb": p["rate"]["reb"] * mn * mm.get("reb_mult", 1) * of ** 0.5,
            "ast": p["rate"]["ast"] * mn * mm.get("ast_mult", 1) * tf ** 0.8,
            "fg3m": p["rate"]["fg3m"] * mn * tf ** 0.5 * mm.get("fg3_mult", 1),
        }
        draws = {s: nb_draw(rng, means[s], STAT_R[s]) for s in STAT_R}
        xr = p.get("xrate")
        if xr:
            pf_ = pace / cfg["league"]["pace"]
            rest = np.maximum(draws["pts"] - 3 * draws["fg3m"], 0)
            if SHOT_THIN:  # la media de lo que queda vuelve a ser puntos − 3 x triples (sin el corte en 0)
                keep = float(np.clip((means["pts"] - 3 * means["fg3m"]).mean() / max(rest.mean(), 1e-6), 0.3, 1))
                rest = rng.binomial(rest, keep)
            if "qft" in xr:  # libres primero; si lo que queda es impar, un libre más o uno menos (sin sesgo)
                ftm = rng.binomial(rest, float(np.clip(xr["qft"] * SHOT_KFT, 0, 0.9)))
                odd = (rest - ftm) % 2 == 1
                ftm = np.clip(ftm + odd * rng.choice([-1, 1], size=ftm.shape), 0, rest)
                ftm = np.where((rest - ftm) % 2 == 1, ftm + 1, ftm)  # rest impar y ftm = 0 o = rest
                draws["fg2m"] = (rest - ftm) // 2
            else:
                draws["fg2m"] = rng.binomial(rest // 2, xr["s2"])
            draws["fg2a"] = draws["fg2m"] + nb_draw(rng, xr["miss2"] * mn, EXTRA_R["miss"])
            draws["fg3a"] = draws["fg3m"] + nb_draw(rng, xr["miss3"] * mn, EXTRA_R["miss"])
            draws["fgm"] = draws["fg2m"] + draws["fg3m"]
            draws["fga"] = draws["fg2a"] + draws["fg3a"]
            draws["stl"] = nb_draw(rng, xr["stl"] * mn * pf_ * EXTRA_K["stl"], EXTRA_R["stl"])
            draws["blk"] = nb_draw(rng, xr["blk"] * mn, EXTRA_R["blk"])
            draws["tov"] = nb_draw(rng, xr["tov"] * mn * pf_ * EXTRA_K["tov"], EXTRA_R["tov"])
            draws["pf"] = np.minimum(nb_draw(rng, xr["pf"] * mn, EXTRA_R["pf"]), 6)
            if "missft" in xr:  # los puntos que no llegan en tiros de campo son tiros libres metidos
                draws["ftm"] = rest - 2 * draws["fg2m"]
                draws["fta"] = draws["ftm"] + nb_draw(rng, xr["missft"] * draws["ftm"], EXTRA_R["miss"])
        for c, parts in COMBOS.items():
            if all(k in draws for k in parts):
                draws[c] = sum(draws[k] for k in parts)
        # 1.3.6: doble-doble / triple-doble (1 = lo logra) contando las categorías con 10 o más en esa simulación:
        # puntos, rebotes, asistencias y, si se proyectan, robos y tapones. Salen de las mismas simulaciones, así
        # que llevan la correlación de minutos y ritmo (un jugador con muchos minutos sube en todo a la vez).
        ten = sum((draws[k] >= 10).astype(int) for k in DD_STATS if k in draws)
        draws["dd"], draws["td"] = (ten >= 2).astype(int), (ten >= 3).astype(int)
        draws["min"] = mn
        res[p["name"]] = dict(team=t, pos=p["pos"], draws=draws, p_play=p.get("p_play", 1.0))

    return dict(ratings=r, mh=mh, ma=ma, pace=pace, ppp_h=ppp_h, ppp_a=ppp_a,
                sh=sh, sa=sa, ot=ot, max_lead_h=max_lead_h, max_lead_a=max_lead_a,
                blowout_any=blowout_any, players=res, n=n)


def fair_line(x):
    """línea .5 más cercana a la mediana."""
    return np.floor(np.median(x)) + 0.5 if np.median(x) % 1 == 0 else np.round(np.median(x) - 0.5) + 0.5


def summarize(cfg, s):
    h, a = cfg["game"]["home"], cfg["game"]["away"]
    sh, sa = s["sh"], s["sa"]
    m = sh - sa
    tot = sh + sa
    mk = cfg["market"]
    out = {
        "teams": {t: {k: round(v, 1) if isinstance(v, float) else v for k, v in s["ratings"][t].items()} for t in (h, a)},
        "pace": round(s["pace"], 1),
        "proj": {h: round(float(sh.mean()), 1), a: round(float(sa.mean()), 1)},
        "median": {h: float(np.median(sh)), a: float(np.median(sa))},
        "win_prob": {h: float((m > 0).mean()), a: float((m < 0).mean())},
        "fair_ml": {h: prob_to_american((m > 0).mean()), a: prob_to_american((m < 0).mean())},
        "proj_margin_away": round(float(-m.mean()), 1),
        "proj_total": round(float(tot.mean()), 1),
        "p_home_cover": float((m + mk["spread_home"] > 0).mean()),
        "p_over": float((tot > mk["total"]).mean()),
        "p_ot": float((s["ot"] > 0).mean()),
        "p_blowout_any": float(s["blowout_any"].mean()),
        "p_blowout_by": {h: float((s["max_lead_h"] >= 20).mean()), a: float((s["max_lead_a"] >= 20).mean())},
        "market_implied": {a: american_to_prob(mk["ml_away"]), h: american_to_prob(mk["ml_home"])},
        "scenarios": {
            f"{a} por 10+": float((m <= -10).mean()),
            f"{a} por 1-9": float(((m < 0) & (m > -10)).mean()),
            f"{h} por 1-9": float(((m > 0) & (m < 10)).mean()),
            f"{h} por 10+": float((m >= 10).mean()),
        },
        "margin_hist": np.histogram(-m, bins=np.arange(-40, 42, 4))[0].tolist(),
        "total_pcts": {q: float(np.percentile(tot, q)) for q in (10, 25, 50, 75, 90)},
        "db_report": cfg.get("_db_report"),
        "h2h_report": cfg.get("_h2h_report"),
        "players": [],
    }
    lines = cfg.get("prop_lines", {})
    for name, d in s["players"].items():
        on = d["draws"]["min"] > 0  # las props se anulan si no juega: todo condicionado a que juegue
        row = dict(name=name, team=d["team"], pos=d["pos"], min=round(float(d["draws"]["min"][on].mean()), 1),
                   p_play=round(float(on.mean()), 3))
        for st in (k for k in d["draws"] if k != "min"):
            x = d["draws"][st][on]
            fl = float(np.floor(np.mean(x)) + 0.5) if np.mean(x) >= 4 else float(np.floor(np.mean(x) - 0.25) + 0.5)
            fl = max(fl, 0.5)
            mu = float(x.mean())
            if st in BINARY:  # sí / no: la media es la probabilidad de lograrlo
                row[st] = dict(mean=round(mu, 3), p10=float(np.percentile(x, 10)), p90=float(np.percentile(x, 90)),
                               line=0.5, p_over=round(mu, 3), ladder={1: round(mu, 3)})
                continue
            ks = range(max(1, int(mu * 0.6)), int(np.ceil(mu * 1.45)) + 2)
            row[st] = dict(mean=round(mu, 1), p10=float(np.percentile(x, 10)),
                           p90=float(np.percentile(x, 90)), line=fl,
                           p_over=round(float((x > fl).mean()), 3),
                           ladder={int(k): round(float((x >= k).mean()), 3) for k in ks})
            if name in lines and st in lines[name] and lines[name][st][1] is not None:
                ln, odds = lines[name][st][:2]  # [línea, cuota over] o [línea, over, under]
                po = float((x > ln).mean())
                row[st]["market"] = dict(line=ln, odds=odds, p_over=round(po, 3),
                                         implied=round(american_to_prob(odds), 3),
                                         edge=round(po - american_to_prob(odds), 3))
        out["players"].append(row)
    return out


def load_game(path, use_db=None, use_h2h=None):
    """Carga el JSON del partido, lo completa con la BD de rankings si corresponde y le añade los H2H de
    la temporada pasada (desactivar con "h2h": {"use": false} en el JSON o use_h2h=False)."""
    cfg = json.load(open(path))
    if use_h2h is not None:
        cfg.setdefault("h2h", {})["use"] = use_h2h
    want = cfg.get("db", {}).get("use", False) if use_db is None else use_db
    if want:
        from db_link import apply_db
        rk = cfg.get("db", {}).get("rankings") or os.path.join(HERE, "datos", "db", "rankings_latest.json")
        cfg = apply_db(cfg, rk)
    cfg = apply_h2h(cfg)
    if USE_MIN2 and cfg.get("minutes2", True):
        try:
            from minutes import project
            cfg = project(cfg, cfg["game"]["date"])
        except Exception as e:  # sin logs: minutos del slate
            print("minutos 1.7 no disponibles:", e, file=sys.stderr)
    if USE_CTX and cfg.get("context", True):
        try:
            from context import add_context
            cfg = add_context(cfg, cfg["game"]["date"])
        except Exception as e:  # sin logs no hay contexto: el modelo sigue con las medias de temporada
            print("contexto no disponible:", e, file=sys.stderr)
    if USE_TRACK and cfg.get("tracking", True):
        try:  # 1.8.2: asistencias y rebotes mezclados con asistencias potenciales / oportunidades de rebote
            from tracking import apply_tracking
            cfg = apply_tracking(cfg, cfg["game"]["date"])
        except Exception as e:
            print("tracking no disponible:", e, file=sys.stderr)
    return cfg


if __name__ == "__main__":
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    flag = True if "--db" in sys.argv else (False if "--no-db" in sys.argv else None)
    path = args[0]
    n = int(args[1]) if len(args) > 1 else 20000
    cfg = load_game(path, flag, False if "--no-h2h" in sys.argv else None)
    s = simulate(cfg, n)
    summ = summarize(cfg, s)
    outp = path.replace(".json", "_results.json")
    json.dump(summ, open(outp, "w"), indent=1, ensure_ascii=False)
    h, a = cfg["game"]["home"], cfg["game"]["away"]
    if cfg.get("_db_report"):
        from db_link import print_report
        print_report(cfg["_db_report"])
    print(f"Ratings: {summ['teams']}  pace {summ['pace']}")
    print(f"Proyección: {a} {summ['proj'][a]} - {h} {summ['proj'][h]} | total {summ['proj_total']}")
    print(f"Win%: {a} {summ['win_prob'][a]:.1%} (justo {summ['fair_ml'][a]}) / {h} {summ['win_prob'][h]:.1%}")
    print(f"Mercado implícito: {summ['market_implied']}")
    print(f"{h} +{cfg['market']['spread_home']} cubre: {summ['p_home_cover']:.1%} | Over {cfg['market']['total']}: {summ['p_over']:.1%}")
    print(f"OT {summ['p_ot']:.1%} | Blowout (20+ en algún momento): {summ['p_blowout_any']:.1%} {summ['p_blowout_by']}")
    print("Escenarios:", {k: f"{v:.1%}" for k, v in summ["scenarios"].items()})
    for p in summ["players"]:
        print(f"{p['team']} {p['name']:<22} min {p['min']:>4} | PTS {p['pts']['mean']:>5} ({p['pts']['p10']:.0f}-{p['pts']['p90']:.0f}) "
              f"REB {p['reb']['mean']:>4} AST {p['ast']['mean']:>4} 3PM {p['fg3m']['mean']:>3} PRA {p['pra']['mean']:>5}"
              + "".join(f" | MKT {st} {p[st]['market']}" for st in ('pts','reb','ast','fg3m') if 'market' in p[st]))

"""
Genera los datos de la web (docs/) a partir de los JSON de partidos en games/.

Uso:
    python nba/build_site.py                 # todos los partidos de datos/games/
    python nba/build_site.py 2026-10-26      # solo los de esa fecha
    python nba/build_site.py --sims 40000

Para cada games/<fecha>_<AWAY>@<HOME>.json corre el modelo (con la BD si el JSON lo pide
y db/rankings_latest.json existe; si no existe intenta reconstruirla) y escribe:
    docs/data/index.json             lista de partidos con resumen y mejores apuestas
    docs/data/<id>.json              detalle completo de cada partido
La web (docs/index.html) solo lee esos archivos, así que se puede servir gratis en Cloudflare Pages.

Partidos ya jugados: si existe results/<fecha>.json con el partido, NO se vuelve a simular; se toma la
predicción publicada (docs/data/<id>.json), se le añade el resultado real y se liquida cada apuesta
(won / lost / push). index.json lleva además "history": récord de los picks con valor por jornada.

Valor de una apuesta:
    prob. implícita = cuota americana -> probabilidad (sin quitar el vig)
    edge = prob. modelo - prob. implícita
    EV por 1 unidad = p * (cuota decimal - 1) - (1 - p)
Mercado opcional en el JSON del partido (si falta la cuota de spread/total se asume -110):
    "market": {"spread_home": 4.5, "spread_odds_home": -110, "spread_odds_away": -110,
               "total": 239.5, "over_odds": -110, "under_odds": -110, "ml_away": -170, "ml_home": 142}
    "prop_lines": {"Jugador": {"pts": [24.5, 117]}}            # cuota del over
    "prop_lines": {"Jugador": {"pts": [24.5, 117, -145]}}       # over y under
    "prop_lines": {"Jugador": {"reb": [7.5, null, -120]}}       # solo under (cualquier estadística de STAT_LABEL)
    "prop_lines": {"Jugador": {"reb": [6.5, -135, -162, 7.5]}}  # under con otra línea (4.º valor)
"""
import base64, glob, json, os, re, subprocess, sys, unicodedata
from datetime import datetime, timezone

import numpy as np

import dos_min
import por_partido
from db_link import PT, _positions
from evaluate import is_over
from model import (BINARY, american_to_prob, current_h2h_games, load_game, prior_season, prob_to_american, season_of,
                   simulate, summarize)
from without import without_view

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raíz del repo
OUT = os.path.join(HERE, "docs", "data")
STAT_LABEL = {"pts": "Puntos", "reb": "Rebotes", "ast": "Asistencias", "fg3m": "Triples", "pra": "PTS+REB+AST",
              "pr": "PTS+REB", "pa": "PTS+AST", "ra": "REB+AST", "stl": "Robos", "blk": "Tapones",
              "stocks": "Robos+Tapones", "tov": "Pérdidas", "pf": "Faltas", "fgm": "Tiros de campo anotados",
              "fga": "Tiros de campo intentados", "fg3a": "Triples intentados", "fg2m": "Dobles anotados",
              "fg2a": "Dobles intentados", "ftm": "Tiros libres anotados", "fta": "Tiros libres intentados",
              "dd": "Doble-doble", "td": "Triple-doble"}
DEFAULT_ODDS = -110
VALUE_EV = 0.0  # EV mínimo para marcar una apuesta como "con valor" (1.8: 3% -> 0%, ver PICK_RULES_18 abajo)

# Modelo 1.5 (1-nov, diagnóstico + backtest 26-31 oct aprobado por Nicolas): el modelo se creía con más ventaja de
# la que tenía (decía 64% en sus picks, la casa pedía 54%, se acertó 49%). Ahora:
# - la probabilidad publicada mezcla la de la casa sin margen con la del modelo: p = p_casa + MKT_W * (p_modelo -
#   p_casa) (p_model guarda la del modelo). Solo hay p_casa si la casa da los dos lados de la misma línea;
#   sin ella la apuesta se muestra pero no se recomienda.
# - solo se recomiendan props (ganador, hándicap y total se muestran sin marca de valor: el mercado proyecta mejor
#   el margen) y nunca el Under de un rookie o de quien no jugó la temporada pasada (el modelo los subestima).
# - por jornada, como mucho MAX_PER_PLAYER picks por jugador (y uno por familia: puntos/P+R/P+A/PRA, rebotes/R+A,
#   asistencias, robos/tapones...) y MAX_DAILY picks en total, los de mayor EV. "cand" = pasa el filtro por apuesta;
#   "value" = además entra en el tope de la jornada.
MKT_W = 0.30  # 1.8: 0.25 -> 0.30
# 1.8 (29-nov, pedido de Nicolas el 15-nov: picks con buena probabilidad de cumplirse y EV >= 0, no picks de EV alto
# y poca probabilidad). PICK_RULES_18: backtest con las 16.212 props liquidadas del 1 al 28-nov (cuotas publicadas, a
# margen Betano desde el 12-nov), tope 15/jornada y 2/jugador:
#   1.5–1.7 (MKT_W 0.25, p >= 50%, EV >= 3%, orden EV x p): 268 picks, 53,7%, cuota 1,91, +8,8 u (publicados: 273, +8,6 u)
#   1.8     (MKT_W 0.30, p >= 55%, EV >= 0,  orden prob.) : 358 picks, 62,6%, cuota 1,70, +20,9 u; 3 de 4 semanas en +
# Ordenar por probabilidad es lo que más aporta (con cualquier peso y piso sube el acierto 5-10 pp); EV >= 3% con
# cuotas colombianas deja fuera justo los picks más probables. Con p >= 60% salen menos picks y menos unidades.
# Probabilidad mínima de un pick (15-nov, pedido de Nicolas): salían como pick con valor (y pick del día) Overs 0.5
# triples de pívots y aleros a cuota ~4 con 26-29% de probabilidad, solo porque el EV daba positivo. Desde el 1-nov los
# candidatos con p < 50% fueron 123 (38,6% acertados, −11,8 u) y los de p >= 50% 474 (+25,9 u). Por debajo de MIN_P la
# apuesta se muestra pero no se recomienda; las de cuota alta siguen disponibles para el soñador y los parlays.
MIN_P = 0.55  # 1.8: 0.50 -> 0.55
MAX_PER_PLAYER = 2
MAX_DAILY = 15
# Versiones del modelo por jornada (pedido de Nicolas, 8-nov): el historial separa picks y unidades por versión para
# ver qué cambió con cada reforma. Cada versión rige desde su fecha (la primera jornada simulada con ella) hasta la
# siguiente. Al publicar una versión nueva, añadirla aquí con la fecha de su primera jornada.
MODEL_VERSIONS = [
    ("1.1", "2026-10-26", "primera versión"),
    ("1.2", "2026-10-27", "minutos más abiertos, calibrada con el 26-oct"),
    ("1.3", "2026-10-29", "H2H con peso y más mercados de props"),
    ("1.5", "2026-11-01", "mezcla con la casa, solo props y tope de 15 picks"),
    # 1.5.1 (cuotas al margen de Betano) y 1.6 (nivel de anotación, puntos más abiertos) empiezan la misma jornada
    # 1.6.1 (12-nov, antes del primer partido): minutos y puntos de las estrellas; la 1.6 no llegó a liquidar jornada
    ("1.6.1", "2026-11-12", "Betano, anotación de esta temporada, puntos más abiertos y más minutos y puntos para las estrellas"),
    ("1.6.2", "2026-11-14", "tiros, libres, pérdidas y faltas calibrados; picks sin cuota de pérdidas y faltas"),
    ("1.7", "2026-11-20", "minutos por los últimos partidos (rotación real y cambios de rol) y errores de cuota"),
    ("1.7.1", "2026-11-26", "minutos según qué compañeros clave juegan hoy (cambio de rol por bajas)"),
    ("1.8", "2026-12-01", "picks más probables: p >= 55%, EV >= 0, ordenados por probabilidad, 30% modelo"),
    ("1.8.1", "2026-12-02", "minutos de los titulares: mitad proyección, mitad media de sus últimos partidos"),
    ("1.8.2", "2026-12-04", "asistencias y rebotes: mitad modelo, mitad asistencias potenciales y oportunidades de rebote (tracking)"),
]
MODEL = MODEL_VERSIONS[-1][0]


def model_for(date):
    return [v for v, d, _ in MODEL_VERSIONS if d <= date][-1] if date >= MODEL_VERSIONS[0][1] else MODEL_VERSIONS[0][0]
PICK_FAMILY = {"pts": "p", "pr": "p", "pa": "p", "pra": "p", "reb": "r", "ra": "r", "ast": "a",
               "stl": "d", "blk": "d", "stocks": "d"}
NO_UNDER_FLAGS = ("rookie", "lesion")


def to_dec(odds):
    return 1 + (odds / 100 if odds > 0 else 100 / -odds)


def bet(kind, label, p, odds, line=None, player=None, team=None, assumed=False, dec=None):
    dec = dec or to_dec(odds)
    imp = 1 / dec
    ev = p * (dec - 1) - (1 - p)
    return dict(kind=kind, label=label, player=player, team=team, line=line, odds=odds, dec=round(dec, 3),
                odds_assumed=assumed, p=round(float(p), 3), implied=round(imp, 3),
                fair=prob_to_american(p), edge=round(float(p - imp), 3), ev=round(float(ev), 3),
                value=bool(ev >= VALUE_EV))


def pair_key(b):
    """Selecciones opuestas de una misma línea (las dos caras de la apuesta)."""
    if b["kind"] == "prop":  # las líneas alternativas solo se emparejan entre ellas (no cambian las de la línea principal)
        return ("alt" if b.get("alt") else "prop", b["player"], b.get("stat"), b["line"])
    if b["kind"] == "total":
        return ("total", b["line"])
    if b["kind"] == "spread":
        return ("spread", abs(b["line"]))
    return (b["kind"],)


# 1.5.1 (pedido de Nicolas, 11-nov): las cuotas de props que leemos (scoresandodds / Covers) son la MEJOR de cada
# lado entre 6 casas de EE. UU., con un margen conjunto de ~3.5-4% (11-nov: 1.035), mientras que en Colombia la casa
# cobra ~7-8% (Kambi 29/30-oct: 1.073; Betano algo más). Así el EV, los parlays y el soñador salían inflados (soñador
# de cuota 50 en la web = ~37 en Betano). Desde CO_PRICE_FROM cada prop se lleva a la cuota que pondría una casa
# colombiana: se quita el margen del par (prob. justa) y se aplica CO_OVERROUND; si la cuota leída ya es más baja,
# se queda. Un lado sin pareja sube su prob. implícita en CO_OVERROUND / US_OVERROUND. La cuota leída queda en
# odds_ref / dec_ref. No toca cuotas que ya son de una casa colombiana (games/*.json con "prop_odds_region": "CO").
CO_OVERROUND = 1.08
US_OVERROUND = 1.035
CO_PRICE_FROM = "2026-11-12"


def localize_odds(bets, over=CO_OVERROUND):
    groups = {}
    for b in bets:
        if b["kind"] == "prop" and not b.get("alt") and not b.get("odds_assumed"):
            groups.setdefault(pair_key(b), []).append(b)
    for g in groups.values():
        imps = [1 / b["dec"] for b in g]
        tot = sum(imps)
        for b, imp in zip(g, imps):
            new = imp / tot * over if len(g) == 2 else imp * over / US_OVERROUND
            dec = min(b["dec"], 1 / min(new, 0.995))
            if dec < b["dec"] - 1e-9:
                b.update(odds_ref=b["odds"], dec_ref=b["dec"], odds=prob_to_american(1 / dec), dec=round(dec, 3),
                         implied=round(1 / dec, 3))
    return bets


def market_blend(bets, flags=None, w=MKT_W):
    """1.5: mezcla cada probabilidad con la de la casa sin margen y marca las candidatas a pick con valor."""
    flags = flags or {}
    groups = {}
    for b in bets:
        groups.setdefault(pair_key(b), []).append(b)
    ovr = {}  # margen de la casa en la línea principal de cada jugador y estadística (para líneas "X+" de un solo lado)
    for k, g in groups.items():
        if k[0] == "prop" and len(g) == 2 and not any(x.get("alt") or x.get("odds_assumed") for x in g):
            ovr[(g[0]["player"], g[0].get("stat"))] = 1 / g[0]["dec"] + 1 / g[1]["dec"]
    for b in bets:
        pm = b.get("p_model", b["p"])
        g = groups[pair_key(b)]
        mkt = None
        if len(g) == 2 and not any(x.get("odds_assumed") for x in g):
            i0, i1 = 1 / g[0]["dec"], 1 / g[1]["dec"]
            mkt = (1 / b["dec"]) / (i0 + i1)
        elif len(g) == 1 and b.get("alt") and (b["player"], b.get("stat")) in ovr:
            mkt = min((1 / b["dec"]) / ovr[(b["player"], b.get("stat"))], 0.99)
        p = pm if mkt is None else mkt + w * (pm - mkt)
        ev = p * b["dec"] - 1
        shift = p - pm
        b.update(p_model=round(float(pm), 3), p_mkt=None if mkt is None else round(float(mkt), 3), p=round(float(p), 3),
                 fair=prob_to_american(p), edge=round(float(p - 1 / b["dec"]), 3), ev=round(float(ev), 3))
        for o in b.get("books", []):  # otras casas / líneas: mismo ajuste que la línea de consenso
            o["p"] = round(min(max(o["p"] + shift, 0.0), 1.0), 3)
            o["ev"] = round(o["p"] * o["dec"] - 1, 3)
        if "best" in b and b.get("books"):
            b["best"] = max(b["books"], key=lambda o: o["ev"])
        why = None
        if mkt is None:
            why = "sin cuota de la casa para el otro lado"
        elif b["kind"] != "prop":
            why = "picks de equipo en pausa"
        elif b.get("alt"):
            why = "línea alternativa: solo para parlays y el soñador"
        elif b.get("side") == "under" and (flags.get(b["player"]) or {}).get("t") in NO_UNDER_FLAGS:
            why = "sin Unders de rookies ni de quien no jugó la temporada pasada"
        elif p < MIN_P:
            why = f"probabilidad menor al {MIN_P:.0%}"
        b["cand"] = bool(ev >= VALUE_EV and why is None)
        b["value"] = b["cand"]
        if why and ev >= VALUE_EV:
            b["no_value_why"] = why
        else:
            b.pop("no_value_why", None)
    bets.sort(key=lambda b: b["ev"], reverse=True)
    return bets


def daily_cap(rs, max_player=MAX_PER_PLAYER, max_daily=MAX_DAILY):
    """1.5: entre los partidos sin jugar de una jornada, deja con valor solo los mejores candidatos por EV."""
    # orden por EV x prob. (15-nov): entre dos picks de EV parecido entra el más probable. Backtest 1-14 nov con
    # MIN_P: por EV 157 picks +19,5 u; por EV x p 157 picks 58,6% +20,7 u; solo por prob. +0,6 u (las muy probables
    # pagan poco y el modelo se pasa de confiado en ellas)
    # 1.8 (29-nov): orden por probabilidad (y EV si empatan): entre los que tienen EV >= 0 entran los más probables
    cands = sorted(((b["p"], b["ev"], i, b) for i, r in enumerate(rs) for b in r["bets"]
                    if b.get("cand", b.get("value"))), key=lambda x: (-x[0], -x[1]))
    for r in rs:
        for b in r["bets"]:
            b["value"] = False
    n, per, fam = 0, {}, set()
    for _, _, i, b in cands:
        if n >= max_daily:
            break
        k = (rs[i]["id"], b.get("player") or b.get("team"))
        if b["kind"] == "prop":
            f = (k, PICK_FAMILY.get(b.get("stat"), b.get("stat")))
            if per.get(k, 0) >= max_player or f in fam:
                continue
            fam.add(f)
        per[k] = per.get(k, 0) + 1
        b["value"] = True
        n += 1
    return rs


# Errores de cuota (pedido de Nicolas, 20-nov): en vez de que el valor salga solo del modelo, marcar las líneas que
# la casa pone mal de forma repetida. Análisis de 5.901 líneas con cuota a los dos lados (1-19 nov, doc
# "Recalibración: errores de cuota de las casas"): acierto real frente a lo que pedía la casa sin margen.
#   A: Over de titular en línea <= 1.5 de triples, asistencias, robos, tapones o pérdidas, con promedio de temporada
#      >= línea x 1.2: 449 líneas, 63,0% vs 54,6% (+8,4 pp), aguantó en 1-11 y 12-19 nov.
#   B: Over de asistencias de titular con promedio >= línea x 1.15: 115, 64,3% vs 52,1% (Anthony Black 18-nov).
#   C: Under de suplente en puntos, rebotes, combinadas o triples: 888, 55,5% vs 50,9%; solo con cuotas reales de
#      una casa colombiana (con las de EE. UU. llevadas a margen CO quedó en cero en 12-19 nov).
# La prob. que se publica es la de la casa sin margen + ERR_UP de la regla (lo que acertó de más en el backtest) y
# solo entra si así el EV >= 0. Por jornada: máximo ERR_PER_PLAYER por jugador (uno por familia) y ERR_DAILY.
# 1-dic (Nicolas eligió "cambiar A y B por las dos nuevas"): con 16.682 props de todas las estadísticas, buscando en
# 1-19 nov y comprobando en 20-30 nov, A (54%, −26 u) y B (55%) se rompieron en la 2.ª mitad. Aguantan en las dos:
#   R: Under de robos con promedio de temporada <= línea: 92 líneas, 75% vs 57% de la casa (ROI +20% / +23%).
#   S: Under de suplente en rebotes (promedio <= 0,9 × línea), triples o puntos (promedio <= línea): 367, 63,5% vs
#      53,7% (ROI +11% en ambas mitades). Re-medir ~15-dic.
ERR_RULES = {"A": dict(up=0.084, hit=0.630, casa=0.546, n=449), "B": dict(up=0.12, hit=0.643, casa=0.521, n=115),
             "C": dict(up=0.046, hit=0.555, casa=0.509, n=888),
             "R": dict(up=0.178, hit=0.750, casa=0.572, n=92, per="1-30 nov"),
             "S": dict(up=0.099, hit=0.636, casa=0.537, n=367, per="1-30 nov")}
ERR_ACTIVE = ("R", "S")
# 15-dic (re-medición 1-14 dic, Nicolas eligió "Sí, los tres cambios"): S publicada 7-9 (−3,8 u) y todas las marcadas
# +1,8% -> se apaga desde la jornada ERR_S_OFF. R sigue (65-35, +7,4 u). P (errores de precio) casi no entraba porque
# su EV (4-10%) queda debajo del de R (~25%): desde ERR_P_FROM tiene ERR_P_DAILY lugares propios, además de los
# ERR_DAILY (todas las P marcadas en 1-14 dic: 51-44, +9,2 u, ROI +9,7%).
ERR_S_OFF = "2026-12-16"
ERR_P_FROM, ERR_P_DAILY = "2026-12-16", 5
ERR_LOW = ("fg3m", "ast", "stl", "blk", "tov")
ERR_UNDER = ("pts", "reb", "pr", "ra", "pra", "pa", "fg3m")
ERR_PER_PLAYER, ERR_DAILY = 2, 10
ERR_MIN_G, ERR_MIN_PLAY, ERR_C_MAX_MIN = 5, 0.9, 26.0
COMBO_PARTS = {"pra": ("pts", "reb", "ast"), "pr": ("pts", "reb"), "pa": ("pts", "ast"), "ra": ("reb", "ast"),
               "stocks": ("stl", "blk")}


def odds_errors(cfg, bets, co_odds):
    """Marca b["err"] = {r: regla, why: texto, p, ev} en las props de la casa que cumplen una regla A/B/C."""
    P = {p["name"]: p for p in cfg["players"]}
    for b in bets:
        b.pop("err", None)
        if b["kind"] != "prop" or b.get("alt") or b.get("p_mkt") is None or b.get("side") not in ("over", "under"):
            continue
        p = P.get(b.get("player"))
        if not p or p.get("p_play", 1.0) < ERR_MIN_PLAY or p.get("g_cur", 0) < ERR_MIN_G:
            continue
        st, ln, cur = b.get("stat"), b.get("line"), p.get("cur", {})
        parts = COMBO_PARTS.get(st, (st,))
        if not all(k in cur for k in parts) or ln is None:
            continue
        avg = sum(cur[k] for k in parts)
        rule = None
        if b["side"] == "under" and st == "stl" and avg <= ln:
            rule = "R"
        elif b["side"] == "under" and not p.get("starter") and ln > 0 and (
                (st == "reb" and avg <= 0.9 * ln) or (st in ("fg3m", "pts") and avg <= ln)):
            rule = "S"
        if rule not in ERR_ACTIVE or (rule == "S" and cfg["game"]["date"] >= ERR_S_OFF):
            continue
        R = ERR_RULES[rule]
        pe = min(b["p_mkt"] + R["up"], 0.95)
        ev = pe * b["dec"] - 1
        if ev < 0:
            continue
        lab = STAT_LABEL.get(st, st).lower()
        mn = p.get("min_note")
        why = (f"suplente: promedia {avg:.1f} {lab} en {p['cur']['min']:.0f} min y la línea es {ln:g}" if rule == "S" else
               f"promedia {avg:.1f} {lab} ({p['cur']['min']:.0f} min) y la línea es {ln:g}")
        why += f"; la casa paga {b['dec']:.2f} ({b['p_mkt']:.0%} sin margen)"
        if mn:
            why += f". Minutos: {mn}"
        b["err"] = dict(r=rule, why=why, p=round(pe, 3), ev=round(ev, 3), hit=R["hit"], casa=R["casa"], n=R["n"],
                        per=R.get("per", "1-19 nov"))
    return bets


# Regla P (1-dic, Nicolas eligió "comparar casas y rachas en observación"): la MISMA prop (jugador, estadística y
# línea) en Betano y en las casas de EE. UU. Si la cuota de Betano, con la probabilidad justa (sin margen) de EE. UU.,
# da EV >= PRICE_EV, es un error de precio de Betano. Necesita odds/props/<fecha>_CO.json (Betano, leído desde el Chrome
# del PC) cuando el slate es de EE. UU., o odds/props/<fecha>_US.json cuando el slate es de Betano.
PRICE_EV = 0.04


def load_other_book(date, region):
    p = os.path.join(HERE, "datos", "odds", "props", f"{date}_{'US' if region == 'CO' else 'CO'}.json")
    if not os.path.exists(p):
        return None
    from evaluate import norm
    return {norm(k): v for k, v in json.load(open(p)).items()}


def price_errors(date, bets, region):
    other = load_other_book(date, region)
    if not other:
        return bets
    from evaluate import norm
    dec_ = lambda a: 1 + (a / 100 if a > 0 else 100 / -a)
    for b in bets:
        if b.get("err") or b["kind"] != "prop" or b.get("alt") or b.get("side") not in ("over", "under") \
                or b.get("p_mkt") is None or b.get("odds_assumed"):
            continue
        v = (other.get(norm(b["player"])) or {}).get(b["stat"])
        if not v or v[0] != b["line"] or v[1] is None or v[2] is None:
            continue
        o, u = dec_(v[1]), dec_(v[2])
        if region == "CO":  # el slate es Betano: la justa sale de EE. UU.
            po = (1 / o) / (1 / o + 1 / u)
            pf, db, book = (po if b["side"] == "over" else 1 - po), b["dec"], None
        else:  # el slate es EE. UU. (p_mkt ya es su prob. sin margen): la cuota es la de Betano
            pf, db, book = b["p_mkt"], (o if b["side"] == "over" else u), "Betano"
        ev = pf * db - 1
        if ev < PRICE_EV:
            continue
        lab = STAT_LABEL.get(b["stat"], b["stat"]).lower()
        side = "Más de" if b["side"] == "over" else "Menos de"
        why = (f"Betano paga {db:.2f} al {side} {b['line']:g} {lab}; en las casas de EE. UU. la prob. justa es "
               f"{pf:.0%} (cuota justa {1 / pf:.2f})")
        b["err"] = dict(r="P", why=why, p=round(pf, 3), ev=round(ev, 3), hit=None, casa=None, n=None,
                        **({"dec": round(db, 3), "book": book} if book else {}))
    return bets


# Rachas en observación (1-dic, pedido de Nicolas): 3 a 5 partidos seguidos pasando la línea de hoy (del lado de la
# prop), cuota >= OBS_MIN_DEC, la proyección del modelo también la pasa y sus minutos proyectados no bajan más de 1
# frente a sus últimos 5. En noviembre las rachas solas no ganaron a la casa (acierto ≈ lo que pedía la cuota): van
# aparte, con récord propio, y no cuentan como picks. Medir ~15-dic.
OBS_STREAK = (3, 5)
OBS_MIN_DEC = 1.70
OBS_DAILY = 8
# 15-dic (re-medición 1-14 dic): las publicadas fueron 44-46 (−12 u), todas las marcadas 207-195 (−25,6 u), igual que en
# noviembre. Nicolas eligió retirarlas: desde OBS_OFF no se marcan (b["streak"] se sigue calculando para la web).
OBS_OFF = "2026-12-16"


def streak_obs(date, bets, summ_players):
    from evaluate import norm
    logs = player_logs(date)
    mins = {p["name"]: p.get("min") for p in summ_players}
    for b in bets:
        b.pop("obs", None)
        if b["kind"] != "prop" or b.get("alt") or b.get("side") not in ("over", "under") or b.get("odds_assumed"):
            continue
        hist = sorted((h for h in logs.get(norm(b["player"]), {}).values() if h["cur"] and b["stat"] in h["line"]
                       and (h["line"].get("min") or 0) > 0), key=lambda h: h["date"], reverse=True)
        if len(hist) < 5:
            continue
        ov = b["side"] == "over"
        n = 0
        for h in hist:
            x = h["line"][b["stat"]]
            if (x > b["line"]) if ov else (x < b["line"]):
                n += 1
            else:
                break
        b["streak"] = n
        if date >= OBS_OFF:
            continue
        m, l5 = mins.get(b["player"]), sum(h["line"]["min"] for h in hist[:5]) / 5
        mean = b.get("mean")
        if not (OBS_STREAK[0] <= n <= OBS_STREAK[1] and b["dec"] >= OBS_MIN_DEC and mean is not None and m is not None
                and ((mean > b["line"]) if ov else (mean < b["line"])) and m >= l5 - 1):
            continue
        lab = STAT_LABEL.get(b["stat"], b["stat"]).lower()
        b["obs"] = dict(n=n, why=f"{n} partidos seguidos {'por encima' if ov else 'por debajo'} de {b['line']:g} {lab}; "
                                 f"el modelo proyecta {mean:.1f} con {m:.0f} min (últ. 5: {l5:.0f})")
    return bets


def obs_cap(rs, max_daily=OBS_DAILY):
    cands = sorted(((b["p"], i, b) for i, r in enumerate(rs) for b in r["bets"] if b.get("obs")), key=lambda x: -x[0])
    for r in rs:
        for b in r["bets"]:
            b.pop("obs_pick", None)
    n, seen = 0, set()
    for _, i, b in cands:
        if n >= max_daily:
            break
        if b["player"] in seen:
            continue
        seen.add(b["player"])
        b["obs_pick"] = True
        n += 1
    return rs


# Ofertas en observación (3-dic, Nicolas aprobó "Si, vamos así"): el detector mira TODAS las ofertas de props, también
# las líneas cuyo Over y Under vienen en números distintos (sin par: no tienen prob. sin margen, se usa la cuota con
# margen / WATCH_MARGIN) y las escaleras X+. Una oferta queda en observación, con el porqué, si
#   - su promedio de temporada está >= 5% del lado de la apuesta, el modelo proyecta del mismo lado y paga >= 1.60
#     (el caso Quickley 1-dic: Over 6.5 asistencias a 1.73 promediando 6.9), o
#   - el modelo le da >= WATCH_MOD (12 pp) más que la casa sin margen.
# Cada oferta lleva un tipo = estadística | lado | titular/suplente | promedio÷línea | línea (par, sin par, X+) y cada tipo
# lleva récord por quincena (odds/watch_seed.json = 1-nov a 2-dic re-liquidado; desde el 3-dic, lo de la web). Un tipo
# pasa a "error de cuota" (regla T) solo si le ganó a la casa en las dos últimas quincenas cerradas, cada una con >=
# WATCH_PROMO["n"] ofertas, ROI >= WATCH_PROMO["roi"] y acierto por encima de lo que pedía la cuota.
# Backtest (22.614 ofertas, 1-nov a 2-dic): las ofertas en observación en conjunto pierden (−6%), y los tipos que
# ganaron en una quincena no repitieron en la siguiente (−6 u), por eso van aparte y no cuentan como picks.
WATCH_MIN_DEC, WATCH_GAP, WATCH_MOD = 1.60, 0.05, 0.12
WATCH_MARGIN = {"sin": 1.035, "x+": 1.06}
WATCH_DAILY = 12
WATCH_PROMO = dict(n=30, roi=0.05)
WATCH_LIVE_FROM = "2026-12-03"  # antes de esta fecha el récord sale de odds/watch_seed.json
WATCH_SG = {"pr": "comb", "pa": "comb", "ra": "comb", "pra": "comb"}
WATCH_LINEA = {"par": "con los dos lados", "sin": "Over y Under en líneas distintas", "x+": "escalera X+"}


def _wgap(x):
    return "<0.8" if x < 0.8 else "0.8-0.95" if x < 0.95 else "0.95-1.05" if x < 1.05 else "1.05-1.2" if x < 1.2 else ">=1.2"


def half_of(d):
    return d[:7] + ("a" if int(d[8:10]) <= 15 else "b")


def watch_types(games, upto):
    """Récord por tipo y quincena: semilla de noviembre + los partidos liquidados desde WATCH_LIVE_FROM."""
    p = os.path.join(HERE, "datos", "odds", "watch_seed.json")
    T = json.load(open(p)) if os.path.exists(p) else {}
    T = {k: {h: list(c) for h, c in v.items()} for k, v in T.items()}
    for g in games:
        if g["date"] < WATCH_LIVE_FROM or not (g.get("result") or {}).get("watch_t"):
            continue
        h = half_of(g["date"])
        for k, c in g["result"]["watch_t"].items():
            x = T.setdefault(k, {}).setdefault(h, [0, 0, 0.0, 0.0])
            for i in range(4):
                x[i] = round(x[i] + c[i], 2)
    hs = sorted({h for v in T.values() for h in v})
    closed = [h for h in hs if h < half_of(upto)][-2:]
    promo = {}
    for k, v in T.items():
        if len(closed) == 2 and all(h in v and v[h][0] >= WATCH_PROMO["n"] and v[h][2] / v[h][0] >= WATCH_PROMO["roi"]
                                    and v[h][1] > v[h][3] for h in closed):
            n, w, imp = (sum(v[h][i] for h in closed) for i in (0, 1, 3))
            promo[k] = dict(n=int(n), hit=round(w / n, 3), casa=round(imp / n / 1.035, 3), per=" y ".join(closed))
    return T, promo


def load_watch_promo():
    p = os.path.join(OUT, "index.json")
    return (json.load(open(p)).get("watch_promoted") or {}) if os.path.exists(p) else {}


def watch_offers(cfg, bets, promo=None):
    """Marca b["watch"] = {t: tipo, why, fair, sc} en las ofertas en observación (y b["err"] regla T si el tipo está
    promovido). bets incluye las X+ (alt) y debe llevar ya "mean" (add_means)."""
    P = {p["name"]: p for p in cfg["players"]}
    sides = {}
    for b in bets:
        if b["kind"] == "prop" and not b.get("alt") and b.get("side") in ("over", "under"):
            sides.setdefault((b["player"], b.get("stat"), b["line"]), set()).add(b["side"])
    for b in bets:
        b.pop("watch", None)
        if b["kind"] != "prop" or b.get("side") not in ("over", "under") or b.get("odds_assumed") or not b.get("line"):
            continue
        p = P.get(b.get("player"))
        if not p or p.get("p_play", 1.0) < ERR_MIN_PLAY or p.get("g_cur", 0) < ERR_MIN_G:
            continue
        st, ln, cur = b.get("stat"), b["line"], p.get("cur", {})
        parts = COMBO_PARTS.get(st, (st,))
        if not all(k in cur for k in parts):
            continue
        avg = sum(cur[k] for k in parts)
        lk = "x+" if b.get("alt") else ("par" if len(sides.get((b["player"], st, ln), ())) == 2 else "sin")
        fair = b["p_mkt"] if b.get("p_mkt") is not None and lk == "par" else 1 / b["dec"] / WATCH_MARGIN.get(lk, 1.035)
        ov, x, mean, pm = b["side"] == "over", avg / ln, b.get("mean"), b.get("p_model")
        by_avg = b["dec"] >= WATCH_MIN_DEC and mean is not None and (
            (ov and x >= 1 + WATCH_GAP and mean > ln) or (not ov and x <= 1 - WATCH_GAP and mean < ln))
        by_mod = pm is not None and pm - fair >= WATCH_MOD
        if not (by_avg or by_mod):
            continue
        t = "|".join((WATCH_SG.get(st, st), b["side"], "tit" if p.get("starter") else "sup", _wgap(x), lk))
        lab = STAT_LABEL.get(st, st).lower()
        why = [f"{'titular' if p.get('starter') else 'suplente'}: promedia {avg:.1f} {lab} en {cur.get('min', 0):.0f} min "
               f"y la línea es {ln:g}"]
        if mean is not None:
            why.append(f"el modelo proyecta {mean:.1f}")
        why.append(f"la casa paga {b['dec']:.2f} ({fair:.0%} sin margen" + ("" if lk == "par" else ", estimado") + ")")
        if by_mod:
            why.append(f"el modelo le da {pm:.0%}")
        if lk != "par":
            why.append(WATCH_LINEA[lk])
        if p.get("min_note"):
            why.append(f"minutos: {p['min_note']}")
        b["watch"] = dict(t=t, why="; ".join(why), fair=round(fair, 3), sc=round((pm if pm is not None else fair) - fair, 3))
        R = (promo or {}).get(t)
        if R and not b.get("err") and not b.get("alt"):
            pe = min(fair + max(R["hit"] - R["casa"], 0), 0.95)
            ev = pe * b["dec"] - 1
            if ev >= 0:
                b["err"] = dict(r="T", why=b["watch"]["why"] + f". Este tipo de oferta le ganó a la casa en {R['per']}",
                                p=round(pe, 3), ev=round(ev, 3), hit=R["hit"], casa=R["casa"], n=R["n"], per=R["per"])
    return bets


def watch_cap(rs, max_daily=WATCH_DAILY):
    """Las WATCH_DAILY ofertas en observación de la jornada para la web (b["watch_pick"]), una por jugador."""
    allb = [(i, b) for i, r in enumerate(rs) for b in r["bets"] + r.get("alt_bets", [])]
    for _, b in allb:
        b.pop("watch_pick", None)
    n, seen = 0, set()
    for _, b in sorted((x for x in allb if x[1].get("watch") and not x[1].get("err")), key=lambda x: -x[1]["watch"]["sc"]):
        if n >= max_daily:
            break
        if b["player"] in seen:
            continue
        seen.add(b["player"])
        b["watch_pick"] = True
        n += 1
    return rs


def err_cap(rs, max_player=ERR_PER_PLAYER, max_daily=ERR_DAILY):
    """Elige los errores de cuota de la jornada (b["err_pick"]) entre los partidos sin jugar, por EV.
    Desde ERR_P_FROM la regla P tiene primero ERR_P_DAILY lugares propios (no cuentan en max_daily)."""
    cands = sorted(((b["err"]["ev"], i, b) for i, r in enumerate(rs) for b in r["bets"] if b.get("err")),
                   key=lambda x: -x[0])
    for r in rs:
        for b in r["bets"]:
            b.pop("err_pick", None)
    per, fam = {}, set()

    def take(pool, cap):
        n = 0
        for _, i, b in pool:
            if n >= cap:
                break
            if b.get("err_pick"):
                continue
            k = (rs[i]["id"], b["player"])
            f = (k, PICK_FAMILY.get(b.get("stat"), b.get("stat")))
            if per.get(k, 0) >= max_player or f in fam:
                continue
            fam.add(f)
            per[k] = per.get(k, 0) + 1
            b["err_pick"] = True
            n += 1

    take([c for c in cands if c[2]["err"]["r"] == "P" and rs[c[1]]["game"]["date"] >= ERR_P_FROM], ERR_P_DAILY)
    take(cands, max_daily)
    return rs


def load_odds(date):
    """odds/<fecha>.json: cuotas de varias casas por partido ("AWAY@HOME": {"books": [...]})."""
    path = os.path.join(HERE, "datos", "odds", f"{date}.json")
    return json.load(open(path)) if os.path.exists(path) else None


def clean_books(books):
    """Descarta datos incoherentes: hándicaps que no son simétricos y totales lejos de la mediana."""
    tl = [b["total"][0] for b in books if b.get("total")]
    med = float(np.median(tl)) if tl else None
    out = []
    for b in books:
        b = dict(b)
        if b.get("spread_home") and b.get("spread_away") and b["spread_home"][0] != -b["spread_away"][0]:
            b["spread_home"] = b["spread_away"] = None
        if b.get("total") and (b["total"][0] is None or abs(b["total"][0] - med) > 10):
            b["total"] = None
        out.append(b)
    return out


def multi_book_bets(cfg, s, books):
    """Una apuesta por selección: línea de consenso (la más repetida), cuota promedio de las casas
    con esa línea, y la mejor oferta (máximo EV) entre todas las casas con su propia línea."""
    h, a = cfg["game"]["home"], cfg["game"]["away"]
    m, tot = s["sh"] - s["sa"], s["sh"] + s["sa"]

    def p_cover(x, line):  # prob. de ganar la apuesta excluyendo push
        win, push = (x + line > 0).mean(), (x + line == 0).mean()
        return win / (1 - push) if push < 1 else 0.0

    sels = [  # (kind, team, nombre, extractor (línea, cuota), prob(línea), etiqueta(línea))
        ("ml", h, "ml_home", lambda b: (None, b.get("ml_home")), lambda l: (m > 0).mean(), lambda l: f"{h} gana"),
        ("ml", a, "ml_away", lambda b: (None, b.get("ml_away")), lambda l: (m < 0).mean(), lambda l: f"{a} gana"),
        ("spread", h, "sp_home", lambda b: tuple(b["spread_home"]) if b.get("spread_home") else (None, None),
         lambda l: p_cover(m, l), lambda l: f"{h} {l:+g}"),
        ("spread", a, "sp_away", lambda b: tuple(b["spread_away"]) if b.get("spread_away") else (None, None),
         lambda l: p_cover(-m, l), lambda l: f"{a} {l:+g}"),
        ("total", None, "over", lambda b: (b["total"][0], b["total"][1]) if b.get("total") else (None, None),
         lambda l: p_cover(tot, -l), lambda l: f"Over {l:g}"),
        ("total", None, "under", lambda b: (b["total"][0], b["total"][2]) if b.get("total") else (None, None),
         lambda l: p_cover(-tot, l), lambda l: f"Under {l:g}"),
    ]
    out, consensus = [], {}
    for kind, team, key, ext, prob, lab in sels:
        offers = []
        for b in books:
            line, odds = ext(b)
            if odds is None or (kind != "ml" and line is None):
                continue
            p = float(prob(line))
            d = to_dec(odds)
            offers.append(dict(book=b["book"], line=line, odds=odds, dec=round(d, 3), p=round(p, 3),
                               ev=round(p * (d - 1) - (1 - p), 3), **({"region": b["region"]} if b.get("region") else {})))
        if not offers:
            continue
        lines = [o["line"] for o in offers]
        cl = max(set(lines), key=lambda l: (lines.count(l), -abs((l or 0) - np.median([x or 0 for x in lines]))))
        at = [o for o in offers if o["line"] == cl]
        dec = float(np.mean([o["dec"] for o in at]))
        p = float(prob(cl))
        r = bet(kind, lab(cl), p, prob_to_american(1 / dec), cl, team=team, dec=dec)
        offers.sort(key=lambda o: o["ev"], reverse=True)
        r.update(n_books=len(at), best=offers[0], books=offers)
        co = [o for o in offers if o.get("region") == "CO"]  # casas colombianas (odds/fetch_co.py)
        if co:
            r["best_co"] = co[0]
        consensus[key] = (cl, prob_to_american(1 / dec))
        out.append(r)
    return out, consensus


def team_bets(cfg, s):
    h, a = cfg["game"]["home"], cfg["game"]["away"]
    mk = cfg.get("market", {})
    m, tot = s["sh"] - s["sa"], s["sh"] + s["sa"]
    out = []
    if "ml_home" in mk:
        out.append(bet("ml", f"{h} gana", (m > 0).mean(), mk["ml_home"], team=h))
    if "ml_away" in mk:
        out.append(bet("ml", f"{a} gana", (m < 0).mean(), mk["ml_away"], team=a))
    if "spread_home" in mk:
        sp = mk["spread_home"]
        win_h, push = (m + sp > 0).mean(), (m + sp == 0).mean()
        oh, oa = mk.get("spread_odds_home"), mk.get("spread_odds_away")
        # con push la apuesta se devuelve: p condicionada a que no haya push
        out.append(bet("spread", f"{h} {sp:+g}", win_h / (1 - push), oh or DEFAULT_ODDS, sp, team=h, assumed=oh is None))
        out.append(bet("spread", f"{a} {-sp:+g}", (1 - win_h - push) / (1 - push), oa or DEFAULT_ODDS, -sp, team=a, assumed=oa is None))
    if "total" in mk:
        t = mk["total"]
        po, push = (tot > t).mean(), (tot == t).mean()
        oo, ou = mk.get("over_odds"), mk.get("under_odds")
        out.append(bet("total", f"Over {t:g}", po / (1 - push), oo or DEFAULT_ODDS, t, assumed=oo is None))
        out.append(bet("total", f"Under {t:g}", (1 - po - push) / (1 - push), ou or DEFAULT_ODDS, t, assumed=ou is None))
    return out


def prop_bets(cfg, s):
    out = []
    for name, stats in cfg.get("prop_lines", {}).items():
        if name not in s["players"]:
            continue
        d = s["players"][name]
        for st, v in stats.items():
            x = d["draws"].get(st)
            if x is None:
                continue
            x = x[d["draws"]["min"] > 0]  # la prop se anula si no juega
            ln, o_over = v[0], v[1]
            o_under = v[2] if len(v) > 2 else None
            lu = v[3] if len(v) > 3 else ln  # la mejor cuota del under puede ser con otra línea
            lab = STAT_LABEL.get(st, st)
            yn = st in BINARY  # doble-doble / triple-doble: sí (over 0.5) / no (under 0.5)
            if o_over is not None:  # algunas fuentes solo dan una selección (over o under)
                po, push = (x > ln).mean(), (x == ln).mean()
                out.append(dict(bet("prop", f"{name} {lab}: Sí" if yn else f"{name} Over {ln:g} {lab}", po / (1 - push),
                                    o_over, ln, name, d["team"]), stat=st, side="over"))
            if o_under is not None:
                pu, push = (x < lu).mean(), (x == lu).mean()
                out.append(dict(bet("prop", f"{name} {lab}: No" if yn else f"{name} Under {lu:g} {lab}", pu / (1 - push),
                                    o_under, lu, name, d["team"]), stat=st, side="under"))
    for name, stats in cfg.get("alt_lines", {}).items():  # líneas alternativas / escalonadas (Rushbet, BetPlay)
        if name not in s["players"]:
            continue
        d = s["players"][name]
        for st, lines in stats.items():
            x = d["draws"].get(st)
            main = (cfg.get("prop_lines", {}).get(name) or {}).get(st)
            if x is None or st in BINARY:
                continue
            x = x[d["draws"]["min"] > 0]
            lab = STAT_LABEL.get(st, st)
            for ln, o_over, o_under in lines:
                if main and ln == main[0]:
                    continue
                if o_over is not None:
                    po, push = (x > ln).mean(), (x == ln).mean()
                    txt = f"{name} Over {ln:g} {lab}" if o_under is not None else f"{name} {ln + 0.5:g}+ {lab}"
                    out.append(dict(bet("prop", txt, po / (1 - push), o_over, ln, name, d["team"]), stat=st, side="over", alt=True))
                if o_under is not None:
                    pu, push = (x < ln).mean(), (x == ln).mean()
                    out.append(dict(bet("prop", f"{name} Under {ln:g} {lab}", pu / (1 - push), o_under, ln, name, d["team"]),
                                    stat=st, side="under", alt=True))
    return out


# Picks del modelo sin cuota (1.3.6, pedido de Nicolas 31-oct): tiros de campo anotados / intentados, doble-doble y
# triple-doble. Las casas que leemos casi nunca publican esas líneas, así que en vez de EV se da la probabilidad del
# modelo y la cuota mínima que hace falta para que la apuesta tenga valor (EV >= VALUE_EV); el usuario la compara
# con su casa. Tiros: la línea de referencia es su promedio por partido (temporada actual mezclada con la anterior
# como en el modelo, en los minutos de hoy), que es de donde parten las casas; el pick es el lado que el modelo ve
# con >= MP_P contra el .5 que menos le conviene (las cuentas de tiros son asimétricas: con la línea justo encima
# del promedio el under gana más de la mitad de las veces sin que el modelo vea nada). Doble-doble y triple-doble: "Sí" desde MP_DD / MP_TD. Solo jugadores que seguro juegan.
# 1.6.2 (13-nov, pedido de Nicolas tras ver bucketsbase): también pérdidas y faltas, que tampoco traen línea de casa.
MP_SHOTS = ("fgm", "fga", "fg2m", "fg2a", "fg3a", "ftm", "fta", "tov", "pf")  # los triples anotados ya tienen líneas de casa
SHOT_SRC = {"fg2m": ("fgm", "fg3m"), "fg2a": ("fga", "fg3a")}
MP_P, MP_DD, MP_TD = 0.55, 0.35, 0.06
MP_MIN, MP_P_PLAY = 20, 0.9   # minutos proyectados mínimos y prob. de jugar
MP_MIN_AVG = {"fgm": 3.0, "fga": 7.0, "fg2m": 2.0, "fg2a": 4.0, "fg3a": 3.0, "ftm": 2.0, "fta": 2.5,
              "tov": 1.5, "pf": 1.5}  # con menos volumen las casas no publican línea
# Backtest bt_shots.py (26-oct a 12-nov, ~2.400 picks): en tiros el modelo daba ~60% y acertaban ~53% (la línea está
# en su promedio, donde la casa pondría ~50/50), así que la probabilidad que se publica se acerca a 0.5 como cuando hay
# casa (MKT_W): p = 0.5 + MP_SHRINK x (p_modelo − 0.5). Pérdidas y faltas no se encogen: acertaron lo que decía el
# modelo o más (faltas Over 62% con 58% del modelo, pérdidas 59% con 57%). La selección sigue siendo p_modelo >= MP_P.
MP_SHRINK, MP_NO_SHRINK = 0.3, ("tov", "pf")


def model_picks(cfg, s):
    from model import player_weight, shot_prior
    lines = cfg.get("prop_lines", {})
    out = []
    for p in cfg["players"]:
        d = s["players"].get(p["name"])
        if not d or p["min"] < MP_MIN or d["p_play"] < MP_P_PLAY:
            continue
        on = d["draws"]["min"] > 0
        mk = lines.get(p["name"], {})

        def add(st, side, line, prob, ref=None):
            raw = prob
            if st in MP_SHOTS and st not in MP_NO_SHRINK:
                prob = 0.5 + MP_SHRINK * (prob - 0.5)
            out.append(dict(kind="prop", model_only=True, player=p["name"], team=p["team"], stat=st, side=side,
                            line=line, p=round(float(prob), 3), fair=round(1 / max(prob, 1e-3), 2),
                            min_dec=round((1 + VALUE_EV) / max(prob, 1e-3), 2), ref=ref, p_model=round(float(raw), 3),
                            label=f"{p['name']} {STAT_LABEL[st]}: Sí" if st in BINARY else
                            f"{p['name']} {'Over' if side == 'over' else 'Under'} {line:g} {STAT_LABEL[st]}"))
        for st in MP_SHOTS:
            x = d["draws"].get(st)
            src = SHOT_SRC.get(st, (st, None))  # dobles = tiros de campo - triples
            if x is None or st in mk or any(c and c not in p["cur"] for c in src):
                continue
            x, w = x[on], player_weight(p)
            pr = shot_prior(p) if all(c is None or p["prior"].get(c) is not None for c in src) and p["prior"].get("min", 0) > 0 else p["cur"]
            per_g = lambda row: row[src[0]] - (row[src[1]] if src[1] else 0)
            per_min = w * per_g(p["cur"]) / max(p["cur"]["min"], 1) + (1 - w) * per_g(pr) / max(pr["min"], 1)
            avg = per_min * p["min"]
            if avg < MP_MIN_AVG[st]:
                continue
            # la casa pone la línea en uno de los dos .5 alrededor del promedio: se prueba cada lado contra el que
            # le es menos favorable (over contra el .5 de arriba, under contra el de abajo)
            hi, lo = float(np.floor(avg) + 0.5), float(np.floor(avg) - 0.5)
            po, pu = float((x > hi).mean()), float((x < lo).mean()) if lo > 0 else 0.0
            if max(po, pu) >= MP_P:
                add(st, "over" if po >= pu else "under", hi if po >= pu else lo, max(po, pu), round(avg, 1))
        for st, thr in (("dd", MP_DD), ("td", MP_TD)):
            x = d["draws"].get(st)
            if x is not None and st not in mk and x[on].mean() >= thr:
                add(st, "over", 0.5, x[on].mean())
    return sorted(out, key=lambda b: -b["p_model"])


# % de cumplimiento (pedido de Nicolas 2-nov, estilo ludocomparador/Linemate): para cada prop, en cuántos de sus
# últimos partidos de esta temporada (hasta HR_N, de results/) y de sus H2H contra el rival de hoy (temporada pasada
# en h2h/ + esta temporada) habría ganado el pick con la misma línea. Solo partidos que jugó (min > 0) y que traen
# esa estadística (los H2H de la temporada pasada solo tienen MIN, PTS, REB, AST y triples). hr = {l10: [aciertos,
# partidos], h2h: [aciertos, partidos]}.
HR_N = 10
_LOGS = {}


PLAYOFFS = ("04-14", "10-15")  # entre estas fechas (mes-día) solo hay play-in / playoffs: no cuentan


def _derive(line):
    if "fga" in line and "fg3a" in line:
        line.update(fg2m=line["fgm"] - line["fg3m"], fg2a=line["fga"] - line["fg3a"])
    if "stl" in line and "blk" in line:
        line["stocks"] = line["stl"] + line["blk"]
    line.update(pra=line["pts"] + line["reb"] + line["ast"], pr=line["pts"] + line["reb"], pa=line["pts"] + line["ast"],
                ra=line["reb"] + line["ast"])
    ten = sum(line.get(k, 0) >= 10 for k in ("pts", "reb", "ast", "stl", "blk"))
    line.update(dd=int(ten >= 2), td=int(ten >= 3))
    return line


def player_logs(date):
    """{nombre normalizado: {fecha: partido}} antes de `date`, temporada regular, juntando (por orden de preferencia):
    gamelogs/nba/ (game logs oficiales de nba.com, con tiros), results/ (box scores que cargamos cada madrugada:
    cubren los días posteriores al último CSV) y h2h/<temporada anterior>.json (cruces, sin tiros).
    Cada partido: dict(date, pair={equipos}, team, cur=temporada actual, line={estadísticas})."""
    if date in _LOGS:
        return _LOGS[date]
    from evaluate import actual_line, norm
    logs = {}

    def put(n, d, row):
        if d >= date or PLAYOFFS[0] <= d[5:] <= PLAYOFFS[1] or season_of(d) not in (season_of(date), prior_season(date)):
            return  # solo temporada regular de esta temporada y la anterior
        have = logs.setdefault(norm(n), {})
        from datetime import date as _d, timedelta
        for k in (1, -1):  # las fuentes pueden fechar distinto el mismo partido (hora de EE. UU. vs Europa)
            dd = (_d.fromisoformat(d) + timedelta(days=k)).isoformat()
            if dd in have and have[dd]["pair"] == row["pair"] and d not in have:
                d = dd
        if d in have:  # mismo partido de otra fuente: solo completa lo que falta (p. ej. tiros)
            for k, v in row["line"].items():
                have[d]["line"].setdefault(k, v)
            have[d]["team"] = have[d]["team"] or row["team"]
            have[d]["home"] = have[d].get("home") or row.get("home")
            return
        row.update(date=d, cur=season_of(d) == season_of(date), name=n)
        have[d] = row
    import csv  # gamelogs/nba/: game logs oficiales de nba.com (leaguegamelog), bajados desde el PC de Nicolas
    for fp in sorted(glob.glob(os.path.join(HERE, "datos", "gamelogs", "nba", "leaguegamelog_P_*.csv"))):
        for r in csv.DictReader(open(fp, encoding="utf-8")):
            try:
                mi = float(r["MIN"] or 0)
            except ValueError:
                mi = 0
            if mi <= 0:
                continue
            opp = re.split(r" @ | vs\. ", r["MATCHUP"])[-1].strip()
            home = opp if " @ " in r["MATCHUP"] else r["TEAM_ABBREVIATION"]
            line = dict(min=round(mi), **{k: int(float(r[c] or 0)) for k, c in (
                ("pts", "PTS"), ("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK"), ("fgm", "FGM"),
                ("fga", "FGA"), ("fg3m", "FG3M"), ("fg3a", "FG3A"), ("ftm", "FTM"), ("fta", "FTA"), ("tov", "TOV"),
                ("pf", "PF"))})
            put(r["PLAYER_NAME"], r["GAME_DATE"][:10], dict(pair={r["TEAM_ABBREVIATION"], opp},
                                                            team=r["TEAM_ABBREVIATION"], home=home, line=_derive(line)))
    for rp in sorted(glob.glob(os.path.join(HERE, "datos", "results", "20??-??-??.json"))):
        R = json.load(open(rp))
        for key, x in R["games"].items():
            a, h = key.split("@")
            for n in x["players"]:
                al = actual_line(x["players"], n)
                if al and al["min"] > 0:
                    put(n, R["date"], dict(pair={a, h}, team=None, home=h, line=al))
    hp = os.path.join(HERE, "datos", "h2h", f"{prior_season(date)}.json")
    if os.path.exists(hp):
        for x in json.load(open(hp))["games"]:
            for team, ps in x["players"].items():
                for n, mi, pts, reb, ast, f3, *_ in ps:
                    if mi > 0:
                        put(n, x["date"], dict(pair={x["away"], x["home"]}, team=team, home=x["home"],
                                               line=_derive(dict(min=mi, pts=pts, reb=reb, ast=ast, fg3m=f3))))
    _LOGS[date] = logs
    return logs


DVP_OF = {"pts": "PTS", "reb": "REB", "ast": "AST", "fg3m": "3PM", "pra": "PRA", "stl": "STL", "blk": "BLK", "tov": "TOV"}


def add_hit_rates(cfg, bets):
    """También el DvP (pedido de Nicolas 2-nov): puesto del rival en lo que concede de esa estadística a la posición
    del jugador (1 = el que menos concede, 30 = el que más), con su valor y la media de la liga."""
    from evaluate import norm
    g = cfg["game"]
    team_of = {p["name"]: p["team"] for p in cfg["players"]}
    pos_of = {p["name"]: (_positions(p.get("slot") or p["pos"]) or [None])[0] for p in cfg["players"]}
    R = load_rankings()
    lg = {}
    logs = player_logs(g["date"])
    for b in bets:
        if b.get("kind") != "prop" or not b.get("stat") or b.get("line") is None:
            continue
        st, L, over = b["stat"], b["line"], is_over(b)
        team = team_of.get(b["player"], b.get("team"))
        rival = g["home"] if team == g["away"] else g["away"]
        rows = sorted(logs.get(norm(b["player"]), {}).values(), key=lambda r: r["date"], reverse=True)
        hit = lambda r: (r["line"][st] > L) if over else (r["line"][st] < L)
        # últimos 10 (regla de Nicolas, 2-nov): los de esta temporada y, si no llegan a 10, los últimos de la pasada
        # (rookies o quien no jugó la pasada solo tienen los de esta)
        cur = [r for r in rows if st in r["line"]][:HR_N]
        hh = [r for r in rows if st in r["line"] and rival in r["pair"] and (r["team"] or team) != rival]
        b["hr"] = dict(l10=[sum(map(hit, cur)), len(cur)], h2h=[sum(map(hit, hh)), len(hh)])
        pos, col = pos_of.get(b["player"]), DVP_OF.get(st)
        row = (((R or {}).get("teams", {}).get(rival) or {}).get("dvp") or {}).get(pos, {}).get(col) if pos and col else None
        if row:
            if (pos, col) not in lg:
                vals = [T["dvp"][pos][col]["value"] for T in R["teams"].values() if (T.get("dvp") or {}).get(pos, {}).get(col)]
                lg[(pos, col)] = round(float(np.mean(vals)), 1)
            b["hr"]["dvp"] = dict(pos=pos, rank=row["rank"], value=row["value"], lg=lg[(pos, col)], n=len(R["teams"]))


por_partido.HIT_RATES, por_partido.PLAYER_LOGS = add_hit_rates, player_logs   # la soñadora por partido mira los partidos recientes y el H2H (justify)

# Parlays recomendados (estilo SGP de Linemate). Mismo partido: la prob. conjunta sale de contar en
# cuántas simulaciones aciertan TODAS las patas a la vez, así entra la correlación (si un equipo anota
# mucho, suben el over y los puntos de sus jugadores). Entre partidos: los partidos son independientes y
# las probabilidades se multiplican. Las props se calculan suponiendo que juegan todos sus jugadores (si
# uno no juega la casa anula esa pata) y no entran jugadores en duda.
PARLAY_LEG_P = 0.55     # prob. mínima de cada pata
PARLAY_MIN_DEC = 2.0    # cuota combinada mínima para que valga la pena como parlay
PARLAY_POOL = 14        # patas candidatas por partido (las más probables)
ALT_LEG_MIN_DEC = 1.2   # líneas alternativas / escalonadas con cuota menor no entran en parlays (casi no suman y la casa cobra mucho margen)
PARLAY_P_PLAY = 0.9     # jugadores en duda (prob. de jugar menor) no entran en parlays
LEG_KEYS = ("kind", "label", "player", "team", "line", "stat", "side", "p", "dec", "ev")


# Líneas escalonadas "X+" (pedido de Nicolas, 9-nov): por jugador y estadística, la probabilidad de llegar a cada
# umbral entero (25+ = Over 24.5) con la cuota mínima para que tenga valor. Si la casa tiene la línea principal con
# cuota a los dos lados, toda la escalera se corre en escala logit lo mismo que la mezcla con la casa movió esa línea
# (así hereda el ajuste del 1.5). Si Rushbet / BetPlay publican ese umbral (alt_lines), va su cuota y su EV.
LADDER_STATS = ("pts", "reb", "ast", "fg3m", "stl", "blk", "pra", "ra")
LADDER_P = (0.5, 0.97)
LADDER_MIN = 15  # minutos proyectados mínimos


def ladders(cfg, s, bets):
    lg = lambda p: np.log(p / (1 - p))
    off, alt = {}, {}
    for b in bets:
        if b["kind"] != "prop" or b.get("side") != "over":
            continue
        if b.get("alt"):
            alt[(b["player"], b["stat"], b["line"])] = b
        elif b.get("p_mkt") is not None and 0 < b["p_model"] < 1 and 0 < b["p"] < 1:
            off[(b["player"], b["stat"])] = lg(b["p"]) - lg(b["p_model"])
    out = {}
    for p in cfg["players"]:
        d = s["players"].get(p["name"])
        if not d or p["min"] < LADDER_MIN or d["p_play"] < PARLAY_P_PLAY:
            continue
        on = d["draws"]["min"] > 0
        for st in LADDER_STATS:
            x = d["draws"].get(st)
            if x is None:
                continue
            x, o, rungs = np.asarray(x)[on], off.get((p["name"], st), 0.0), []
            for k in range(1, int(x.max()) + 1):
                pm = float((x >= k).mean())
                if not 0 < pm < 1:
                    continue
                q = float(1 / (1 + np.exp(-(lg(pm) + o))))
                if q < LADDER_P[0]:
                    break
                if q > LADDER_P[1]:
                    continue
                rung = [k, round(q, 3), round((1 + VALUE_EV) / q, 2)]
                ab = alt.get((p["name"], st, k - 0.5))
                if ab:
                    rung += [ab["dec"], ab["ev"]]
                rungs.append(rung)
            if rungs:
                out.setdefault(p["name"], {"team": d["team"]})[st] = rungs
    return out


def leg_hits(b, g, s):
    """(acierta, válida) por simulación. Push cuenta como acierto (no hace perder); una prop solo es
    válida en las simulaciones en que el jugador juega, igual que la prob. de la apuesta suelta."""
    h = g["home"]
    m, tot = s["sh"] - s["sa"], s["sh"] + s["sa"]
    ok = np.ones(len(m), bool)
    if b["kind"] == "ml":
        return (m > 0) == (b["team"] == h), ok
    if b["kind"] == "spread":
        return (m if b["team"] == h else -m) + b["line"] >= 0, ok
    if b["kind"] == "total":
        return (tot >= b["line"] if b["label"].startswith("Over") else tot <= b["line"]), ok
    d = s["players"][b["player"]]["draws"]
    x = d[b["stat"]]
    return (x >= b["line"]) if is_over(b) else (x <= b["line"]), d["min"] > 0


def leg_group(b):  # patas que no se combinan entre sí: ganador/hándicap, total, y cada jugador
    return "side" if b["kind"] in ("ml", "spread") else "total" if b["kind"] == "total" else b["player"]


def parlay(legs, p, n_ind=None):
    dec = float(np.prod([l["dec"] for l in legs]))
    ind = float(np.prod([l["p"] for l in legs])) if n_ind is None else n_ind
    return dict(legs=legs, n=len(legs), p=round(p, 3), p_indep=round(ind, 3), corr=round(p / ind, 2) if ind else None,
                dec=round(dec, 2), fair=round(1 / p, 2) if p else None, ev=round(p * dec - 1, 3))


def best_parlays(cands, joint, distinct, exclusive=False, sizes=(2, 3, 4)):
    """Para 2, 3 y 4 patas: la combinación con mayor prob. conjunta, con cuota >= PARLAY_MIN_DEC y EV > 0.
    exclusive (1.5): cada parlay usa patas que no están en los anteriores, así una pata fallada no tumba a todos."""
    from itertools import combinations
    out, used = [], set()
    for k in sizes:
        best = None
        for c in combinations([i for i in range(len(cands)) if i not in used], k):
            if not distinct([cands[i] for i in c]):
                continue
            dec = float(np.prod([cands[i]["dec"] for i in c]))
            if dec < PARLAY_MIN_DEC:
                continue
            p = joint(c)
            if p * dec - 1 <= 0:
                continue
            if best is None or (p, p * dec) > (best[0], best[0] * best[1]):
                best = (p, dec, c)
        if best:
            out.append(best)
            if exclusive:
                used |= set(best[2])
    return out


def sgp(r, g, s):
    """Parlays del mismo partido. Devuelve (parlays, patas candidatas para los parlays entre partidos)."""
    flags = player_flags(g["date"], os.path.join(HERE, "datos", "games", f"{g['date']}_{g['away']}@{g['home']}.json"))
    pool = [b for b in r["bets"] + r.get("alt_bets", []) if (not b.get("alt") or b["dec"] >= ALT_LEG_MIN_DEC) and b["p"] >= PARLAY_LEG_P and b["ev"] >= 0 and b.get("p_mkt") is not None and
            b["kind"] == "prop" and b.get("stat") and s["players"][b["player"]]["p_play"] >= PARLAY_P_PLAY
            and (flags.get(b["player"]) or {}).get("t") not in NO_UNDER_FLAGS]  # 1.5: solo props, sin rookies
    pool = sorted(pool, key=lambda b: -b["p"])[:PARLAY_POOL]
    hits = [leg_hits(b, g, s) for b in pool]
    legs = [dict({k: b.get(k) for k in LEG_KEYS}, gid=r["id"], game=f"{g['away']} @ {g['home']}") for b in pool]
    distinct = lambda ls: len({leg_group(l) for l in ls}) == len(ls)

    def joint(c):
        # correlación de las simulaciones (conjunta / producto de las marginales del modelo) aplicada a las
        # probabilidades publicadas (mezcladas con la casa, 1.5)
        win = np.logical_and.reduce([hits[i][0] for i in c])
        ok = np.logical_and.reduce([hits[i][1] for i in c])
        if not ok.any():
            return 0.0
        pj = float(win[ok].mean())
        marg = float(np.prod([hits[i][0][ok].mean() for i in c]))
        q = [legs[i]["p"] for i in c]
        return min(pj / marg * float(np.prod(q)), min(q)) if marg else 0.0
    res = best_parlays(legs, joint, distinct, exclusive=True)
    return [dict(parlay([legs[i] for i in c], p), type="sgp") for p, _, c in res], legs


def cross_parlays(legs_by_game):
    """Parlays entre partidos con las 2 patas más probables y con valor (EV >= VALUE_EV) de cada partido."""
    cands = []
    for legs in legs_by_game:
        cands += sorted([l for l in legs if l["ev"] >= VALUE_EV and l["kind"] == "prop"], key=lambda l: -l["p"])[:2]
    distinct = lambda ls: len({l["gid"] for l in ls}) == len(ls)
    joint = lambda c: float(np.prod([cands[i]["p"] for i in c]))
    return [dict(parlay([cands[i] for i in c], p), type="cross")
            for p, _, c in best_parlays(cands, joint, distinct, exclusive=True, sizes=(2,))]  # 1.5: solo de 2 patas


# Parlay soñador (pedido de Nicolas, 9-nov): una combinada larga por jornada con cuota total entre DREAM_MIN y
# DREAM_MAX, armada con las patas más probables del modelo. Entre partidos las patas son independientes; dentro de un
# mismo partido van como mucho DREAM_PER_GAME patas y solo si no se estorban (correlación contada en la muestra de
# simulaciones docs/data/sims/<id>.bin >= DREAM_MIN_CORR). Se elige la combinación con la mayor prob. conjunta.
# Unidades: 1 por jornada; si una pata se anula (jugador que no juega) cuenta la cuota de las demás, como en la casa.
DREAM_MIN, DREAM_MAX = 50.0, 200.0
DREAM_LEG_P = 0.55       # prob. mínima de cada pata (mezclada con la casa)
DREAM_POOL = 10          # patas candidatas por partido (las más probables)
DREAM_PER_GAME = 2
DREAM_MAX_LEGS = 10
DREAM_MAX_UNDER = 0.5    # como mucho la mitad de las patas al Under (pedido de Nicolas, 9-nov: que no salga todo Under)
DREAM_LEG_EV = -0.03     # 1.5.1: EV mínimo de cada pata a cuota colombiana (con el margen de Betano casi ninguna
                         # pata llega a EV >= 0, y el soñador es una combinada de probabilidad, no de valor)
DREAM_CO_FROM = "2026-11-11"  # el soñador del 11-nov (aún sin jugar) se rehizo a cuota colombiana (pedido de Nicolas)
DREAM_MIN_CORR = 0.97    # pares del mismo partido: conjunta / producto >= esto (no se estorban)
DREAM_STATS = {"pra": ("pts", "reb", "ast"), "pr": ("pts", "reb"), "pa": ("pts", "ast"), "ra": ("reb", "ast"),
               "stocks": ("stl", "blk")}


def read_sample(gid):
    """docs/data/sims/<id>.bin → {columna: array} (ver write_sample)."""
    if not ensure_sample(gid):
        return None
    raw = open(sample_path(gid), "rb").read()
    hl = int.from_bytes(raw[:4], "little")
    head = json.loads(raw[4:4 + hl])
    n, body = head["n"], np.frombuffer(raw[4 + hl:], np.uint8)
    return {c: body[i * n:(i + 1) * n].astype(float) for i, c in enumerate(head["cols"])}


def sample_hits(b, smp):
    """(acierta, juega) de una prop en la muestra, o None si la muestra no trae esa estadística."""
    on = smp.get(f"{b['player']}|on")
    if on is None:
        return None
    parts = DREAM_STATS.get(b["stat"], (b["stat"],))
    if any(f"{b['player']}|{p}" not in smp for p in parts):
        return None
    x = sum(smp[f"{b['player']}|{p}"] for p in parts)
    return ((x >= b["line"]) if is_over(b) else (x <= b["line"])), on > 0


# Escalones si con las reglas normales ninguna combinación llega a cuota 50 (15-nov: el 14 y el 15 salieron vacíos,
# jornada corta con pocas Overs ≥ 55% y mañana solo con props de puntos/rebotes). Se prueban en orden y la jornada
# queda marcada con `relaxed` para que la web lo diga. Backtest 9-15 nov: con el 1.er escalón sale el 14-nov.
DREAM_RELAX = [dict(leg_p=0.52), dict(max_under=0.6), dict(leg_p=0.52, max_under=0.6)]  # 0.52 = DREAM_SWAP_MIN_P


DREAM_TRIAL = True  # 17-nov (Nicolas eligió "las dos, 2 semanas de prueba"): la normal sin respaldo escalonado y la
                    # escalonada aparte, en index.json `dream_ladder`, cada una con su récord


def dream_parlay(rs, ladder_fallback=not DREAM_TRIAL):
    """rs = partidos publicados (sin jugar) de una jornada. Devuelve el parlay soñador o None (con las reglas
    normales; si no sale, el escalonado de ladder_dream y luego los escalones de DREAM_RELAX)."""
    pl = _dream_parlay(rs)
    if pl:
        return pl
    pl = ladder_dream(rs) if ladder_fallback else None  # 1.er respaldo: Bet Builders X+ (pedido de Nicolas, 15-nov)
    if pl:
        return pl
    for i, kw in enumerate(DREAM_RELAX, 1):
        pl = _dream_parlay(rs, **kw)
        if pl:
            pl["relaxed"] = dict(kw, step=i)
            return pl
    return None


def _dream_parlay(rs, leg_p=None, max_under=None):
    from itertools import combinations
    import math
    leg_p = DREAM_LEG_P if leg_p is None else leg_p
    max_under = DREAM_MAX_UNDER if max_under is None else max_under
    opts = []  # por partido: [(log p, log cuota, patas)]
    wide = {}  # por partido: (patas candidatas, muestra de simulaciones), para los reemplazos
    for r in rs:
        g = r["game"]
        if g["date"] >= DREAM_CO_FROM:  # jornadas publicadas antes de 1.5.1: el soñador ya va a cuota colombiana
            old = [b for b in r["bets"] + r.get("alt_bets", []) if "dec_ref" not in b]
            for b in localize_odds(old):
                if "dec_ref" in b:
                    b["ev"] = round(b["p"] * b["dec"] - 1, 3)
        pp = {p["name"]: p.get("p_play", 1) for p in r["summary"]["players"]}
        pool = [b for b in r["bets"] + r.get("alt_bets", []) if (not b.get("alt") or b["dec"] >= ALT_LEG_MIN_DEC) and b["kind"] == "prop" and b.get("stat") and b.get("p_mkt") is not None
                and b["p"] >= DREAM_SWAP_MIN_P and b["ev"] >= (DREAM_LEG_EV if g["date"] >= DREAM_CO_FROM else 0) and pp.get(b["player"], 0) >= PARLAY_P_PLAY
                and (b.get("flag") or {}).get("t") not in NO_UNDER_FLAGS]
        pool = sorted(pool, key=lambda b: -b["p"])
        if not pool:
            continue
        mk = lambda b: dict({k: b.get(k) for k in LEG_KEYS}, gid=r["id"], game=f"{g['away']} @ {g['home']}",
                            **({"flag": b["flag"]} if b.get("flag") else {}))
        smp = read_sample(r["id"])
        wide[r["id"]] = ([mk(b) for b in pool[:DREAM_SWAP_POOL]], smp)  # candidatas a reemplazo
        legs = [mk(b) for b in pool if b["p"] >= leg_p][:DREAM_POOL]
        if not legs:
            continue
        o = [(math.log(l["p"]), math.log(l["dec"]), (l,)) for l in legs]
        if smp and DREAM_PER_GAME >= 2:
            hits = [sample_hits(l, smp) for l in legs]
            for i, j in combinations(range(len(legs)), 2):
                if legs[i]["player"] == legs[j]["player"] or not hits[i] or not hits[j]:
                    continue
                ok = hits[i][1] & hits[j][1]
                if ok.sum() < 100:
                    continue
                pa, pb = hits[i][0][ok].mean(), hits[j][0][ok].mean()
                c = (hits[i][0] & hits[j][0])[ok].mean() / (pa * pb) if pa * pb else 0
                if c < DREAM_MIN_CORR:
                    continue
                p = min(c * legs[i]["p"] * legs[j]["p"], legs[i]["p"], legs[j]["p"])
                o.append((math.log(p), math.log(legs[i]["dec"] * legs[j]["dec"]),
                          (dict(legs[i], corr=round(c, 2)), dict(legs[j], corr=round(c, 2)))))
        opts.append(o)
    # programación dinámica: estado (n.º de patas, cuota en pasos de 1% en log) → mejor (log p, patas)
    top = math.log(DREAM_MAX)
    best = {(0, 0, 0): (0.0, ())}  # (patas, Unders, cuota) → mejor (log p, patas)
    for o in opts:
        nxt = dict(best)
        for (n, u, d), (lp, ls) in best.items():
            for olp, old, ol in o:
                n2, u2 = n + len(ol), u + sum(l.get("side") == "under" for l in ol)
                ld = d / 100 + old
                if n2 > DREAM_MAX_LEGS or ld > top + 1e-9:
                    continue
                k = (n2, u2, round(ld * 100))
                if k not in nxt or nxt[k][0] < lp + olp:
                    nxt[k] = (lp + olp, ls + ol)
        best = nxt
    ok = [(lp, ls) for (n, u, d), (lp, ls) in best.items() if ls and u <= max_under * n
          and DREAM_MIN <= float(np.prod([l["dec"] for l in ls])) <= DREAM_MAX]
    if not ok:
        return None
    lp, legs = max(ok, key=lambda x: x[0])
    legs = sorted(legs, key=lambda l: (l["gid"], -l["p"]))
    pl = parlay(list(legs), math.exp(lp))
    pl["type"] = "dream"
    pl["games"] = len({l["gid"] for l in legs})
    pl["max_under"] = max_under
    dream_swaps(pl, wide, max_under)
    return pl


# Soñador escalonado (pedido de Nicolas, 15-nov, con su combinada de Betano de ejemplo): si con las reglas normales no
# llega a cuota 50, se arma como él lo hace a mano: en cada partido un Bet Builder de hasta 2 patas "X+" (líneas más
# bajas que la principal, siempre al Over), en 4-6 partidos. Las patas salen de la muestra de simulaciones
# (docs/data/sims/<id>.bin) y solo de jugadores/estadísticas con línea principal de la casa, que sirve de ancla:
# prob. = escalera del modelo movida en logit como la mezcla movió la línea principal (igual que `ladders`); cuota
# ESTIMADA = la de la casa en ese umbral (escalera movida hasta la prob. sin margen de la casa) con el margen de una
# casa colombiana (CO_OVERROUND). Dos patas del mismo partido: correlación >= DREAM_MIN_CORR, y a la cuota del par se
# le quita la correlación positiva (el Bet Builder la cobra). Se elige la combinación con la mayor prob. conjunta.
LAD_Q = (0.60, 0.90)      # prob. de cada pata
LAD_MIN_DEC = 1.25        # cuota estimada mínima por pata
LAD_LEG_EV = -0.06        # EV mínimo de cada pata a la cuota estimada (con el margen de la casa casi nada pasa de 0)
LAD_POOL = 12             # patas candidatas por partido
LAD_MAX_LEGS = 12
LAD_STATS = ("pts", "reb", "ast", "fg3m", "pra", "pr", "pa", "ra")


def ladder_legs(r, smp, stats=None):
    """Patas "X+" de un partido con cuota estimada de casa colombiana (ver arriba)."""
    import math
    lg = lambda p: math.log(p / (1 - p))
    sg = lambda x: 1 / (1 + math.exp(-x))
    g = r["game"]
    pp = {p["name"]: p.get("p_play", 1) for p in r["summary"]["players"]}
    anchor = {}
    for b in r["bets"]:
        if b["kind"] == "prop" and b.get("side") == "over" and not b.get("alt") and b.get("p_mkt") is not None \
                and 0 < b.get("p_model", 0) < 1 and 0 < b["p"] < 1 and 0 < b["p_mkt"] < 1:
            anchor[(b["player"], b["stat"])] = (lg(b["p"]) - lg(b["p_model"]), lg(b["p_mkt"]) - lg(b["p_model"]), b["team"])
    out = []
    for (pl, st), (sb, sm, team) in anchor.items():
        if st not in (stats or LAD_STATS) or pp.get(pl, 0) < PARLAY_P_PLAY:
            continue
        on = smp.get(f"{pl}|on")
        parts = DREAM_STATS.get(st, (st,))
        if on is None or any(f"{pl}|{p}" not in smp for p in parts):
            continue
        ok = on > 0
        x = sum(smp[f"{pl}|{p}"] for p in parts)[ok]
        if len(x) < 300:
            continue
        rungs = []
        for k in range(1, int(x.max()) + 1):
            pm = float((x >= k).mean())
            if not 0.02 < pm < 0.98:
                continue
            q, qm = sg(lg(pm) + sb), sg(lg(pm) + sm)
            dec = 1 / min(qm * CO_OVERROUND, 0.995)
            if not LAD_Q[0] <= q <= LAD_Q[1] or dec < LAD_MIN_DEC or q * dec - 1 < LAD_LEG_EV:
                continue
            lab = f"{pl} {k}+ {STAT_LABEL.get(st, st)}"
            rungs.append(dict(kind="prop", label=lab, player=pl, team=team, line=k - 0.5, stat=st, side="over",
                              p=round(q, 3), dec=round(dec, 2), ev=round(q * dec - 1, 3), alt=True, est=True,
                              gid=r["id"], game=f"{g['away']} @ {g['home']}"))
        out += rungs
    return out

def ladder_dream(rs):
    """Soñador escalonado: hasta 2 patas X+ por partido (como un Bet Builder) hasta cuota DREAM_MIN–DREAM_MAX."""
    import math
    from itertools import combinations
    opts, wide = [], {}  # wide: por partido (candidatas a reemplazo, muestra), como en _dream_parlay
    for r in rs:
        smp = read_sample(r["id"])
        if not smp:
            continue
        legs = sorted(ladder_legs(r, smp), key=lambda l: -(l["p"] * l["dec"]))
        best_ps = {}  # reemplazos: el umbral de mejor EV de cada jugador y estadística
        for l in legs:
            best_ps.setdefault((l["player"], l["stat"]), l)
        wide[r["id"]] = (list(best_ps.values())[:DREAM_SWAP_POOL], smp)
        # una por jugador-estadística de cada banda, las de mejor EV
        seen, pool = set(), []
        for l in legs:
            k = (l["player"], l["stat"], round(l["p"], 1))
            if k in seen: continue
            seen.add(k); pool.append(l)
        pool = pool[:LAD_POOL]
        if not pool: continue
        hits = [sample_hits(l, smp) for l in pool]
        o = [(math.log(l["p"]), math.log(l["dec"]), (l,)) for l in pool]
        for i, j in combinations(range(len(pool)), 2):
            a, b = pool[i], pool[j]
            if a["player"] == b["player"] or not hits[i] or not hits[j]:
                continue
            ok = hits[i][1] & hits[j][1]
            if ok.sum() < 100: continue
            pa, pb = hits[i][0][ok].mean(), hits[j][0][ok].mean()
            c = (hits[i][0] & hits[j][0])[ok].mean() / (pa * pb) if pa * pb else 0
            if c < DREAM_MIN_CORR: continue
            p = min(c * a["p"] * b["p"], a["p"], b["p"])
            d = a["dec"] * b["dec"] / max(c, 1.0)  # el Bet Builder cobra la correlación positiva
            o.append((math.log(p), math.log(d), (dict(a, corr=round(c, 2)), dict(b, corr=round(c, 2)))))
        opts.append(o)
    top = math.log(DREAM_MAX)
    best = {(0, 0): (0.0, (), 0.0)}
    for o in opts:
        nxt = dict(best)
        for (n, d), (lp, ls, ld0) in best.items():
            for olp, old, ol in o:
                n2, ld = n + len(ol), ld0 + old
                if n2 > LAD_MAX_LEGS or ld > top + 1e-9: continue
                k = (n2, round(ld * 100))
                if k not in nxt or nxt[k][0] < lp + olp:
                    nxt[k] = (lp + olp, ls + ol, ld)
        best = nxt
    ok = [(lp, ls, ld) for (n, d), (lp, ls, ld) in best.items() if ls and math.log(DREAM_MIN) <= ld]
    if not ok: return None
    lp, legs, ld = max(ok, key=lambda x: x[0])
    legs = sorted(legs, key=lambda l: (l["gid"], -l["p"]))
    pl = parlay(list(legs), math.exp(lp))
    pl["dec"] = round(math.exp(ld), 2); pl["ev"] = round(math.exp(lp) * pl["dec"] - 1, 3)
    pl.update(type="dream", style="ladder", games=len({l["gid"] for l in legs}), max_under=1.0)
    dream_swaps(pl, wide, 1.0)  # "No está en mi casa" (pedido de Nicolas, 15-nov): otras X+ con las mismas reglas
    return pl



# Soñadora mixta (1-dic, Nicolas tras 2 semanas de prueba: normal 0-10 y escalonada 0-10, con patas que sí cumplían
# 63% y 67%): una sola soñadora con cuota ~30 (menos patas) que mezcla Over/Under de la línea principal (cuota real de
# la casa) y X+ escalonadas (cuota estimada), de cualquier estadística, y elige la combinación con la mayor prob.
# conjunta. Dentro de un partido hasta 2 patas (Bet Builder) solo si no se estorban en las simulaciones; a la cuota del
# par se le quita la correlación positiva, como cobra la casa. Como mucho la mitad de las patas al Under (9-nov).
DREAM_MIX = True
MIX_FROM = "2026-12-02"  # primera jornada con la mixta (la del 1-dic ya tenía publicadas las dos de la prueba)
MIX_MIN, MIX_MAX = 27.0, 35.0
MIX_MAX_LEGS = 8
MIX_POOL = 14
LAD_STATS_MIX = LAD_STATS + ("stl", "blk", "tov", "stocks")


def mixed_dream(rs, max_under=DREAM_MAX_UNDER, rng=None):
    import math
    from itertools import combinations
    lo, hi = rng or (MIX_MIN, MIX_MAX)
    opts, wide = [], {}
    for r in rs:
        g = r["game"]
        smp = read_sample(r["id"])
        old = [b for b in r["bets"] + r.get("alt_bets", []) if "dec_ref" not in b]
        for b in localize_odds(old):
            if "dec_ref" in b:
                b["ev"] = round(b["p"] * b["dec"] - 1, 3)
        pp = {p["name"]: p.get("p_play", 1) for p in r["summary"]["players"]}
        mk = lambda b: dict({k: b.get(k) for k in LEG_KEYS}, gid=r["id"], game=f"{g['away']} @ {g['home']}",
                            **({"flag": b["flag"]} if b.get("flag") else {}))
        main = [mk(b) for b in r["bets"] + r.get("alt_bets", [])
                if (not b.get("alt") or b["dec"] >= ALT_LEG_MIN_DEC) and b["kind"] == "prop" and b.get("stat")
                and b.get("p_mkt") is not None and b["p"] >= DREAM_LEG_P and b["ev"] >= DREAM_LEG_EV
                and pp.get(b["player"], 0) >= PARLAY_P_PLAY and (b.get("flag") or {}).get("t") not in NO_UNDER_FLAGS]
        lad = ladder_legs(r, smp, LAD_STATS_MIX) if smp else []
        # una pata por jugador, estadística, lado y banda de prob.: la de más p × cuota
        best = {}
        for l in main + lad:
            k = (l["player"], l["stat"], l.get("side"), round(l["p"], 1))
            if k not in best or l["p"] * l["dec"] > best[k]["p"] * best[k]["dec"]:
                best[k] = l
        pool = sorted(best.values(), key=lambda l: -l["p"])
        if not pool:
            continue
        wide[r["id"]] = (pool[:DREAM_SWAP_POOL], smp)
        pool = pool[:MIX_POOL]
        o = [(math.log(l["p"]), math.log(l["dec"]), (l,)) for l in pool]
        if smp:
            hits = [sample_hits(l, smp) for l in pool]
            for i, j in combinations(range(len(pool)), 2):
                a, b = pool[i], pool[j]
                if a["player"] == b["player"] or not hits[i] or not hits[j]:
                    continue
                ok = hits[i][1] & hits[j][1]
                if ok.sum() < 100:
                    continue
                pa, pb = hits[i][0][ok].mean(), hits[j][0][ok].mean()
                c = (hits[i][0] & hits[j][0])[ok].mean() / (pa * pb) if pa * pb else 0
                if c < DREAM_MIN_CORR:
                    continue
                p = min(c * a["p"] * b["p"], a["p"], b["p"])
                d = a["dec"] * b["dec"] / max(c, 1.0)
                o.append((math.log(p), math.log(d), (dict(a, corr=round(c, 2)), dict(b, corr=round(c, 2)))))
        opts.append(o)
    top = math.log(hi)
    best = {(0, 0, 0): (0.0, (), 0.0)}
    for o in opts:
        nxt = dict(best)
        for (n, u, d), (lp, ls, ld0) in best.items():
            for olp, old, ol in o:
                n2, ld = n + len(ol), ld0 + old
                u2 = u + sum(l.get("side") == "under" for l in ol)
                if n2 > MIX_MAX_LEGS or ld > top + 1e-9:
                    continue
                k = (n2, u2, round(ld * 50))
                if k not in nxt or nxt[k][0] < lp + olp:
                    nxt[k] = (lp + olp, ls + ol, ld)
        best = nxt
    ok = [(lp, ls, ld) for (n, u, d), (lp, ls, ld) in best.items()
          if ls and u <= max_under * n and math.log(lo) <= ld]
    if not ok:
        return None
    lp, legs, ld = max(ok, key=lambda x: x[0])
    legs = sorted(legs, key=lambda l: (l["gid"], -l["p"]))
    pl = parlay(list(legs), math.exp(lp))
    pl["dec"] = round(math.exp(ld), 2)
    pl["ev"] = round(math.exp(lp) * pl["dec"] - 1, 3)
    pl.update(type="dream", style="mix", games=len({l["gid"] for l in legs}), max_under=max_under)
    dream_swaps(pl, wide, max_under, rng=(lo, hi), swap_dec=(lo * 0.8, hi * 1.5))
    return pl


# Techo alto (pedido de Nicolas, 29-nov, con sus Bet Builders de Betano de ejemplo: Bam 10+ reb, Diabaté 13+ reb,
# Giddey 10+ reb...): líneas X+ bastante por encima de la principal de la casa que, por el contexto del partido (bajas,
# minutos, rival, ritmo), el modelo ve alcanzables. Solo lee la muestra de simulaciones (docs/data/sims/<id>.bin), así
# que no cambia ningún pick. Umbral mínimo = línea principal + CEIL_STEP. La prob. es la escalera del modelo movida en
# logit como la mezcla con la casa movió la línea principal (igual que `ladders`) y encogida con CEIL_SHRINK: en el
# backtest del 22 al 28-nov (45 partidos) la cola alta del modelo salía inflada (decía 29% y pasaba 20%; en puntos
# 29% → 16%), pero ordenaba bien: con la misma frecuencia en Últ.10, las que el modelo veía altas pasaban 4 veces más.
# Las 5 mejores de cada día con las reglas finales (triples +2, CEIL_SHRINK) acertaron 12 de 30 (las 8: 15 de 46). Cuota ≈ = la de la casa estimada con su línea
# principal y el margen de una casa colombiana; cuota mínima = la que hace falta para que tenga valor.
# 15-dic (pedido de Nicolas tras los 6 tapones de Kessler y los 4 robos de Thybulle del 14-dic): también robos, tapones
# y reb+ast. Backtest de colas 1-nov a 14-dic (289 partidos, primer escalón = línea + 1 en robos/tapones, + 2 en R+A):
# desde 3+ (CEIL_MIN_K; 2+ robos no es un techo) los tapones salen calibrados (dice 0.25 → pasa 0.24, n=51) y los robos
# algo inflados (0.22 → 0.16, n=132); R+A bien hasta 0.35 y inflado arriba (0.43 → 0.29), como los rebotes.
# No hay cuotas X+ reales de estas tres (CEIL_NOQUOTE): la web muestra solo la cuota mínima y no entran a la soñadora.
CEIL_STATS = ("pts", "reb", "ast", "fg3m", "stl", "blk", "ra")
CEIL_STEP = {"pts": 4, "reb": 2, "ast": 2, "fg3m": 2, "stl": 1, "blk": 1, "ra": 2}
CEIL_SHRINK = {"pts": 0.55, "reb": 0.75, "ast": 0.65, "fg3m": 0.8, "stl": 0.75, "blk": 0.95, "ra": 0.8}  # real / dicho
CEIL_MIN_K = {"stl": 3, "blk": 3}
CEIL_MIN_LINE = {"ra": 12}  # R+A solo de quien tiene línea de 12.5 o más: abajo salían muchos de rotación con 8+ o 9+
CEIL_NOQUOTE = ("stl", "blk", "ra")
# 30-nov: cuotas X+ reales de Betano (74 escalones, 5 partidos) / nuestra cuota ≈: la estimada salía muy generosa.
# Solo ajusta la cuota mostrada (y el EV), no la probabilidad del modelo.
CEIL_DEC_ADJ = {"pts": 0.73, "reb": 0.88, "ast": 0.93, "fg3m": 1.0, "stl": 1.0, "blk": 1.0, "ra": 0.88}
CEIL_P = (0.18, 0.5)   # prob. corregida de cada escalón que se muestra
CEIL_MIN = 20          # minutos proyectados mínimos
CEIL_RUNGS = 3         # escalones por jugador y estadística
CEIL_TOP = 8           # "Techo alto del día" en la portada (1 por jugador, los más probables)
CEIL_OPP_OUT = {"reb": 7.0, "ast": 5.0}  # aviso "el rival juega sin X" si X promedia esto o más en la temporada
CEIL_NOLINE = ("reb",)  # estadísticas que entran aunque la casa no tenga línea (30-nov)
CEIL_SHADOW = ("pts", "ast", "fg3m")  # 1-dic (Nicolas: "hay que verlas todas"): techo sin línea de estas estadísticas se
                                      # guarda en r["ceil_shadow"] y se liquida, pero NO se muestra; medir ~15-dic
CEIL_TOP_STAT = 3      # como mucho 3 de la misma estadística, para que no salgan solo triples
CEIL_TOP_STAT_NEW = 2  # 15-dic: robos, tapones y R+A, como mucho 2 cada una
CEIL_TOP_NEW = 3       # y entre las tres, como mucho 3 de las 8 del día


def ceilings(r, smp, p_rng=CEIL_P, n_rungs=CEIL_RUNGS, mins=None, noline=None):
    """Escalones de techo alto de un partido (ver arriba), por jugador y estadística, con los motivos."""
    import math
    from evaluate import norm
    if not smp:
        return []
    lg = lambda p: math.log(p / (1 - p))
    sg = lambda x: 1 / (1 + math.exp(-x))
    g = r["game"]
    pp = {p["name"]: p for p in r["summary"]["players"]}
    rot = {x["name"]: x for t in (r.get("rotation") or {}).values() for x in t}
    logs = player_logs(g["date"])
    absent = list(g.get("out") or []) + [p["name"] for p in r["summary"]["players"] if p.get("p_play", 1) < 0.6]
    main = {}
    for b in r["bets"]:
        if b["kind"] == "prop" and not b.get("alt") and b.get("stat") in CEIL_STATS and b.get("line") is not None:
            main.setdefault((b["player"], b["stat"]), b)
    # 30-nov (casos de Nicolas del 29-nov: 7 de 13 líneas no tenían línea de casa): rebotes de jugadores SIN línea de la
    # casa, con la línea justa del modelo (media .5) como referencia y sin mezcla con la casa. Backtest 22-28 nov: 24%
    # real vs 21% dicho (n=50). Puntos (8%) y asistencias (14%) sin línea salían mal: no entran.
    for P0 in r["summary"]["players"]:
        for st in (CEIL_NOLINE if noline is None else noline):
            d0 = P0.get(st) or {}
            if (P0["name"], st) not in main and d0.get("mean") is not None:
                main[(P0["name"], st)] = dict(kind="prop", player=P0["name"], stat=st, side="over", noline=True,
                                              line=math.floor(d0["mean"]) + 0.5, p=0.5, p_model=0.5, p_mkt=None)
    out = []
    for (pl, st), b in main.items():
        P = pp.get(pl)
        if not P or P.get("p_play", 1) < PARLAY_P_PLAY or P["min"] < CEIL_MIN or b["line"] < CEIL_MIN_LINE.get(st, 0):
            continue
        on = smp.get(f"{pl}|on")
        parts = DREAM_STATS.get(st, (st,))  # R+A = rebotes + asistencias de cada simulación
        if on is None or any(f"{pl}|{q}" not in smp for q in parts):
            continue
        x = sum(smp[f"{pl}|{q}"] for q in parts)[on > 0]
        if len(x) < 300:
            continue
        sb = sm = 0.0  # desplazamientos de la mezcla y de la casa, del lado Over
        pm, pk = b.get("p_model"), b.get("p_mkt")
        if pk is not None and pm is not None and 0 < pm < 1 and 0 < b["p"] < 1 and 0 < pk < 1:
            o = is_over(b)
            f = (lambda p: p) if o else (lambda p: 1 - p)
            sb, sm = lg(f(b["p"])) - lg(f(pm)), lg(f(pk)) - lg(f(pm))
        rungs = []
        for k in range(max(int(math.floor(b["line"])) + 1 + CEIL_STEP[st], CEIL_MIN_K.get(st, 0)), int(x.max()) + 1):
            raw = float((x >= k).mean())
            if not 0.01 < raw < 0.99:
                continue
            q = sg(lg(raw) + sb)
            p = q * CEIL_SHRINK[st]
            if p > p_rng[1]:
                continue
            if p < p_rng[0]:
                break
            qm = sg(lg(raw) + sm) * CEIL_SHRINK[st]
            dec = max(1.01, CEIL_DEC_ADJ[st] / min(qm * CO_OVERROUND, 0.995))
            rungs.append(dict(k=k, p=round(p, 3), p_model=round(q, 3), dec=round(dec, 2), dec_min=round((1 + VALUE_EV) / p, 2),
                              ev=round(p * dec - 1, 3), **({"noq": True} if st in CEIL_NOQUOTE else {})))
            if len(rungs) >= n_rungs:
                break
        if not rungs:
            continue
        team = P["team"]
        rival = g["home"] if team == g["away"] else g["away"]
        hist = sorted(logs.get(norm(pl), {}).values(), key=lambda h: h["date"], reverse=True)
        l10 = [h["line"][st] for h in hist if st in h["line"]][:HR_N]
        h2h = [h["line"][st] for h in hist if st in h["line"] and rival in h["pair"] and (h["team"] or team) != rival][:5]
        R = rot.get(pl, {})
        oo = []  # 29-nov: el rival juega sin su reboteador / pasador (de los OUT y los muy dudosos)
        if st in CEIL_OPP_OUT:
            for nm in absent:
                rows_o = [h for h in logs.get(norm(nm), {}).values() if h["cur"] and st in h["line"]]
                tm = next((h["team"] for h in sorted(rows_o, key=lambda h: h["date"], reverse=True) if h["team"]), None)
                if tm == rival and len(rows_o) >= 3:
                    av = float(np.mean([h["line"][st] for h in rows_o]))
                    if av >= CEIL_OPP_OUT[st]:
                        oo.append([nm, round(av, 1)])
        out.append(dict(player=pl, team=team, opp_out=oo, noline=bool(b.get("noline")), pos=P.get("pos"), stat=st, line=b["line"], mean=round(float(x.mean()), 1),
                        min=(mins or {}).get(pl, P["min"]), mpg=R.get("mpg"), l10=l10, h2h=h2h, dvp=(b.get("hr") or {}).get("dvp"),
                        rungs=rungs))
    out.sort(key=lambda c: -c["rungs"][0]["p"])
    return out


# Techo "si el dudoso no juega" (pedido de Nicolas, 29-nov, tras revisar sus Bet Builders ganadores del 25-nov: Embiid
# y Kalkbrenner venían en duda, no jugaron y Bam, LeBron, Diabaté y Giddey se fueron por encima): para cada jugador en
# duda con minutos importantes se repite la simulación sin él (misma semilla y n, como en "Si no juega…") y se sacan las
# líneas de techo de los demás, de su equipo y del rival, que suben respecto a la simulación publicada. No cambia picks.
CEIL_OUT_MIN = 15      # minutos proyectados mínimos del dudoso
CEIL_OUT_P = 0.85      # "dudoso" = prob. de jugar menor que esto (en duda / cuestionable)
CEIL_OUT_GAIN = 0.04   # subida mínima de la prob. corregida del escalón frente a la publicada
CEIL_OUT_N = 6         # líneas por dudoso
CEIL_OUT_ON = False    # 29-nov: apagado (hoy solo movía 1 línea); falta la parte web. Ver nba-techo-alto en memoria


def ceil_out(cfg, r):
    import copy
    from model import simulate
    g = r["game"]
    S = {p["name"]: p for p in r["summary"]["players"]}
    smp0 = read_sample(r["id"])
    if not smp0:
        return []
    base = {(c["player"], c["stat"], x["k"]): x["p"] for c in ceilings(r, smp0, (0.0, 1.0), 99) for x in c["rungs"]}
    out = []
    for p in cfg["players"]:
        sp = S.get(p["name"])
        if not sp or p.get("p_play", 1.0) >= CEIL_OUT_P or p.get("p_play", 1.0) <= 0 or sp["min"] < CEIL_OUT_MIN:
            continue
        c = copy.deepcopy(cfg)
        for q in c["players"]:
            if q["name"] == p["name"]:
                q["p_play"] = 0.0
        t = p["team"]
        bench = [x["pts"]["mean"] / x["min"] for x in r["summary"]["players"] if x["team"] == t and x["min"] > 0
                 and not next((q for q in cfg["players"] if q["name"] == x["name"]), {}).get("starter")]
        repl = float(np.median(bench)) if bench else 0.35
        lost = 0.3 * max(sp["pts"]["mean"] - repl * sp["min"], 0)  # = without.LOST_SHARE
        c["teams"][t]["adj"]["o"] = c["teams"][t]["adj"].get("o", 0) - lost * 100 / r["summary"]["pace"]
        sw = simulate(c, r["sims"], 7)
        smp = {}
        for nm, d in sw["players"].items():
            smp[f"{nm}|on"] = np.asarray(d["draws"]["min"]) > 0
            for st in CEIL_STATS:
                if st in d["draws"]:
                    smp[f"{nm}|{st}"] = np.asarray(d["draws"][st], float)
        mins = {nm: round(float(np.asarray(d["draws"]["min"])[np.asarray(d["draws"]["min"]) > 0].mean()), 1)
                for nm, d in sw["players"].items() if (np.asarray(d["draws"]["min"]) > 0).any()}
        rows = []
        for cc in ceilings(r, smp, mins=mins):
            if cc["player"] == p["name"]:
                continue
            up = [dict(x, base=base.get((cc["player"], cc["stat"], x["k"]), 0.0)) for x in cc["rungs"]]
            up = [x for x in up if x["p"] - x["base"] >= CEIL_OUT_GAIN]
            if up:
                rows.append(dict(cc, rungs=up, min_base=S.get(cc["player"], {}).get("min")))
        rows.sort(key=lambda c: -(c["rungs"][0]["p"] - c["rungs"][0]["base"]))
        if rows:
            out.append(dict(name=p["name"], team=t, pos=p.get("pos"), p_play=p.get("p_play"), min=sp["min"],
                            rows=rows[:CEIL_OUT_N]))
    return out


def ceil_settle(r, res):
    """Lo que hizo cada jugador del techo alto de un partido ya jugado."""
    from evaluate import actual_line
    for c in (r.get("ceil") or []) + (r.get("ceil_shadow") or []) + [x for o in r.get("ceil_out") or [] for x in o["rows"]]:
        al = actual_line(res["players"], c["player"])
        c["actual"] = al.get(c["stat"]) if al and al["min"] > 0 else None


def ceil_leg(r, c, rung):
    g = r["game"]
    return dict(kind="prop", label=f"{c['player']} {rung['k']}+ {STAT_LABEL.get(c['stat'], c['stat'])}", player=c["player"],
                team=c["team"], line=rung["k"] - 0.5, stat=c["stat"], side="over", p=rung["p"], dec=rung["dec"],
                ev=rung["ev"], alt=True, est=True, ceil=True, main=c["line"], mean=c["mean"], gid=r["id"],
                game=f"{g['away']} @ {g['home']}", **({"noq": True} if rung.get("noq") else {}))


def ceil_top(rs):
    """"Techo alto del día": el escalón más probable de cada jugador, los CEIL_TOP mejores de la jornada."""
    best = {}
    for r in rs:
        for c in r.get("ceil") or []:
            l = dict(ceil_leg(r, c, c["rungs"][0]), dec_min=c["rungs"][0]["dec_min"], l10=c["l10"], h2h=c["h2h"],
                     dvp=c["dvp"], min=c["min"], mpg=c["mpg"], opp_out=c.get("opp_out"), noline=c.get("noline"), tip_et=r["game"].get("tip_et"))
            if "actual" in c:
                l["actual"] = c.get("actual")
                l["result"] = None if c.get("actual") is None else "won" if c["actual"] >= rung_k(l) else "lost"
            if c["player"] not in best or best[c["player"]]["p"] < l["p"]:
                best[c["player"]] = l
    out, n = [], {}
    for l in sorted(best.values(), key=lambda l: -l["p"]):
        new = l["stat"] in CEIL_NOQUOTE
        if n.get(l["stat"], 0) < (CEIL_TOP_STAT_NEW if new else CEIL_TOP_STAT) and not (new and n.get("_new", 0) >= CEIL_TOP_NEW):
            n[l["stat"]] = n.get(l["stat"], 0) + 1
            n["_new"] = n.get("_new", 0) + new
            out.append(l)
    return out[:CEIL_TOP]


# Cruces favorables → techo (14-dic, pedido de Nicolas): el escalón más probable de cada jugador cuyo rival es de los 5
# que más conceden en esa estadística a su posición (mismo umbral que la sección "Cruces favorables" de la web). La web
# los pone bajo los cruces ("Pueden llevar a…") sin repetir lo que ya dice el "Techo alto del día". Solo presentación.
CEIL_CRUCE = 12
CEIL_CRUCE_STATS = ("pts", "reb", "ast", "fg3m", "stl")  # 15-dic: robos sí (top 5 de 3+: 21% → 24%), tapones no (n=12, 8%)


def ceil_cruce(rs):
    best = {}
    for r in rs:
        for c in r.get("ceil") or []:
            d = c.get("dvp") or {}
            if not d.get("rank") or d["rank"] <= d.get("n", 30) * 5 / 6 or c["stat"] not in CEIL_CRUCE_STATS:
                continue
            l = dict(ceil_leg(r, c, c["rungs"][0]), dec_min=c["rungs"][0]["dec_min"], dvp=d, noline=c.get("noline"),
                     tip_et=r["game"].get("tip_et"))
            if "actual" in c:
                l["actual"] = c.get("actual")
                l["result"] = None if c.get("actual") is None else "won" if c["actual"] >= rung_k(l) else "lost"
            k = (c["player"], c["stat"])
            if k not in best or best[k]["p"] < l["p"]:
                best[k] = l
    return sorted(best.values(), key=lambda l: -l["p"])[:CEIL_CRUCE]


def rung_k(l):
    return int(l["line"] + 0.5)


# Soñadora de techo (pedido de Nicolas, 29-nov: "no mezcles tantas líneas, como son de valores tan altos"): 2 patas de
# techo alto (3 solo si la tercera es casi segura dentro de lo que es un techo, CEIL_THIRD_P), la combinación con mayor
# prob. conjunta y cuota estimada dentro de CEIL_DREAM_DEC. Mismas reglas que las otras soñadoras: sin repetir
# jugador, del mismo partido como mucho 2 y solo si no se estorban en las simulaciones (corr. >= DREAM_MIN_CORR); al
# par del mismo partido se le quita la correlación positiva de la cuota (el Bet Builder la cobra).
CEIL_DREAM_DEC = (6.0, 40.0)
CEIL_THIRD_P = 0.45
CEIL_LEG_P = 0.25


def ceil_dream(rs):
    import math
    from itertools import combinations
    cands, smps, wide = [], {}, {}
    for r in rs:
        smp = read_sample(r["id"])
        if not smp:
            continue
        smps[r["id"]] = smp
        legs = [ceil_leg(r, c, c["rungs"][0]) for c in r.get("ceil") or [] if c["stat"] not in CEIL_NOQUOTE]
        wide[r["id"]] = (sorted(legs, key=lambda l: -l["p"])[:DREAM_SWAP_POOL], smp)
        cands += [l for l in legs if l["p"] >= CEIL_LEG_P]
    hits = {}

    def corr(a, b):
        for l in (a, b):
            k = (l["gid"], leg_key(l))
            if k not in hits:
                hits[k] = sample_hits(l, smps[l["gid"]])
        ha, hb = hits[(a["gid"], leg_key(a))], hits[(b["gid"], leg_key(b))]
        if not ha or not hb:
            return None
        ok = ha[1] & hb[1]
        if ok.sum() < 100:
            return None
        pa, pb = ha[0][ok].mean(), hb[0][ok].mean()
        return float((ha[0] & hb[0])[ok].mean() / (pa * pb)) if pa * pb else None

    def total(legs):
        by = {}
        for l in legs:
            by.setdefault(l["gid"], []).append(l)
        p = d = 1.0
        for gl in by.values():
            if len(gl) > 2:
                return None
            if len(gl) == 2:
                c = corr(*gl)
                if c is None or c < DREAM_MIN_CORR:
                    return None
                p *= min(c * gl[0]["p"] * gl[1]["p"], gl[0]["p"], gl[1]["p"])
                d *= gl[0]["dec"] * gl[1]["dec"] / max(c, 1.0)
                for l in gl:
                    l["corr"] = round(c, 2)
            else:
                p *= gl[0]["p"]
                d *= gl[0]["dec"]
        return p, d

    best = None
    for a, b in combinations(cands, 2):
        if a["player"] == b["player"]:
            continue
        t = total([a, b])
        if t and CEIL_DREAM_DEC[0] <= t[1] <= CEIL_DREAM_DEC[1] and (best is None or t[0] > best[0]):
            best = (t[0], t[1], [dict(a), dict(b)])
    if not best:
        return None
    p, d, legs = best
    third = None
    for c in cands:
        if c["p"] < CEIL_THIRD_P or c["player"] in {l["player"] for l in legs}:
            continue
        t = total(legs + [c])
        if t and t[1] <= CEIL_DREAM_DEC[1] and (third is None or t[0] > third[0]):
            third = (t[0], t[1], dict(c))
    if third:
        p, d, legs = third[0], third[1], legs + [third[2]]
    pl = parlay(sorted(legs, key=lambda l: (l["gid"], -l["p"])), p)
    pl["dec"] = round(d, 2)
    pl["ev"] = round(p * d - 1, 3)
    pl.update(type="dream", style="ceil", games=len({l["gid"] for l in legs}), max_under=1.0)
    dream_swaps(pl, wide, 1.0, leg_p=CEIL_LEG_P, rng=CEIL_DREAM_DEC, swap_dec=(CEIL_DREAM_DEC[0] * 0.8, CEIL_DREAM_DEC[1] * 1.5))
    return pl


# Reemplazos (pedido de Nicolas, 11-nov): si la casa no ofrece una pata (p. ej. el jugador no sale en Betano), la web
# deja cambiarla por otra muy probable que cumpla las mismas reglas: p >= DREAM_LEG_P, EV >= 0, sin repetir jugador,
# máx. DREAM_PER_GAME patas por partido y, si comparte partido con otra pata, correlación >= DREAM_MIN_CORR en las
# simulaciones; máx. DREAM_MAX_UNDER de Unders y cuota total dentro de DREAM_MIN–DREAM_MAX. Cada pata lleva en
# `swaps` hasta DREAM_SWAPS candidatas (las más probables), y cada candidata en `pc` su correlación con las demás
# patas y candidatas de su partido, para que la web pueda combinar varios reemplazos y recalcular cuota y prob.
# Si con todas las reglas no salen 3, entran después (marcadas en `soft`) las que solo fallan en reglas blandas: prob.
# entre DREAM_SWAP_MIN_P y DREAM_LEG_P ("p") o cuota total fuera de 50–200 pero dentro de DREAM_SWAP_DEC ("dec").
# El tope de Unders, el de patas por partido, el jugador repetido y la correlación no se relajan nunca.
DREAM_SWAP_POOL = 25     # candidatas por partido que se miran
DREAM_SWAPS = 6          # candidatas guardadas por pata (la web muestra las 3 mejores que encajan)
DREAM_SWAP_MIN_P = 0.52
DREAM_SWAP_DEC = (40.0, 250.0)


def leg_key(l):
    return f"{l['player']}|{l['stat']}|{l['side']}|{l['line']}"


def dream_swaps(pl, wide, max_under=DREAM_MAX_UNDER, leg_p=DREAM_LEG_P, rng=(DREAM_MIN, DREAM_MAX), swap_dec=DREAM_SWAP_DEC):
    legs = pl["legs"]
    n = len(legs)
    keys = {leg_key(l) for l in legs}
    players = {l["player"] for l in legs}
    hits = {}

    def h(l):
        k = (l["gid"], leg_key(l))
        if k not in hits:
            smp = wide.get(l["gid"], (None, None))[1]
            hits[k] = sample_hits(l, smp) if smp else None
        return hits[k]

    def corr(a, b):
        ha, hb = h(a), h(b)
        if not ha or not hb:
            return None
        ok = ha[1] & hb[1]
        if ok.sum() < 100:
            return None
        pa, pb = ha[0][ok].mean(), hb[0][ok].mean()
        return round(float((ha[0] & hb[0])[ok].mean() / (pa * pb)), 2) if pa * pb else None
    dec = float(np.prod([l["dec"] for l in legs]))
    under = sum(l.get("side") == "under" for l in legs)
    chosen = {}  # candidatas elegidas por partido (para la tabla pc)
    for i, l in enumerate(legs):
        rest = [x for j, x in enumerate(legs) if j != i]
        out = []
        for gid, (cands, _) in wide.items():
            mates = [x for x in rest if x["gid"] == gid]
            if len(mates) >= DREAM_PER_GAME:
                continue
            for c in cands:
                if c["player"] in players or leg_key(c) in keys:
                    continue
                if under - (l.get("side") == "under") + (c.get("side") == "under") > max_under * n:
                    continue
                d = dec / l["dec"] * c["dec"]
                if not swap_dec[0] <= d <= swap_dec[1]:
                    continue
                soft = (["p"] if c["p"] < leg_p else []) + ([] if rng[0] <= d <= rng[1] else ["dec"])
                cc = None
                if mates:
                    cc = corr(c, mates[0])
                    if cc is None or cc < DREAM_MIN_CORR:
                        continue
                out.append((len(soft), -c["p"], dict(c, **({"soft": soft} if soft else {}))))
        out.sort(key=lambda x: x[:2])
        l["swaps"] = [c for *_, c in out[:DREAM_SWAPS]]
        for c in l["swaps"]:
            chosen.setdefault(c["gid"], {})[leg_key(c)] = c
    # correlación de cada candidata con las patas y demás candidatas de su partido (None = no se puede comprobar)
    for gid, cs in chosen.items():
        group = [x for x in legs if x["gid"] == gid] + list(cs.values())
        for c in cs.values():
            pc = {}
            for x in group:
                if x is c or x["player"] == c["player"]:
                    continue
                pc[leg_key(x)] = corr(c, x)
            for l in legs:
                for s in l["swaps"]:
                    if s["gid"] == gid and leg_key(s) == leg_key(c):
                        s["pc"] = pc
    for l in legs:
        l["key"] = leg_key(l)
        for s in l["swaps"]:
            s["key"] = leg_key(s)


def dream_units(pl):
    """Ganancia apostando 1 unidad: las patas anuladas no cuentan en la cuota."""
    if pl.get("result") == "won" and not any(l.get("result") == "push" for l in pl["legs"]):
        return round(pl["dec"] - 1, 2)  # escalonado: pl["dec"] ya descuenta la correlación de cada par
    if pl.get("result") == "won":
        return round(float(np.prod([l["dec"] for l in pl["legs"] if l.get("result") != "push"])) - 1, 2)
    return -1.0 if pl.get("result") == "lost" else 0.0 if pl.get("result") == "push" else None


def settle_parlay(pl, results):
    """won / lost / push (todas anuladas) / None si falta algún partido."""
    from evaluate import actual_line, settle
    rs = []
    for l in pl["legs"]:
        res = results.get(l["gid"])
        if res is None:
            return None
        x = settle(l, res["game"], res["res"])
        l["result"] = "push" if x is None else ("won" if x else "lost")
        if l["kind"] == "prop" and l.get("stat"):  # lo que hizo de verdad (la web lo muestra en jornadas pasadas)
            al = actual_line(res["res"]["players"], l["player"])
            l["actual"] = al.get(l["stat"]) if al and al["min"] > 0 else None
        rs.append(l["result"])
    return "lost" if "lost" in rs else "push" if all(x == "push" for x in rs) else "won"


# Ataque de un equipo vs lo que concede el rival (rank 1 = mejor en ambos lados, como en db/build_db.py)
MATCHUP_KEYS = [("PTS", "OPP_PTS", "Puntos"), ("OFF_RATING", "DEF_RATING", "Rating (pts/100 pos.)"),
                ("PTS_PAINT", "OPP_PTS_PAINT", "Puntos en la pintura"), ("FG3A", "OPP_FG3A", "Triples intentados"),
                ("FG3_PCT", "OPP_FG3_PCT", "% de triples"), ("FTA", "OPP_FTA", "Tiros libres intentados"),
                ("AST", "OPP_AST", "Asistencias"), ("PTS_FB", "OPP_PTS_FB", "Puntos en transición"),
                ("PTS_2ND_CHANCE", "OPP_PTS_2ND_CHANCE", "Puntos de segunda oportunidad"),
                ("OREB_PCT", "DREB_PCT", "Rebote ofensivo vs defensivo")]
DVP_COLS = ["PTS", "REB", "AST", "3PM"]


def load_rankings():
    path = os.path.join(HERE, "datos", "db", "rankings_latest.json")
    return json.load(open(path)) if os.path.exists(path) else None


def matchup_view(R, g, players, db_report=None):
    """Lo que la web muestra en "Enfrentamiento según los rankings": para cada equipo que ataca, sus
    métricas frente a lo que concede el rival, sus tipos de jugada frente a la defensa rival de esos
    tipos y la defensa del rival por posición (con los jugadores del equipo en cada posición)."""
    h, a = g["home"], g["away"]
    pick = lambda d: (d or {}).get("blend") or (d or {}).get(R["season"])
    lg_ppp = {f"{p}|{s}": float(np.mean([pick(R["teams"][t]["play_types"].get(f"{p}|{s}"))["ppp"] for t in R["teams"]]))
              for p in PT for s in ("off", "def")}
    dvp_lg = {}
    for pos in ("PG", "SG", "SF", "PF", "C"):
        for c in DVP_COLS:
            vals = [R["teams"][t]["dvp"][pos][c]["value"] for t in R["teams"] if R["teams"][t].get("dvp")]
            dvp_lg[f"{pos}|{c}"] = round(float(np.mean(vals)), 1) if vals else None
    rep_players = (db_report or {}).get("players", {})
    out = dict(snapshot=R["snapshot_date"], season=R["season"], prior_season=R.get("prior_season"),
               w_cur={t: round(R["teams"][t]["gp"] / (R["teams"][t]["gp"] + R.get("shrink_games", 10)), 2) for t in (a, h)},
               gp={t: R["teams"][t]["gp"] for t in (a, h)}, attack={})
    for t, o in ((a, h), (h, a)):
        T, O = R["teams"][t], R["teams"][o]
        keys = []
        for om, dm, lab in MATCHUP_KEYS:
            x, y = pick(T["metrics"].get(om)), pick(O["metrics"].get(dm))
            if x and y:
                keys.append(dict(label=lab, off=round(x["value"], 3), off_rank=x["rank"], deff=round(y["value"], 3), def_rank=y["rank"]))
        styles = []
        for p in PT:
            fo, dd = pick(T["play_types"].get(f"{p}|off")), pick(O["play_types"].get(f"{p}|def"))
            if not fo or not dd:
                continue
            # PPP esperado aprox.: lo que el ataque saca de más + lo que la defensa concede de más, sobre la media
            exp = lg_ppp[f"{p}|off"] + (fo["ppp"] - lg_ppp[f"{p}|off"]) + (dd["ppp"] - lg_ppp[f"{p}|def"])
            styles.append(dict(play=p, freq=round(fo["freq"], 3), freq_rank=fo["freq_rank"], ppp=round(fo["ppp"], 3),
                               ppp_rank=fo["ppp_rank"], def_freq=round(dd["freq"], 3), def_ppp=round(dd["ppp"], 3),
                               def_rank=dd["ppp_rank"], lg_ppp=round(lg_ppp[f"{p}|off"], 3), exp_ppp=round(exp, 3)))
        styles.sort(key=lambda r: -r["freq"])
        dvp = {}
        for pos in ("PG", "SG", "SF", "PF", "C"):
            row = (O.get("dvp") or {}).get(pos)
            if not row:
                continue
            who = [dict(name=p["name"], pos=p["pos"], min=p["min"],
                        mult={k: v for k, v in rep_players.get(p["name"], {}).items() if k in ("pts", "reb", "ast", "fg3m")})
                   for p in players if p["team"] == t and p["min"] >= 10 and pos in _positions(p["pos"])]
            dvp[pos] = dict(stats={c: dict(value=row[c]["value"], rank=row[c]["rank"], lg=dvp_lg[f"{pos}|{c}"])
                                   for c in DVP_COLS if c in row}, players=sorted(who, key=lambda x: -x["min"]))
        out["attack"][t] = dict(vs=o, keys=keys, styles=styles, dvp=dvp)
        zv = zones_view(R, t, o, players, g["date"])
        if zv:
            out["attack"][t]["zones"] = zv
    return out


# Fortalezas y debilidades por zona (pedido de Nicolas, 16-dic, SAS-CLE: "CLE es de los peores defendiendo el perímetro").
# Equipo: puntos por partido desde cada zona (tiros de campo, NBA.com) que anota el que ataca y que concede el rival.
# Jugadores: de dónde salen sus puntos de campo (datos/zonas/, partidos anteriores al de hoy) y si el rival concede
# más o menos que la media justo en esas zonas. Solo análisis: el backtest bt_zonas.py (16-dic, 3.185 jugador-partido)
# no mejoró puntos ni triples por encima de lo que ya usa el modelo (DRtg, triples que concede el rival y DvP).
ZONES = [("RA", "Aro", 2), ("PaintNonRA", "Pintura (fuera del aro)", 2), ("MidRange", "Media distancia", 2),
         ("Corner3", "Triple de esquina", 3), ("ATB3", "Triple frontal", 3)]
ZONE_GROUPS = [("Pintura", (0, 1)), ("Media distancia", (2,)), ("Triples", (3, 4))]
ZONE_TILT = 0.04  # factor del jugador fuera de 1 ± esto = zona a favor / en contra
_ZPROF = {}


def _zone_profiles(season, date):
    """jugador normalizado -> [[intentados, anotados] x 5 zonas] en partidos anteriores a la fecha (datos/zonas/)."""
    key = (season, date)
    if key not in _ZPROF:
        f = os.path.join(HERE, "datos", "zonas", f"{season}.json")
        P = {}
        if os.path.exists(f):
            Z = _ZPROF.setdefault(("_raw", season), None) or json.load(open(f))
            _ZPROF[("_raw", season)] = Z
            for k, pl in Z["games"].items():
                if k.split("|")[0] >= date:
                    continue
                for n, z in pl.items():
                    acc = P.setdefault(_norm(n), [[0, 0] for _ in range(5)])
                    for i, (a, m) in enumerate(z):
                        acc[i][0] += a
                        acc[i][1] += m
        _ZPROF[key] = P
    return _ZPROF[key]


def zones_view(R, t, o, players, date):
    S = R["season"]
    zs = lambda team, side, z: ((R["teams"][team].get("shot_zones") or {}).get(f"{z}|{side}") or {}).get(S)
    if not zs(t, "off", "RA") or not zs(o, "def", "RA"):
        return None
    teams = [x for x in R["teams"] if zs(x, "off", "RA") and zs(x, "def", "RA")]
    pts = {(x, side): [zs(x, side, z)["fga"] * zs(x, side, z)["fg_pct"] * v for z, _, v in ZONES]
           for x in teams for side in ("off", "def")}
    fga = {(x, side): [zs(x, side, z)["fga"] for z, _, _ in ZONES] for x in teams for side in ("off", "def")}
    lg = [float(np.mean([pts[(x, "def")][i] for x in teams])) for i in range(5)]

    def rank(side, val, best_high):  # 1 = mejor ataque (más puntos) / mejor defensa (menos concede)
        vals = sorted((val(x) for x in teams), reverse=best_high)
        return vals.index(val(t if side == "off" else o)) + 1

    def row(label, idx, kind):
        sp = lambda x, side: sum(pts[(x, side)][i] for i in idx)
        sa = lambda x, side: sum(fga[(x, side)][i] for i in idx)
        r = dict(label=label, kind=kind,
                 off=round(sp(t, "off"), 1), off_rank=rank("off", lambda x: sp(x, "off"), True),
                 deff=round(sp(o, "def"), 1), def_rank=rank("def", lambda x: sp(x, "def"), False),
                 lg=round(float(np.mean([sp(x, "def") for x in teams])), 1),
                 off_fga=round(sa(t, "off"), 1), def_fga=round(sa(o, "def"), 1),
                 off_pct=round(sum(pts[(t, "off")][i] / ZONES[i][2] for i in idx) / max(sa(t, "off"), 1e-6), 3),
                 def_pct=round(sum(pts[(o, "def")][i] / ZONES[i][2] for i in idx) / max(sa(o, "def"), 1e-6), 3))
        r["def_pct_rank"] = rank("def", lambda x: sum(pts[(x, "def")][i] / ZONES[i][2] for i in idx) / sa(x, "def"), False)
        r["def_fga_rank"] = rank("def", lambda x: sa(x, "def"), False)
        return r

    groups = [row(lab, idx, "grupo") for lab, idx in ZONE_GROUPS]
    zones = [row(lab, (i,), "zona") for i, (_, lab, _) in enumerate(ZONES)]
    # jugadores de la rotación: de dónde salen sus puntos de campo y si el rival concede más en esas zonas
    P = _zone_profiles(S, date)
    ratio = [pts[(o, "def")][i] / lg[i] for i in range(5)]
    pl = []
    for p in players:
        if p["team"] != t or p.get("min", 0) < 15 or p.get("p_play", 1) < 0.5:
            continue
        prof = P.get(_norm(p["name"]))
        if not prof or sum(a for a, _ in prof) < 40:
            continue
        zp = [prof[i][1] * ZONES[i][2] for i in range(5)]
        if sum(zp) <= 0:
            continue
        share = [x / sum(zp) for x in zp]
        f = sum(w * r for w, r in zip(share, ratio))
        pl.append(dict(name=p["name"], min=p["min"], share=[round(x, 3) for x in share], fac=round(f, 3),
                       tag="favor" if f >= 1 + ZONE_TILT else "contra" if f <= 1 - ZONE_TILT else "neutro"))
    pl.sort(key=lambda x: -x["min"])
    return dict(groups=groups, zones=zones, players=pl[:9])


def _norm(name):
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n.replace("-", " "))
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def _key(name):  # apellido + 3 primeras letras del nombre: "Ron Holland" = "Ronald Holland II"
    w = _norm(name).split()
    return f"{w[-1]} {w[0][:3]}" if len(w) > 1 else " ".join(w)


def h2h_view(g, players):
    """Enfrentamientos entre los dos equipos esta temporada (results/, vía model.current_h2h_games) y la anterior
    (h2h/<temporada>.json, box scores de ESPN), de liga y de Copa, y la línea de cada jugador de hoy en esos
    partidos (aunque entonces jugara en otro equipo)."""
    files = sorted(glob.glob(os.path.join(HERE, "datos", "h2h", "*.json")))
    pair = {g["home"], g["away"]}
    games = []
    if files:
        H = json.load(open(files[-1]))
        games = [dict(x, season=H["season"]) for x in H["games"]
                 if {x["home"], x["away"]} == pair and x["date"] < g["date"]]
    games += current_h2h_games(g["date"], pair)
    if not games:  # todos los equipos se enfrentan 2-4 veces: vacío = ese cruce aún no está cargado
        return None
    games.sort(key=lambda x: x["date"], reverse=True)
    out_games, lines = [], {}
    for x in games:
        lead = x.get("largest_lead", {})
        comp = cup_round(x)
        out_games.append(dict(date=x["date"], season=x["season"], away=x["away"], home=x["home"], score=x["score"],
                              ot=x.get("ot", 0), largest_lead=lead, blowout=[t for t, v in lead.items() if v >= 20],
                              comp="cup" if comp else "league", cup_round=comp))
        for team, ps in x["players"].items():
            for n, mi, pts, reb, ast, f3 in ps:
                lines.setdefault(_key(n), []).append(dict(date=x["date"], season=x["season"], team=team, min=mi,
                                                           pts=pts, reb=reb, ast=ast, fg3m=f3, pra=pts + reb + ast,
                                                           cup=bool(comp)))
    pl = {p["name"]: lines[_key(p["name"])] for p in players if _key(p["name"]) in lines}
    seasons = sorted({x["season"] for x in games}, reverse=True)
    return dict(season=" y ".join(seasons), seasons=seasons, games=out_games, players=pl)


def cup_round(x):
    """Ronda de Copa de un partido ya jugado (None si fue de liga): cup/history.json para temporadas pasadas (las
    fechas del H2H pueden ir un día corridas) y cup/<temporada>.json para la actual."""
    pair = {x["home"], x["away"]}
    sched = cup_schedule()
    k = (x["date"], frozenset(pair))
    if k in sched:
        return sched[k] or "Copa"
    C = cup_history() or {}
    d = datetime.fromisoformat(x["date"])
    for c in C.get("games", []):
        if {c["home"], c["away"]} == pair and abs((datetime.fromisoformat(c["date"]) - d).days) <= 1:
            return c.get("round") or "Copa"
    return None


_CUP = None


def _cup_files():
    global _CUP
    if _CUP is None:
        _CUP = [json.load(open(p)) for p in sorted(glob.glob(os.path.join(HERE, "datos", "cup", "20??-??.json")))]
    return _CUP


def cup_schedule():
    """cup/<temporada>.json: {(fecha, {equipo, equipo}): ronda} de los partidos de Copa conocidos (por pareja de
    equipos, así no importa si una fuente invierte local y visitante)."""
    out = {}
    for d in _cup_files():
        for x in d.get("games", []):
            out[(x["date"], frozenset((x["away"], x["home"])))] = x.get("round")
    return out


def cup_dates():
    """Fechas cuyo calendario de Copa está completo en cup/<temporada>.json (fase de grupos): en ellas, un partido
    que no esté en la lista es de liga aunque su JSON diga otra cosa."""
    return {f for d in _cup_files() for f in d.get("group_stage_dates", [])}


def tag_cup(g):
    """Separa liga y Copa según cup/<temporada>.json (la rutina diaria no tiene que saberlo)."""
    k = (g["date"], frozenset((g["away"], g["home"])))
    sched = cup_schedule()
    if k in sched:
        g["competition"] = "cup"
        g["cup_round"] = g.get("cup_round") or sched[k] or "Copa"
    elif g["date"] in cup_dates() and g.get("competition") == "cup":
        g["competition"] = "regular"
        g.pop("cup_round", None)
    return g


def cup_history():
    p = os.path.join(HERE, "datos", "cup", "history.json")
    return json.load(open(p)) if os.path.exists(p) else None


def cup_view(g):
    """Para partidos de Copa: cruces previos de Copa entre ambos equipos (con la línea de cierre del total) y cómo
    anotó cada equipo en la Copa frente a sus partidos de liga del mismo tramo (cup/history.json)."""
    C = cup_history()
    if g.get("competition") != "cup" or not C:
        return None
    pair = {g["home"], g["away"]}
    meetings = [x for x in C["games"] if {x["home"], x["away"]} == pair and x["date"] < g["date"]]
    return dict(meetings=meetings, teams={t: C["teams"].get(t, {}) for t in (g["away"], g["home"])},
                model_total_adj=C.get("model_total_adj", 0.0))


def rotation_view(cfg, summ):
    """Quinteto probable (puesto que cubre cada titular) y rotación estimada: minutos proyectados por el modelo y
    papel de cada jugador. Los tramos de cada cuarto los dibuja la web con el patrón típico de la NBA."""
    mins = {p["name"]: p["min"] for p in summ["players"]}
    g = cfg["game"]
    out = {}
    for t in (g["away"], g["home"]):
        rows = []
        for p in cfg["players"]:
            if p["team"] != t:
                continue
            m = mins.get(p["name"], p["min"])
            role = "titular" if p["starter"] else "rotacion" if m >= 18 else "rol" if m >= 8 else "reserva"
            rows.append(dict(name=p["name"], pos=p["pos"], slot=p.get("slot"), min=round(m, 1), role=role,
                             p_play=p.get("p_play", 1.0), mpg=p["cur"]["min"],
                             **({"seq": p["min_seq"]} if p.get("min_seq") else {}),
                             **({"note": p["min_note"]} if p.get("min_note") else {})))
        rows += [dict(name=x["name"], pos=x["pos"], slot=None, min=0.0, role="reserva", mpg=x["min"])
                 for x in g.get("reserves", {}).get(t, [])]
        order = {"PG": 0, "SG": 1, "SF": 2, "PF": 3, "C": 4}
        rows.sort(key=lambda r: (r["role"] != "titular", order.get(r["slot"], 9), -r["min"], -r["mpg"]))
        out[t] = rows
    return out


def cup_summary():
    """Resumen de liga para el inicio de la pestaña NBA Cup."""
    C = cup_history()
    if not C:
        return None
    out = dict(seasons=C["seasons"], pooled=C["pooled"], model_total_adj=C.get("model_total_adj", 0.0))
    cur = _cup_files()[-1] if _cup_files() else None
    if cur and cur.get("groups"):   # grupos de la Copa en curso: la web arma la tabla G–P de Copa con los resultados
        out.update(season=cur.get("season"), groups=cur["groups"], knockout=cur.get("knockout", {}),
                   schedule=[dict(date=g["date"], away=g["away"], home=g["home"], round=g.get("round")) for g in cur.get("games", [])])
    return out


def player_flags(date, cfg_path):
    """Etiquetas de jugadores con poca historia NBA (más varianza): {nombre: {t, note}}.
    t = "rookie" (players/<temporada>.json), "lesion" (no jugó la temporada pasada, misma lista) o
    "sin_datos" (no está en raw/<fecha>/prior.csv: el modelo solo usa sus partidos de esta temporada)."""
    meta_p = os.path.join(HERE, "datos", "players", f"{season_of(date)}.json")
    meta = json.load(open(meta_p)) if os.path.exists(meta_p) else {}
    rook = {_key(n) for n in meta.get("rookies", [])}
    miss = {_key(n): why for n, why in meta.get("missed_prior", {}).items()}
    prior_p = os.path.join(HERE, "datos", "raw", date, "prior.csv")
    prior = None
    if os.path.exists(prior_p):
        import csv
        prior = {_key(r["Player"]) for r in csv.DictReader(open(prior_p, encoding="utf-8"))}
    cfg = json.load(open(cfg_path)) if os.path.exists(cfg_path) else {}
    ps = season_of(date)
    out = {}
    for p in cfg.get("players", []):
        k, g = _key(p["name"]), p.get("g_cur", 0)
        games = f"{g} partido{'s' if g != 1 else ''} esta temporada"
        if k in rook:
            out[p["name"]] = dict(t="rookie", note=f"Rookie {ps}: sin temporada NBA previa, {games}")
        elif k in miss:
            out[p["name"]] = dict(t="lesion", note=f"{miss[k][0].upper() + miss[k][1:]}; {games}")
        elif prior is not None and k not in prior:
            out[p["name"]] = dict(t="sin_datos", note=f"Sin datos {prior_season(date)} en el modelo; {games}")
    return out


def apply_flags(r, flags):
    """Pone la etiqueta en los jugadores del resumen, sus props y las patas de los parlays."""
    for p in r["summary"]["players"]:
        p.pop("flag", None)
        if p["name"] in flags:
            p["flag"] = flags[p["name"]]
    for b in r["bets"] + r.get("alt_bets", []) + [l for pl in r.get("parlays", []) for l in pl["legs"]]:
        b.pop("flag", None)
        if b.get("player") in flags:
            b["flag"] = flags[b["player"]]
    return r


# Picks plan B (pedido de Nicolas, 15-nov): cuando un jugador está en duda, los compañeros que suben si no juega se
# pueden tomar ANTES de que se confirme la baja, mientras la casa aún tiene la línea "con él" (después la sube y el
# pick pierde el valor; p. ej. CLE sin sus titulares el 14-nov). Para cada jugador que without.py simula fuera:
# p_plan_b = p publicada (modelo mezclado con la casa, con él según su prob. de jugar) + PLANB_SHIFT x (p del modelo
# sin él - p del modelo publicada). Es decir: la mezcla con la casa se queda como está (el nivel lo pone la casa) y se
# suma lo que el modelo cree que cambia por su ausencia (los minutos y tiros que reparte). PLANB_SHIFT < 1 porque
# los suplentes no siempre heredan todo lo que el modelo les reparte. Pasa a plan B si con la cuota de hoy tiene
# EV >= VALUE_EV y sube al menos PLANB_GAIN de probabilidad; solo compañeros de su equipo, mismas reglas de los picks
# (cuota a ambos lados, sin Unders de rookies, 1 por familia y MAX_PER_PLAYER por jugador), como mucho PLANB_MAX por
# ausente. No cuentan en el tope de MAX_DAILY ni en las unidades del sistema: son condicionales. Al liquidar se
# guardan como "void" si el ausente al final jugó.
PLANB_SHIFT = 0.75
PLANB_GAIN = 0.04
PLANB_MAX = 4
PLANB_INDEX = ("kind", "label", "player", "team", "stat", "side", "line", "dec", "p", "base_p", "ev", "if_out", "mean",
               "mean0")  # lo que va a index.json (la portada); el JSON del partido guarda todo
PLANB_KEEP = ("kind", "label", "player", "team", "stat", "side", "line", "odds", "dec", "odds_ref", "dec_ref", "hr", "flag")


def plan_b_bets(cfg, base, flags, absent, team, sw):
    """base: {bet_key: apuesta publicada (ya mezclada)}; sw: simulación sin `absent`."""
    out = []
    pl = {nm: v for nm, v in cfg.get("prop_lines", {}).items()
          if nm != absent and nm in sw["players"] and sw["players"][nm]["team"] == team
          and (sw["players"][nm]["draws"]["min"] > 0).any()}
    for w in prop_bets({"prop_lines": pl}, sw):
        if w.get("alt") or w["team"] != team or w["player"] == absent:
            continue
        b = base.get(bet_key(w))
        if not b or b.get("p_mkt") is None or b.get("line") != w["line"]:
            continue
        if w["side"] == "under" and (flags.get(w["player"]) or {}).get("t") in NO_UNDER_FLAGS:
            continue
        p = min(max(b["p"] + PLANB_SHIFT * (w["p"] - b["p_model"]), 0.01), 0.99)
        ev = p * b["dec"] - 1
        if ev < VALUE_EV or p < MIN_P or p - b["p"] < PLANB_GAIN:
            continue
        d = sw["players"][w["player"]]["draws"]
        on = d["min"] > 0
        x = {k: b[k] for k in PLANB_KEEP if k in b}
        x.update(p=round(float(p), 3), ev=round(float(ev), 3), p_model=round(float(w["p"]), 3), base_p=b["p"],
                 base_ev=b["ev"], fair=prob_to_american(p), if_out=absent,
                 mean=round(float(d[w["stat"]][on].mean()), 1) if w["stat"] in d and on.any() else None,
                 mean0=b.get("mean"))
        out.append(x)
    out.sort(key=lambda x: -x["ev"])
    keep, per, fam = [], {}, set()
    for x in out:
        f = (x["player"], PICK_FAMILY.get(x["stat"], x["stat"]))
        if f in fam or per.get(x["player"], 0) >= MAX_PER_PLAYER:
            continue
        fam.add(f)
        per[x["player"]] = per.get(x["player"], 0) + 1
        keep.append(x)
        if len(keep) >= PLANB_MAX:
            break
    return keep


def game_id(path):
    return os.path.basename(path)[:-5].replace("@", "-at-").replace("_", "-")


# Muestra de simulaciones para "Mi combinada" de la web (31-oct): con ella el navegador cuenta en cuántas simulaciones
# aciertan a la vez las patas de un mismo partido que el usuario elija (incluidas líneas propias de la calculadora).
# docs/data/sims/<id>.bin: 4 bytes (largo de la cabecera, little-endian) + cabecera JSON {n, cols} + n bytes (0-255)
# por columna: marcador visitante/local y, por jugador, si juega y sus estadísticas base. Tiros de campo (dobles +
# triples), combinadas (PRA, R+T...) y doble-doble se rehacen en la web. La web usa la muestra solo para la
# correlación (conjunta / producto de las marginales en la muestra) y la aplica a las probabilidades publicadas.
# Solo de partidos sin jugar: al cargar el resultado se borra (la combinada ya se liquida con el box score).
# 22-dic: ya no se guardan en git (eran la mitad del peso del repo); la web las lee de R2 (auto/subir_r2.py). Si hace
# falta la de un partido publicado y no está en el disco, ensure_sample la rehace: misma semilla, sale idéntica.
SIMS_OUT = os.path.join(OUT, "sims")
SAMPLE_N = 1500
SAMPLE_STATS = ("pts", "reb", "ast", "fg3m", "stl", "blk", "tov", "pf", "fg2m", "fg2a", "fg3a", "ftm", "fta")


def sample_path(gid):
    return os.path.join(SIMS_OUT, f"{gid}.bin")


def write_sample(gid, s):
    os.makedirs(SIMS_OUT, exist_ok=True)
    k = min(SAMPLE_N, len(s["sh"]))
    u8 = lambda a: np.clip(np.round(np.asarray(a[:k], float)), 0, 255).astype(np.uint8).tobytes()
    cols, data = ["sa", "sh"], [u8(s["sa"]), u8(s["sh"])]
    for name, d in s["players"].items():
        dr = d["draws"]
        on = np.asarray(dr["min"][:k]) > 0
        if not on.any():
            continue
        cols.append(f"{name}|on"); data.append(u8(on))
        for st in SAMPLE_STATS:
            if st in dr:
                cols.append(f"{name}|{st}"); data.append(u8(dr[st]))
    head = json.dumps(dict(n=k, cols=cols), ensure_ascii=False).encode()
    with open(sample_path(gid), "wb") as f:
        f.write(len(head).to_bytes(4, "little") + head + b"".join(data))


def remake_sample(gid):
    """Rehace la muestra de un partido ya publicado (misma semilla y mismo número de simulaciones que lo publicado)."""
    date, teams = gid[:10], gid[11:].replace("-at-", "@")
    r = json.load(open(os.path.join(OUT, f"{gid}.json")))
    write_sample(gid, simulate(load_game(os.path.join(HERE, "datos", "games", f"{date}_{teams}.json"), r["used_db"]), r["sims"]))


def ensure_sample(gid):
    """¿Hay muestra de este partido? La rehace si está publicado y sin jugar (un checkout limpio no trae las .bin)."""
    if os.path.exists(sample_path(gid)):
        return True
    out_path = os.path.join(OUT, f"{gid}.json")
    if not os.path.exists(out_path) or "result" in json.load(open(out_path)):
        return False
    try:
        remake_sample(gid)
    except Exception as e:  # sin muestra se sigue como antes: solo falta la correlación de ese partido
        print(f"AVISO muestra {gid}: {e}")
        return False
    return True


def drop_sample(gid):
    if os.path.exists(sample_path(gid)):
        os.remove(sample_path(gid))


def run_game(path, n):
    cfg_raw = json.load(open(path))
    use_db = cfg_raw.get("db", {}).get("use", False) and os.path.exists(os.path.join(HERE, "datos", "db", "rankings_latest.json"))
    cfg = load_game(path, use_db)
    s = simulate(cfg, n)
    write_sample(game_id(path), s)
    g = tag_cup(cfg["game"])
    od = load_odds(g["date"])
    books = (od or {}).get("games", {}).get(f"{g['away']}@{g['home']}", {}).get("books")
    if books:
        tb, cons = multi_book_bets(cfg, s, clean_books(books))
        mk = cfg.setdefault("market", {})  # el resumen usa el consenso de las casas
        if "sp_home" in cons: mk["spread_home"] = cons["sp_home"][0]
        if "over" in cons: mk["total"] = cons["over"][0]
        if "ml_home" in cons: mk["ml_home"] = cons["ml_home"][1]
        if "ml_away" in cons: mk["ml_away"] = cons["ml_away"][1]
        mk["source"] = f"promedio de {len(books)} casas ({od.get('source', '')})"
    else:
        tb = team_bets(cfg, s)
    summ = summarize(cfg, s)
    pb = prop_bets(cfg, s)
    if g["date"] >= CO_PRICE_FROM and cfg_raw.get("prop_odds_region") != "CO":
        localize_odds(pb)
    bets = market_blend(tb + pb, player_flags(g["date"], path))
    odds_errors(cfg, bets, cfg_raw.get("prop_odds_region") == "CO")
    price_errors(g["date"], bets, cfg_raw.get("prop_odds_region") or "US")
    R = load_rankings()
    mv = matchup_view(R, g, summ["players"], summ.get("db_report")) if R else None
    r = dict(id=game_id(path), game=g, market=cfg.get("market", {}), used_db=use_db, sims=n,
                summary=summ, bets=bets, matchup_view=mv, h2h=h2h_view(g, summ["players"]), cup=cup_view(g),
                records={t: cfg["teams"][t].get("record") for t in (g["away"], g["home"])},
                context={t: cfg["teams"][t].get("context", {}) for t in (g["away"], g["home"])})
    r["model_picks"] = model_picks(cfg, s)
    add_hit_rates(cfg, r["bets"] + r["model_picks"])
    r["rotation"] = rotation_view(cfg, summ)
    add_means(r)
    streak_obs(g["date"], r["bets"], summ["players"])  # rachas en observación (1-dic)
    watch_offers(cfg, r["bets"], load_watch_promo())  # todas las ofertas en observación (3-dic)
    dos_min.mark(s, r["bets"], r["id"], MKT_W)  # ¿aguanta 2 minutos en contra? en observación (29-dic), no cambia picks
    base = {bet_key(b): b for b in r["bets"] if b["kind"] == "prop" and not b.get("alt")}
    flags = player_flags(g["date"], path)
    r["without"] = without_view(cfg, s, n, plan_b=lambda a, t, sw: plan_b_bets(cfg, base, flags, a, t, sw))  # "Sin un jugador" + picks plan B
    r["alt_bets"] = [b for b in r["bets"] if b.get("alt")]
    r["bets"] = [b for b in r["bets"] if not b.get("alt")]
    r["ladders"] = ladders(cfg, s, r["bets"] + r["alt_bets"])
    r["parlays"], r["_legs"] = sgp(r, g, s)
    return r


# Movimiento de línea y línea de cierre (pedido de Nicolas 12-nov, idea de bucketsbase). Cada apuesta guarda en
# "open" = [línea, cuota] la primera vez que se publicó (análisis de la mañana); al re-simular en las revisiones
# horarias se conserva y line / dec pasan a ser las de la última revisión, que al empezar el partido es la de cierre.
# clv(): +1 si el pick le ganó a la línea de cierre (la línea se movió hacia su lado o su cuota bajó), -1 si se movió
# en contra, 0 si no cambió. Es la señal de valor más estable: no depende de la suerte del resultado.
CLV_DEC = 0.01  # cambio mínimo de cuota (sin cambio de línea) para contarlo como movimiento


def bet_key(b):
    side = b.get("side") or (b["label"].split()[0] if b["kind"] == "total" else None)
    return "|".join(str(x) for x in (b["kind"], b.get("player") or "", b.get("team") or "", b.get("stat") or "", side or "",
                                      b["line"] if b.get("alt") else ""))


def add_means(r):
    """Proyección media del modelo en cada prop (para "Proy. vs línea" en la web; idea 7 de bucketsbase)."""
    sp = {p["name"]: p for p in r["summary"]["players"]}
    for b in r["bets"] + r.get("model_picks", []):
        st = (sp.get(b.get("player")) or {}).get(b.get("stat") or "")
        if b.get("kind") == "prop" and isinstance(st, dict) and "mean" in st and b.get("stat") not in ("dd", "td"):
            b["mean"] = st["mean"]
    return r


def carry_open(r, old):
    """Pasa a r (re-simulado) la línea y cuota de apertura de la versión publicada antes (old)."""
    prev = {bet_key(b): b for b in (old or {}).get("bets", [])}
    for b in r["bets"]:
        o = prev.get(bet_key(b))
        b["open"] = (o.get("open") or [o.get("line"), o.get("dec")]) if o else [b.get("line"), b.get("dec")]
    return r


def clv(b):
    o = b.get("open")
    if not o or o[1] is None or b.get("dec") is None:
        return None
    ol, od = o
    if ol is not None and b.get("line") is not None and ol != b["line"]:
        up = b["line"] > ol
        if b["kind"] == "spread":
            return 1 if not up else -1   # hándicap de su equipo más negativo = el mercado lo quiere más
        over = (b.get("side") or b["label"].split()[0].lower()) == "over"
        return 1 if up == over else -1
    if abs(b["dec"] - od) < CLV_DEC:
        return 0
    return 1 if b["dec"] < od else -1


def load_results(date):
    """results/<fecha>.json: marcadores y box scores reales (ver evaluate.py)."""
    path = os.path.join(HERE, "datos", "results", f"{date}.json")
    return json.load(open(path))["games"] if os.path.exists(path) else {}


def attach_result(r, res):
    """Congela un partido ya jugado: guarda el resultado real y liquida cada apuesta publicada."""
    from evaluate import actual_line, settle
    g = r["game"]
    h, a = g["home"], g["away"]
    r["result"] = dict(score={a: res["away"], h: res["home"]}, ot=res.get("ot", 0),
                       winner=h if res["home"] > res["away"] else a,
                       winner_ok=(r["summary"]["win_prob"][h] >= 0.5) == (res["home"] > res["away"]))
    for b in r["bets"] + r.get("alt_bets", []):  # X+ también (récord de ofertas en observación, 3-dic)
        x = settle(b, g, res)
        b["result"] = "push" if x is None else ("won" if x else "lost")
    for p in r["summary"]["players"]:
        al = actual_line(res["players"], p["name"])
        p["actual"] = al if al and al["min"] > 0 else None
    for b in r.get("model_picks", []):
        x = settle(b, g, res)
        b["result"] = "push" if x is None else ("won" if x else "lost")
    for pl in r.get("parlays", []):
        pl["result"] = settle_parlay(pl, {r["id"]: dict(game=g, res=res)})
    for W in (r.get("without") or {}).values():  # picks plan B: solo cuentan si el ausente al final no jugó
        for A in W.get("absent") or []:
            if not A.get("plan_b"):
                continue
            al = actual_line(res["players"], A["name"])
            met = not (al and al["min"] > 0)
            A["plan_b_met"] = met
            for b in A["plan_b"]:
                x = settle(b, g, res) if met else None
                b["result"] = "void" if not met else "push" if x is None else ("won" if x else "lost")
    return r


def wo_index(r):
    """Para la sección "Beneficiados por bajas" de la portada: por equipo, a quién sube la proyección si falta cada
    jugador (simulación sin él, de without.py) y, para los que ya están fuera hoy, cómo les fue a los compañeros en
    los partidos reales sin él frente a los partidos con él. {equipo: {"model": {ausente: [[compañero, +pts, +min]]},
    "real": {ausente: [[compañero, +pts, n sin, n con]]}}}"""
    out = {}
    for t, W in (r.get("without") or {}).items():
        B, mod, real = W.get("base") or {}, {}, {}
        for A in W.get("absent") or []:
            up = sorted(([n, round(v["pts"][0] - B[n]["pts"][0], 1), round(v.get("min", 0) - B[n].get("min", 0), 1)]
                         for n, v in (A.get("model") or {}).items() if n in B and v.get("pts") and B[n].get("pts")),
                        key=lambda x: -x[1])
            up = [x for x in up if x[1] >= 0.5][:3]
            if up:
                mod[A["name"]] = up
        for O in W.get("out_today") or []:
            ms = []
            for n, v in ((O.get("real") or {}).get("mates") or {}).items():
                o, i = v.get("out"), v.get("in")
                if o and i and o["n"] >= 2 and i["n"] >= 2 and o["pts"] - i["pts"] >= 1.5:
                    ms.append([n, round(o["pts"] - i["pts"], 1), o["n"], i["n"]])
            if ms:
                real[O["name"]] = sorted(ms, key=lambda x: -x[1])[:3]
        doubt = [[p["name"], round(p["p_play"], 2)] for p in r["summary"]["players"]
                 if p["team"] == t and p.get("p_play", 1) < 0.95 and p["name"] in mod]
        planb = {A["name"]: dict(p_play=A.get("p_play", 1.0), min=A.get("min"),
                                 picks=[{k: b[k] for k in PLANB_INDEX if b.get(k) is not None} for b in A["plan_b"]])
                 for A in W.get("absent") or [] if A.get("plan_b")}
        if mod or real or planb:
            out[t] = dict(model=mod, real=real, doubt=doubt)
            if planb:
                out[t]["planb"] = planb
    return out


# Detalle que la portada solo usa en la última jornada. De los partidos ya jugados de jornadas anteriores no va a
# index.json (22-dic: pesaba 9,8 MB y Cloudflare Pages no admite archivos de más de 25 MiB): sigue completo en
# docs/data/<id>.json, y los récords salen de "result", "value_bets" y "parlays", que se quedan.
OLD_DROP = ("model_picks", "err_bets", "obs_bets", "watch_bets")


def slim_old(games):
    """Quita de los partidos que no son de la última jornada lo que la portada no usa."""
    last = max((g["date"] for g in games), default=None)
    for g in games:
        if g["date"] != last:
            g.pop("all_bets", None)  # la lista completa de apuestas solo de la última jornada
            if "result" in g:
                for k in OLD_DROP:
                    g.pop(k, None)
    return games


def write_index(index, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))


def index_entry(r):
    g, sm = r["game"], r["summary"]
    vb = [b for b in r["bets"] if b["value"]]
    e = dict(id=r["id"], date=g["date"], away=g["away"], home=g["home"], tip_et=g.get("tip_et"),
             venue=g.get("venue"), competition=g.get("competition", "regular"), cup_round=g.get("cup_round"),
             records=r["records"], proj=sm["proj"], win_prob=sm["win_prob"],
             proj_total=sm["proj_total"], used_db=r["used_db"],
             n_value=len(vb), top_bets=r["bets"][:3], value_bets=vb, parlays=r.get("parlays", []),
             model_picks=r.get("model_picks", []),
             err_bets=[dict({k: v for k, v in b.items() if k not in ("books", "fair")}, dec=b["err"].get("dec", b["dec"]))
                       for b in r["bets"] if b.get("err_pick")],
             obs_bets=[{k: v for k, v in b.items() if k not in ("books", "fair")} for b in r["bets"] if b.get("obs_pick")],
             watch_bets=[{k: v for k, v in b.items() if k not in ("books", "fair")}
                         for b in r["bets"] + r.get("alt_bets", []) if b.get("watch_pick")],
             all_bets=[{k: v for k, v in b.items() if k not in ("books", "fair")} for b in r["bets"]])
    if "result" not in r and r.get("without"):
        e["wo"] = wo_index(r)
    if "result" in r:
        e["result"] = dict(r["result"], picks_won=sum(b["result"] == "won" for b in vb),
                           picks_lost=sum(b["result"] == "lost" for b in vb),
                           units=round(sum(b["dec"] - 1 if b["result"] == "won" else -1 if b["result"] == "lost" else 0
                                           for b in vb), 2))
        eb = [b for b in r["bets"] if b.get("err_pick")]
        if eb:
            e["result"].update(err_won=sum(b.get("result") == "won" for b in eb),
                               err_lost=sum(b.get("result") == "lost" for b in eb),
                               err_units=round(sum(b["err"].get("dec", b["dec"]) - 1 if b.get("result") == "won" else
                                                   -1 if b.get("result") == "lost" else 0 for b in eb), 2))
        wb = [b for b in r["bets"] + r.get("alt_bets", []) if b.get("watch") and b.get("result") in ("won", "lost")]
        if wb:
            wt = {}
            for b in wb:
                c = wt.setdefault(b["watch"]["t"], [0, 0, 0.0, 0.0])
                c[0] += 1
                c[1] += b["result"] == "won"
                c[2] = round(c[2] + (b["dec"] - 1 if b["result"] == "won" else -1), 2)
                c[3] = round(c[3] + 1 / b["dec"], 3)
            pk = [b for b in wb if b.get("watch_pick")]
            e["result"].update(watch_t=wt, watch_won=sum(b["result"] == "won" for b in pk),
                               watch_lost=sum(b["result"] == "lost" for b in pk),
                               watch_units=round(sum(b["dec"] - 1 if b["result"] == "won" else -1 for b in pk), 2))
        ob = [b for b in r["bets"] if b.get("obs_pick")]
        if ob:
            e["result"].update(obs_won=sum(b.get("result") == "won" for b in ob),
                               obs_lost=sum(b.get("result") == "lost" for b in ob),
                               obs_units=round(sum(b["dec"] - 1 if b.get("result") == "won" else
                                                   -1 if b.get("result") == "lost" else 0 for b in ob), 2))
    return e


# Las tres actualizaciones diarias (--stage): "results" = madrugada, resultados reales de la jornada (partidos,
# picks, SGP y parlays liquidados); "morning" = mañana, análisis y picks de la jornada con sus cuotas; "pregame" =
# 30-60 min antes del primer partido, re-simulación con bajas de última hora. --for <fecha> = jornada a la que
# corresponde (por defecto la fecha más reciente de los partidos procesados).
STAGES = ("results", "morning", "pregame")


def main():
    argv = sys.argv[1:]
    opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else None
    n = int(opt("--sims") or 20000)
    stage, stage_for = opt("--stage"), opt("--for")
    if stage and stage not in STAGES:
        sys.exit(f"--stage debe ser uno de {', '.join(STAGES)}")
    skip = {i + 1 for i, x in enumerate(argv) if x in ("--sims", "--stage", "--for", "--dream", "--ceil-dream")}
    args = [x for i, x in enumerate(argv) if not x.startswith("--") and i not in skip]
    if not os.path.exists(os.path.join(HERE, "datos", "db", "rankings_latest.json")):
        subprocess.run([sys.executable, os.path.join(HERE, "nba", "fuentes", "build_db.py")], check=False)
    paths = sorted(p for p in glob.glob(os.path.join(HERE, "datos", "games", "*.json")) if not p.endswith("_results.json"))
    if args:
        paths = [p for p in paths if any(os.path.basename(p).startswith(a) for a in args)]
    os.makedirs(OUT, exist_ok=True)
    if "--samples-only" in argv:
        # solo la muestra de simulaciones de los partidos ya publicados que aún no se juegan (misma semilla y mismo
        # número de simulaciones que lo publicado: no cambia ningún pick)
        for p in paths:
            gid, out_path = game_id(p), os.path.join(OUT, f"{game_id(p)}.json")
            if not os.path.exists(out_path) or load_results(os.path.basename(p)[:10]).get(os.path.basename(p)[11:-5]):
                continue
            try:
                remake_sample(gid)
                print(f"OK muestra {gid}")
            except Exception as e:  # un partido con problemas no deja a los demás sin muestra
                print(f"::warning::muestra {gid}: {e}")
        return
    idx_path = os.path.join(OUT, "index.json")
    index = json.load(open(idx_path)) if os.path.exists(idx_path) else {"games": []}
    keep = {g["id"]: g for g in index["games"]}
    cross = index.get("parlays", {})  # parlays entre partidos por jornada
    legs_by_date = {}
    sim_dates = set()  # jornadas con partidos sin jugar en esta pasada (tope diario de picks, 1.5)
    all_flags = {}  # etiquetas de los jugadores de esta pasada (para las patas de los parlays entre partidos)
    for p in paths:
        gid, date = game_id(p), os.path.basename(p)[:10]
        res = load_results(date).get(os.path.basename(p)[11:-5])
        out_path = os.path.join(OUT, f"{gid}.json")
        try:
            if res and os.path.exists(out_path):
                # partido ya jugado: no se vuelve a simular (la web muestra lo que se publicó antes del partido)
                r = attach_result(json.load(open(out_path)), res)
                drop_sample(gid)
                if not r.get("matchup_view") and load_rankings():  # partidos publicados antes de esta sección
                    r["matchup_view"] = matchup_view(load_rankings(), r["game"], r["summary"]["players"],
                                                     r["summary"].get("db_report"))
                if not (r.get("h2h") or {}).get("games"):
                    r["h2h"] = h2h_view(r["game"], r["summary"]["players"])
                if "cup" not in r:
                    r["cup"] = cup_view(tag_cup(r["game"]))
                if "without" not in r:  # partidos publicados antes de "Sin un jugador": misma simulación, sin cada uno
                    cfg = load_game(p, r["used_db"])
                    r["without"] = without_view(cfg, simulate(cfg, r["sims"]), r["sims"])
            elif "--ladder-only" in argv and os.path.exists(out_path):
                # solo la escalera X+ de un partido ya publicado sin jugar (misma semilla y simulaciones: no cambia picks)
                r = json.load(open(out_path))
                cfg = load_game(p, r["used_db"])
                r["ladders"] = ladders(cfg, simulate(cfg, r["sims"]), r["bets"] + r.get("alt_bets", []))
            elif "--ceil-only" in argv and os.path.exists(out_path):
                # solo el techo alto de un partido ya publicado sin jugar: lee su muestra, no re-simula ni cambia picks
                r = json.load(open(out_path))
            elif "--hr-only" in argv and os.path.exists(out_path):
                # solo recalcula los % de cumplimiento (últ. 10, H2H, DvP) de un partido ya publicado sin jugar,
                # p. ej. tras bajar historiales nuevos a gamelogs/: no re-simula ni cambia ningún pick
                r = json.load(open(out_path))
                add_hit_rates(load_game(p, r["used_db"]), r["bets"] + r.get("model_picks", []))
            else:
                old = json.load(open(out_path)) if os.path.exists(out_path) else None
                r = carry_open(run_game(p, n), old)
                if res:
                    r = attach_result(r, res)
                    drop_sample(gid)
        except Exception as e:  # un JSON roto no debe tumbar toda la jornada
            print(f"ERROR {os.path.basename(p)}: {e}")
            continue
        if res:
            ceil_settle(r, res)
        elif ensure_sample(gid):
            smp_c = read_sample(gid)
            r["ceil"] = ceilings(r, smp_c)  # techo alto (29-nov): solo lee la muestra
            r["ceil_shadow"] = [c for c in ceilings(r, smp_c, noline=CEIL_SHADOW) if c.get("noline") and c["stat"] in CEIL_SHADOW]
            if CEIL_OUT_ON and ("--ceil-only" in argv or not any(f in argv for f in ("--hr-only", "--ladder-only"))):
                r["ceil_out"] = ceil_out(load_game(p, r["used_db"]), r)  # techo si el dudoso no juega
        add_means(r)
        flags = player_flags(date, p)
        apply_flags(r, flags)
        all_flags.update(flags)
        if "_legs" in r:
            legs_by_date.setdefault(date, []).append(r.pop("_legs"))
        json.dump(r, open(out_path, "w"), ensure_ascii=False, separators=(",", ":"))
        keep[r["id"]] = index_entry(r)
        if "result" not in r and not any(f in argv for f in ("--hr-only", "--ladder-only", "--ceil-only")):
            sim_dates.add(date)
        g, sm = r["game"], r["summary"]
        print(f"OK {r['id']}: {g['away']} {sm['proj'][g['away']]} - {g['home']} {sm['proj'][g['home']]}, "
              f"{keep[r['id']]['n_value']} apuestas con valor" + (" (resultado real cargado)" if res else ""))
    for date in sorted(sim_dates):  # 1.5: tope de picks por jugador y por jornada, entre todos sus partidos sin jugar
        ps = [os.path.join(OUT, f"{gid}.json") for gid, e in keep.items() if e["date"] == date and "result" not in e]
        rs = watch_cap(obs_cap(err_cap(daily_cap([json.load(open(x)) for x in ps if os.path.exists(x)]))))
        for r in rs:
            json.dump(r, open(os.path.join(OUT, f"{r['id']}.json"), "w"), ensure_ascii=False, separators=(",", ":"))
            keep[r["id"]] = index_entry(r)
        print(f"Jornada {date}: {sum(b['value'] for r in rs for b in r['bets'])} picks con valor "
              f"(de {sum(b.get('cand', False) for r in rs for b in r['bets'])} candidatos)")
    games = sorted(keep.values(), key=lambda g: (g["date"], g.get("tip_et") or "", g["id"]), reverse=False)
    last = max((g["date"] for g in games), default=None)
    slim_old(games)
    for date, lbg in legs_by_date.items():
        # solo se rehacen si se simularon todos los partidos aún sin jugar de esa jornada
        if len(lbg) == sum(g["date"] == date and "result" not in g for g in games):
            cross[date] = cross_parlays(lbg)
            for pl in cross[date]:
                for l in pl["legs"]:
                    if l.get("player") in all_flags:
                        l["flag"] = all_flags[l["player"]]
    ceil_days = index.get("ceil_top", {})  # "Techo alto del día" por jornada (29-nov)
    for date in {os.path.basename(p)[:10] for p in paths}:
        ps = [os.path.join(OUT, f"{g['id']}.json") for g in games if g["date"] == date]
        top = ceil_top([json.load(open(x)) for x in ps if os.path.exists(x)])
        if top:
            ceil_days[date] = top
    ceil_days = {d: ceil_days[d] for d in sorted(ceil_days)[-14:]}
    cruce_days = index.get("ceil_cruce", {})  # techo de los cruces favorables por jornada (14-dic)
    for date in {os.path.basename(p)[:10] for p in paths}:
        ps = [os.path.join(OUT, f"{g['id']}.json") for g in games if g["date"] == date]
        cruce_days[date] = ceil_cruce([json.load(open(x)) for x in ps if os.path.exists(x)])
    cruce_days = {d: v for d, v in sorted(cruce_days.items())[-3:] if v}
    dream = index.get("dream", {})  # parlay soñador por jornada
    dream_lad = index.get("dream_ladder", {})  # soñador escalonado por jornada (prueba desde 17-nov, DREAM_TRIAL)
    dream_ceil = index.get("dream_ceil", {})  # soñadora de techo por jornada (29-nov)
    dream_pp = index.get("dream_pp", {})  # soñadora por partido (23-dic): reemplaza a la mixta y a la de techo desde PP_FROM
    dream_mix = index.get("dream_mix", {})  # soñadora mixta (1-dic): reemplaza a la normal y la escalonada desde MIX_FROM
    if DREAM_MIX:  # las dos de la prueba solo se liquidan (y se arman para jornadas anteriores a MIX_FROM)
        kinds = [("Soñador", dream, dream_parlay), ("Soñador escalonado", dream_lad, ladder_dream),
                 ("Soñadora", dream_mix, mixed_dream), ("Soñadora de techo", dream_ceil, ceil_dream),
                 ("Soñadora por partido", dream_pp, por_partido.build)]
    else:
        kinds = [("Soñador", dream, dream_parlay)] + ([("Soñador escalonado", dream_lad, ladder_dream)] if DREAM_TRIAL else []) \
            + [("Soñadora de techo", dream_ceil, ceil_dream)]
    # Una vez publicado, el soñador de la jornada NO se cambia (pedido de Nicolas, 17-nov: el 16-nov se rehízo en las
    # revisiones de la tarde y quien ya lo había metido se quedó con otro). Las bajas de última hora las cubre la web
    # cambiando la pata por su reemplazo. Solo se rehace a mano con --dream <fecha>.
    # Jornada sin soñador y sin ningún partido empezado: se vuelve a intentar en cada corrida (15-nov: por la mañana solo
    # había props de puntos/rebotes y las combinadas llegaron en una revisión que no re-simuló todo, así que no se rehizo).
    from zoneinfo import ZoneInfo
    now_et = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M")
    for name, store, build in kinds:
        redo = {d for d, lbg in legs_by_date.items() if d in cross and d not in store
                and len(lbg) == sum(g["date"] == d and "result" not in g for g in games)}
        for d in {g["date"] for g in games if "result" not in g} - set(store):
            tips = [f"{d} {g.get('tip_et') or '00:00':>5}" for g in games if g["date"] == d]
            if all("result" not in g for g in games if g["date"] == d) and now_et < min(tips):
                redo.add(d)
        if opt("--dream"):  # --dream <fecha>: rehace el soñador con lo ya publicado (usar con un filtro "ninguno")
            redo.add(opt("--dream"))
        if build is ceil_dream and opt("--ceil-dream"):  # --ceil-dream <fecha>: solo la de techo, sin tocar las demás
            redo.add(opt("--ceil-dream"))
        if DREAM_MIX:  # desde MIX_FROM solo la mixta; antes, solo las de la prueba
            redo = {d for d in redo if (d >= MIX_FROM) == (build is mixed_dream) or build in (ceil_dream, por_partido.build)}
            # desde PP_FROM solo la soñadora por partido (pedido de Nicolas, 23-dic); las publicadas antes se siguen liquidando
            redo = {d for d in redo if (d >= por_partido.PP_FROM) == (build is por_partido.build)}
        for date in sorted(redo):
            ps = [os.path.join(OUT, f"{g['id']}.json") for g in games if g["date"] == date and "result" not in g
                  and (build is not ceil_dream or f"{date} {g.get('tip_et') or '00:00':>5}" > now_et)]  # techo: sin empezar
            if not ps:
                continue
            pl = build([json.load(open(x)) for x in ps if os.path.exists(x)])
            if pl:
                store[date] = pl
                print(f"{name} {date}: {pl['n']} patas, cuota {pl['dec']}, prob. {pl['p']:.1%}")
            else:
                store.pop(date, None)
                print(f"{name} {date}: sin combinación que cumpla las reglas")
        for date, pl in store.items():
            res = load_results(date)
            rs = {g["id"]: dict(game=dict(home=g["home"], away=g["away"]), res=res[f"{g['away']}@{g['home']}"])
                  for g in games if g["date"] == date and f"{g['away']}@{g['home']}" in res}
            pl["result"] = settle_parlay(pl, rs)
            pl["units"] = dream_units(pl)
            if pl.get("style") == "partido":
                por_partido.settle_short(pl)
    for date, pls in cross.items():
        res = load_results(date)
        rs = {g["id"]: dict(game=dict(home=g["home"], away=g["away"]), res=res[f"{g['away']}@{g['home']}"])
              for g in games if g["date"] == date and f"{g['away']}@{g['home']}" in res}
        for pl in pls:
            pl["result"] = settle_parlay(pl, rs)
    history = []  # récord de los picks con valor por jornada (solo jornadas con resultados)
    for date in sorted({g["date"] for g in games if "result" in g}):
        rs = [g["result"] for g in games if g["date"] == date and "result" in g]
        sg = [pl.get("result") for g in games if g["date"] == date for pl in g.get("parlays", [])]
        cr = [pl.get("result") for pl in cross.get(date, [])]
        cl = [clv(b) for g in games if g["date"] == date and "result" in g for b in g.get("value_bets", [])]
        cl = [c for c in cl if c is not None]
        history.append(dict(date=date, model=model_for(date), games=len(rs), winners_ok=sum(x["winner_ok"] for x in rs),
                            clv_beat=cl.count(1), clv_same=cl.count(0), clv_lost=cl.count(-1),
                            picks_won=sum(x["picks_won"] for x in rs), picks_lost=sum(x["picks_lost"] for x in rs),
                            units=round(sum(x["units"] for x in rs), 2),
                            sgp_won=sg.count("won"), sgp_lost=sg.count("lost"),
                            cross_won=cr.count("won"), cross_lost=cr.count("lost")))
    versions = []  # récord por versión del modelo (mismas cuentas que el historial por jornada)
    for v, start, desc in MODEL_VERSIONS:
        hs = [x for x in history if x["model"] == v]
        if hs:
            w, l = sum(x["picks_won"] for x in hs), sum(x["picks_lost"] for x in hs)
            u = round(sum(x["units"] for x in hs), 2)
            versions.append(dict(model=v, desc=desc, first=hs[0]["date"], last=hs[-1]["date"], days=len(hs),
                                 games=sum(x["games"] for x in hs), winners_ok=sum(x["winners_ok"] for x in hs),
                                 picks_won=w, picks_lost=l, units=u, roi=round(u / (w + l), 4) if w + l else None,
                                 sgp_won=sum(x["sgp_won"] for x in hs), sgp_lost=sum(x["sgp_lost"] for x in hs),
                                 cross_won=sum(x["cross_won"] for x in hs), cross_lost=sum(x["cross_lost"] for x in hs),
                                 **{k: sum(x.get(k, 0) for x in hs) for k in ("clv_beat", "clv_same", "clv_lost")}))
    wtypes, wpromo = watch_types(games, last or "2026-12-03")  # récord por tipo de oferta (3-dic)
    now = datetime.now(timezone.utc).isoformat(timespec="minutes")
    updates = index.get("updates", {})  # las tres actualizaciones diarias: {jornada: {etapa: hora UTC}}
    if stage:
        day = stage_for or max((os.path.basename(p)[:10] for p in paths), default=last)
        updates.setdefault(day, {})[stage] = now
    updates = {d: updates[d] for d in sorted(updates)[-14:]}
    write_index(dict(generated=now, value_ev=VALUE_EV, min_p=MIN_P, model=MODEL, mkt_w=MKT_W, max_daily=MAX_DAILY, last_stage=stage or index.get("last_stage"), updates=updates,
                   history=history, versions=versions, parlays=cross, dream=dream, dream_ladder=dream_lad, dream_mix=dream_mix, dream_ceil=dream_ceil, dream_pp=dream_pp, ceil_top=ceil_days, ceil_cruce=cruce_days, cup=cup_summary(), watch_types=wtypes, watch_promoted=wpromo, games=games), idx_path)
    try:  # widget de iPhone (16-dic): docs/data/widget.json, picks con valor de las 2 últimas jornadas
        import widget_feed
        widget_feed.build(games, OUT, now, ceil_top=ceil_days)
    except Exception as e:
        print(f"ERROR widget_feed: {e}")
    if stage == "morning":  # aviso "ya están los picks del día" (uno por jornada; avisos.py lo omite si ya existe)
        try:
            import avisos
            avisos.day(day)
        except Exception as e:
            print(f"ERROR aviso de la jornada: {e}")
    try:  # pestaña Liga: equipos, líderes y margen de las casas (docs/data/league.json)
        import league_view
        league_view.build(last)
    except Exception as e:
        print(f"ERROR league_view: {e}")
    try:  # "¿qué le han hecho a esa posición?" (15-dic, solo web): docs/data/dvp_hist.json
        import dvp_hist
        dvp_hist.build()
    except Exception as e:
        print(f"ERROR dvp_hist: {e}")
    try:  # "Dónde tira" de la ficha (15-dic, solo web): docs/data/zonas.json si el PC ya bajó datos/zonas/
        import zonas
        zonas.build()
    except Exception as e:
        print(f"ERROR zonas: {e}")
    import player_cards  # ficha de jugador y rachas: docs/data/players/<fecha>.json de las jornadas tocadas
    for date in sorted({os.path.basename(p)[:10] for p in paths} | sim_dates):
        if any(g["date"] == date and "result" not in g for g in games) or not os.path.exists(os.path.join(OUT, "players", f"{date}.json")):
            player_cards.build(date)
    try:  # emparejamientos defensivos (solo web, no toca picks): docs/data/defmatch/<id>.json de las jornadas tocadas
        sys.path.insert(0, os.path.join(HERE, "nba", "fuentes"))
        import defmatch
        defmatch.build({os.path.basename(p)[:10] for p in paths} | sim_dates)
    except Exception as e:
        print(f"ERROR defmatch: {e}")
    try:  # roles y estilos (solo web): docs/data/roles/<id>.json con roles/<fecha>.json del PC
        import roles_view
        roles_view.build({os.path.basename(p)[:10] for p in paths} | sim_dates)
    except Exception as e:
        print(f"ERROR roles: {e}")
    if sim_dates:  # bajas de última hora (bajas.py): las que ya entraron en la simulación quedan marcadas "sim"
        import bajas
        bajas.sync(sim_dates)


if __name__ == "__main__":
    main()

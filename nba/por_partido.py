"""Soñadora por partido (pedido de Nicolas, 23-dic-2026): partido a partido, las líneas de jugador que arrancan muy
por debajo de lo que proyecta el modelo (p. ej. proyecta 11 rebotes y la casa paga 1.30 por 9+), y con ellas la
combinada del día. Reemplaza a la soñadora mixta y a la de techo (0-31 y 1-21 entre todas): juntaban 6-10 patas o
líneas difíciles, y así la combinada casi nunca entra.

Reglas (margen = (proyección - línea X+) / desviación del jugador en las simulaciones):
  - solo cuotas REALES de "N+": Betano (datos/odds/props/<fecha>_COX.json, lo baja el PC) y si no la tiene, Rushbet /
    BetPlay (alt_bets). Si un partido no tiene esas cuotas, no sale: nunca se supone una cuota;
  - si ese día hay cuotas de Betano, solo Betano: la combinada se tiene que poder armar en una sola casa;
  - cuota entre PP_DEC, margen >= PP_MARGIN y prob. del modelo x cuota >= PP_VALUE;
  - la línea se tiene que sostener también fuera del modelo (Nicolas, 23-dic: "picks que por contexto, H2H, y partidos
    recientes no estén tan lejos o se vengan dando"). `justify` puntúa cada línea con cuatro cosas y pide WHY_MIN:
      recientes: +2 si la pasó en 8+ de sus últimos 10; +1 si en 6-7 y su promedio llega a la línea; menos, no entra;
      H2H de esta temporada: +1 si la cumplió, -1 si no, 0 si no se han enfrentado (duda, no veto);
      rival: +1 si es de los 10 que más conceden a su posición (DvP >= 21), -1 si de los 10 que menos;
      otros de su posición contra ese rival (dvp_hist): +1 si la mayoría pasó su línea, -1 si la mayoría se quedó corta;
  - jugador que casi seguro juega (p_play >= PP_PLAY); sin robos ni tapones (en el backtest perdían);
  - sin tope por partido: entran todas las líneas con valor claro, sean ninguna, una o cinco (una por jugador). Si no hay
    ninguna, el partido no se incluye (Nicolas, 23-dic: "no debes restringirte a solo una o solo dos o solo tres");
  - primero las líneas individuales (puntos, rebotes, asistencias, triples); las sumas (PRA, P+R...) solo si el
    jugador no tiene una individual con valor;
  - cada partido con 2 o más picks tiene su propia combinada (`pairs`);
  - combinada del día: todas las líneas de la jornada (hacen falta 2).

Backtest 3 al 22-dic (19 jornadas, 116 partidos, cuotas y simulaciones tal como se publicaron): ver CHANGELOG.
"""
import json
import math
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PP_FROM = "2026-12-23"
PP_DEC = (1.12, 1.60)   # una cuota baja también vale: lo que cuenta es la distancia (Nicolas, 23-dic)
PP_MARGIN = 0.70     # valor claro: la proyección lejos de la línea...
PP_VALUE = 1.00      # ...y el modelo cree que pasa al menos tanto como pide la cuota (p x cuota)
WHY_MIN = 2          # puntos de justificación (ver arriba)
WHY_GAMES = 5        # partidos recientes mínimos del jugador, y casos mínimos de otros de su posición
PP_PLAY = 0.9
PP_W = 0.5          # prob. publicada: mitad modelo, mitad casa sin margen (PP_OVERROUND); la del modelo sola exagera
PP_OVERROUND = 1.06
PP_STATS = ("pts", "reb", "ast", "fg3m", "pra", "pr", "pa", "ra")
PP_SINGLE = ("pts", "reb", "ast", "fg3m")  # van antes que las sumas (PRA, P+R...), que solo rellenan (Nicolas, 23-dic)
HIT_RATES = None     # build_site.add_hit_rates: puesto del rival (DvP) de las líneas que no lo traen publicado
PLAYER_LOGS = None   # build_site.player_logs (lo asigna build_site): partidos de cada jugador antes de la fecha
PARTS = {"pra": ("pts", "reb", "ast"), "pr": ("pts", "reb"), "pa": ("pts", "ast"), "ra": ("reb", "ast")}
LABEL = {"pts": "Puntos", "reb": "Rebotes", "ast": "Asistencias", "fg3m": "Triples", "pra": "PTS+REB+AST",
         "pr": "PTS+REB", "pa": "PTS+AST", "ra": "REB+AST"}


def load_betano(date):
    """{jugador normalizado: {stat: [[k, cuota], ...]}} de las escaleras X+ de Betano, o {}."""
    p = os.path.join(HERE, "datos", "odds", "props", f"{date}_COX.json")
    if not os.path.exists(p):
        return {}
    from evaluate import norm
    return {norm(k): v for k, v in json.load(open(p, encoding="utf-8")).items()}


_PEERS = {}


def _peers(date, rival, pos, st):
    """Cómo les fue a los rivales de esa posición contra ese equipo en sus últimos 10: [(hizo, línea de la casa), ...]."""
    import dvp_hist
    if not _PEERS:
        _PEERS.update(dvp_hist.table(n_games=None))
    out = []
    for g in [x for x in (_PEERS.get(rival) or {}).get(pos, []) if x["d"] < date][:dvp_hist.N_GAMES]:
        for _, _, v in g["rows"]:
            x = [v.get(s) for s in PARTS.get(st, (st,))]
            if all(x) and all(q[1] is not None for q in x):
                out.append((sum(q[0] for q in x), sum(q[1] for q in x)))
    return out


def justify(r, l):
    """Llena l["why"] con lo que sostiene la línea fuera del modelo; False si no hay partidos suficientes para saberlo."""
    import dvp_hist
    from evaluate import norm
    g, st, k = r["game"], l["stat"], l["line"] + 0.5
    rival = g["home"] if l["team"] == g["away"] else g["away"]
    rows = sorted(PLAYER_LOGS(g["date"]).get(norm(l["player"]), {}).values(), key=lambda x: x["date"], reverse=True)
    rows = [x for x in rows if st in x["line"]]
    v = [x["line"][st] for x in rows[:10]]
    if len(v) < WHY_GAMES:
        return False
    hit, avg = sum(x >= k for x in v), sum(v) / len(v)
    hh = [x["line"][st] for x in rows if x["cur"] and rival in x["pair"] and (x["team"] or l["team"]) != rival]
    ho = sum(x >= k for x in hh)
    listed = next(p.get("pos") for p in r["summary"]["players"] if p["name"] == l["player"])
    slot = dvp_hist._slots(g["date"], g["away"], g["home"]).get(l["player"])
    pos = (dvp_hist._positions(slot or listed or "") or [None])[0]
    pe = _peers(g["date"], rival, pos, st)
    over, diff = sum(a > b for a, b in pe), sum(a - b for a, b in pe) / (len(pe) or 1)
    rank = (l["hr"].get("dvp") or {}).get("rank")
    pts = dict(
        rec=2 if hit >= 0.8 * len(v) else 1 if hit >= 0.6 * len(v) and avg >= k else 0,
        h2h=0 if not hh else 1 if ho >= 0.5 * len(hh) else -1,
        dvp=0 if not rank else 1 if rank >= 21 else -1 if rank <= 10 else 0,
        peers=0 if len(pe) < WHY_GAMES else 1 if over >= 0.55 * len(pe) and diff > 0 else -1 if over <= 0.45 * len(pe) and diff < 0 else 0)
    l["why"] = dict(l10=[hit, len(v)], avg=round(avg, 1), h2h=[ho, len(hh)], h2h_v=hh[:4], rival=rival, pos=pos,
                    peers=[over, len(pe), round(diff, 1)], pts=pts)
    return True


def candidates(r, betano=None):
    """Todas las líneas X+ del partido que cumplen las reglas: primero las individuales, de más a menos margen."""
    from evaluate import norm
    g, betano = r["game"], betano or {}
    kush = {}  # (jugador, stat) -> {k: cuota} de Rushbet / BetPlay
    for b in r.get("alt_bets") or []:
        if b.get("side") == "over" and b.get("dec") and b["line"] != int(b["line"]):
            kush.setdefault((b["player"], b["stat"]), {})[int(b["line"] + 0.5)] = b["dec"]
    hr = {(b.get("player"), b.get("stat")): b["hr"] for b in r["bets"] + (r.get("alt_bets") or [])
          if b.get("side") == "over" and (b.get("hr") or {}).get("dvp")}
    main = {(b.get("player"), b.get("stat")): b["line"] for b in r["bets"] if b.get("side") == "over"}
    out = []
    for p in r["summary"]["players"]:
        if p.get("p_play", 1) < PP_PLAY:
            continue
        for st in PP_STATS:
            v = p.get(st)
            if not isinstance(v, dict) or "mean" not in v:
                continue
            bet = {int(k): d for k, d in (betano.get(norm(p["name"])) or {}).get(st, [])}
            quotes, book = (bet, "Betano") if betano else (kush.get((p["name"], st)) or {}, "Rushbet/BetPlay")
            sd = max((v["p90"] - v["p10"]) / 2.563, 0.5)
            for k, dec in quotes.items():
                pm = (v.get("ladder") or {}).get(str(k))
                if pm is None or not PP_DEC[0] <= dec <= PP_DEC[1]:
                    continue
                m = (v["mean"] - k) / sd
                if m < PP_MARGIN or pm * dec < PP_VALUE:
                    continue
                pb = PP_W * pm + (1 - PP_W) / (dec * PP_OVERROUND)
                leg = dict(kind="prop", label=f"{p['name']} {k}+ {LABEL[st]}", player=p["name"], team=p["team"],
                           line=k - 0.5, stat=st, side="over", p=round(pb, 3), p_model=round(pm, 3), dec=round(dec, 3),
                           ev=round(pb * dec - 1, 3), alt=True, book=book, mean=v["mean"], margin=round(m, 2),
                           main=main.get((p["name"], st)), gid=r["id"], game=f"{g['away']} @ {g['home']}")
                leg["hr"] = dict(dvp=(hr.get((p["name"], st)) or {}).get("dvp"))
                out.append(leg)
    faltan = [l for l in out if not l["hr"]["dvp"]]
    if faltan:
        import dvp_hist
        slot = dvp_hist._slots(g["date"], g["away"], g["home"])
        HIT_RATES(dict(game=g, players=[dict(p, slot=slot.get(p["name"])) for p in r["summary"]["players"]]), faltan)
    out = [l for l in out if justify(r, l) and sum(l["why"]["pts"].values()) >= WHY_MIN and l["why"]["pts"]["rec"] > 0]
    return sorted(out, key=lambda l: (l["stat"] not in PP_SINGLE, -l["margin"], -l["p"], l["label"]))


def of_game(cands):
    """Todas las líneas con valor claro del partido (ninguna, una o varias), una por jugador."""
    best = {}
    for l in cands:
        best.setdefault(l["player"], l)
    return list(best.values())


def _total(legs):
    p, d = math.prod(l["p"] for l in legs), math.prod(l["dec"] for l in legs)
    return dict(n=len(legs), p=round(p, 4), dec=round(d, 2), fair=round(1 / p, 2), ev=round(p * d - 1, 3))


def build(rs):
    """rs = partidos publicados sin jugar de una jornada -> soñadora por partido o None."""
    if not rs:
        return None
    betano = load_betano(rs[0]["game"]["date"])
    legs, skipped, pairs = [], [], []
    for r in rs:
        best = of_game(candidates(r, betano))
        legs += best
        if len(best) > 1:
            pairs.append(dict(gid=r["id"], **_total(best)))
        if not best:
            g = r["game"]
            has = bool(betano) or any(b.get("side") == "over" for b in r.get("alt_bets") or [])
            skipped.append(dict(gid=r["id"], game=f"{g['away']} @ {g['home']}", why="margen" if has else "cuotas"))
    if len(legs) < 2:
        return None
    for l in legs:
        l["short"] = True
    return dict(_total(legs), type="dream", style="partido", legs=legs, games=len({l["gid"] for l in legs}), skipped=skipped,
                pairs=pairs, short=_total(legs))


def settle_short(pl):
    """Liquida la combinada del día (patas con short) y la de cada partido, una vez liquidadas las patas: las anuladas no
    cuentan en la cuota."""
    if any(l.get("result") is None for l in pl["legs"]):
        return pl
    for tot, legs in [(pl["short"], [l for l in pl["legs"] if l.get("short")])] + [
            (x, [l for l in pl["legs"] if l["gid"] == x["gid"]]) for x in pl.get("pairs") or []]:
        rs = [l["result"] for l in legs]
        res = "lost" if "lost" in rs else "push" if all(x == "push" for x in rs) else "won"
        dec = math.prod(l["dec"] for l in legs if l["result"] != "push")
        tot.update(result=res, units=round(dec - 1, 2) if res == "won" else -1.0 if res == "lost" else 0.0)
    pl["legs_units"] = round(sum(l["dec"] - 1 if l["result"] == "won" else -1 if l["result"] == "lost" else 0
                                 for l in pl["legs"]), 2)
    return pl

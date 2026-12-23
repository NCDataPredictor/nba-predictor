"""Soñadora por partido (pedido de Nicolas, 23-dic-2026): partido a partido, las líneas de jugador que arrancan muy
por debajo de lo que proyecta el modelo (p. ej. proyecta 11 rebotes y la casa paga 1.30 por 9+), y con ellas la
combinada del día. Reemplaza a la soñadora mixta y a la de techo (0-31 y 1-21 entre todas): juntaban 6-10 patas o
líneas difíciles, y así la combinada casi nunca entra.

Reglas (margen = (proyección - línea X+) / desviación del jugador en las simulaciones):
  - solo cuotas REALES de "N+": Betano (datos/odds/props/<fecha>_COX.json, lo baja el PC) y si no la tiene, Rushbet /
    BetPlay (alt_bets). Si un partido no tiene esas cuotas, no sale: nunca se supone una cuota;
  - si ese día hay cuotas de Betano, solo Betano: la combinada se tiene que poder armar en una sola casa;
  - cuota entre PP_DEC, margen >= PP_MARGIN y prob. del modelo x cuota >= PP_VALUE;
  - la línea se tiene que sostener también fuera del modelo: el jugador la pasó en al menos PP_L10 de sus últimos 10
    partidos (Nicolas, 23-dic: que haya una justificación aparte de la proyección). Cada línea guarda además su H2H y el
    puesto del rival (`hr`) para mostrarlos; no filtran, porque en la prueba el puesto del rival no separa las que pasan;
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
PP_L10 = 0.8         # ...y la pasó en 8 de sus últimos 10 (con menos de PP_L10_MIN partidos no hay cómo saberlo)
PP_L10_MIN = 5
PP_PLAY = 0.9
PP_W = 0.5          # prob. publicada: mitad modelo, mitad casa sin margen (PP_OVERROUND); la del modelo sola exagera
PP_OVERROUND = 1.06
PP_STATS = ("pts", "reb", "ast", "fg3m", "pra", "pr", "pa", "ra")
PP_SINGLE = ("pts", "reb", "ast", "fg3m")  # van antes que las sumas (PRA, P+R...), que solo rellenan (Nicolas, 23-dic)
HIT_RATES = None     # build_site.add_hit_rates: Últ.10, H2H y puesto del rival en cada línea (lo asigna build_site)
LABEL = {"pts": "Puntos", "reb": "Rebotes", "ast": "Asistencias", "fg3m": "Triples", "pra": "PTS+REB+AST",
         "pr": "PTS+REB", "pa": "PTS+AST", "ra": "REB+AST"}


def load_betano(date):
    """{jugador normalizado: {stat: [[k, cuota], ...]}} de las escaleras X+ de Betano, o {}."""
    p = os.path.join(HERE, "datos", "odds", "props", f"{date}_COX.json")
    if not os.path.exists(p):
        return {}
    from evaluate import norm
    return {norm(k): v for k, v in json.load(open(p, encoding="utf-8")).items()}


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
    exact = {(b.get("player"), b.get("stat"), b["line"]): b["hr"] for b in r["bets"] + (r.get("alt_bets") or [])
             if b.get("side") == "over" and b.get("hr")}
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
                leg["hr"] = exact.get((p["name"], st, k - 0.5))
                out.append(leg)
    faltan = [l for l in out if not l["hr"]]
    if faltan and HIT_RATES:
        HIT_RATES(dict(game=g, players=r["summary"]["players"]), faltan)
    for l in out:
        l["hr"] = l["hr"] or {}
        d = (hr.get((l["player"], l["stat"])) or {}).get("dvp") or l["hr"].get("dvp")
        if d:
            l["hr"]["dvp"] = d
    out = [l for l in out if (l["hr"].get("l10") or [0, 0])[1] >= PP_L10_MIN and l["hr"]["l10"][0] >= PP_L10 * l["hr"]["l10"][1]]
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

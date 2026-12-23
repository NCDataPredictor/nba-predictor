"""Soñadora por partido (pedido de Nicolas, 23-dic-2026): partido a partido, 1 o 2 líneas de jugador que arrancan muy
por debajo de lo que proyecta el modelo (p. ej. proyecta 11 rebotes y la casa paga 1.30 por 9+), y con ellas la
combinada del día. Reemplaza a la soñadora mixta y a la de techo (0-31 y 1-21 entre todas): juntaban 6-10 patas o
líneas difíciles, y así la combinada casi nunca entra.

Reglas (margen = (proyección - línea X+) / desviación del jugador en las simulaciones):
  - solo cuotas REALES de "N+": Betano (datos/odds/props/<fecha>_COX.json, lo baja el PC) y si no la tiene, Rushbet /
    BetPlay (alt_bets). Si un partido no tiene esas cuotas, no sale: nunca se supone una cuota;
  - cuota entre PP_DEC, margen >= PP_MARGIN, y que con la prob. del modelo no pierda valor (p x cuota >= 1);
  - jugador que casi seguro juega (p_play >= PP_PLAY); sin robos ni tapones (en el backtest perdían);
  - hasta 2 por partido (con más de PP_MANY partidos, el 2.º solo si su margen es >= PP_STRONG); un 3.º si hay mucho
    valor (margen >= PP_EXTRA). Un partido donde la proyección casi iguala la línea se salta;
  - primero las líneas individuales (puntos, rebotes, asistencias, triples); las sumas solo si no hay individuales;
  - cada partido con 2 o más picks tiene su propia combinada (`pairs`);
  - combinada del día: los PP_GAMES partidos de más margen, cada uno con todas sus líneas. Además se da la cuota de
    todos juntos.

Backtest 3 al 22-dic (19 jornadas, 116 partidos, cuotas y simulaciones tal como se publicaron): ver CHANGELOG.
"""
import json
import math
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PP_FROM = "2026-12-23"
PP_DEC = (1.20, 1.50)
PP_MARGIN = 0.60
PP_STRONG = 0.80
PP_EXTRA = 1.00
PP_MANY = 8
PP_PLAY = 0.9
PP_GAMES = 3        # partidos de la combinada del día, cada uno con todas sus líneas (elección de Nicolas, 23-dic)
PP_W = 0.5          # prob. publicada: mitad modelo, mitad casa sin margen (PP_OVERROUND); la del modelo sola exagera
PP_OVERROUND = 1.06
PP_STATS = ("pts", "reb", "ast", "fg3m", "pra", "pr", "pa", "ra")
PP_SINGLE = ("pts", "reb", "ast", "fg3m")  # van antes que las sumas (PRA, P+R...), que solo rellenan (Nicolas, 23-dic)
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
    out = []
    for p in r["summary"]["players"]:
        if p.get("p_play", 1) < PP_PLAY:
            continue
        for st in PP_STATS:
            v = p.get(st)
            if not isinstance(v, dict) or "mean" not in v:
                continue
            bet = {int(k): d for k, d in (betano.get(norm(p["name"])) or {}).get(st, [])}
            quotes, book = (bet, "Betano") if bet else (kush.get((p["name"], st)) or {}, "Rushbet/BetPlay")
            sd = max((v["p90"] - v["p10"]) / 2.563, 0.5)
            for k, dec in quotes.items():
                pm = (v.get("ladder") or {}).get(str(k))
                if pm is None or not PP_DEC[0] <= dec <= PP_DEC[1]:
                    continue
                m = (v["mean"] - k) / sd
                if m < PP_MARGIN or pm * dec < 1:
                    continue
                pb = PP_W * pm + (1 - PP_W) / (dec * PP_OVERROUND)
                leg = dict(kind="prop", label=f"{p['name']} {k}+ {LABEL[st]}", player=p["name"], team=p["team"],
                           line=k - 0.5, stat=st, side="over", p=round(pb, 3), p_model=round(pm, 3), dec=round(dec, 3),
                           ev=round(pb * dec - 1, 3), alt=True, book=book, mean=v["mean"], margin=round(m, 2),
                           main=main.get((p["name"], st)), gid=r["id"], game=f"{g['away']} @ {g['home']}")
                d = (hr.get((p["name"], st)) or {}).get("dvp")
                if d:
                    leg["dvp"] = d
                out.append(leg)
    return sorted(out, key=lambda l: (l["stat"] not in PP_SINGLE, -l["margin"], -l["p"], l["label"]))


def of_game(cands, many):
    """1-2 picks del partido (3 si hay mucho valor), de jugadores distintos."""
    best = []
    for l in cands:
        if l["player"] in {x["player"] for x in best}:
            continue
        need = (PP_MARGIN, PP_STRONG if many else PP_MARGIN, PP_EXTRA)[len(best)]
        if l["margin"] < need:
            continue
        best.append(l)
        if len(best) == 3:
            break
    return best


def _total(legs):
    p, d = math.prod(l["p"] for l in legs), math.prod(l["dec"] for l in legs)
    return dict(n=len(legs), p=round(p, 4), dec=round(d, 2), fair=round(1 / p, 2), ev=round(p * d - 1, 3))


def build(rs):
    """rs = partidos publicados sin jugar de una jornada -> soñadora por partido o None."""
    if not rs:
        return None
    betano = load_betano(rs[0]["game"]["date"])
    legs, skipped, first, pairs = [], [], [], []
    for r in rs:
        best = of_game(candidates(r, betano), len(rs) > PP_MANY)
        legs += best
        if best:
            first.append(best[0])
        if len(best) > 1:
            pairs.append(dict(gid=r["id"], **_total(best)))
        if not best:
            g = r["game"]
            has = bool(betano) or any(b.get("side") == "over" for b in r.get("alt_bets") or [])
            skipped.append(dict(gid=r["id"], game=f"{g['away']} @ {g['home']}", why="margen" if has else "cuotas"))
    top = [l["gid"] for l in sorted(first, key=lambda l: -l["margin"])[:PP_GAMES]]
    short = [l for l in legs if l["gid"] in top]
    if len(top) < 2:
        return None
    for l in short:
        l["short"] = True
    return dict(_total(legs), type="dream", style="partido", legs=legs, games=len(first), skipped=skipped,
                pairs=pairs, short=_total(short))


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

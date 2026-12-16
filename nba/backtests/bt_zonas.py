"""Backtest: ¿cruzar el perfil de tiro del jugador por zona con la defensa del rival por zona mejora puntos y triples?

Idea de Nicolas (16-dic, SAS-CLE: "CLE es de los peores defendiendo el perímetro"): si el rival concede mucho en las
zonas desde donde anota un jugador, ese jugador debería rendir más (y al revés).

Sin mirar el futuro: perfil del jugador = sus tiros por zona (datos/zonas/<temp>.json) en partidos ANTERIORES a la
fecha; defensa del rival = datos/db/raw/<fecha>/nbacom_shots_<temp>.csv (foto de la mañana de ese día).
  factor_pts(i) = Σ_z w_z(i) · (anotados que concede el rival en z / media de liga en z)  [w_z = parte de sus puntos de campo
                  que salen de z], dividido por el promedio del equipo (ponderado por puntos proyectados): solo REPARTE,
                  el nivel del equipo ya lo dan ORtg/DRtg.
  factor_3pm(i) = Σ_{esquina, frontal} w_z(i) · (triples que concede el rival en z / liga), dividido por el factor de
                  equipo que el modelo ya usa (triples totales que concede el rival / liga).
  También "solo3": el triple total del rival otra vez (¿el modelo lo encoge de más? usa K=0,6).
Ajuste probado: media × (1 + K·(factor − 1)), K en una rejilla. Se mide log-loss sobre la línea de la casa (prob. del
modelo leída de su escalera, desplazada por el factor), MAE de la media y correlación factor ↔ error por minuto.

    python nba/backtests/bt_zonas.py [desde] [hasta]
"""
import bisect, csv, glob, json, math, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "nba"))
from evaluate import actual_line, norm  # noqa: E402

ZN = ["RA", "PaintNonRA", "MidRange", "Corner3", "ATB3"]
VAL = [2, 2, 2, 3, 3]
MIN_FGA = 40
KS = [0, 0.25, 0.5, 0.75, 1.0, 1.5]


def snap(date):
    ds = sorted(d for d in os.listdir(os.path.join(ROOT, "datos", "db", "raw")) if d <= date)
    for d in reversed(ds):
        f = os.path.join(ROOT, "datos", "db", "raw", d, "nbacom_shots_2026-27.csv")
        if os.path.exists(f):
            D = {}
            for r in csv.DictReader(open(f)):
                if r["side"] == "def":
                    D.setdefault(r["team"], [0] * 5)[ZN.index(r["zone"])] = float(r["fgm"])
            lg = [sum(v[i] for v in D.values()) / len(D) for i in range(5)]
            return D, lg
    return None, None


def profiles(Z, date):
    """jugador normalizado -> [[fga, fgm] x 5] con partidos anteriores a la fecha."""
    P = {}
    for k, pl in Z["games"].items():
        if k.split("|")[0] >= date:
            continue
        for n, z in pl.items():
            acc = P.setdefault(norm(n), [[0, 0] for _ in range(5)])
            for i, (a, m) in enumerate(z):
                acc[i][0] += a
                acc[i][1] += m
    return P


def p_over(ladder, line, m):
    """P(X > line) con la escalera del modelo, desplazando la distribución por el factor m (X' = m·X)."""
    ks = sorted((int(k), v) for k, v in ladder.items())
    xs = [0] + [k for k, _ in ks]
    ps = [1.0] + [v for _, v in ks]
    t = (math.floor(line) + 1) / m
    if t <= xs[0]:
        return ps[0]
    if t >= xs[-1]:
        return max(ps[-1] * (xs[-1] / t) ** 6, 1e-4) if t > xs[-1] else ps[-1]
    j = bisect.bisect_right(xs, t)
    x0, x1, p0, p1 = xs[j - 1], xs[j], ps[j - 1], ps[j]
    if x1 - x0 > 1 and x0 == 0:  # hueco de 0 al primer escalón: interpolar lineal
        return p0 + (p1 - p0) * (t - x0) / (x1 - x0)
    w = (t - x0) / (x1 - x0)
    return math.exp(math.log(max(p0, 1e-6)) * (1 - w) + math.log(max(p1, 1e-6)) * w)


def ll(p, y):
    p = min(max(p, 0.01), 0.99)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def corr(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((x - mb) ** 2 for x in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) if sa and sb else 0


def main(start="2026-11-10", end="2099"):
    Z = json.load(open(os.path.join(ROOT, "datos", "zonas", "2026-27.json")))
    rows = []
    cacheP, cacheS = {}, {}
    for f in sorted(glob.glob(os.path.join(ROOT, "docs", "data", "20*-at-*.json"))):
        r = json.load(open(f))
        g = r["game"]
        d = g["date"]
        if not (start <= d <= end) or "result" not in r:
            continue
        rp = os.path.join(ROOT, "datos", "results", f"{d}.json")
        if not os.path.exists(rp):
            continue
        box = json.load(open(rp))["games"].get(f"{g['away']}@{g['home']}")
        if not box:
            continue
        if d not in cacheP:
            cacheP[d] = profiles(Z, d)
            cacheS[d] = snap(d)
        P, (D, lg) = cacheP[d], cacheS[d]
        if not D:
            continue
        lg3 = lg[3] + lg[4]
        opp = {g["away"]: g["home"], g["home"]: g["away"]}
        for t in (g["away"], g["home"]):
            o = opp[t]
            if o not in D:
                continue
            ratio = [D[o][i] / lg[i] for i in range(5)]
            team3 = (D[o][3] + D[o][4]) / lg3
            tm = []
            for p in r["summary"]["players"]:
                if p["team"] != t or p.get("p_play", 1) < 0.5:
                    continue
                prof = P.get(norm(p["name"]))
                if not prof or sum(a for a, _ in prof) < MIN_FGA:
                    continue
                ptsz = [prof[i][1] * VAL[i] for i in range(5)]
                if sum(ptsz) <= 0:
                    continue
                fp = sum(w * x for w, x in zip(ptsz, ratio)) / sum(ptsz)
                m3 = prof[3][1] + prof[4][1]
                f3 = ((prof[3][1] * ratio[3] + prof[4][1] * ratio[4]) / m3) / team3 if m3 >= 5 else 1.0
                share = [prof[i][0] / sum(a for a, _ in prof) for i in range(5)]
                tm.append(dict(p=p, fp=fp, f3=f3, team3=team3, share=share))
            if not tm:
                continue
            wsum = sum(x["p"]["pts"]["mean"] for x in tm)
            avg = sum(x["fp"] * x["p"]["pts"]["mean"] for x in tm) / wsum if wsum else 1
            for x in tm:
                a = actual_line(box["players"], x["p"]["name"])
                if not a or not a["min"]:
                    continue
                x.update(fpn=x["fp"] / avg, act=a, date=d, opp=o, team=t)
                rows.append(x)

    print(f"jugador-partido con perfil: {len(rows)}  ({start} a {end})")
    for st, key in (("pts", "fpn"), ("fg3m", "f3"), ("fg3m", "team3")):
        sub = [x for x in rows if x["p"].get(st) and x["p"][st].get("ladder") and x["act"]["min"] >= 15]
        res = [(x["act"][st] / x["act"]["min"]) / max(x["p"][st]["mean"] / max(x["p"]["min"], 1), 1e-3) for x in sub]
        fac = [x[key] for x in sub]
        spread = sorted(fac)
        print(f"\n== {st} con factor '{key}' (n={len(sub)}, factor p10 {spread[len(spread)//10]:.3f} "
              f"p90 {spread[9*len(spread)//10]:.3f})")
        print(f"   corr(log factor, log real/proyectado por minuto) = "
              f"{corr([math.log(v) for v in fac], [math.log(max(v, 0.05)) for v in res]):+.3f}")
        # quintiles del factor: real/proyectado por minuto
        order = sorted(range(len(sub)), key=lambda i: fac[i])
        q = len(order) // 5
        print("   quintil del factor -> real/proyectado (por minuto, mediana-robusta = media recortada):")
        for k in range(5):
            idx = order[k * q:(k + 1) * q] if k < 4 else order[4 * q:]
            vals = sorted(res[i] for i in idx)
            cut = vals[len(vals) // 10: -len(vals) // 10 or None]
            print(f"     Q{k+1} factor {sum(fac[i] for i in idx)/len(idx):.3f}  real/proy {sum(cut)/len(cut):.3f}  "
                  f"suma real {sum(sub[i]['act'][st] for i in idx)} vs proy {sum(sub[i]['p'][st]['mean'] for i in idx):.0f}")
        mk = [x for x in sub if x["p"][st].get("market")]
        if not mk:
            continue
        dates = sorted({x["date"] for x in mk})
        half = dates[len(dates) // 2]
        print(f"   log-loss sobre la línea de la casa (n={len(mk)}; mitades por fecha, corte {half}):")
        for K in KS:
            out = []
            for part in (lambda x: x["date"] < half, lambda x: x["date"] >= half, lambda x: True):
                L, M = [], []
                for x in mk:
                    if not part(x):
                        continue
                    line = x["p"][st]["market"]["line"]
                    if x["act"][st] == line:
                        continue
                    m = 1 + K * (x[key] - 1)
                    L.append(ll(p_over(x["p"][st]["ladder"], line, m), int(x["act"][st] > line)))
                    M.append(abs(x["act"][st] - x["p"][st]["mean"] * m))
                out.append((sum(L) / len(L), sum(M) / len(M), len(L)))
            print(f"     K={K:<4}  ll 1.ª {out[0][0]:.4f}  2.ª {out[1][0]:.4f}  total {out[2][0]:.4f}   MAE {out[2][1]:.3f}")
    json.dump([dict(n=x["p"]["name"], t=x["team"], o=x["opp"], d=x["date"], fpn=round(x["fpn"], 4), f3=round(x["f3"], 4),
                    team3=round(x["team3"], 4)) for x in rows], open("/tmp/bt/bt_zonas_rows.json", "w"))


if __name__ == "__main__":
    main(*sys.argv[1:])

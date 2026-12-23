"""Backtest de la soñadora por partido (nba/por_partido.py) con lo ya publicado: cuotas X+ reales de Rushbet / BetPlay
y simulaciones de antes de cada partido (docs/data/<id>.json), liquidado con el box score.

    python nba/backtests/bt_por_partido.py [DESDE] [HASTA]
"""
import glob
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(HERE, "nba"))
import build_site  # noqa: E402,F401  (le da a por_partido los partidos de cada jugador)
import por_partido as PP  # noqa: E402


def main():
    a, b = (sys.argv[1:] + ["2026-12-03", "2099"][len(sys.argv) - 1:])[:2]
    days = {}
    for f in sorted(glob.glob(os.path.join(HERE, "docs", "data", "20*-at-*.json"))):
        d = os.path.basename(f)[:10]
        if a <= d <= b:
            r = json.load(open(f, encoding="utf-8"))
            if r.get("result"):
                days.setdefault(d, []).append(r)
    allp, sh, full, pairs = [], [], [], []
    for d, rs in days.items():
        act = {(r["id"], p["name"]): p.get("actual") for r in rs for p in r["summary"]["players"]}
        pl = PP.build(rs)
        if not pl:
            print(d, len(rs), "partidos: sin combinada")
            continue
        for l in pl["legs"]:
            x = act[(l["gid"], l["player"])]
            l["result"] = "push" if not x or not x.get("min") else "won" if x[l["stat"]] > l["line"] else "lost"
        PP.settle_short(pl)
        rr = [l["result"] for l in pl["legs"]]
        full.append(math.prod(l["dec"] for l in pl["legs"] if l["result"] != "push") - 1 if "lost" not in rr else -1)
        sh.append(pl["short"])
        allp += pl["legs"]
        pairs += pl["pairs"]
        print(d, len(rs), "partidos:", f"{rr.count('won')}/{len(rr)} picks, combinada de {pl['short']['n']} a {pl['short']['dec']}: "
              f"{pl['short']['result']}, todos a {pl['dec']}: {'won' if full[-1] > 0 else 'lost'}")
    k = [l for l in allp if l["result"] != "push"]
    w = sum(l["result"] == "won" for l in k)
    print(f"picks {w}-{len(k) - w} ({w / len(k):.1%}, decía {sum(l['p'] for l in k) / len(k):.1%}), "
          f"{sum(l['dec'] - 1 if l['result'] == 'won' else -1 for l in k):+.2f} u")
    print(f"combinada del día {sum(s['result'] == 'won' for s in sh)}-{sum(s['result'] == 'lost' for s in sh)}, "
          f"{sum(s['units'] for s in sh):+.2f} u, prob. media {sum(s['p'] for s in sh) / len(sh):.1%}")
    print(f"por partido {sum(s['result'] == 'won' for s in pairs)}-{sum(s['result'] == 'lost' for s in pairs)}, "
          f"{sum(s['units'] for s in pairs):+.2f} u")
    print(f"todos juntos {sum(u > 0 for u in full)}-{sum(u < 0 for u in full)}, {sum(full):+.2f} u")


if __name__ == "__main__":
    main()

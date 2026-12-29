"""
Prueba de los dos minutos, EN OBSERVACIÓN (29-dic, aprobada por Nicolas; idea de las guías de DCRACKS): ¿el pick
seguiría teniendo valor si los minutos salen dos en contra? Más: el jugador juega 2 minutos menos. Menos: 2 más.

No quita, ordena ni cambia ningún pick ni se enseña en la web: solo guarda en cada prop b["m2"] = {p, ev, ok}
(probabilidad y EV con los 2 minutos en contra; ok = sigue con EV >= 0) para medir si los que aguantan van mejor.
Usa las mismas simulaciones del partido, con un generador aleatorio propio (no mueve las del modelo): cada simulación
pierde o gana la parte de su estadística que toca a 2 de sus minutos. La casa no cambia y el modelo pesa MKT_W.

Punto de partida (4 al 28-dic, picks con valor de pts/reb/ast/triples, cálculo aproximado): los que aguantan 90, 61%,
+1,5 u; los que no 74, 53%, -9,4 u. Regla fijada antes de medir: comparar los picks publicados que aguantan con los que
no, desde el 30-dic; las demás props con EV >= 0 son la comprobación.
Uso: python nba/dos_min.py [DESDE] [HASTA]
"""
import glob, json, os, sys, zlib
import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MINUTES = 2.0
SKIP = ("dd", "td")  # sí / no: no se pueden repartir por minutos


def _p(x, line, side):
    """Prob. de ganar la apuesta sin contar los empates con la línea."""
    win = (x > line).mean() if side == "over" else (x < line).mean()
    push = (x == line).mean()
    return float(win / (1 - push)) if push < 1 else 0.0


def mark(s, bets, seed, w):
    for b in bets:
        d = s["players"].get(b.get("player"))
        if b["kind"] != "prop" or b.get("alt") or b.get("p_mkt") is None or b.get("side") not in ("over", "under") \
                or b.get("stat") in SKIP or not d or b["stat"] not in d["draws"]:
            continue
        on = d["draws"]["min"] > 0
        x, mn = np.asarray(d["draws"][b["stat"]])[on].astype(int), np.asarray(d["draws"]["min"])[on]
        if not len(x):
            continue
        rng = np.random.default_rng(zlib.crc32(f"{seed}|{b['player']}|{b['stat']}|{b['side']}".encode()))
        moved = rng.binomial(x, np.minimum(MINUTES / mn, 1.0))
        y = x - moved if b["side"] == "over" else x + moved
        p = min(max(b["p"] + w * (_p(y, b["line"], b["side"]) - _p(x, b["line"], b["side"])), 0.0), 1.0)
        ev = p * b["dec"] - 1
        b["m2"] = dict(p=round(p, 3), ev=round(ev, 3), ok=bool(ev >= 0))
    return bets


def report(since="2026-12-30", until="9999"):
    out = {}
    for f in sorted(glob.glob(os.path.join(HERE, "docs", "data", "20??-??-??-*-at-*.json"))):
        if not since <= os.path.basename(f)[:10] <= until:
            continue
        for b in json.load(open(f)).get("bets", []):
            if not b.get("m2") or b.get("result") not in ("won", "lost") or not (b.get("value") or b["ev"] >= 0):
                continue
            won = b["result"] == "won"
            out.setdefault((not b.get("value"), not b["m2"]["ok"]), []).append((won, b["dec"] - 1 if won else -1, b["p"]))
    for (rest, fails), v in sorted(out.items()):
        v = np.array(v, float)
        print(f"{'otras props con EV >= 0' if rest else 'picks con valor':24s} {'NO aguantan' if fails else 'aguantan':12s} "
              f"{len(v):4d}  acierto {v[:, 0].mean():.1%} (decía {v[:, 2].mean():.1%})  {v[:, 1].sum():+.1f} u  ROI {v[:, 1].mean():+.1%}")
    if not out:
        print("Aún no hay props liquidadas con la prueba de los dos minutos.")


if __name__ == "__main__":
    report(*sys.argv[1:3])

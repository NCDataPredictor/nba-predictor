"""Feed liviano para el widget de iPhone (16-dic, pedido de Nicolas): docs/data/widget.json.

index.json pesa >10 MB y el widget solo puede bajar 512 KB, así que build_site.py escribe aquí los picks con valor
de las dos últimas jornadas (ordenados por EV, como la portada) con lo justo para mostrarlos. Las bajas de última
hora NO se aplican aquí: el widget baja también docs/data/bajas.json y quita a esos jugadores, igual que la web.
El pick del día lo elige el widget con la misma regla que la web (POTD_MIN_P = 0.55 en docs/index.html).
"techo" (16-dic) alimenta el segundo widget, "Techo alto": las líneas de ceil_top de la última jornada y cuántas pasaron
en las anteriores (solo liga regular, como la portada).
"""
import json
import os

KEYS = ("label", "player", "team", "stat", "side", "line", "dec", "p", "ev", "result", "actual")
CEIL_KEYS = ("player", "team", "stat", "p", "dec_min", "main", "mean", "l10", "gid", "game", "actual", "result")


def ceilings(games, ceil_top):
    """Techo alto del día para el widget: líneas de la última jornada y récord de las anteriores (None si no hay)."""
    if not games or not ceil_top:
        return None
    day = max(g["date"] for g in games)
    cup = {g["id"] for g in games if g.get("competition") == "cup"}
    lines = []
    for l in ceil_top.get(day) or []:
        x = {k: l[k] for k in CEIL_KEYS if l.get(k) is not None}
        x.update(k=round(l["line"] + 0.5), tip=l.get("tip_et"), cup=l["gid"] in cup)
        if l.get("noline"):
            x.pop("main", None)  # sin línea de la casa en nuestras fuentes
        lines.append(x)
    prev = []
    for d in sorted(ceil_top):
        done = [l for l in ceil_top[d] if d < day and l.get("result") and l["gid"] not in cup]
        if done:
            prev.append(dict(date=d, won=sum(l["result"] == "won" for l in done), n=len(done)))
    return dict(date=day, lines=lines, prev=prev)


def build(games, out_dir, generated, min_p=0.55, ceil_top=None):
    dates = sorted({g["date"] for g in games})[-2:]
    days = []
    for d in reversed(dates):
        todays = [g for g in games if g["date"] == d]
        picks = []
        for g in todays:
            for b in g.get("value_bets") or []:
                x = {k: b[k] for k in KEYS if b.get(k) is not None}
                x.update(gid=g["id"], game=f"{g['away']} @ {g['home']}", tip=g.get("tip_et"),
                         cup=g.get("competition") == "cup")
                picks.append(x)
        picks.sort(key=lambda x: -x.get("ev", 0))
        days.append(dict(date=d, games=len(todays), played=sum(1 for g in todays if g.get("result")), picks=picks))
    out = dict(generated=generated, min_p=min_p, site="https://ncdatapredictor.pages.dev/nba/", days=days)
    techo = ceilings(games, ceil_top)
    if techo:
        out["techo"] = techo
    with open(os.path.join(out_dir, "widget.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

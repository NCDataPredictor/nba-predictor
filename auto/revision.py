"""
Autopiloto NBA: revisión de bajas y cuotas de los partidos de HOY que aún no empiezan (sin sesiones de Claude).

Uso:
    python auto/revision.py 2026-12-03 [--label "Revisión 18:15 ET"]

Compara slates/<fecha>.json con lo actual:
  - parte de ESPN (OUT nuevo, vuelve a jugar, duda nueva o que cambió >= 0.2)
  - cuotas de DraftKings vía ESPN (spread o total >= 1 punto, ML >= 15 céntimos americanos)
  - props de scoresandodds: línea movida de un jugador con pick publicado
Si algo cambió: anota las bajas en docs/data/bajas.json (bajas.py), actualiza el slate y las cuotas, re-simula solo
los partidos pendientes (build_slate + build_site --stage pregame) y deja los avisos (avisos.py snap/diff).
Código de salida: 0 = re-simuló, 4 = sin cambios, 5 = sin partidos pendientes. No hace commit (lo hace la acción).
"""
import json, os, subprocess, sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "auto"))
sys.path.insert(0, HERE)
import manana as M  # noqa: E402

PY = sys.executable


def run(*a, soft=False):
    r = subprocess.run([PY, *a], cwd=HERE, capture_output=True, text=True)
    if r.returncode and soft:  # p. ej. bajas.py con un jugador que no estaba en la rotación publicada
        print("  (aviso)", (r.stdout + r.stderr).strip()[-300:])
        return ""
    if r.returncode:
        print(r.stdout[-2000:], r.stderr[-2000:])
        raise SystemExit(f"falló: {' '.join(a)}")
    return r.stdout


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    date = args[0]
    now = datetime.now(timezone.utc).astimezone(M.ET)
    label = sys.argv[sys.argv.index("--label") + 1] if "--label" in sys.argv else f"Revisión {now:%H:%M} ET"
    if label in args:
        args.remove(label)
    sp = os.path.join(HERE, "slates", f"{date}.json")
    if not os.path.exists(sp):
        print(f"No hay slates/{date}.json")
        return 5
    sl = json.load(open(sp, encoding="utf-8"))
    tip = lambda g: datetime.fromisoformat(f"{date}T{g['tip_et']}:00").replace(tzinfo=M.ET)  # noqa: E731
    pend = [g for g in sl["games"] if tip(g) > now + timedelta(minutes=5)]
    if not pend:
        print("Sin partidos por empezar.")
        return 5
    print(f"{label}: {len(pend)} partidos pendientes: " + ", ".join(f"{g['away']}@{g['home']}" for g in pend))
    run("avisos.py", "snap", date)

    import csv
    cur = list(csv.DictReader(open(os.path.join(HERE, "raw", date, "cur.csv"), encoding="utf-8")))
    cur_names = {M.norm(r["Player"]): r["Player"] for r in cur}
    teams = {t for g in pend for t in (g["away"], g["home"])}
    out, gtd, notes = M.injuries(date, teams, cur_names)
    live = {f"{g['away']}@{g['home']}": g for g in M.schedule(date)}
    changes, resim, new_out, back = [], [], [], []
    stamp = f"{now:%H:%M} ET"
    for g in pend:
        key = f"{g['away']}@{g['home']}"
        ch = []
        o_new = set(out.get(g["away"], []) + out.get(g["home"], []))
        o_old = set(g.get("out", []))
        for n in sorted(o_new - o_old):
            ch.append(f"{n} OUT")
            new_out.append((n, key))
        for n in sorted(o_old - o_new):
            if n not in (g.get("gtd") or {}):  # ya no figura como baja en ESPN
                ch.append(f"{n} vuelve")
                back.append(n)
        gt_new = {**gtd.get(g["away"], {}), **gtd.get(g["home"], {})}
        gt_old = g.get("gtd") or {}
        for n in set(gt_new) | set(gt_old):
            a, b = gt_old.get(n, 1.0), gt_new.get(n, 0.0 if n in o_new else 1.0)
            if abs(a - b) >= 0.2 and not (n in o_new and n not in o_old):
                ch.append(f"{n} duda {a:.2f}→{b:.2f}")
        mk_new, mk_old = (live.get(key) or {}).get("market") or {}, g.get("market") or {}
        for k, thr in (("spread_home", 1.0), ("total", 1.0)):
            if k in mk_new and k in mk_old and abs(mk_new[k] - mk_old[k]) >= thr:
                ch.append(f"{k} {mk_old[k]}→{mk_new[k]}")
        for k in ("ml_home", "ml_away"):
            if k in mk_new and k in mk_old and abs(mk_new[k] - mk_old[k]) >= 15:
                ch.append(f"{k} {mk_old[k]}→{mk_new[k]}")
        if ch:
            g["out"] = sorted(o_new | (o_old - set(back)))
            g["gtd"] = {n: p for n, p in gt_new.items() if n not in g["out"]}
            g["adj"] = {t: a for t in (g["away"], g["home"])
                        if (a := M.roster_adj(t, [n for n in g["out"] if any(r["Player"] == n and r["Team"] == t for r in cur)],
                                              gtd.get(t, {}), cur))}
            if all(k in mk_new for k in ("ml_home", "spread_home", "total")):
                g["market"] = mk_new
            g.setdefault("notes", []).append(f"{label}: " + "; ".join(ch))
            changes.append(f"{key}: " + "; ".join(ch))
            resim.append(g)

    # props: línea movida de un jugador con pick publicado en un partido pendiente
    pl_new, _ = M.sao_props(date, pend, cur_names)
    pick_players = set()
    for g in pend:
        p = os.path.join(HERE, "docs", "data", f"{date}-{g['away']}-at-{g['home']}.json")
        if os.path.exists(p):
            for b in json.load(open(p, encoding="utf-8")).get("model_picks") or []:
                if b.get("player"):
                    pick_players.add((b["player"], b.get("stat")))
    moved = []
    for (n, st) in pick_players:
        a, b = (sl["prop_lines"].get(n) or {}).get(st), (pl_new.get(n) or {}).get(st)
        if a and b and a[0] != b[0]:
            moved.append(f"{n} {st} {a[0]}→{b[0]}")
    for n, stats in pl_new.items():  # refresca todas las líneas de los pendientes
        sl["prop_lines"].setdefault(n, {}).update(stats)
    if moved:
        changes.append("props: " + "; ".join(moved))
        for g in pend:
            if g not in resim:
                resim.append(g)

    if not changes:
        print(f"{label}: sin cambios en bajas ni cuotas.")
        return 4
    print("\n".join(changes))
    for n, key in new_out:
        run("bajas.py", "add", date, n, "--note", "parte de ESPN", "--source", f"ESPN {stamp} (autopiloto)", soft=True)
    for n in back:
        run("bajas.py", "rm", date, n, soft=True)
    json.dump(sl, open(sp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    op = os.path.join(HERE, "odds", f"{date}.json")
    od = json.load(open(op, encoding="utf-8")) if os.path.exists(op) else {"date": date, "games": {}}
    for key, g in live.items():
        if g.get("_book"):
            books = [b for b in od["games"].get(key, {}).get("books", []) if not b["book"].endswith("(ESPN)")]
            od["games"].setdefault(key, {})["books"] = [g["_book"]] + books
    json.dump(od, open(op, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    run("db/build_db.py")
    run("build_slate.py", f"slates/{date}.json", "40000")
    ids = [f"{date}_{g['away']}@{g['home']}" for g in resim]
    print(run("build_site.py", *ids, "--sims", "40000", "--stage", "pregame", "--for", date)[-1500:])
    print(run("avisos.py", "diff", date, "--label", label)[-800:])
    return 0


if __name__ == "__main__":
    sys.exit(main())

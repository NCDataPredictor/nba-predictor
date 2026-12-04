"""
"Roles y estilos" (pedido de Nicolas, 4-dic): uso del balón (USG%) y rol real en cancha de cada jugador de la
rotación, más sus tipos de jugada (Synergy) frente a lo que concede la defensa rival en cada uno. Solo web: no
cambia la simulación ni los picks.

Entrada: datos/roles/<fecha>.json (pc/tarea_pc.py roles, desde el PC; se usa el más reciente <= fecha del partido),
docs/data/<id>.json (rotación proyectada) y db/rankings_latest.json (play types defensivos de cada equipo).
Salida: docs/data/roles/<id>.json.

Posición en cancha (fpos, 1 = base ... 5 = pívot): 3 − manejo + interior, con
  manejo   = 0,5·z(% de asistencias) + 0,3·z(segundos con el balón por minuto) + 0,2·z(penetraciones por minuto)
  interior = 0,6·z(% de rebotes) + 0,4·z(toques en la pintura y el poste por minuto)
(z contra los jugadores de la liga con 150+ minutos). Entre los cinco titulares, el de fpos más baja hace de base,
el siguiente de escolta, etc. (fslot). Así LeBron (PF en la lista) sale como armador si es quien más crea.

    python nba/roles_view.py [fecha ...]     (sin fechas: todas las jornadas con roles disponibles)
"""
import glob, json, os, sys, unicodedata, re

import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raíz del repo
OUT = os.path.join(HERE, "docs", "data", "roles")
SLOTS = ("PG", "SG", "SF", "PF", "C")
PT = ["Isolation", "Transition", "PRBallHandler", "PRRollman", "Postup", "Spotup", "Handoff", "Cut", "OffScreen",
      "OffRebound"]
MIN_TOT = 150  # minutos de temporada para entrar en la referencia de la liga
POS_NUM = {"PG": 1, "SG": 2, "SF": 3, "PF": 4, "C": 5, "G": 1.5, "F": 3.5}


def _key(n):
    n = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n.replace("-", " "))
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def roles_file(date):
    fs = sorted(f for f in glob.glob(os.path.join(HERE, "datos", "roles", "????-??-??.json")) if os.path.basename(f)[:10] <= date)
    return fs[-1] if fs else None


def listed_num(pos):
    parts = [POS_NUM[x] for x in (pos or "SF").replace("/", "-").split("-") if x in POS_NUM]
    return sum(parts) / len(parts) if parts else 3


class League:
    def __init__(self, path):
        self.R = json.load(open(path))
        P = self.R["players"]
        self.by_name = {_key(p["name"]): p for p in P.values() if p.get("name")}
        for p in P.values():  # MIN de nba.com viene por partido; penetraciones, toques y tiempo con balón, totales
            p["_mt"] = (p.get("min") or 0) * (p.get("gp") or 0)
            m = max(p["_mt"], 1)
            p["_poss_min"] = (p.get("time_of_poss") or 0) * 60 / m
            p["_drv_min"] = (p.get("drives") or 0) / m
            p["_in_min"] = ((p.get("paint_touches") or 0) + (p.get("post_touches") or 0)) / m
        ref = [p for p in P.values() if p["_mt"] >= MIN_TOT]
        self.mu, self.sd = {}, {}
        for k in ("ast_pct", "_poss_min", "_drv_min", "reb_pct", "_in_min", "usg_pct"):
            v = np.array([p.get(k) or 0 for p in ref], float)
            self.mu[k], self.sd[k] = float(v.mean()), float(v.std() or 1)
        self.n_ref = len(ref)

    def z(self, p, k):
        return ((p.get(k) or 0) - self.mu[k]) / self.sd[k]

    def fpos(self, p):
        h = 0.5 * self.z(p, "ast_pct") + 0.3 * self.z(p, "_poss_min") + 0.2 * self.z(p, "_drv_min")
        b = 0.6 * self.z(p, "reb_pct") + 0.4 * self.z(p, "_in_min")
        return float(np.clip(3 - h + b, 1, 5))


def tags(p):
    pt = p.get("pt") or {}
    tot = sum(v[0] for v in pt.values()) or 1
    sh = {k: v[0] / tot for k, v in pt.items()}
    m = max(p.get("_mt") or 0, 1)
    out = []
    if (p.get("ast_pct") or 0) >= 0.25:
        out.append("Armador")
    if sh.get("PRBallHandler", 0) + sh.get("Isolation", 0) >= 0.35:
        out.append("Crea su tiro")
    if sh.get("Postup", 0) >= 0.15:
        out.append("Juega de espaldas")
    if sh.get("PRRollman", 0) + sh.get("Cut", 0) + sh.get("OffRebound", 0) >= 0.40:
        out.append("Finalizador")
    if sh.get("Spotup", 0) + sh.get("OffScreen", 0) + sh.get("Handoff", 0) >= 0.40:
        out.append("Tirador")
    if (p.get("drives") or 0) / m * 36 >= 11:
        out.append("Penetrador")
    if (p.get("reb_pct") or 0) >= 0.15:
        out.append("Reboteador")
    return out or ["Complemento"]


def view(gid, L, R, lg_def):
    d = json.load(open(os.path.join(HERE, "docs", "data", f"{gid}.json")))
    g, rot = d["game"], d.get("rotation") or {}
    proj = {p["name"]: p for p in d["summary"]["players"]}
    teams = {}
    for t, o in ((g["away"], g["home"]), (g["home"], g["away"])):
        rows = []
        for r in rot.get(t, []):
            if r.get("role") == "reserva" or (r.get("min") or 0) < 8:
                continue
            p = L.by_name.get(_key(r["name"]))
            if not p or not p.get("min"):
                continue
            gp = max(p.get("gp") or 1, 1)
            pt = p.get("pt") or {}
            tot = sum(v[0] for v in pt.values()) or 0
            plays = []
            for k, (poss, ppp, _) in sorted(pt.items(), key=lambda kv: -kv[1][0]):
                if not tot or poss / tot < 0.08 or poss < 10:
                    continue
                dd = (((R or {}).get("teams", {}).get(o, {}).get("play_types") or {}).get(f"{k}|def") or {})
                dd = dd.get("blend") or dd.get((R or {}).get("season")) or {}
                plays.append(dict(play=k, share=round(poss / tot, 3), ppp=round(ppp, 2), poss_pg=round(poss / gp, 1),
                                  def_ppp=round(dd["ppp"], 2) if dd.get("ppp") is not None else None,
                                  def_rank=dd.get("ppp_rank"), lg_def=lg_def.get(k)))
            m = p["min"]
            rows.append(dict(
                name=r["name"], pos=r.get("pos") or (proj.get(r["name"]) or {}).get("pos"), slot=r.get("slot"),
                starter=r.get("role") == "titular", min=r.get("min"), gp=p.get("gp"), mpg=round(m, 1),
                usg=p.get("usg_pct"), usg10=p.get("usg_pct10"), ast_pct=p.get("ast_pct"), reb_pct=p.get("reb_pct"),
                ts=p.get("ts_pct"), drives=round((p.get("drives") or 0) / gp, 1),
                drive_pts=round((p.get("drive_pts") or 0) / gp, 1), drive_ast=round((p.get("drive_ast") or 0) / gp, 1),
                touches=round((p.get("touches") or 0) / gp, 1), poss_sec=round(p["_poss_min"] * m, 0),
                paint=round(((p.get("paint_touches") or 0) + (p.get("post_touches") or 0)) / gp, 1),
                pot_ast=round((p.get("potential_ast") or 0) / gp, 1),
                fpos=round(L.fpos(p), 2), listed=round(listed_num(r.get("pos")), 1), tags=tags(p), plays=plays[:4]))
        st = sorted([x for x in rows if x["starter"]], key=lambda x: x["fpos"])
        if len(st) == 5:
            for i, x in enumerate(st):
                x["fslot"] = SLOTS[i]
        # parte del uso del equipo: USG% × minutos proyectados (suma 100% en la rotación)
        tot_u = sum((x["usg"] or 0) * (x["min"] or 0) for x in rows) or 1
        for x in rows:
            x["use_share"] = round((x["usg"] or 0) * (x["min"] or 0) / tot_u, 3)
        rows.sort(key=lambda x: (not x["starter"], -(x["use_share"])))
        teams[t] = dict(vs=o, rows=rows)
    return dict(date=g["date"], src=os.path.basename(roles_file(g["date"]) or "")[:10], season=L.R.get("season"),
                league=dict(usg=round(L.mu["usg_pct"], 3), ast_pct=round(L.mu["ast_pct"], 3), n=L.n_ref), teams=teams)


def build(dates=None):
    rk = os.path.join(HERE, "datos", "db", "rankings_latest.json")
    R = json.load(open(rk)) if os.path.exists(rk) else None
    lg_def = {}
    if R:
        for k in PT:
            v = [((T.get("play_types") or {}).get(f"{k}|def") or {}) for T in R["teams"].values()]
            v = [(x.get("blend") or x.get(R["season"]) or {}).get("ppp") for x in v]
            v = [x for x in v if x is not None]
            if v:
                lg_def[k] = round(float(np.mean(v)), 3)
    os.makedirs(OUT, exist_ok=True)
    cache, n = {}, 0
    for f in sorted(glob.glob(os.path.join(HERE, "docs", "data", "????-??-??-*-at-*.json"))):
        gid = os.path.basename(f)[:-5]
        date = gid[:10]
        if dates and date not in dates:
            continue
        rf = roles_file(date)
        if not rf:
            continue
        L = cache.get(rf) or cache.setdefault(rf, League(rf))
        try:
            v = view(gid, L, R, lg_def)
        except Exception as e:  # noqa: BLE001
            print(f"roles {gid}: {e}")
            continue
        if not any(T["rows"] for T in v["teams"].values()):
            continue
        json.dump(v, open(os.path.join(OUT, f"{gid}.json"), "w"), ensure_ascii=False, separators=(",", ":"))
        n += 1
    print(f"roles: {n} partidos")


if __name__ == "__main__":
    build(set(sys.argv[1:]) or None)

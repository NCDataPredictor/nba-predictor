"""
Tarea del PC de Nicolas (Programador de tareas de Windows), SIN Claude: baja lo que solo se puede bajar desde ese PC
(GitHub Actions recibe 403 de stats.nba.com y de Betano CO) y lo sube a main.

Uso (desde la carpeta del repo, con el venv .venv-auto que tiene requests y nba_api):
    python pc/tarea_pc.py rankings [--fecha 2026-12-04] [--sin-push]
    python pc/tarea_pc.py betano   [--fecha 2026-12-04] [--sin-push]
    python pc/tarea_pc.py tracking [--fecha 2026-12-04] [--sin-push]   (también corre dentro de "rankings")
    python pc/tarea_pc.py roles    [--fecha 2026-12-04] [--sin-push] [--hist 2026-11-09,2026-11-16]  (también en "rankings")
    python pc/tarea_pc.py zonas    [--fecha 2026-12-04] [--sin-push]   (también en "rankings")
    python pc/tarea_pc.py jugadas  [--fecha 2026-12-04] [--sin-push] [--max 500]   (también en "rankings")

rankings: las 54 peticiones de nba/fuentes/fetch_nbacom.js (una a una, 1,5 s entre cada una; stats.nba.com bloquea la IP si
          recibe ráfagas) -> datos/db/raw/<fecha>/page_dump.txt -> `python nba/fuentes/ingest_dump.py <fecha> --no-build` (sumas de
          control) -> commit de db/raw/<fecha>/ (sin page_dump.txt ni ptw/shw). team_pergame/opp_pergame (B-Ref) y el
          DvP se heredan del snapshot anterior; la sesión de la mañana pone los de B-Ref del día.
betano:   props O/U de jugador de los partidos NBA de <fecha> (hora del Este) desde la API pública de betano.co, SOLO
          LECTURA (sin cookies ni cuenta) -> odds/props/<fecha>_CO.json {jugador: {stat: [línea, over, under]}} con
          cuotas americanas y la línea principal (cuotas más parejas), el formato que usan compare_books.py y la
          regla P de build_site.py. Además las escaleras "N+" (27+ puntos...) -> odds/props/<fecha>_COX.json
          {jugador: {stat: [[N, cuota decimal], ...]}}, para la soñadora por partido (nba/por_partido.py).
tracking: 4 consultas leaguedashptstats (Passing/Rebounding, últimos 10 y temporada) -> tracking/<fecha>.csv para el
          modelo 1.8.2 (asistencias potenciales y oportunidades de rebote); lista antes de las 10:30 Bogotá.
roles:    uso (USG%), % de asistencias/rebotes, penetraciones, toques y play types por jugador -> datos/roles/<fecha>.json
          (sección "Roles y estilos" del Análisis y backtest de posición funcional); ~17 consultas.
zonas:    tiros de la temporada por equipo (shotchartdetail, 30 consultas) -> datos/zonas/<temporada>.json con los tiros
          de cada jugador en cada partido por zona (aro, pintura, media, triple de esquina, triple frontal), para el
          mapa de zonas con/sin un compañero de la ficha de jugador (15-dic). También corre dentro de "rankings".
jugadas:  jugada a jugada (playbyplayv3) de los partidos que falten -> datos/zonas/ar_<temporada>.json: por partido y
          jugador, sus asistencias según la zona del tiro que asistió y sus rebotes según la zona del tiro fallado
          (ofensivos/defensivos). La primera vez baja toda la temporada (~430 consultas, ~12 min); luego ~10 al día.
          También corre dentro de "rankings", al final.
Siempre: git pull --rebase antes, commit "NCData PC" y push a main (4 intentos). Registro en pc/logs/ (no se sube).
"""
import json, math, os, shutil, subprocess, sys, time
from datetime import datetime, timedelta, timezone

import requests

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.abspath(__file__), "rb") as _f:
    SELF = _f.read()  # para notar si el git pull trajo una versión nueva de este script
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001  (Windows sin tzdata: aproximación EST)
    ET = timezone(timedelta(hours=-5))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
LOG = []


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.append(f"{datetime.now():%H:%M:%S} {s}")


def git(*a, check=True):
    r = subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"git {' '.join(a)} falló: {r.stdout}{r.stderr}")
    return r


def publish(paths, msg):
    git("add", "-A", "--", *paths)
    if not git("diff", "--cached", "--quiet", check=False).returncode:
        log("Sin cambios que subir.")
        return
    git("-c", "user.name=NCData PC", "-c", "user.email=pc@ncdatapredictor.local", "commit", "-q", "-m", msg)
    for i in range(4):
        if not git("push", "-q", "origin", "HEAD:main", check=False).returncode:
            log("Subido a main:", msg)
            return
        time.sleep(5 * (i + 1))
        git("pull", "-q", "--rebase", "origin", "main", check=False)
    raise SystemExit("No se pudo hacer push a main.")


# ---------------------------------------------------------------- rankings (port de nba/fuentes/fetch_nbacom.js)
SEASONS = ["2026-27", "2025-26"]
PT = ["Isolation", "Transition", "PRBallHandler", "PRRollman", "Postup", "Spotup", "Handoff", "Cut", "OffScreen",
      "OffRebound"]
Z = ["Restricted Area", "In The Paint (Non-RA)", "Mid-Range", "Corner 3", "Above the Break 3"]
ZS = ["RA", "PaintNonRA", "MidRange", "Corner3", "ATB3"]
BASE = "https://stats.nba.com/stats/"


def dash(s, mt):
    return (f"{BASE}leaguedashteamstats?Conference=&DateFrom=&DateTo=&Division=&GameScope=&GameSegment=&Height="
            f"&ISTRound=&LastNGames=0&LeagueID=00&Location=&MeasureType={mt}&Month=0&OpponentTeamID=0&Outcome="
            f"&PORound=0&PaceAdjust=N&PerMode=PerGame&Period=0&PlayerExperience=&PlayerPosition=&PlusMinus=N&Rank=N"
            f"&Season={s}&SeasonSegment=&SeasonType=Regular%20Season&ShotClockRange=&StarterBench=&TeamID=0&TwoWay=0"
            f"&VsConference=&VsDivision=")


def shots(s, mt):
    return (f"{BASE}leaguedashteamshotlocations?Conference=&DateFrom=&DateTo=&DistanceRange=By%20Zone&Division="
            f"&GameScope=&GameSegment=&LastNGames=0&LeagueID=00&Location=&MeasureType={mt}&Month=0&OpponentTeamID=0"
            f"&Outcome=&PORound=0&PaceAdjust=N&PerMode=PerGame&Period=0&PlayerExperience=&PlayerPosition=&PlusMinus=N"
            f"&Rank=N&Season={s}&SeasonSegment=&SeasonType=Regular%20Season&ShotClockRange=&StarterBench=&TeamID=0"
            f"&VsConference=&VsDivision=")


def pt(s, t, g):
    return (f"{BASE}synergyplaytypes?LeagueID=00&PerMode=PerGame&PlayType={t}&PlayerOrTeam=T"
            f"&SeasonType=Regular%20Season&SeasonYear={s}&TypeGrouping={g}")


def stats_headers():
    try:  # las mismas cabeceras que usa la librería nba_api
        from nba_api.stats.library.http import STATS_HEADERS
        return dict(STATS_HEADERS)
    except Exception:  # noqa: BLE001
        return {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Referer": "https://www.nba.com/",
                "Origin": "https://www.nba.com", "x-nba-stats-origin": "stats", "x-nba-stats-token": "true"}


def fmt(v):
    if isinstance(v, float):
        v = round(v, 4)
        return str(int(v)) if v == int(v) else repr(v)
    return "" if v is None else str(v)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def csum(lines, i):
    return round(sum(num(l.split(",")[i]) for l in lines), 3)


def fetch_rankings(date):
    jobs = []
    for s in SEASONS:
        for mt in ("Base", "Advanced", "Misc", "Opponent", "Scoring"):
            jobs.append((f"{s}|dash|{mt}", dash(s, mt)))
        jobs += [(f"{s}|shots|Base", shots(s, "Base")), (f"{s}|shots|Opponent", shots(s, "Opponent"))]
        for t in PT:
            for g in ("offensive", "defensive"):
                jobs.append((f"{s}|pt|{t}|{g}", pt(s, t, g)))
    H, R, errs = stats_headers(), {}, []
    ses = requests.Session()
    for n, (k, u) in enumerate(jobs, 1):
        for a in range(2):
            try:
                r = ses.get(u, headers=H, timeout=30)
                r.raise_for_status()
                j = r.json()
                R[k] = j["resultSets"][0] if isinstance(j["resultSets"], list) else j["resultSets"]
                break
            except Exception as e:  # noqa: BLE001
                if a == 1:
                    errs.append(f"{k}: {e}")
                time.sleep(5)
        if errs and n <= 2:  # si la primera falla, no seguir (evita el bloqueo de 15 min)
            raise SystemExit("stats.nba.com no responde: " + "; ".join(errs))
        time.sleep(1.5)
    if errs:
        raise SystemExit(f"{len(errs)} peticiones fallaron: " + "; ".join(errs[:5]))
    log(f"stats.nba.com: {len(R)} de {len(jobs)} respuestas")

    n2a = {"LA Clippers": "LAC"}
    for k, rs in R.items():
        if "|pt|" in k:
            h = rs["headers"]
            for r in rs["rowSet"]:
                n2a[r[h.index("TEAM_NAME")]] = r[h.index("TEAM_ABBREVIATION")]
    out, cks = {}, {}
    skip = {"TEAM_ID", "TEAM_NAME", "GP", "W", "L", "W_PCT", "MIN", "CFID", "CFPARAMS"}
    for s in SEASONS:
        cols, rows = ["TEAM_ABBREVIATION", "GP"], {}
        for mt in ("Base", "Advanced", "Misc", "Opponent", "Scoring"):
            rs = R[f"{s}|dash|{mt}"]
            h = rs["headers"]
            for r in rs["rowSet"]:
                a = n2a.get(r[h.index("TEAM_NAME")], r[h.index("TEAM_NAME")])
                row = rows.setdefault(a, {"TEAM_ABBREVIATION": a, "GP": r[h.index("GP")]})
                for i, c in enumerate(h):
                    if c.endswith("_RANK") or c in skip or c.startswith("E_") or c.startswith("SP_WORK"):
                        continue
                    if c not in row:
                        row[c] = r[i]
                        if c not in cols:
                            cols.append(c)
        tl = [",".join(fmt(o.get(c)) for c in cols) for o in rows.values()]
        out[f"nbacom_team_{s}"] = "\n".join([",".join(cols)] + tl)
        cks[f"nbacom_team_{s}"] = [csum(tl, i + 1) for i in range(len(cols) - 1)]
        pr = {}
        for t in PT:
            for g in ("offensive", "defensive"):
                rs = R[f"{s}|pt|{t}|{g}"]
                h = rs["headers"]
                side = "off" if g == "offensive" else "def"
                for r in rs["rowSet"]:
                    d = pr.setdefault(f"{r[h.index('TEAM_ABBREVIATION')]},{side}", {})
                    d[t + "_f"], d[t + "_p"] = r[h.index("POSS_PCT")], r[h.index("PPP")]
        pc = [c for t in PT for c in (t + "_f", t + "_p")]
        pl = [k + "," + ",".join(fmt(pr[k].get(c)) for c in pc) for k in sorted(pr)]
        out[f"ptw_{s}"] = "\n".join(["team,side," + ",".join(pc)] + pl)
        cks[f"ptw_{s}"] = [csum(pl, i + 2) for i in range(len(pc))]
        sl = []
        for mt, side in (("Base", "off"), ("Opponent", "def")):
            rs = R[f"{s}|shots|{mt}"]
            zones = rs["headers"][0]["columnNames"]
            for r in rs["rowSet"]:
                a = n2a.get(r[1], r[1])
                vals = []
                for z in Z:
                    b = 2 + zones.index(z) * 3
                    vals += [r[b + 1], r[b + 2]]
                sl.append(a + "," + side + "," + ",".join(fmt(v) for v in vals))
        sl.sort()
        out[f"shw_{s}"] = "\n".join(["team,side," + ",".join(f"{z}_{x}" for z in ZS for x in ("fga", "pct"))] + sl)
        cks[f"shw_{s}"] = [csum(sl, 2 + i) for i in range(len(ZS) * 2)]
    return "\n".join(f"### {k}\n{v}" for k, v in out.items()) + "\n### CHECKSUMS\n" + json.dumps(cks) + "\n### END\n"


def rankings(date, push):
    raw = os.path.join(HERE, "datos", "db", "raw")
    snap = os.path.join(raw, date)
    prev = sorted(d for d in os.listdir(raw) if d < date and os.path.isdir(os.path.join(raw, d)))
    existed = os.path.isdir(snap)
    os.makedirs(snap, exist_ok=True)
    if prev:  # B-Ref (respaldo) y DvP del snapshot anterior; meta.json lo hereda ingest_dump
        for f in ("team_pergame.csv", "opp_pergame.csv", "dvp_statpick.csv"):
            src = os.path.join(raw, prev[-1], f)
            if os.path.exists(src) and not os.path.exists(os.path.join(snap, f)):
                shutil.copy(src, snap)
    open(os.path.join(snap, "page_dump.txt"), "w", encoding="utf-8").write(fetch_rankings(date))
    r = subprocess.run([sys.executable, os.path.join(HERE, "nba", "fuentes", "ingest_dump.py"), date, "--no-build"], cwd=HERE,
                       capture_output=True, text=True)
    log(r.stdout.strip(), r.stderr.strip()[-500:])
    if r.returncode:
        raise SystemExit("ingest_dump.py falló")
    meta_p = os.path.join(snap, "meta.json")
    meta = json.load(open(meta_p, encoding="utf-8"))
    meta["cutoff"] = f"NBA.com consultado {date} {datetime.now(ET):%H:%M} ET desde el PC (tarea de Windows, sin Claude)"
    if not existed:
        meta["notes"] = ("Métricas, play types y zonas de tiro de stats.nba.com (pc/tarea_pc.py). team_pergame/opp_pergame "
                         f"y DvP heredados de {prev[-1] if prev else '-'} hasta que la sesión de la mañana ponga los del día.")
    else:
        meta["notes"] = (meta.get("notes") or "") + " Métricas, play types y zonas de tiro de stats.nba.com (pc/tarea_pc.py)."
    json.dump(meta, open(meta_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for f in os.listdir(snap):  # formato de transporte: no se sube
        if f == "page_dump.txt" or f.startswith(("ptw_", "shw_")) or f == "checksums.json":
            os.remove(os.path.join(snap, f))
    if push:
        publish([f"datos/db/raw/{date}"], f"Rankings NBA.com {date} (tarea del PC, sin Claude)")


# ---------------------------------------------------------------- tracking (modelo 1.8.2)
def pts_url(mt, last_n):
    return (f"{BASE}leaguedashptstats?College=&Conference=&Country=&DateFrom=&DateTo=&Division=&DraftPick=&DraftYear="
            f"&GameScope=&Height=&LastNGames={last_n}&LeagueID=00&Location=&Month=0&OpponentTeamID=0&Outcome=&PORound=0"
            f"&PerMode=Totals&PlayerExperience=&PlayerOrTeam=Player&PlayerPosition=&PtMeasureType={mt}"
            f"&Season={SEASONS[0]}&SeasonSegment=&SeasonType=Regular%20Season&StarterBench=&TeamID=0&VsConference="
            f"&VsDivision=&Weight=")


def tracking(date, push):
    """tracking/<fecha>.csv: asistencias potenciales y oportunidades de rebote (últ. 10 y temporada), 4 consultas."""
    H, ses, R = stats_headers(), requests.Session(), {}
    for k, mt, n in (("a", "Passing", 10), ("b", "Rebounding", 10), ("c", "Passing", 0), ("d", "Rebounding", 0)):
        for a in range(2):
            try:
                r = ses.get(pts_url(mt, n), headers=H, timeout=30)
                r.raise_for_status()
                rs = r.json()["resultSets"]
                rs = rs[0] if isinstance(rs, list) else rs
                R[k] = {row[rs["headers"].index("PLAYER_ID")]: dict(zip(rs["headers"], row)) for row in rs["rowSet"]}
                break
            except Exception as e:  # noqa: BLE001
                if a == 1:
                    raise SystemExit(f"tracking {mt} {n}: {e}")
                time.sleep(5)
        time.sleep(2)
    cols = "player_id,player,team,g10,min10,ast10,pa10,reb10,rc10,g,min,ast,pa,reb,rc".split(",")
    g = lambda k, pid, c: fmt((R[k].get(pid) or {}).get(c) or 0)  # noqa: E731
    lines = [",".join(cols)]
    for pid, x in R["a"].items():
        name = str(x.get("PLAYER_NAME", "")).replace(",", " ")
        lines.append(",".join([str(pid), name, str(x.get("TEAM_ABBREVIATION", "")), g("a", pid, "GP"), g("a", pid, "MIN"),
                               g("a", pid, "AST"), g("a", pid, "POTENTIAL_AST"), g("b", pid, "REB"),
                               g("b", pid, "REB_CHANCES"), g("c", pid, "GP"), g("c", pid, "MIN"), g("c", pid, "AST"),
                               g("c", pid, "POTENTIAL_AST"), g("d", pid, "REB"), g("d", pid, "REB_CHANCES")]))
    p = os.path.join(HERE, "datos", "tracking", f"{date}.csv")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
    log(f"tracking: {len(lines) - 1} jugadores -> tracking/{date}.csv")
    if push:
        publish([f"datos/tracking/{date}.csv"], f"Tracking NBA.com {date} (tarea del PC, sin Claude)")


# ---------------------------------------------------------------- roles (uso y rol real en cancha, 4-dic)
def pdash_url(mt, last_n="0", date_to="", season=None):
    return (f"{BASE}leaguedashplayerstats?College=&Conference=&Country=&DateFrom=&DateTo={date_to}&Division="
            f"&DraftPick=&DraftYear=&GameScope=&GameSegment=&Height=&ISTRound=&LastNGames={last_n}&LeagueID=00"
            f"&Location=&MeasureType={mt}&Month=0&OpponentTeamID=0&Outcome=&PORound=0&PaceAdjust=N&PerMode=Totals"
            f"&Period=0&PlayerExperience=&PlayerPosition=&PlusMinus=N&Rank=N&Season={season or SEASONS[0]}"
            f"&SeasonSegment=&SeasonType=Regular%20Season&ShotClockRange=&StarterBench=&TeamID=0&TwoWay=0"
            f"&VsConference=&VsDivision=&Weight=")


def ppt_url(t, season=None):
    return (f"{BASE}synergyplaytypes?LeagueID=00&PerMode=Totals&PlayType={t}&PlayerOrTeam=P"
            f"&SeasonType=Regular%20Season&SeasonYear={season or SEASONS[0]}&TypeGrouping=offensive")


ADV = ("GP", "MIN", "USG_PCT", "AST_PCT", "AST_TO", "OREB_PCT", "DREB_PCT", "REB_PCT", "TS_PCT", "PACE", "POSS")


def _rs(ses, H, u, what):
    for a in range(2):
        try:
            r = ses.get(u, headers=H, timeout=30)
            r.raise_for_status()
            rs = r.json()["resultSets"]
            rs = rs[0] if isinstance(rs, list) else rs
            time.sleep(1.5)
            return [dict(zip(rs["headers"], row)) for row in rs["rowSet"]]
        except Exception as e:  # noqa: BLE001
            if a == 1:
                raise SystemExit(f"roles {what}: {e}")
            time.sleep(5)


def roles(date, push, hist=()):
    """datos/roles/<fecha>.json: uso (USG%), % de asistencias, rebotes, penetraciones, toques y play types por jugador
    (temporada y últimos 10), para la sección "Roles y estilos" y el backtest de posición funcional. ~17 consultas.
    hist: fechas YYYY-MM-DD para guardar además roles/hist/<fecha>.csv (Advanced hasta ese día, para backtests)."""
    H, ses = stats_headers(), requests.Session()
    P = {}

    def put(rows, keys, suffix=""):
        for x in rows:
            p = P.setdefault(x["PLAYER_ID"], {"name": x.get("PLAYER_NAME"), "team": x.get("TEAM_ABBREVIATION")})
            for k in keys:
                v = x.get(k)
                if v is not None:
                    p[k.lower() + suffix] = round(v, 4) if isinstance(v, float) else v

    put(_rs(ses, H, pdash_url("Advanced"), "advanced"), ADV)
    put(_rs(ses, H, pdash_url("Advanced", "10"), "advanced10"), ("GP", "MIN", "USG_PCT", "AST_PCT", "REB_PCT"), "10")
    put(_rs(ses, H, pdash_url("Base"), "base"), ("FGA", "FG3A", "FTA", "TOV", "AST", "PTS", "REB"))
    put(_rs(ses, H, pts_url("Drives", 0), "drives"), ("DRIVES", "DRIVE_PTS", "DRIVE_PASSES", "DRIVE_AST", "DRIVE_FGA"))
    put(_rs(ses, H, pts_url("Possessions", 0), "possessions"),
        ("TOUCHES", "FRONT_CT_TOUCHES", "TIME_OF_POSS", "ELBOW_TOUCHES", "POST_TOUCHES", "PAINT_TOUCHES"))
    put(_rs(ses, H, pts_url("Passing", 0), "passing"), ("PASSES_MADE", "POTENTIAL_AST"))
    for t in PT:
        for x in _rs(ses, H, ppt_url(t), f"pt {t}"):
            p = P.setdefault(x["PLAYER_ID"], {"name": x.get("PLAYER_NAME"), "team": x.get("TEAM_ABBREVIATION")})
            p.setdefault("pt", {})[t] = [x.get("POSS") or 0, round(x.get("PPP") or 0, 3), round(x.get("POSS_PCT") or 0, 4)]
    P = {str(k): v for k, v in P.items() if v.get("min")}
    out = {"date": date, "season": SEASONS[0], "fetched": f"{datetime.now(ET):%Y-%m-%d %H:%M} ET", "players": P}
    p = os.path.join(HERE, "datos", "roles", f"{date}.json")
    os.makedirs(os.path.join(HERE, "datos", "roles", "hist"), exist_ok=True)
    json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    paths = [f"datos/roles/{date}.json"]
    for d in hist:
        mdy = f"{d[5:7]}%2F{d[8:10]}%2F{d[:4]}"
        rows = _rs(ses, H, pdash_url("Advanced", date_to=mdy), f"hist {d}")
        cols = ["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", *ADV]
        lines = [",".join(c.lower() for c in cols)] + [
            ",".join(fmt(x.get(c)).replace(",", " ") for c in cols) for x in rows]
        open(os.path.join(HERE, "datos", "roles", "hist", f"{d}.csv"), "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
        paths.append(f"datos/roles/hist/{d}.csv")
    log(f"roles: {len(P)} jugadores -> datos/roles/{date}.json" + (f" + {len(hist)} históricos" if hist else ""))
    if push:
        publish(paths, f"Roles y uso NBA.com {date} (tarea del PC, sin Claude)")


# ---------------------------------------------------------------- zonas de tiro por partido (15-dic)
TEAM_IDS = {"ATL": 37, "BOS": 38, "CLE": 39, "NOP": 40, "CHI": 41, "DAL": 42, "DEN": 43, "GSW": 44, "HOU": 45, "LAC": 46,
            "LAL": 47, "MIA": 48, "MIL": 49, "MIN": 50, "BKN": 51, "NYK": 52, "ORL": 53, "IND": 54, "PHI": 55, "PHX": 56,
            "POR": 57, "SAC": 58, "SAS": 59, "OKC": 60, "TOR": 61, "UTA": 62, "MEM": 63, "WAS": 64, "DET": 65, "CHA": 66}
ZONE_OF = {"Restricted Area": 0, "In The Paint (Non-RA)": 1, "Mid-Range": 2, "Left Corner 3": 3, "Right Corner 3": 3,
           "Above the Break 3": 4}  # Backcourt se descarta


def shotchart_url(team_id, season=None):
    return (f"{BASE}shotchartdetail?AheadBehind=&CFID=&CFPARAMS=&ClutchTime=&Conference=&ContextFilter="
            f"&ContextMeasure=FGA&DateFrom=&DateTo=&Division=&EndPeriod=10&EndRange=28800&GROUP_ID=&GameEventID="
            f"&GameID=&GameSegment=&GroupID=&GroupMode=&GroupQuantity=5&LastNGames=0&LeagueID=00&Location=&Month=0"
            f"&OnOff=&OpponentTeamID=0&Outcome=&PORound=0&Period=0&PlayerID=0&PlayerID1=&PlayerID2=&PlayerID3="
            f"&PlayerID4=&PlayerID5=&PlayerPosition=&PointDiff=&Position=&RangeType=0&RookieYear=&Season={season or SEASONS[0]}"
            f"&SeasonSegment=&SeasonType=Regular%20Season&ShotClockRange=&StartPeriod=1&StartRange=0&StarterBench="
            f"&TeamID=16106127{team_id}&VsConference=&VsDivision=&VsPlayerID1=&VsPlayerID2=&VsPlayerID3=&VsPlayerID4="
            f"&VsPlayerID5=&VsTeamID=")


def zonas(date, push):
    """datos/zonas/<temporada>.json: {"zones": [...], "games": {"YYYY-MM-DD|EQUIPO": {jugador: [[intentos, anotados] x 5]}}}"""
    H, ses = stats_headers(), requests.Session()
    G = {}
    for t, tid in TEAM_IDS.items():
        for x in _rs(ses, H, shotchart_url(tid), f"zonas {t}"):
            z = ZONE_OF.get(x.get("SHOT_ZONE_BASIC"))
            d = str(x.get("GAME_DATE") or "")
            if z is None or len(d) != 8:
                continue
            row = G.setdefault(f"{d[:4]}-{d[4:6]}-{d[6:]}|{t}", {}).setdefault(x["PLAYER_NAME"], [[0, 0] for _ in range(5)])
            row[z][0] += 1
            row[z][1] += int(x.get("SHOT_MADE_FLAG") or 0)
    if len(G) < 30:
        raise SystemExit(f"zonas: solo {len(G)} partidos-equipo, algo falló")
    out = {"season": SEASONS[0], "fetched": f"{datetime.now(ET):%Y-%m-%d %H:%M} ET",
           "zones": ["Aro", "Pintura", "Media distancia", "Triple de esquina", "Triple frontal"], "games": G}
    os.makedirs(os.path.join(HERE, "datos", "zonas"), exist_ok=True)
    json.dump(out, open(os.path.join(HERE, "datos", "zonas", f"{SEASONS[0]}.json"), "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))
    log(f"zonas: {len(G)} partidos-equipo -> datos/zonas/{SEASONS[0]}.json")
    if push:
        publish([f"datos/zonas/{SEASONS[0]}.json"], f"Zonas de tiro NBA.com {date} (tarea del PC, sin Claude)")


# ---------------------------------------------------------------- asistencias y rebotes por zona (15-dic)
def gamelog_url(season=None):
    return (f"{BASE}leaguegamelog?Counter=0&DateFrom=&DateTo=&Direction=DESC&LeagueID=00&PlayerOrTeam=P"
            f"&Season={season or SEASONS[0]}&SeasonType=Regular%20Season&Sorter=DATE")


def zone_xy(x, y, dist, three):
    """Zona (0 aro, 1 pintura, 2 media, 3 triple de esquina, 4 triple frontal) con coordenadas legacy de nba.com
    (décimas de pie, aro en 0,0): misma partición que SHOT_ZONE_BASIC del shot chart."""
    x, y, dist = x or 0, y or 0, dist or 0
    if three:
        return 3 if y <= 92 and abs(x) >= 220 else 4
    if dist <= 4:
        return 0
    return 1 if abs(x) <= 80 and y <= 142 else 2


AST_RE = None


def pbp_game(actions, names):
    """Por jugador (nombre completo de nba.com): a = asistencias por zona del tiro asistido; ro / rd = rebotes ofensivos /
    defensivos por zona del tiro fallado. names: personId -> nombre completo."""
    import re
    global AST_RE
    AST_RE = AST_RE or re.compile(r"\(([^()]+?) \d+ AST\)")
    fam = {}  # (equipo, apellido) -> personId, para el pasador que solo sale por apellido en la descripción
    for a in actions:
        if a.get("personId") and a.get("playerName") and a.get("teamTricode"):
            ni = (a.get("playerNameI") or "").split(". ", 1)[-1]  # "T. Young" -> "Young"
            for k in {a["playerName"], ni, names.get(a["personId"], "").split(" ", 1)[-1]} - {""}:
                fam.setdefault((a["teamTricode"], plain(k)), set()).add(a["personId"])
    out, miss = {}, None
    row = lambda pid: out.setdefault(names.get(pid, str(pid)), {"a": [0] * 5, "ro": [0] * 5, "rd": [0] * 5})
    for a in actions:
        t, typ = a.get("actionType") or "", a.get("teamTricode")
        if a.get("isFieldGoal") == 1:
            desc = a.get("description") or ""
            three = (a.get("shotValue") == 3) or "3PT" in desc
            z = zone_xy(a.get("xLegacy"), a.get("yLegacy"), a.get("shotDistance"), three)
            if a.get("shotResult") == "Made":
                miss = None
                m = AST_RE.search(desc)
                ids = fam.get((typ, plain(m.group(1).strip()))) if m else None  # sin tildes: "Jokic" vs "Jokić"
                if ids and len(ids) == 1:
                    row(next(iter(ids)))["a"][z] += 1
            else:
                miss = (typ, z)
        elif t == "Rebound":
            if miss and a.get("personId") and a["personId"] in names:
                row(a["personId"])["ro" if typ == miss[0] else "rd"][miss[1]] += 1
            miss = None
        elif t not in ("Block", "Substitution", "Timeout", "Instant Replay", "Violation", "Jump Ball", ""):
            miss = None  # libres, pérdidas, faltas, fin de periodo...
    return out


def jugadas(date, push, max_games=500):
    H, ses = stats_headers(), requests.Session()
    rows = _rs(ses, H, gamelog_url(), "gamelog")
    names, games = {}, {}
    for x in rows:
        names[x["PLAYER_ID"]] = x["PLAYER_NAME"]
        games.setdefault(x["GAME_ID"], (str(x["GAME_DATE"])[:10], set()))[1].add(x["TEAM_ABBREVIATION"])
    p = os.path.join(HERE, "datos", "zonas", f"ar_{SEASONS[0]}.json")
    D = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"season": SEASONS[0], "done": [], "games": {}}
    done = set(D["done"])
    todo = sorted((g for g in games if g not in done), key=lambda g: games[g][0])[:max_games]
    log(f"jugadas: {len(todo)} partidos por bajar")
    n = 0
    for gid in todo:
        try:
            r = ses.get(f"{BASE}playbyplayv3?EndPeriod=0&GameID={gid}&StartPeriod=0", headers=H, timeout=30)
            r.raise_for_status()
            acts = r.json()["game"]["actions"]
        except Exception as e:  # noqa: BLE001
            log(f"jugadas {gid}: {e}")
            time.sleep(5)
            continue
        d, teams = games[gid]
        team_of = {}
        for a in acts:
            if a.get("personId") and a.get("teamTricode"):
                team_of[names.get(a["personId"], str(a["personId"]))] = a["teamTricode"]
        for nm, v in pbp_game(acts, names).items():
            t = team_of.get(nm)
            if t in teams:
                D["games"].setdefault(f"{d}|{t}", {})[nm] = v
        D["done"].append(gid)
        n += 1
        time.sleep(1.5)
    D["fetched"] = f"{datetime.now(ET):%Y-%m-%d %H:%M} ET"
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump(D, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    log(f"jugadas: {n} partidos nuevos -> datos/zonas/ar_{SEASONS[0]}.json")
    if push and n:
        publish([f"datos/zonas/ar_{SEASONS[0]}.json"], f"Jugada a jugada NBA.com {date}: {n} partidos (tarea del PC, sin Claude)")


# ---------------------------------------------------------------- Betano (solo lectura)
BETANO = "https://www.betano.co"
# título del mercado (sin "Más/Menos", minúsculas, sin acentos) -> estadística del modelo
STATS = [
    ("tiros de tres puntos anotados", "fg3m"),
    ("robos + bloqueos", "stocks"), ("bloqueos", "blk"), ("perdidas de balon", "tov"),
    ("total de tiros de tres puntos anotados", "fg3m"),
    ("puntos + rebotes + asistencias", "pra"), ("puntos + rebotes", "pr"), ("puntos + asistencias", "pa"),
    ("rebotes + asistencias", "ra"), ("robos + tapones", "stocks"), ("puntos", "pts"), ("rebotes", "reb"),
    ("asistencias", "ast"), ("triples", "fg3m"), ("tiros de 3", "fg3m"), ("robos", "stl"), ("tapones", "blk"),
    ("perdidas", "tov"),
]


def plain(s):
    import unicodedata
    return " ".join(unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().split())


def stat_of(title, xplus=False):
    t = plain(title)
    ou = "mas/menos" in t or "mas / menos" in t
    if ou == xplus:
        return None  # O/U cuando se piden escalonadas X+ y al revés
    t = t.replace("mas/menos", "").replace("mas / menos", "").strip(" -")
    t = t.replace(" y ", " + ").replace("+", " + ")
    t = " ".join(t.split())
    for k, v in STATS:
        if t == k or t == k + " anotados" or t.startswith(k + " ("):
            return v
    return None


def amer(d):
    d = float(d)
    return round((d - 1) * 100, 1) if d >= 2 else round(-100 / (d - 1), 1)


def bget(path):
    r = requests.get(BETANO + path, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=30)
    r.raise_for_status()
    return r.json()


def betano(date, push):
    lg = bget("/api/sport/baloncesto/ee-uu/nba/441g/")
    evs = [e for b in lg["data"].get("blocks", []) for e in b.get("events", [])]
    day = datetime.fromisoformat(date).date()
    todays = []
    for e in evs:
        st = e.get("startTime")
        if st:
            when = datetime.fromtimestamp(st / 1000, timezone.utc).astimezone(ET).date()
            if when != day:
                continue
        todays.append(e)
    log(f"Betano: {len(evs)} partidos NBA en la lista, {len(todays)} del {date}")
    props, unknown, ladder = {}, set(), {}
    for e in todays:
        time.sleep(2)
        try:
            ev = bget(f"/api{e['url']}?bt=1")["data"]["event"]
        except Exception as ex:  # noqa: BLE001
            log("  error en", e.get("name"), ex)
            continue
        n0 = sum(len(v) for v in props.values())
        for m in ev.get("markets", []):
            tl = m.get("tableLayout") or {}
            title = tl.get("title") or m.get("name") or ""
            sx = stat_of(title, xplus=True)  # escalera "N+" (23-dic): cuotas reales para la soñadora por partido
            if sx:
                for row in tl.get("rows", []):
                    player = (row.get("title") or "").strip()
                    rungs = {}
                    for gs in row.get("groupSelections", []):
                        for sel in gs.get("selections", []):
                            nm = (sel.get("name") or "").strip()
                            if nm.endswith("+") and nm[:-1].isdigit() and (sel.get("price") or 0) > 1:
                                rungs[int(nm[:-1])] = sel["price"]
                    if player and rungs:
                        ladder.setdefault(player, {})[sx] = [[k, rungs[k]] for k in sorted(rungs)]
                continue
            st = stat_of(title)
            if not st:
                if "mas/menos" in plain(title):
                    unknown.add(title)
                continue
            for row in tl.get("rows", []):
                player = (row.get("title") or "").strip()
                best = None
                for gs in row.get("groupSelections", []):
                    o = u = None
                    for sel in gs.get("selections", []):
                        nm = plain(sel.get("name") or "")
                        if nm.startswith("mas"):
                            o = sel.get("price")
                        elif nm.startswith("menos"):
                            u = sel.get("price")
                    line = gs.get("handicap")
                    if not (player and o and u and line is not None and o > 1 and u > 1):
                        continue
                    gap = abs(math.log(o - 1) + math.log(u - 1))
                    if best is None or gap < best[0]:
                        best = (gap, float(line), amer(o), amer(u))
                if best:
                    props.setdefault(player, {})[st] = list(best[1:])
        log(f"  {e.get('name')}: {sum(len(v) for v in props.values()) - n0} props")
    if unknown:
        log("  mercados O/U sin estadística conocida:", "; ".join(sorted(unknown)))
    if not props:
        raise SystemExit("Betano: 0 props (¿aún no publica los mercados de jugadores?)")
    p = os.path.join(HERE, "datos", "odds", "props", f"{date}_CO.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump(props, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log(f"Betano: {len(props)} jugadores, {sum(len(v) for v in props.values())} props -> odds/props/{date}_CO.json")
    files = [f"datos/odds/props/{date}_CO.json"]
    if ladder:
        json.dump(ladder, open(p.replace("_CO.json", "_COX.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        files.append(f"datos/odds/props/{date}_COX.json")
    log(f"Betano X+: {len(ladder)} jugadores, {sum(len(v) for v in ladder.values())} escaleras"
        + (f" -> odds/props/{date}_COX.json" if ladder else " (sin mercados N+)"))
    if push:
        publish(files, f"Props Betano {date} (tarea del PC, sin Claude)")


def main():
    a = sys.argv[1:]
    what = a[0] if a else ""
    date = a[a.index("--fecha") + 1] if "--fecha" in a else f"{datetime.now(ET):%Y-%m-%d}"
    push = "--sin-push" not in a
    os.makedirs(os.path.join(HERE, "pc", "logs"), exist_ok=True)
    code = 0
    try:
        if push:
            git("pull", "-q", "--rebase", "origin", "main")
            with open(os.path.abspath(__file__), "rb") as f:
                nuevo = f.read() != SELF
            if nuevo and not os.environ.get("NCDATA_RECARGADO"):
                # el pull trajo otra versión de este script (p. ej. rutas nuevas): correr esa en vez de la vieja
                log("tarea_pc.py cambió con el pull: se vuelve a lanzar con la versión nueva.")
                env = dict(os.environ, NCDATA_RECARGADO="1")
                return subprocess.run([sys.executable, os.path.abspath(__file__), *sys.argv[1:]], cwd=HERE, env=env).returncode
        if what == "rankings":  # 9:30: tracking primero (lo lee el borrador de las 10:45), luego rankings
            try:
                tracking(date, push)
            except SystemExit as e:
                log("ERROR tracking:", e.code)
                code = 1
            time.sleep(5)
            try:
                roles(date, push)
            except SystemExit as e:
                log("ERROR roles:", e.code)
                code = 1
            time.sleep(5)
            rankings(date, push)
            time.sleep(5)
            for fn in (zonas, jugadas):  # al final: el borrador de las 10:45 no los necesita
                try:
                    fn(date, push)
                except SystemExit as e:
                    log(f"ERROR {fn.__name__}:", e.code)
                    code = 1
        elif what == "tracking":
            tracking(date, push)
        elif what == "roles":
            roles(date, push, a[a.index("--hist") + 1].split(",") if "--hist" in a else ())
        elif what == "zonas":
            zonas(date, push)
        elif what == "jugadas":
            jugadas(date, push, int(a[a.index("--max") + 1]) if "--max" in a else 500)
        elif what == "betano":
            betano(date, push)
        else:
            raise SystemExit(__doc__)
    except SystemExit as e:
        if e.code not in (None, 0):
            log("ERROR:", e.code)
            code = 1
    except Exception as e:  # noqa: BLE001
        log("ERROR:", repr(e))
        code = 1
    with open(os.path.join(HERE, "pc", "logs", f"{date}_{what}.log"), "a", encoding="utf-8") as f:
        f.write("\n".join(LOG) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())

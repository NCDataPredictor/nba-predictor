"""
Resultados reales de una jornada desde la API JSON de ESPN (sin Claude, para GitHub Actions).

Uso:
    python auto/fetch_results.py 2026-12-01          # escribe/actualiza results/2026-12-01.json
    python auto/fetch_results.py 2026-12-01 --check  # solo dice qué partidos faltan

Lee los partidos publicados (games/<fecha>_AWAY@HOME.json), busca cada uno en el scoreboard de ESPN de esa fecha
(hora de EE. UU.), baja el box score (site.api.espn.com .../summary?event=<id>) y guarda por jugador
[MIN, PTS, REB, AST, 3PM, FGM, FGA, 3PA, STL, BLK, TOV, PF, FTM, FTA] (formato de evaluate.py). Solo guarda
partidos en Final y con todas las columnas cuadrando con los totales del equipo; los nombres se pasan al del
slate cuando coinciden normalizados (acentos, Jr., III). Sale con código 3 si falta algún partido.
"""
import glob, json, os, sys, time, unicodedata, urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
# ESPN -> abreviatura NBA que usa el repo
ABBR = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX"}
COLS = ("MIN", "PTS", "REB", "AST", "3PM", "FGM", "FGA", "3PA", "STL", "BLK", "TO", "PF", "FTM", "FTA")


def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (nba-predictor results)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            print(f"  reintento {i + 1} ({e})", file=sys.stderr)
            time.sleep(3 * (i + 1))


def ab(x):
    return ABBR.get(x, x)


def norm(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    for t in (".", "'", "-"):
        s = s.replace(t, " " if t == "-" else "")
    for suf in (" jr", " sr", " iii", " ii", " iv"):
        if s.endswith(suf):
            s = s[: -len(suf)]
    return " ".join(s.split())


def slate_names(date, key):
    """Nombres de jugadores del partido publicado (y de cur.csv), para guardar los resultados con el mismo nombre."""
    import csv
    names = set()
    path = os.path.join(HERE, "datos", "games", f"{date}_{key}.json")
    if os.path.exists(path):
        names.update(p["name"] for p in json.load(open(path)).get("players") or [] if p.get("name"))
    cur = os.path.join(HERE, "datos", "raw", date, "cur.csv")
    if os.path.exists(cur):
        names.update(r["Player"] for r in csv.DictReader(open(cur, encoding="utf-8")) if r.get("Player"))
    return {norm(n): n for n in names}


def split(v):
    a, b = (v or "0-0").split("-")
    return int(a or 0), int(b or 0)


def parse_stats(labels, stats):
    d = dict(zip(labels, stats))
    if not d or d.get("MIN") in (None, "", "--"):
        return None
    fgm, fga = split(d.get("FG"))
    f3m, f3a = split(d.get("3PT"))
    ftm, fta = split(d.get("FT"))
    i = lambda k: int(float(d.get(k) or 0))  # noqa: E731
    return dict(MIN=i("MIN"), PTS=i("PTS"), REB=i("REB"), AST=i("AST"), **{"3PM": f3m}, FGM=fgm, FGA=fga,
                **{"3PA": f3a}, STL=i("STL"), BLK=i("BLK"), TO=i("TO"), PF=i("PF"), FTM=ftm, FTA=fta)


def box(event_id, date, key):
    s = get(f"{API}/summary?event={event_id}")
    comp = s["header"]["competitions"][0]
    if not comp["status"]["type"].get("completed"):
        return None, f"{key}: no está en Final ({comp['status']['type'].get('description')})"
    score = {c["homeAway"]: int(c["score"]) for c in comp["competitors"]}
    period = int(comp["status"].get("period") or 4)
    names = slate_names(date, key)
    players, problems = {}, []
    for team in s["boxscore"]["players"]:
        st = team["statistics"][0]
        labels = st["labels"]
        tot = {k: 0 for k in COLS}
        for a in st["athletes"]:
            n = a["athlete"]["displayName"]
            v = parse_stats(labels, a.get("stats") or [])
            if v is None:  # no jugó: solo se guarda (en ceros) si estaba en el partido publicado, como antes
                if norm(n) not in names:
                    continue
                v = {k: 0 for k in COLS}
            for k in COLS:
                tot[k] += v[k]
            players[names.get(norm(n), n)] = [v[k] for k in COLS]
        # Totales del equipo: cada columna debe cuadrar con la suma de jugadores (salvo MIN)
        t = parse_stats(labels, st.get("totals") or [])
        if t:
            for k in COLS[1:]:
                if t[k] != tot[k]:
                    problems.append(f"{team['team']['abbreviation']} {k}: jugadores {tot[k]} vs total {t[k]}")
    if problems:
        return None, f"{key}: no cuadra ({'; '.join(problems)})"
    return dict(away=score["away"], home=score["home"], ot=max(0, period - 4), players=players), None


def scoreboard_ids(date):
    sb = get(f"{API}/scoreboard?dates={date.replace('-', '')}&limit=50")
    ids = {}
    for ev in sb.get("events", []):
        side = {x["homeAway"]: ab(x["team"]["abbreviation"]) for x in ev["competitions"][0]["competitors"]}
        ids[f"{side['away']}@{side['home']}"] = ev["id"]
    return ids


def compare(date, keys, res):
    ids, bad = scoreboard_ids(date), 0
    for k in keys:
        g, err = box(ids[k], date, k) if k in ids else (None, f"{k}: sin id")
        old = res["games"].get(k)
        if err or not old:
            print("  ·", err or f"{k}: no estaba en results/"); bad += 1; continue
        diffs = [f"marcador {old['away']}-{old['home']} vs {g['away']}-{g['home']}"] if (old["away"], old["home"]) != (g["away"], g["home"]) else []
        on = {norm(n): v for n, v in old["players"].items()}
        for n, v in g["players"].items():
            o = on.pop(norm(n), None)
            if o is None:
                diffs.append(f"nuevo {n}")
            elif o != v:
                diffs.append(f"{n}: {o} vs {v}")
        diffs += [f"falta {n}" for n in on]
        bad += bool(diffs)
        print(f"{k}: {'OK' if not diffs else '; '.join(diffs[:6])}")
    return 1 if bad else 0


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    date = args[0]
    keys = sorted(os.path.basename(p)[len(date) + 1:-5] for p in glob.glob(os.path.join(HERE, "datos", "games", f"{date}_*.json"))
                  if not p.endswith("_results.json"))
    if not keys:
        print(f"No hay partidos publicados del {date} (games/{date}_*.json).")
        return 0
    path = os.path.join(HERE, "datos", "results", f"{date}.json")
    res = json.load(open(path)) if os.path.exists(path) else {"date": date, "source": "", "games": {}}
    missing = [k for k in keys if k not in res["games"]]
    if not missing and "--compare" not in sys.argv:
        print(f"datos/results/{date}.json ya tiene los {len(keys)} partidos.")
        return 0
    if "--compare" in sys.argv:  # prueba: baja todo y compara con el results/ ya guardado (no escribe nada)
        return compare(date, keys, res)
    if "--check" in sys.argv:
        print("Faltan:", ", ".join(missing))
        return 3
    ids = scoreboard_ids(date)
    got, notes = [], []
    for k in missing:
        if k not in ids:
            notes.append(f"{k}: no aparece en el scoreboard de ESPN del {date}")
            continue
        g, err = box(ids[k], date, k)
        if err:
            notes.append(err)
            continue
        res["games"][k] = g
        got.append(f"{k} {ids[k]}")
    if got:
        src = (f"ESPN API (site.api.espn.com summary; GitHub Actions {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC): "
               + ", ".join(got) + ". Formato por jugador: [" + ", ".join(COLS) + "]; columnas validadas contra los totales.")
        res["source"] = (res["source"] + " | " if res.get("source") else "") + src
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(res, open(path, "w"), ensure_ascii=False, indent=1)
    for n in notes:
        print("  ·", n)
    left = [k for k in keys if k not in res["games"]]
    print(f"{date}: {len(got)} partidos nuevos; faltan {len(left)} de {len(keys)}.")
    return 3 if left else 0


if __name__ == "__main__":
    sys.exit(main())

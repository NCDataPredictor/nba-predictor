"""
Autopiloto NBA: arma la jornada de HOY sin sesiones de Claude (GitHub Actions).

Uso:
    python auto/manana.py 2026-12-03 [--sin-props-us] [--sin-co] [--fixtures DIR]

Escribe lo mismo que armaba a mano la tarea de la mañana y deja todo listo para
`nba/build_slate.py slates/<fecha>.json 40000` y `nba/build_site.py <fecha> --sims 40000 --stage morning --for <fecha>`:

  slates/<fecha>.json         partidos y hora (ESPN), cuotas de equipo (DraftKings vía ESPN), back-to-back, bajas y dudas
                              (parte de ESPN), ajuste de roster por bajas (regla fija, ver ADJ_*), props (scoresandodds)
  odds/<fecha>.json           casas: DraftKings (ESPN) + Rushbet/BetPlay (Kambi, odds/fetch_co.py)
  raw/<fecha>/cur.csv         medias 2026-27 por jugador (basketball-reference, leagues/NBA_2027_per_game.html)
  raw/<fecha>/prior.csv       copia del último prior.csv (temporada 2025-26 cerrada)
  db/raw/<fecha>/             copia del último snapshot + team/opp per game de basketball-reference (NBA_2027.html)
  h2h/<temporada pasada>.json cruces que falten, desde los game logs 2025-26 del repo (gamelogs/build_raw.py)

Lo que NO hace (y sí hacía Claude): leer noticias sueltas (X, Rotoworld, partes de última hora fuera de ESPN), ajustar
el adj de roster a ojo, ni leer Betano (solo desde el PC de Nicolas). --fixtures DIR lee las fuentes de archivos
guardados (para pruebas) en vez de la red.
"""
import csv, glob, gzip, html, json, os, re, shutil, subprocess, sys, time, unicodedata, urllib.request
from datetime import date as D, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "nba"))
ET = ZoneInfo("America/New_York")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
ESPN_AB = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX"}
BREF_AB = {"BRK": "BKN", "CHO": "CHA", "PHO": "PHX"}
SAO_AB = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX", "BRK": "BKN",
          "CHO": "CHA", "GSW": "GSW"}

# Ajuste de roster por bajas (regla fija que reemplaza el ajuste a ojo de las sesiones de Claude).
# Ajustada a los 534 equipo-partido del 26-oct al 1-dic: el adj "o" que puso Claude ~ -0.03 x puntos por partido
# de los jugadores OUT (corr. 0.60) y "d" ~ +0.01 x esos puntos. Un jugador en duda cuenta (1 - p_play).
ADJ_O_PER_PPG, ADJ_D_PER_PPG, ADJ_O_MIN, ADJ_D_MAX = -0.03, 0.01, -2.0, 0.75
# Probabilidad de jugar según el parte de ESPN (estado o comentario de los últimos 3 días)
GTD_P = {"probable": 0.85, "questionable": 0.5, "game-time decision": 0.5, "doubtful": 0.2}
FIX = None


def norm(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = s.replace(".", "").replace("'", "").replace("-", " ")
    return " ".join(w for w in s.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def fetch(url, name, as_json=True, tries=4):
    """Baja una URL (o la lee de --fixtures DIR/<name>[.gz])."""
    if FIX:
        for p in (os.path.join(FIX, name), os.path.join(FIX, name + ".gz")):
            if os.path.exists(p):
                t = (gzip.open if p.endswith(".gz") else open)(p, "rt", encoding="utf-8").read()
                return json.loads(t) if as_json else t
        raise FileNotFoundError(name)
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
            with urllib.request.urlopen(req, timeout=40) as r:
                t = r.read().decode("utf-8", "replace")
            return json.loads(t) if as_json else t
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            print(f"  reintento {url} ({e})", file=sys.stderr)
            time.sleep(4 * (i + 1))


def american(x):
    try:
        return int(float(str(x).replace("+", "")))
    except (TypeError, ValueError):
        return None


def line(x):
    try:
        return float(str(x).lstrip("ou+"))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- calendario y cuotas de equipo (ESPN)
def schedule(date):
    sb = fetch(f"{ESPN}/scoreboard?dates={date.replace('-', '')}&limit=50", f"espn_scoreboard_{date}.json")
    games = []
    for ev in sb.get("events", []):
        c = ev["competitions"][0]
        if c["status"]["type"].get("state") != "pre":
            print(f"  {ev['shortName']}: ya empezó o terminó, no se arma")
            continue
        side = {x["homeAway"]: ESPN_AB.get(x["team"]["abbreviation"], x["team"]["abbreviation"]) for x in c["competitors"]}
        tip = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(ET)
        g = {"away": side["away"], "home": side["home"], "tip_et": tip.strftime("%H:%M"),
             "venue": (c.get("venue") or {}).get("fullName", ""), "espn_id": ev["id"]}
        if c.get("neutralSite"):
            g["neutral"] = True
        o = (c.get("odds") or [{}])[0]
        mk, book = {}, {"book": f"{(o.get('provider') or {}).get('name', 'ESPN')} (ESPN)"}
        ml, ps, tot = o.get("moneyline") or {}, o.get("pointSpread") or {}, o.get("total") or {}
        cl = lambda d, k="odds": ((d or {}).get("close") or {}).get(k)  # noqa: E731
        mlh, mla = american(cl(ml.get("home"))), american(cl(ml.get("away")))
        sh, sho, sao = line(cl(ps.get("home"), "line")), american(cl(ps.get("home"))), american(cl(ps.get("away")))
        tl, oo, uo = line(cl(tot.get("over"), "line")), american(cl(tot.get("over"))), american(cl(tot.get("under")))
        if mlh and mla:
            mk.update(ml_home=mlh, ml_away=mla)
            book.update(ml_home=mlh, ml_away=mla)
        if sh is not None and sho and sao:
            mk.update(spread_home=sh, spread_odds_home=sho, spread_odds_away=sao)
            book.update(spread_home=[sh, sho], spread_away=[-sh, sao])
        if tl and oo and uo:
            mk.update(total=tl, over_odds=oo, under_odds=uo)
            book.update(total=[tl, oo, uo])
        g["market"], g["_book"] = mk, (book if len(book) > 1 else None)
        games.append(g)
    return games


def played_on(date):
    sb = fetch(f"{ESPN}/scoreboard?dates={date.replace('-', '')}&limit=50", f"espn_scoreboard_{date}.json")
    return {ESPN_AB.get(x["team"]["abbreviation"], x["team"]["abbreviation"])
            for ev in sb.get("events", []) for x in ev["competitions"][0]["competitors"]}


# ---------------------------------------------------------------- jugadores (basketball-reference)
def bref_rows(t, table_id):
    i = t.find(f'id="{table_id}"')
    if i < 0:
        title = re.search(r"<title[^>]*>(.*?)</title>", t, re.S)
        ids = re.findall(r"<table[^>]*\bid=[\"']?([\w-]+)", t)
        raise ValueError(f"basketball-reference sin tabla {table_id} (página de {len(t)} caracteres, título "
                         f"{title.group(1).strip()[:80] if title else '-'!r}, tablas {ids[:8]})")
    body = t[t.find("<tbody", i):t.find("</tbody>", i)]
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        cells = {k: html.unescape(re.sub(r"<[^>]+>", "", v)).strip()
                 for k, v in re.findall(r'data-stat="([a-z0-9_]+)"[^>]*>(.*?)</t[dh]>', tr, re.S)}
        if cells.get("name_display") or cells.get("team_name") or cells.get("team"):
            out.append(cells)
    return out


def bref_cur(date):
    t = fetch("https://www.basketball-reference.com/leagues/NBA_2027_per_game.html", "bref_per_game.html", as_json=False)
    by = {}
    for c in bref_rows(t, "per_game_stats"):
        n, tm = c.get("name_display"), c.get("team_name_abbr", "")
        if not n or n == "League Average":
            continue
        e = by.setdefault(n, {"rows": []})
        e["rows"].append(c)
    f = lambda c, k: c.get(k) or "0"  # noqa: E731
    rows = []
    for n, e in by.items():
        tot = next((c for c in e["rows"] if re.fullmatch(r"\dTM", c.get("team_name_abbr", ""))), e["rows"][0])
        team = [c for c in e["rows"] if not re.fullmatch(r"\dTM", c.get("team_name_abbr", ""))][-1]["team_name_abbr"]
        rows.append({"Team": BREF_AB.get(team, team), "Player": n, "Pos": tot.get("pos") or "F", "G": f(tot, "games"),
                     "GS": f(tot, "games_started"), "MP": f(tot, "mp_per_g"), "PTS": f(tot, "pts_per_g"),
                     "TRB": f(tot, "trb_per_g"), "AST": f(tot, "ast_per_g"), "3P": f(tot, "fg3_per_g"),
                     "FG": f(tot, "fg_per_g"), "FGA": f(tot, "fga_per_g"), "3PA": f(tot, "fg3a_per_g"),
                     "STL": f(tot, "stl_per_g"), "BLK": f(tot, "blk_per_g"), "TOV": f(tot, "tov_per_g"),
                     "PF": f(tot, "pf_per_g"), "FT": f(tot, "ft_per_g"), "FTA": f(tot, "fta_per_g")})
    rows.sort(key=lambda r: (r["Team"], -float(r["MP"])))
    return rows


def bref_teams():
    t = fetch("https://www.basketball-reference.com/leagues/NBA_2027.html", "bref_league.html", as_json=False)
    t = t.replace("<!--", "").replace("-->", "")  # B-Ref esconde algunas tablas en comentarios
    cols = ["Team", "G", "MP", "FG", "FGA", "FG%", "3P", "3PA", "3P%", "2P", "2PA", "2P%", "FT", "FTA", "FT%", "ORB",
            "DRB", "TRB", "AST", "STL", "BLK", "TOV", "PF", "PTS"]
    key = {"Team": "team", "G": "g", "MP": "mp", "FG": "fg", "FGA": "fga", "FG%": "fg_pct", "3P": "fg3",
           "3PA": "fg3a", "3P%": "fg3_pct", "2P": "fg2", "2PA": "fg2a", "2P%": "fg2_pct", "FT": "ft", "FTA": "fta",
           "FT%": "ft_pct", "ORB": "orb", "DRB": "drb", "TRB": "trb", "AST": "ast", "STL": "stl", "BLK": "blk",
           "TOV": "tov", "PF": "pf", "PTS": "pts"}
    out = {}
    for tid, pre in (("per_game-team", ""), ("per_game-opponent", "opp_")):
        rows = []
        for c in bref_rows(t, tid):
            name = (c.get("team") or c.get("team_name", "")).rstrip("*").strip()
            if not name or name.startswith("League"):
                continue
            g = lambda k: c.get(k) or c.get(pre + k) or c.get(k + "_per_g") or c.get(pre + k + "_per_g") or ""  # noqa: E731
            rows.append({k: (name if k == "Team" else g(v)) for k, v in key.items()})
        if len(rows) != 30:
            raise ValueError(f"{tid}: {len(rows)} equipos (se esperaban 30)")
        out[tid] = [{k: r[k] for k in cols} for r in rows]
    return out["per_game-team"], out["per_game-opponent"]


def cur_respaldo(date):
    """Medias por jugador sin basketball-reference: el último cur.csv del repo (de la mañana de su fecha) más los
    datos/results/ de esa fecha en adelante. Devuelve (filas, fecha del cur.csv de partida)."""
    from evaluate import norm as key_of  # une los nombres de ESPN con los de B-Ref (p. ej. Ronald Holland II)
    path = latest_before(os.path.join(HERE, "datos", "raw", "*", "cur.csv"), date)
    base = os.path.basename(os.path.dirname(path))
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    by = {key_of(r["Player"]): r for r in rows}
    cols = ["MP", "PTS", "TRB", "AST", "3P", "FG", "FGA", "3PA", "STL", "BLK", "TOV", "PF", "FT", "FTA"]  # orden de results/
    d, new = D.fromisoformat(base), []
    while d.isoformat() < date:
        p = os.path.join(HERE, "datos", "results", f"{d.isoformat()}.json")
        for key, g in (json.load(open(p, encoding="utf-8"))["games"] if os.path.exists(p) else {}).items():
            starters = {t: 5 for t in key.split("@")}  # en cada equipo los titulares van primero
            for n, v in g["players"].items():
                if not v[0] or len(v) < len(cols):
                    continue
                r = by.get(key_of(n))
                if not r:
                    new.append(n)
                    continue
                G = int(r["G"])
                for c, x in zip(cols, v):
                    r[c] = f"{(float(r[c]) * G + x) / (G + 1):.1f}"
                r["G"] = str(G + 1)
                if starters.get(r["Team"], 0) > 0:
                    starters[r["Team"]] -= 1
                    r["GS"] = str(int(r["GS"]) + 1)
        d += timedelta(days=1)
    if new:
        print(f"  respaldo: sin medias previas (quedan fuera): {', '.join(new)}")
    return rows, base


def write_csv(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def latest_before(pattern, date):
    c = sorted(p for p in glob.glob(pattern) if os.path.basename(os.path.dirname(p) if os.path.isfile(p) else p) < date)
    return c[-1] if c else None


# ---------------------------------------------------------------- bajas (ESPN)
DIAS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def parte_de(com, i, date):
    """A qué partido se refiere el comentario de ESPN ("... for Tuesday's game"): "hoy", "viejo" o None (no se sabe).
    "viejo" solo si nombra otro día y ESPN espera al jugador de vuelta para `date` o antes: en un back-to-back ESPN deja
    todo el día la nota (y a veces el estado Out) del partido de ayer (23-dic: Curry, Green, Duren, Poeltl...)."""
    dias = set(re.findall(r"\b(" + "|".join(DIAS) + r")\b", com))
    if DIAS[D.fromisoformat(date).weekday()] in dias:
        return "hoy"
    vuelve = ((i.get("details") or {}).get("returnDate") or "")[:10]
    return "viejo" if dias and vuelve and vuelve <= date else None


def injuries(date, teams, cur_names, viejos=None):
    """(out, gtd, notas) por equipo según ESPN. Quien solo tiene la nota de un partido ya jugado queda en duda (0.5) y
    se añade a `viejos` (un set, si se pasa): ESPN todavía no dice nada del partido de hoy."""
    data = fetch(f"{ESPN}/injuries", "espn_injuries.json")
    now = datetime.fromisoformat(date + "T12:00:00+00:00")
    out, gtd, notes = {}, {}, {}
    names = {}
    for t in data.get("injuries", []):
        for i in t.get("injuries", []):
            a = i.get("athlete") or {}
            team = ESPN_AB.get(((a.get("team") or {}).get("abbreviation")) or "", "")
            n = a.get("displayName", "")
            names[norm(n)] = (n, i, team, t.get("displayName", ""))
    from fuentes.build_db import ABBR
    for k, (n, i, team, tname) in names.items():
        team = team or ABBR.get(tname, "")
        if team not in teams:
            continue
        name = cur_names.get(k, n)
        st = (i.get("status") or "").lower()
        com = (i.get("shortComment") or "").lower()
        fresh = False
        try:
            fresh = (now - datetime.fromisoformat(i["date"].replace("Z", "+00:00"))) <= timedelta(days=3)
        except (KeyError, ValueError):
            pass
        word = next((w for w in GTD_P if w in com), None) if fresh else None
        parte = parte_de(com, i, date) if fresh and st != "suspension" else None
        if parte == "viejo":
            gtd.setdefault(team, {})[name] = 0.5
            notes.setdefault(team, []).append(f"{name} en duda (ESPN solo tiene la nota del partido anterior)")
            if viejos is not None:
                viejos.add(name)
            continue
        if parte == "hoy" and word and st == "out":
            st = ""  # "Out ... questionable for Wednesday's game": manda la nota del partido de hoy
        if st in ("out", "suspension") or (fresh and re.search(r"\b(ruled out|will not play|won't play|is out|will miss)\b", com)):
            out.setdefault(team, []).append(name)
            why = "suspendido" if st == "suspension" else (com.split("(")[1].split(")")[0] if "(" in com else "lesión")
            notes.setdefault(team, []).append(f"{name} OUT ({why})")
        elif word:
            gtd.setdefault(team, {})[name] = GTD_P[word]
            notes.setdefault(team, []).append(f"{name} {word}")
        elif st in ("day-to-day", "questionable", "doubtful", "probable"):
            gtd.setdefault(team, {})[name] = GTD_P.get(st, 0.6)
            notes.setdefault(team, []).append(f"{name} {st}")
    return out, gtd, notes


def roster_adj(team, out, gtd, cur):
    ppg = {r["Player"]: (float(r["PTS"]), int(r["G"] or 0)) for r in cur if r["Team"] == team}
    miss = [(n, ppg[n][0]) for n in out if n in ppg and ppg[n][1] >= 3]
    lost = sum(p for _, p in miss) + sum(ppg[n][0] * (1 - p) for n, p in gtd.items() if n in ppg and ppg[n][1] >= 3)
    o = max(ADJ_O_MIN, round(ADJ_O_PER_PPG * lost * 4) / 4)
    d = min(ADJ_D_MAX, round(ADJ_D_PER_PPG * lost * 4) / 4)
    if not o and not d:
        return None
    top = ", ".join(f"{n} ({p:.1f} ppg)" for n, p in sorted(miss, key=lambda x: -x[1])[:3])
    return {"o": o, "d": d, "why": f"auto: {lost:.1f} ppg fuera" + (f"; {top}" if top else "")}


# ---------------------------------------------------------------- props (scoresandodds)
SAO_STATS = {"points": "pts", "rebounds": "reb", "assists": "ast", "3-pointers": "fg3m", "steals": "stl", "blocks": "blk",
             "points-&-rebounds": "pr", "points-&-assists": "pa", "rebounds-&-assists": "ra",
             "points,-rebounds,-&-assists": "pra"}


def sao_props(date, games, cur_names):
    pairs = {frozenset((g["away"], g["home"])) for g in games}
    lines, count = {}, {}
    for page, st in SAO_STATS.items():
        try:
            t = fetch(f"https://www.scoresandodds.com/nba/props/{page}", f"sao_{page}.html", as_json=False)
        except Exception as e:  # noqa: BLE001
            print(f"  scoresandodds {page}: {e}")
            continue
        n = 0
        for li in re.split(r'<li class="border"', t)[1:]:
            state = re.search(r'data-state="([^"]*)"', li)
            if not state or state.group(1) != "Pregame":
                continue
            m = re.search(r'class="props-name">\s*<a[^>]*>([^<]+)</a>.*?<span[^>]*>([A-Z]+) (?:vs|@) ([A-Z]+)</span>', li, re.S)
            if not m:
                continue
            a, b = SAO_AB.get(m.group(2), m.group(2)), SAO_AB.get(m.group(3), m.group(3))
            if frozenset((a, b)) not in pairs:
                continue
            ou = re.findall(r'data-moneyline">\s*([ou])([\d.]+)\s*</span>\s*<small class="data-odds[^"]*">\s*([+-]?\d+)', li)
            ov = next(((float(l), int(o)) for s, l, o in ou if s == "o"), None)
            un = next(((float(l), int(o)) for s, l, o in ou if s == "u"), None)
            if not ov or not un:
                continue
            name = cur_names.get(norm(html.unescape(m.group(1))), html.unescape(m.group(1)).strip())
            v = [ov[0], ov[1], un[1]] + ([un[0]] if un[0] != ov[0] else [])
            lines.setdefault(name, {})[st] = v
            n += 1
        count[st] = n
        time.sleep(0 if FIX else 1.5)
    return lines, count


# ---------------------------------------------------------------- main
def main():
    global FIX
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--fixtures" in sys.argv:
        FIX = sys.argv[sys.argv.index("--fixtures") + 1]
        args = [a for a in args if a != FIX]
    date = args[0]
    prev = (D.fromisoformat(date) - timedelta(days=1)).isoformat()
    src = {}
    games = schedule(date)
    if not games:
        print(f"{date}: sin partidos por empezar en ESPN.")
        return 2
    teams = {t for g in games for t in (g["away"], g["home"])}
    print(f"{date}: {len(games)} partidos: " + ", ".join(f"{g['away']}@{g['home']} {g['tip_et']}" for g in games))
    src["schedule_odds"] = (f"ESPN scoreboard API ({len(games)} partidos, ids "
                            f"{', '.join(g['espn_id'] for g in games)}); cuotas DraftKings vía ESPN")

    # jugadores
    try:
        cur, cur_src = bref_cur(date), "basketball-reference leagues/NBA_2027_per_game.html"
    except Exception as e:  # noqa: BLE001  (27-dic: B-Ref respondió sin la tabla y no hubo borrador)
        print(f"  jugadores: {e}")
        cur, base = cur_respaldo(date)
        cur_src = f"respaldo sin basketball-reference: cur.csv del {base} + datos/results/ posteriores"
        print(f"  jugadores: {cur_src}")
    write_csv(os.path.join(HERE, "datos", "raw", date, "cur.csv"), cur)
    pp = latest_before(os.path.join(HERE, "datos", "raw", "*", "prior.csv"), date)
    shutil.copy(pp, os.path.join(HERE, "datos", "raw", date, "prior.csv"))
    cur_names = {norm(r["Player"]): r["Player"] for r in cur}
    stamp = datetime.now(timezone.utc).astimezone(ET).strftime("%Y-%m-%d %H:%M ET")
    src["players_cur"] = f"{cur_src} ({stamp}, autopiloto)"
    src["players_prior"] = f"copia de {os.path.relpath(pp, HERE)}"

    # BD: snapshot nuevo = último snapshot + per game de equipos de B-Ref (en --borrador lo hace la sesión de Claude)
    borrador = "--borrador" in sys.argv
    snap = os.path.join(HERE, "datos", "db", "raw", date)
    if borrador:
        snap = None
    last = latest_before(os.path.join(HERE, "datos", "db", "raw", "*"), date)
    if snap and not os.path.exists(snap):
        shutil.copytree(last, snap)
    try:
        tp, op = bref_teams()
    except Exception as e:  # noqa: BLE001
        print(f"  equipos: {e}; se usan los per game del snapshot {os.path.basename(last)}")
        tp, op = (list(csv.DictReader(open(os.path.join(last, f), encoding="utf-8")))
                  for f in ("team_pergame.csv", "opp_pergame.csv"))
    if snap:
        write_csv(os.path.join(snap, "team_pergame.csv"), sorted(tp, key=lambda r: -float(r["PTS"] or 0)))
        write_csv(os.path.join(snap, "opp_pergame.csv"), sorted(op, key=lambda r: float(r["PTS"] or 0)))
        mp = os.path.join(snap, "meta.json")
        meta = json.load(open(mp)) if os.path.exists(mp) else {"season": "2026-27", "prior_season": "2025-26", "sources": {}}
        meta["cutoff"] = (f"Autopiloto {stamp}: per game de equipos y rivales de basketball-reference; play types, zonas y "
                          f"DvP heredados del snapshot {os.path.basename(last)}.")
        json.dump(meta, open(mp, "w"), ensure_ascii=False)
        src["db"] = f"snapshot {date} = {os.path.basename(last)} + basketball-reference NBA_2027.html"
    else:  # borrador: los per game de equipos quedan al lado del borrador para que la sesión los copie si le sirven
        bd = os.path.join(HERE, "datos", "slates", "borrador", date)
        write_csv(os.path.join(bd, "team_pergame.csv"), sorted(tp, key=lambda r: -float(r["PTS"] or 0)))
        write_csv(os.path.join(bd, "opp_pergame.csv"), sorted(op, key=lambda r: float(r["PTS"] or 0)))

    # H2H de la temporada pasada (game logs 2025-26 del repo)
    from fuentes import build_raw as BR
    hp = os.path.join(HERE, "datos", "h2h", "2025-26.json")
    H = json.load(open(hp))
    have = {frozenset((x["away"], x["home"])) for x in H["games"]}
    pairs = {frozenset((g["away"], g["home"])) for g in games}
    if pairs - have:
        new = BR.h2h_games(BR.rows("2025-26", date), pairs - have)
        H["games"] = sorted(H["games"] + new, key=lambda x: x["date"])
        json.dump(H, open(hp, "w"), ensure_ascii=False, indent=1)
        print(f"  h2h: {len(new)} partidos nuevos")
    src["h2h"] = f"datos/h2h/2025-26.json ({len(pairs - have)} cruces añadidos desde gamelogs/nba 2025-26)"

    # bajas
    out, gtd, notes = injuries(date, teams, cur_names)
    src["injuries"] = f"ESPN injuries API ({stamp}); dudas: probable 0.85, questionable 0.5, doubtful 0.2"
    b2b = played_on(prev)
    b2b_adj = {"o": -1.0, "d": 1.0, "pace": -0.5}
    for p in sorted(glob.glob(os.path.join(HERE, "datos", "slates", "20*.json")))[::-1]:
        if "_results" not in p and os.path.basename(p)[:10] < date:
            b2b_adj = json.load(open(p)).get("b2b_adj", b2b_adj)
            break
    sl_games, books = [], {}
    for g in games:
        key = f"{g['away']}@{g['home']}"
        o = sorted(set(out.get(g["away"], []) + out.get(g["home"], [])))
        gt = {**gtd.get(g["away"], {}), **gtd.get(g["home"], {})}
        adj = {}
        for t in (g["away"], g["home"]):
            a = roster_adj(t, out.get(t, []), gtd.get(t, {}), cur)
            if a:
                adj[t] = a
        ng = {k: g[k] for k in ("away", "home", "tip_et", "venue")}
        if g.get("neutral"):
            ng["neutral"] = True
        ng.update(market=g["market"], b2b=sorted(t for t in (g["away"], g["home"]) if t in b2b), adj=adj, out=o, gtd=gt,
                  notes=[f"{t}: " + "; ".join(notes[t]) for t in (g["away"], g["home"]) if notes.get(t)]
                  + [f"Autopiloto {stamp}: parte de ESPN, sin revisión manual"])
        sl_games.append(ng)
        if g["_book"]:
            books[key] = {"books": [g["_book"]]}

    # cuotas de equipo: DraftKings (ESPN) + Rushbet/BetPlay (Kambi, odds/fetch_co.py las mezcla en odds/<fecha>.json)
    op_ = os.path.join(HERE, "datos", "odds", f"{date}.json")
    json.dump({"date": date, "source": f"DraftKings vía ESPN scoreboard ({stamp})", "games": books},
              open(op_, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    co = {}
    if "--sin-co" not in sys.argv and not FIX:
        r = subprocess.run([sys.executable, os.path.join(HERE, "nba", "fuentes", "fetch_co.py"), date], capture_output=True, text=True)
        print("  kambi:", (r.stdout.strip().splitlines() or ["(sin salida)"])[-1], r.stderr.strip()[-300:])
        cop = os.path.join(HERE, "datos", "odds", "co", f"{date}.json")
        if r.returncode == 0 and os.path.exists(cop):
            co = json.load(open(cop, encoding="utf-8"))["games"]
    keep = []
    for g in sl_games:  # sin cuotas de DraftKings: mercado de Rushbet; sin ninguna, el partido espera a la revisión
        key = f"{g['away']}@{g['home']}"
        mk = g["market"]
        if not all(k in mk for k in ("ml_home", "spread_home", "total")):
            b = next((b for b in co.get(key, {}).get("books", []) if all(k in b for k in ("ml_home", "spread_home", "total"))), None)
            if b:
                g["market"] = {"ml_home": b["ml_home"], "ml_away": b["ml_away"], "spread_home": b["spread_home"][0],
                               "spread_odds_home": b["spread_home"][1], "spread_odds_away": b["spread_away"][1],
                               "total": b["total"][0], "over_odds": b["total"][1], "under_odds": b["total"][2]}
                g["notes"].append(f"Mercado de {b['book']} (DraftKings aún sin línea)")
            else:
                print(f"  {key}: sin cuotas de equipo en ninguna casa; queda fuera hasta la revisión")
                continue
        keep.append(g)
    sl_games = keep
    if not sl_games:
        print("Ningún partido tiene cuotas todavía.")
        return 2

    # props
    pl, cnt = ({}, {}) if "--sin-props-us" in sys.argv else sao_props(date, games, cur_names)
    src["props"] = f"scoresandodds /nba/props/<stat> sin ?date= ({stamp}; mejor cuota por lado): " + \
        ", ".join(f"{k} {v}" for k, v in cnt.items())
    slate = {"date": date, "sources": src, "b2b_adj": b2b_adj, "games": sl_games, "prop_lines": pl}
    sp = os.path.join(HERE, "datos", "slates", f"{date}.json")
    json.dump(slate, open(sp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if co:  # props de Rushbet/BetPlay que no traiga scoresandodds (combinadas, robos...) y escalonadas X+
        from fuentes import fetch_co
        fetch_co.merge_props(date, co)
    if borrador:  # la sesión de Claude lo revisa (adj, bajas de otras fuentes) y lo copia a slates/<fecha>.json
        os.makedirs(os.path.join(HERE, "datos", "slates", "borrador"), exist_ok=True)
        os.replace(sp, os.path.join(HERE, "datos", "slates", "borrador", f"{date}.json"))
        print(f"borrador en datos/slates/borrador/{date}.json")
    print(f"slate: {len(sl_games)} partidos, {sum(len(g['out']) for g in sl_games)} OUT, "
          f"{sum(len(g['gtd']) for g in sl_games)} en duda, props de {len(pl)} jugadores")
    return 0


if __name__ == "__main__":
    sys.exit(main())

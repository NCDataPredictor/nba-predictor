"""Avisos al celular cuando una revisión de bajas/cuotas cambia los picks de un partido (15-nov).

Flujo (lo usa tareas/revision_bajas_cuotas.txt):
  1. Al empezar la revisión, ANTES de tocar bajas o re-simular:
       python nba/avisos.py snap 2026-11-15
     guarda en .avisos/snap_<fecha>.json los picks con valor (value_bets) y las bajas de cada partido de la jornada.
  2. Después de bajas.py y/o build_site.py:
       python nba/avisos.py diff 2026-11-15 --label "Revisión 18:15 ET"
     compara con la foto y, por cada partido que aún no empieza y cuyos picks o bajas cambiaron, añade un aviso a
     docs/data/avisos.json (título, texto y enlace al partido). Imprime lo que añadió; si nada cambió no toca el archivo.
  3. git add docs/data/avisos.json junto con el resto del PR. Al llegar a main, la acción de GitHub
     .github/workflows/avisos.yml manda por OneSignal los avisos nuevos a quienes los activaron en la web.

Aviso "ya están los picks del día" (18-nov, pedido de Nicolas): build_site.py --stage morning llama a day(FECHA)
al terminar; añade un solo aviso por jornada (gid "") cuando ya hay picks con valor o soñadora. A mano:
  python nba/avisos.py day 2026-11-18 [--force]

Otros:
  python nba/avisos.py send --before <sha>   # (lo corre la acción) envía los avisos que no estaban en <sha>
  python nba/avisos.py test ["texto"]        # (acción manual) aviso de prueba a todos los suscritos
  python nba/avisos.py list [fecha]

La web también muestra estos avisos en la campana del encabezado, así que sirven aunque el usuario no active el push.
Sin snapshot, diff compara contra --ref (por defecto origin/main).
"""
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raíz del repo
DATA = os.path.join(HERE, "docs", "data")
PATH = os.path.join(DATA, "avisos.json")
CONF = os.path.join(DATA, "push.json")
SNAP_DIR = os.path.join(HERE, ".avisos")
KEEP_DAYS = 7
ET = timezone(timedelta(hours=-5))  # hora del este (sin horario de verano en noviembre-marzo)


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# Dirección pública de la web (para los enlaces de los avisos). Se cambia en docs/data/push.json → "site".
SITE = _load(CONF, {}).get("site") or "https://nba-predictor-9hf.pages.dev/"


def _git_json(ref, rel, default):
    try:
        out = subprocess.run(["git", "show", f"{ref}:{rel}"], cwd=HERE, capture_output=True, check=True).stdout
        return json.loads(out.decode("utf-8"))
    except (subprocess.CalledProcessError, ValueError):
        return default


def bet_key(b):
    return "|".join(str(b.get(k) or "") for k in ("kind", "player", "team", "stat", "side")) or b.get("label", "")


def state(index, bajas, date):
    """{gid: {matchup, tip, picks: {key: label}, outs: {player: status}}} de la jornada."""
    st = {}
    for g in index.get("games", []):
        if g.get("date") != date:
            continue
        st[g["id"]] = dict(away=g["away"], home=g["home"], tip=g.get("tip_et"),
                           picks={bet_key(b): b["label"] for b in g.get("value_bets") or []},
                           lines={bet_key(b): b.get("line") for b in g.get("value_bets") or []}, outs={})
    for x in (bajas or {}).get("list", []):
        if x.get("date") == date and x.get("gid") in st:
            st[x["gid"]]["outs"][x["player"]] = x.get("status", "out")
    return st


def current(date):
    return state(_load(os.path.join(DATA, "index.json"), {}), _load(os.path.join(DATA, "bajas.json"), {}), date)


def planb_picks(gid, players):
    """Etiquetas de los picks plan B (index.json games[].wo[equipo].planb) de esos jugadores, si siguen en la simulación."""
    g = next((x for x in _load(os.path.join(DATA, "index.json"), {}).get("games", []) if x.get("id") == gid), None)
    out = []
    for W in ((g or {}).get("wo") or {}).values():
        for who, A in (W.get("planb") or {}).items():
            if who in players:
                out += [b["label"] for b in A.get("picks", [])]
    return out


def snap(date):
    os.makedirs(SNAP_DIR, exist_ok=True)
    p = os.path.join(SNAP_DIR, f"snap_{date}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(current(date), f, ensure_ascii=False, indent=1)
    print(f"Foto de {date} guardada en {os.path.relpath(p, HERE)}")


def tip_dt(date, tip):
    try:
        h, m = map(int, (tip or "").split(":"))
        y, mo, d = map(int, date.split("-"))
        return datetime(y, mo, d, h, m, tzinfo=ET)
    except ValueError:
        return None


def hhmm(tip):
    try:
        h, m = map(int, tip.split(":"))
        return f"{(h - 1) % 12 + 1}:{m:02d} {'pm' if h >= 12 else 'am'}"
    except (ValueError, AttributeError):
        return tip or ""


def short(name):
    p = name.split()
    return " ".join(p[1:]) if len(p) > 1 else name


def diff(date, label="", ref="origin/main", force=False):
    snap_p = os.path.join(SNAP_DIR, f"snap_{date}.json")
    before = _load(snap_p, None)
    if before is None:
        print(f"(sin foto en {os.path.relpath(snap_p, HERE)}: comparo contra {ref})")
        before = state(_git_json(ref, "docs/data/index.json", {}), _git_json(ref, "docs/data/bajas.json", {}), date)
    after = current(date)
    now = datetime.now(timezone.utc)
    new = []
    for gid, a in after.items():
        b = before.get(gid)
        if not b:
            continue
        t = tip_dt(date, a.get("tip"))
        if t and t <= now and not force:
            continue  # ya empezó: nadie puede tomar el pick
        added = [a["picks"][k] for k in a["picks"] if k not in b["picks"]]
        removed = [b["picks"][k] for k in b["picks"] if k not in a["picks"]]
        moved = [a["picks"][k] for k in a["picks"] if k in b["picks"] and b["picks"][k] != a["picks"][k]]
        outs = [p for p, s in a["outs"].items() if b["outs"].get(p) != s and s == "out"]
        doubts = [p for p, s in a["outs"].items() if b["outs"].get(p) != s and s != "out"]
        back = [p for p in b["outs"] if p not in a["outs"]]
        if not (added or removed or moved or outs or doubts or back):
            continue
        parts = []
        if outs:
            parts.append("Bajas: " + ", ".join(short(p) for p in outs) + " OUT.")
        if doubts:
            parts.append("En duda: " + ", ".join(short(p) for p in doubts) + ".")
        if back:
            parts.append("Vuelve" + ("n" if len(back) > 1 else "") + ": " + ", ".join(short(p) for p in back) + ".")
        if added:
            parts.append(("Pick nuevo: " if len(added) == 1 else "Picks nuevos: ") + "; ".join(added) + ".")
        if moved:
            parts.append("Línea movida: " + "; ".join(moved) + ".")
        if removed:
            parts.append(("Sale: " if len(removed) == 1 else "Salen: ") + "; ".join(removed) + ".")
        pb = planb_picks(gid, outs + doubts)  # picks plan B de quien pasó a OUT o a duda (si no se re-simuló aún)
        if pb:
            parts.append("Plan B: " + "; ".join(pb[:3]) + ".")
        if not (added or removed or moved or pb):
            parts.append("Los picks del modelo no cambian.")
        body = " ".join(parts)
        if len(body) > 230:
            body = body[:227].rstrip() + "…"
        title = f"{a['away']} @ {a['home']} ({hhmm(a.get('tip'))} ET): " + ("cambian los picks" if (added or removed or moved)
                                                                           else "picks plan B" if pb else "novedades de bajas")
        at = now.isoformat(timespec="minutes")
        aid = hashlib.sha1(f"{gid}|{at}|{body}".encode()).hexdigest()[:16]
        new.append(dict(id=aid, at=at, date=date, gid=gid, title=title, body=body, label=label, url=SITE + "#" + gid,
                        added=added, removed=removed, moved=moved, outs=outs, doubts=doubts, back=back,
                        planb=pb, picks_changed=bool(added or removed or moved or pb)))
    if not new:
        print("Sin cambios de picks ni bajas en partidos por empezar: no hay aviso.")
        return []
    data = _load(PATH, {"list": []})
    cut = (now - timedelta(days=KEEP_DAYS)).date().isoformat()
    data["list"] = [x for x in data.get("list", []) if x.get("date", "") >= cut] + new
    data["updated"] = now.isoformat(timespec="minutes")
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    for x in new:
        print(f"AVISO {x['title']}\n  {x['body']}")
    return new


def _fmt_day(date):
    meses = "ene feb mar abr may jun jul ago sep oct nov dic".split()
    y, m, d = map(int, date.split("-"))
    return f"{d}-{meses[m - 1]}"


def _dec(x):
    return f"{x:.2f}".rstrip("0").rstrip(".")


def day(date, force=False):
    """Un aviso por jornada cuando se publican los picks de la mañana. No repite si ya hay uno de esa fecha."""
    data = _load(PATH, {"list": []})
    if not force and any(x.get("kind") == "jornada" and x.get("date") == date for x in data.get("list", [])):
        print(f"Ya hay aviso de picks del {date}: no se repite.")
        return None
    index = _load(os.path.join(DATA, "index.json"), {})
    games = [g for g in index.get("games", []) if g.get("date") == date]
    now = datetime.now(timezone.utc)
    pending = [g for g in games if not (tip_dt(date, g.get("tip_et")) and tip_dt(date, g.get("tip_et")) <= now)]
    n_val = sum(len(g.get("value_bets") or []) for g in pending)
    dream, ladder = (index.get("dream") or {}).get(date), (index.get("dream_ladder") or {}).get(date)
    pp = ((index.get("dream_pp") or {}).get(date) or {}).get("short")  # soñadora por partido (23-dic): su combinada del día
    if not pending or not (n_val or dream or ladder or pp):
        print(f"Jornada {date} sin picks con valor ni soñadora en partidos por empezar: todavía no hay aviso.")
        return None
    n_g = sum(1 for g in pending if g.get("value_bets"))
    parts = []
    if n_val:
        parts.append(f"{n_val} pick{'s' if n_val > 1 else ''} con valor en {n_g} partido{'s' if n_g > 1 else ''}.")
    sd = [f"{lab} cuota {_dec(x['dec'])}" for lab, x in (("Soñadora", dream), ("escalonada", ladder), ("Combinada por partido", pp)) if x and x.get("dec")]
    if sd:
        parts.append(" y ".join(sd) + ".")
    first = min((g.get("tip_et") for g in pending if g.get("tip_et")), default=None)
    if first:
        parts.append(f"Primer partido {hhmm(first)} ET.")
    body = " ".join(parts)
    at = now.isoformat(timespec="minutes")
    title = f"Ya están los picks del {_fmt_day(date)} ({len(pending)} partido{'s' if len(pending) > 1 else ''})"
    aid = hashlib.sha1(f"jornada|{date}|{at}".encode()).hexdigest()[:16]
    x = dict(id=aid, at=at, date=date, gid="", kind="jornada", title=title, body=body, label="Picks del día", url=SITE,
             added=[], removed=[], moved=[], outs=[], doubts=[], back=[], planb=[], picks_changed=False)
    cut = (now - timedelta(days=KEEP_DAYS)).date().isoformat()
    data["list"] = [y for y in data.get("list", []) if y.get("date", "") >= cut] + [x]
    data["updated"] = at
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"AVISO {title}\n  {body}")
    return x


# ---------- envío ----------
# Desde la acción de GitHub (avisos.yml) o, mientras Actions no corra, desde la propia revisión en la nube tras el merge:
#   python nba/avisos.py send --before <sha de main antes del merge>
# Ambos usan la misma idempotency_key por aviso, así que OneSignal no lo manda dos veces.

def _post(payload, key):
    req = urllib.request.Request("https://api.onesignal.com/notifications", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Key {key}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


# Sitio central: un solo OneSignal para NBA, Serie A, Premier y Champions, y cada liga manda en paralelo.
# 30-nov: antes la NBA solo llegaba a quien tenía el tag "nba" o no tenía "serie_a"; quien activó los avisos desde una
# liga de fútbol (tag serie_a/premier) y nunca abrió la campana de la NBA dejó de recibirla. Ahora va a todos los
# suscritos salvo quien desactivó la NBA (tag nba = "0"); las ligas de fútbol usan la misma regla con su tag.
FILTRO_NBA = [{"field": "tag", "key": "nba", "relation": "not_exists"}, {"operator": "OR"},
              {"field": "tag", "key": "nba", "relation": "=", "value": "1"}]


def push(title, body, url, ident):
    app = (_load(CONF, {}) or {}).get("onesignal_app_id") or os.environ.get("ONESIGNAL_APP_ID")
    key = os.environ.get("ONESIGNAL_REST_API_KEY")
    if not app or not key:
        print("Falta onesignal_app_id en docs/data/push.json o el secreto ONESIGNAL_REST_API_KEY: no se envía.")
        return False
    uid = hashlib.md5(ident.encode()).hexdigest()
    if not title.startswith("🏀"):
        title = "🏀 " + title   # emoji de la liga: en el celular se distingue de un vistazo de los de fútbol (⚽)
    payload = dict(app_id=app, target_channel="push", filters=FILTRO_NBA,
                   headings={"en": title, "es": title}, contents={"en": body, "es": body}, web_url=url,
                   chrome_web_icon=SITE + "icons/icon-192.png", firefox_icon=SITE + "icons/icon-192.png", web_push_topic=ident.split("|")[0][:60],
                   idempotency_key=f"{uid[:8]}-{uid[8:12]}-4{uid[13:16]}-a{uid[17:20]}-{uid[20:32]}")
    try:
        r = _post(payload, key)
    except Exception as e:  # red bloqueada, clave mala…: no debe tumbar la revisión
        detail = e.read().decode(errors="replace")[:300] if hasattr(e, "read") else ""
        print(f"No se pudo enviar «{title}»: {e} {detail}")
        return False
    if not r.get("id") or r.get("errors"):
        print(f"OneSignal no lo mandó a nadie: {title} → {r}")
        return False
    print(f"Enviado: {title} → {r}")
    entrega(app, key, r["id"])
    return True


def entrega(app, key, nid, espera=15):
    """Cuántos dispositivos lo recibieron (OneSignal tarda unos segundos en contarlo). Solo informa."""
    import time
    time.sleep(espera)
    req = urllib.request.Request(f"https://api.onesignal.com/notifications/{nid}?app_id={app}",
                                 headers={"Authorization": f"Key {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode())
        print(f"  Entrega: {d.get('successful')} recibidos, {d.get('failed')} fallidos, {d.get('errored')} con error, "
              f"{d.get('remaining')} pendientes")
    except Exception as e:
        print(f"  No se pudo leer la entrega: {e}")


def send(before):
    old = {x["id"] for x in _git_json(before, "docs/data/avisos.json", {}).get("list", [])} if before else set()
    now = datetime.now(timezone.utc)
    n = 0
    for x in _load(PATH, {}).get("list", []):
        if x["id"] in old:
            continue
        t = tip_dt(x["date"], next((g.get("tip_et") for g in _load(os.path.join(DATA, "index.json"), {}).get("games", [])
                                    if g["id"] == x["gid"]), None))
        if t and t <= now:
            print(f"Omitido (ya empezó): {x['title']}")
            continue
        push(x["title"], x["body"], x["url"], (x["gid"] or f"jornada-{x['date']}") + "|" + x["id"])
        n += 1
    print(f"{n} aviso(s) nuevos procesados.")


def main(a):
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd = a[0]
    opt = lambda k, d=None: a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else d
    if cmd == "snap":
        snap(a[1])
    elif cmd == "diff":
        diff(a[1], label=opt("--label", ""), ref=opt("--ref", "origin/main"), force="--force" in a)
    elif cmd == "day":
        day(a[1], force="--force" in a)
    elif cmd == "send":
        send(opt("--before"))
    elif cmd == "test":
        msg = a[1] if len(a) > 1 else "Prueba: así te llegará un aviso cuando cambien los picks de un partido."
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        push("NBA Predictor", msg, SITE, "prueba|" + stamp)
    elif cmd == "list":
        for x in _load(PATH, {}).get("list", []):
            if len(a) < 2 or x["date"] == a[1]:
                print(f"{x['at']} {x['title']}\n  {x['body']}")
    else:
        sys.exit(f"Comando desconocido: {cmd}")


if __name__ == "__main__":
    main(sys.argv[1:])

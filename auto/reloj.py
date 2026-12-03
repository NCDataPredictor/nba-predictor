"""
Reloj de respaldo del autopiloto (3-dic): los cron de GitHub (schedule) de este repo no se disparan, así que este
proceso corre dentro de una acción (reloj.yml) y lanza con workflow_dispatch las acciones del autopiloto a su hora.
Si en ese turno la acción ya corrió por su cuenta (p. ej. porque el cron de GitHub volvió a funcionar), no la repite.
Corre ~5 h 40 min y al final se relanza a sí mismo (el GITHUB_TOKEN sí puede lanzar workflow_dispatch).

Uso (en la acción): python auto/reloj.py [--minutos 340]
"""
import json, os, subprocess, sys, time
from datetime import datetime, timedelta, timezone

REPO = os.environ.get("GITHUB_REPOSITORY", "NCDataPredictor/nba-predictor")
# (acción, horas UTC "HH:MM"): las mismas horas que los cron de cada .yml
SLOTS = [
    ("auto-resultados.yml", ["07:30", "09:40", "13:40"]),
    ("auto-manana.yml", ["15:45"]),
    ("auto-revision.yml", [f"{h:02d}:15" for h in list(range(16, 24)) + list(range(0, 4))]),
]
WINDOW = timedelta(minutes=50)  # si el reloj arranca tarde, aún lanza los turnos de los últimos 50 min


def gh(*a):
    r = subprocess.run(["gh", "api", *a], capture_output=True, text=True)
    if r.returncode:
        print("  gh api falló:", " ".join(a), r.stderr.strip()[-300:], flush=True)
        return None
    return r.stdout


def ran_since(wf, t):
    out = gh(f"repos/{REPO}/actions/workflows/{wf}/runs?per_page=5&created=%3E%3D{t:%Y-%m-%dT%H:%M:%SZ}",
             "--jq", ".total_count")
    return out is not None and out.strip() not in ("", "0")


def due(now):
    for wf, hours in SLOTS:
        for hm in hours:
            h, m = map(int, hm.split(":"))
            for day in (now.date() - timedelta(days=1), now.date()):
                t = datetime(day.year, day.month, day.day, h, m, tzinfo=timezone.utc)
                if t <= now < t + WINDOW:
                    yield wf, t


def main():
    a = sys.argv[1:]
    mins = int(a[a.index("--minutos") + 1]) if "--minutos" in a else 340
    end = datetime.now(timezone.utc) + timedelta(minutes=mins)
    done = set()
    print(f"Reloj hasta {end:%H:%M} UTC", flush=True)
    while datetime.now(timezone.utc) < end:
        now = datetime.now(timezone.utc)
        for wf, t in due(now):
            if (wf, t) in done:
                continue
            done.add((wf, t))
            if ran_since(wf, t - timedelta(minutes=2)):
                print(f"{now:%H:%M} {wf} ({t:%H:%M}) ya corrió solo", flush=True)
            elif gh("-X", "POST", f"repos/{REPO}/actions/workflows/{wf}/dispatches", "-f", "ref=main") is not None:
                print(f"{now:%H:%M} lanzada {wf} (turno {t:%H:%M} UTC)", flush=True)
        time.sleep(60)
    out = gh("-X", "POST", f"repos/{REPO}/actions/workflows/reloj.yml/dispatches", "-f", "ref=main")
    print("Relevo del reloj:", "lanzado" if out is not None else "FALLÓ", flush=True)
    return 0 if out is not None else 1


if __name__ == "__main__":
    sys.exit(main())

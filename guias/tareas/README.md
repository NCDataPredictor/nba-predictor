# Tareas programadas (rutinas)

| Tarea | Cuándo (Bogotá) | Qué publica |
|---|---|---|
| Resultados NBA (madrugada) | 3:10 | resultados de la jornada anterior |
| Picks diarios NBA (mañana) | 11:20 | desde el 3-dic parte del borrador del autopiloto (`datos/slates/borrador/HOY.json`): revisa bajas y el `adj`, añade Betano, simula y publica |
| ~~Revisión de bajas y cuotas~~ | — | desde el 3-dic la hace `auto-revision.yml` (GitHub Actions); la mañana ya no programa la cadena de Claude |

**Merge automático (desde el 2-dic):** las rutinas no mergean desde la sesión. Al crear el PR le ponen la etiqueta
`auto-merge` (`gh api repos/NCDataPredictor/nba-predictor/issues/<N>/labels -f "labels[]=auto-merge"`) y
`.github/workflows/automerge.yml` lo mergea con squash, redespliega Cloudflare y manda los avisos. Si choca con
main, la acción lo comenta en el PR: rebasar y hacer push. Los cambios de modelo no llevan la etiqueta.

**Autopiloto (GitHub Actions, sin sesiones de Claude, desde el 3-dic):**

| Acción | Cuándo (Bogotá) | Qué publica |
|---|---|---|
| `auto-resultados.yml` | 2:30, reintentos 4:40 y 8:40 | box scores de AYER desde la API JSON de ESPN (`auto/fetch_results.py`), `evaluate.py`, `nba/build_site.py --stage results`; sube directo a main (`auto/publicar.sh`) |
| `auto-revision.yml` | cada hora de 11:15 a 22:15 (sale enseguida si no quedan partidos) | parte de ESPN, cuotas DraftKings y props de scoresandodds de los partidos por empezar; si algo cambió: `bajas.py`, re-simula los pendientes `--stage pregame` y avisos (`auto/revision.py`) |
| `auto-manana.yml` | 10:45 (modo borrador: solo insumos para la sesión de las 11:20; 13:30 si en publicar salió sin props) | jornada de HOY con `auto/manana.py` (ESPN: calendario, cuotas DraftKings, parte de lesiones; basketball-reference; scoresandodds; Rushbet/BetPlay por Kambi) + build_db/build_slate/build_site `--stage morning` |

Modos (variables de repositorio `AUTOPILOTO_MANANA` y `AUTOPILOTO_REVISION`): la mañana va por defecto en `borrador`
(insumos a main para la sesión de Claude + ensayo completo en la rama `autopiloto-ensayo`); `ensayo` no toca main;
`publicar` publica sin Claude (si main ya tiene `datos/slates/HOY.json`, no lo pisa). Las revisiones van por defecto en
`publicar` (sobre main); `ensayo` las manda a la rama. Diferencias con la tarea de Claude: el ajuste de roster por bajas
(`adj`) sale de una regla fija (`ADJ_*` en `auto/manana.py`), las dudas salen solo del parte de ESPN (probable 0.85,
questionable 0.5, doubtful 0.2) y no lee Betano ni noticias sueltas (X, Rotoworld).

Si `datos/results/AYER.json` ya tiene todos los partidos, no hace nada (así no choca con la tarea de Claude de las 3:10).
A mano: Actions → "Autopiloto NBA - resultados" → Run workflow (fecha opcional).

## Tarea de Windows del PC (sin Claude, desde el 3-dic)

Lo que GitHub Actions no puede bajar (stats.nba.com y Betano CO dan 403 desde sus servidores) lo baja el PC de Nicolas
con `pc/tarea_pc.py`, en una copia del repo aparte (`Documents\NCDataPredictor\nba-auto`, venv `..\.venv-auto` con
requests, nba_api, pandas y numpy), y lo sube directo a main:

| Hora (Bogotá) | Modo | Sube |
|---|---|---|
| 9:30 | `rankings` | `datos/tracking/HOY.csv` (modelo 1.8.2) y `datos/db/raw/HOY/` (stats.nba.com: métricas, play types, zonas) |
| 10:50 y 16:30 | `betano` | `datos/odds/props/HOY_CO.json` (props O/U de Betano, solo lectura) |

Se instalan con `pc\instalar_tareas.bat` (carpeta "NCData" del Programador de tareas). Registro en `pc/logs/`.
Si el PC está apagado no pasa nada: la sesión de la mañana usa el snapshot anterior y Betano por Chrome si falta.

## Reloj de respaldo (desde el 3-dic)

El 3-dic ningún cron (schedule) de GitHub se disparó en este repo. `reloj.yml` corre `auto/reloj.py` ~5 h 40 min: a la
hora de cada cron del autopiloto (resultados, borrador de la mañana, revisiones) lanza esa acción con workflow_dispatch
si no corrió sola en ese turno, y al terminar se relanza. Para pararlo, desactivar "Reloj del autopiloto" en Actions.

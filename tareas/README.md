# Tareas programadas (rutinas)

| Tarea | Cuándo (Bogotá) | Qué publica |
|---|---|---|
| Resultados NBA (madrugada) | 3:10 | resultados de la jornada anterior |
| Picks diarios NBA (mañana) | 11:20 | picks del día y programa la 1.ª revisión de bajas |
| Revisión de bajas y cuotas | 45 min antes del 1.er partido y cada hora | bajas, cuotas y re-simulación (`revision_bajas_cuotas.txt`) |

**Merge automático (desde el 2-dic):** las rutinas no mergean desde la sesión. Al crear el PR le ponen la etiqueta
`auto-merge` (`gh api repos/NCDataPredictor/nba-predictor/issues/<N>/labels -f "labels[]=auto-merge"`) y
`.github/workflows/automerge.yml` lo mergea con squash, redespliega Cloudflare y manda los avisos. Si choca con
main, la acción lo comenta en el PR: rebasar y hacer push. Los cambios de modelo no llevan la etiqueta.

**Autopiloto (GitHub Actions, sin sesiones de Claude, desde el 3-dic):**

| Acción | Cuándo (Bogotá) | Qué publica |
|---|---|---|
| `auto-resultados.yml` | 2:30, reintentos 4:40 y 8:40 | box scores de AYER desde la API JSON de ESPN (`auto/fetch_results.py`), `evaluate.py`, `build_site.py --stage results`; sube directo a main (`auto/publicar.sh`) |
| `auto-revision.yml` | cada hora de 11:15 a 22:15 (sale enseguida si no quedan partidos) | parte de ESPN, cuotas DraftKings y props de scoresandodds de los partidos por empezar; si algo cambió: `bajas.py`, re-simula los pendientes `--stage pregame` y avisos (`auto/revision.py`) |
| `auto-manana.yml` | 11:30 (13:30 si salió sin props) | jornada de HOY con `auto/manana.py` (ESPN: calendario, cuotas DraftKings, parte de lesiones; basketball-reference; scoresandodds; Rushbet/BetPlay por Kambi) + build_db/build_slate/build_site `--stage morning` |

`auto-manana.yml` y `auto-revision.yml` tienen dos modos (variables de repositorio `AUTOPILOTO_MANANA` y `AUTOPILOTO_REVISION`): `ensayo` (por defecto) sube el
resultado solo a la rama `autopiloto-ensayo` para compararlo con lo que publica Claude; `publicar` lo sube a main
(si main ya tiene `slates/HOY.json`, no lo pisa). Diferencias con la tarea de Claude: el ajuste de roster por bajas
(`adj`) sale de una regla fija (`ADJ_*` en `auto/manana.py`), las dudas salen solo del parte de ESPN (probable 0.85,
questionable 0.5, doubtful 0.2) y no lee Betano ni noticias sueltas (X, Rotoworld).

Si `results/AYER.json` ya tiene todos los partidos, no hace nada (así no choca con la tarea de Claude de las 3:10).
A mano: Actions → "Autopiloto NBA - resultados" → Run workflow (fecha opcional).

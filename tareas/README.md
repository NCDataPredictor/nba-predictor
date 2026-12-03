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

Si `results/AYER.json` ya tiene todos los partidos, no hace nada (así no choca con la tarea de Claude de las 3:10).
A mano: Actions → "Autopiloto NBA - resultados" → Run workflow (fecha opcional).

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

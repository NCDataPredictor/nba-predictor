# CLAUDE.md — mapa del repo (leer esto antes de explorar)

Repo de NCData Predictor NBA. Todo se corre **desde la raíz**: `python nba/<script>.py ...`.
Responde en español. Los cambios de modelo se revisan con Nicolas antes de mergear; los PR de rutinas llevan la
etiqueta `auto-merge` (la acción `.github/workflows/automerge.yml` los mergea; las sesiones nunca mergean).

## Dónde está cada cosa

| Carpeta | Qué hay |
|---|---|
| `nba/` | código del modelo y la web: `model.py`, `build_slate.py`, `build_site.py`, `por_partido.py` (soñadora por partido), `evaluate.py`, `bajas.py`, `avisos.py`, `without.py`, `minutes.py`, `tracking.py`, `context.py`, `db_link.py`, `player_cards.py`, `league_view.py`, `roles_view.py`, `line_moves.py`, `injuries.py`, `dos_min.py` (prueba de 2 minutos en contra, en observación), `widget_feed.py` (docs/data/widget.json para el widget de iPhone) |
| `nba/fuentes/` | bajan o arman datos: `build_db.py` (BD de rankings), `ingest_dump.py`, `build_raw.py` (game logs → raw/h2h), `fetch_co.py` (Rushbet/BetPlay, solo PC), `merge_combos.py`, `compare_books.py`, `defmatch.py`, `cup_stats.py`, `fetch_nbacom.js` y `fetch_matchups.js` (consola de Chrome) |
| `nba/backtests/` | `backtest_h2h.py` (corre cada madrugada), `backtest_market.py`, `bt_shots.py`, `bt_stars.py`, `bt_defmatch.py` |
| `datos/` | `games/` `slates/` (+`borrador/`) `raw/` `results/` `odds/` (`props/`, `co/`, `combos/`) `h2h/` `players/` `gamelogs/nba/` `tracking/` `roles/` `matchups/nba/` `cup/` `db/` (`raw/` + sqlite/json generados, ignorados) |
| `auto/` | autopiloto en GitHub Actions: `manana.py`, `revision.py`, `fetch_results.py`, `reloj.py`, `publicar.sh` |
| `pc/` | tareas de Windows del PC (`correr.bat rankings|betano|tracking` → `tarea_pc.py`); no mover: las tareas instaladas apuntan aquí |
| `docs/` | la web (Cloudflare Pages); `docs/data/` lo escribe `build_site.py` y la web lo lee de R2 (lo sube `datos-r2.yml` con cada cambio en main, sin build). `docs/README.md` = guía de publicación y rutinas |
| `guias/` | `tareas/` (prompts de tareas programadas), `futbol/`, `migracion/` |

## Comandos frecuentes

```
python nba/fuentes/build_db.py                                   # BD de rankings (si falta datos/db/rankings_latest.json)
python nba/build_slate.py datos/slates/FECHA.json 40000          # slate -> datos/games/
python nba/build_site.py FECHA --sims 40000 --stage morning --for FECHA
python nba/build_site.py FECHA_AWAY@HOME --sims 40000 --stage pregame --for FECHA
python nba/evaluate.py FECHA && python nba/build_site.py FECHA --stage results --for FECHA
python nba/bajas.py add FECHA "Jugador" --note "..." --source "..."   # baja sin re-simular (commit docs/data/bajas.json)
python nba/avisos.py snap|diff FECHA
```

## Reglas
- No editar `docs/data/` a mano: se regenera con `build_site.py`.
- Las soñadoras publicadas no se reemplazan en el día (`build_site.py` lo garantiza).
- Historia de cambios del modelo: `CHANGELOG.md` (las rutas viejas que cita, sin `nba/` ni `datos/`, son de antes del 4-dic-2026).

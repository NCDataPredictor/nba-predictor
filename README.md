# NBA Predictor

Simulador Monte Carlo de partidos NBA y player props, con una web estática que muestra
por partido las apuestas con mayor valor (probabilidad del modelo vs cuota).

Mapa rápido de carpetas y comandos: [`CLAUDE.md`](CLAUDE.md). Publicar y rutinas diarias: [`docs/README.md`](docs/README.md).
Cambios del modelo: [`CHANGELOG.md`](CHANGELOG.md).

## Estructura

```
nba/              código del modelo y de la web (se corre desde la raíz: python nba/<script>.py)
  fuentes/        scripts que bajan o arman datos (BD de rankings, game logs, cuotas CO, emparejamientos, Copa)
  backtests/      pruebas del modelo contra resultados reales
datos/            todo lo que generan o leen las rutinas (JSON/CSV versionados)
auto/             autopiloto en GitHub Actions (mañana, revisiones, resultados, reloj)
pc/               tareas de Windows del PC de Nicolas (rankings, tracking, Betano)
docs/             la web publicada (Cloudflare Pages); docs/data/ lo escribe nba/build_site.py
guias/            notas: tareas programadas, fútbol, migración
.github/workflows acciones de GitHub
```

## Piezas del modelo (`nba/`)

- `model.py`: modelo y simulación (`python nba/model.py datos/games/<partido>.json`)
- `build_slate.py`: arma los JSON de una jornada (`datos/slates/<fecha>.json` + `datos/raw/<fecha>/` → `datos/games/`) y los simula
- `build_site.py`: corre el modelo para todos los partidos y escribe `docs/data/`
- `evaluate.py`: compara lo publicado con lo real (`python nba/evaluate.py <fecha>` → `datos/results/<fecha>_eval.json`)
- `without.py`: sección "Si no juega…" y picks plan B (simulación sin cada titular); `build_site.py` la llama sola
- `db_link.py`, `context.py`, `minutes.py`, `tracking.py`: ajustes del modelo (BD de rankings, contexto, minutos, tracking)
- `player_cards.py`, `league_view.py`, `roles_view.py`, `line_moves.py`: vistas extra de la web
- `bajas.py`, `avisos.py`, `injuries.py`: bajas de última hora, avisos al celular y parte de lesiones de la liga
- `fuentes/build_db.py`: BD de rankings de los 30 equipos (ver `datos/db/README.md`)

## Datos (`datos/`)

- `games/`: un JSON de entrada por partido · `slates/`: una jornada por fecha (y `slates/borrador/`)
- `raw/<fecha>/`: stats por jugador (cur.csv / prior.csv) · `db/raw/<fecha>/`: snapshots de rankings
- `results/`: box scores reales y su evaluación · `odds/`: cuotas por casa, props US/CO, combinadas
- `h2h/<temporada>.json`: cruces de la temporada anterior · `gamelogs/nba/`: game logs oficiales de nba.com
- `players/`: rookies / sin temporada previa · `tracking/`: tracking ast/reb de nba.com · `roles/`: uso y rol real (USG%, toques, play types) del PC
- `matchups/nba/`: emparejamientos defensivos · `cup/`: NBA Cup (partidos de Copa e historia)

## Detalles

- **H2H**: `datos/h2h/<temporada>.json` trae los enfrentamientos de la temporada anterior (box scores de ESPN por jugador y
  máxima ventaja de cada equipo); los cruces de esta temporada salen solos de `datos/results/` (modelo 1.3.3) y se
  muestran junto a los de la anterior, marcando los de Copa.
- **"Si no juega…" y plan B** (`nba/without.py`): compañeros con / sin cada titular (simulación sin él y partidos reales
  sin él); añade ~15 s por partido. Con esa simulación, `build_site.plan_b_bets` arma los **picks plan B** (15-nov):
  props de sus compañeros con valor si él no juega (p publicada + 75% del cambio del modelo, EV ≥ 3%, +4 pts de prob.,
  máx. 4 por ausente). Van en `without[equipo].absent[].plan_b` y en index.json `wo[equipo].planb`; la portada los
  muestra para los jugadores en duda (gtd < 0.95 o `bajas.py --duda`) y como "Activado" si `bajas.py add` lo da OUT.
  No cuentan en el tope diario ni en las unidades; al liquidar quedan "void" si el ausente jugó.
- **NBA Cup**: `datos/cup/<temporada>.json` lista los partidos de Copa por fecha y grupo; `build_site.py` los marca como
  de Copa aunque su JSON no lo diga (añadir cada noche de Copa nueva). `datos/cup/history.json`
  (`python nba/fuentes/cup_stats.py` con `datos/cup/raw/`): fase de grupos 2023-24 a 2025-26 con la línea de cierre;
  la Copa no tiene más puntos (-1.2 pts por partido frente a la liga, 58-61 al over).

## Después de cada jornada
1. Guardar marcadores y box scores en `datos/results/<fecha>.json` (lo hace `auto/fetch_results.py`).
2. `python nba/evaluate.py <fecha>`: aciertos, calibración, picks ganados/perdidos, errores por jugador.
3. `python nba/build_site.py <fecha>`: los partidos con resultado no se vuelven a simular; la web muestra
   el resultado real, cada pick liquidado y el historial del modelo.

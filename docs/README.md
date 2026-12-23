# Web del NBA Predictor

Sitio estático (sin servidor) que muestra, por partido, la proyección del modelo y las apuestas
ordenadas por valor esperado (probabilidad del modelo vs cuota).

## Actualizar
```
python nba/build_site.py              # corre el modelo para todos los datos/games/*.json y escribe docs/data/
python nba/build_site.py 2026-10-27   # solo los partidos de una fecha
```
Luego sube los cambios de `docs/` (git add docs && git commit && git push).

## Las tres actualizaciones diarias
Cada jornada se publica tres veces (tareas programadas en la nube, hora de Colombia). Cada una pasa `--stage` a
`build_site.py` para que la web muestre en "Actualizaciones de la jornada" qué se hizo y cuándo:

| Etapa | Cuándo | Qué hace | Comando |
|---|---|---|---|
| `results` | madrugada (~3:10) | box scores reales de AYER en `datos/results/AYER.json`, `evaluate.py`; picks, SGP y parlays entre partidos quedan liquidados | `python nba/build_site.py AYER --stage results --for AYER` |
| `morning` | mañana (~11:20) | partidos de HOY con BD, bajas, H2H y cuotas; programa la revisión de bajas | `python nba/build_site.py HOY --sims 40000 --stage morning --for HOY` |
| `pregame` | 30-60 min antes del primer partido | bajas de última hora (ESPN injuries); re-simula solo si algo cambió | `python nba/build_site.py HOY --sims 40000 --stage pregame --for HOY` |
| `pregame` (horaria) | cada hora después, mientras queden partidos por empezar | bajas y cuotas de los partidos aún sin empezar; re-simula y publica solo si algo cambió; se detiene sola | `python nba/build_site.py HOY_<AWAY>@<HOME> ... --sims 40000 --stage pregame --for HOY` |

**Mañana con borrador del autopiloto (desde el 3-dic):** a las 10:45 la acción `auto-manana.yml` sube a main
`datos/slates/borrador/HOY.json` (calendario, horas, cuotas DraftKings, b2b, bajas y dudas del parte de ESPN, `adj` por regla,
props de scoresandodds y de Rushbet/BetPlay), `datos/raw/HOY/cur.csv` y `prior.csv` (basketball-reference), `datos/odds/HOY.json`
(DraftKings + Rushbet/BetPlay), `datos/odds/co/HOY.json`, los H2H 2025-26 que faltaban y `datos/slates/borrador/HOY/team_pergame.csv`
/ `opp_pergame.csv`. La sesión de las 11:20 NO vuelve a bajar nada de eso: copia el borrador a `datos/slates/HOY.json`, revisa
bajas con otras fuentes y el `adj` (es cálculo de la sesión), añade Betano, simula y publica.
**Revisiones de bajas y cuotas (desde el 3-dic):** las hace `auto-revision.yml` cada hora (sin Claude). La sesión de la
mañana ya no programa la cadena de revisiones.

**Mañana: segunda fuente de props (obligatorio desde el 2-dic).** Además de las props del slate, la tarea de la
mañana guarda SIEMPRE las de la otra fuente en `datos/odds/props/HOY_CO.json` (Betano, leído desde el Chrome del PC: memoria
nba-betano-chrome; todos los O/U, también robos, tapones y robos+tapones) o `datos/odds/props/HOY_US.json` (scoresandodds,
si el slate es de Betano), ANTES de `build_site.py`. Sin ese archivo la regla P de errores de cuota (error de precio)
no puede salir. En las combinadas de scoresandodds pedir también `stl`, `blk` y `stocks` (los usa la regla R).

**Revisiones horarias (10-nov):** la tarea de la mañana programa la primera revisión 45 min antes del primer partido con el prompt de `tareas/revision_bajas_cuotas.txt` (cambia FECHA y DETALLE). Cada revisión mira bajas y cuotas solo de los partidos que aún no empiezan y, al terminar, se reprograma una vez (dentro de 60 min, o 30 min antes del siguiente partido si es antes) mientras quede algún partido que empiece más de 40 min después; si no queda ninguno, no programa nada y la cadena se acaba. Para cambiar lo que hacen las revisiones basta editar ese archivo.

**Bajas de última hora (11-nov):** `docs/data/bajas.json` es una lista rápida de jugadores confirmados fuera después de
la última simulación. La web la lee al abrir y, en los partidos sin jugar, quita al momento a esos jugadores de los
player props, picks, picks sin cuota, escalones X+, parlays (SGP y entre partidos) y del soñador (su pata se cambia
sola por el mejor reemplazo que cumpla las reglas, o queda anulada), muestra "Bajas de última hora" en la portada y
"Bajas del partido" en cada partido (nuevas, ya simuladas y dudas, con lo que dice "Si no juega…"), y marca con ⚠ las
apuestas de equipo y de compañeros que aún cuentan con él. Comandos: `python nba/bajas.py add FECHA "Jugador" [--duda]
[--note ...] [--source ...]`, `python nba/bajas.py rm FECHA "Jugador"`, `python nba/bajas.py list`. Se publica con un commit
solo de ese archivo (sin build_site.py). Al re-simular, `build_site.py` llama a `bajas.sync()`: la baja que ya no
está en la simulación queda `"sim": true` (la web solo la muestra en el resumen); las jornadas de hace más de 3 días
se borran solas.

Para solo marcar una etapa sin re-simular nada: `python nba/build_site.py ninguno --stage pregame --for HOY` (un filtro
que no coincide con ningún partido reconstruye solo `index.json`). `index.json` guarda `updates` = `{jornada: {etapa:
hora UTC}}` (últimas 14 jornadas) y `last_stage`.

**Commit de cada etapa: siempre `git add -A docs/`** (no solo `docs/data/*.json`). Desde "Mi combinada" (PR #40),
`build_site.py` escribe `docs/data/sims/<id>.bin` para cada partido sin jugar y lo borra al cargar su resultado. Desde
el 22-dic esos `.bin` **no van a git** (están en `.gitignore`: eran la mitad del peso del repo), solo a R2: los sube la
propia corrida o, si la jornada entró por PR, la acción "Datos a R2", que los rehace idénticos (misma semilla) con
`python nba/build_site.py --samples-only`. Si a `build_site.py` le falta el de un partido sin jugar, lo rehace solo.

**Soñadora por partido (23-dic, la vigente):** `nba/por_partido.py` → `index.json` `dream_pp` = `{jornada: combinada}`. Va
partido a partido y saca todas las líneas X+ con valor (sin tope; ninguna si no hay margen) con cuota real entre 1,12 y 1,60 que la
casa ofrece muy por debajo de la proyección y que se sostiene en recientes, H2H, rival y otros de su posición (`why`); `short` es la combinada del día (todas esas líneas). Cuotas:
`datos/odds/props/<fecha>_COX.json` (escaleras de Betano, las baja el PC; si las hay, solo Betano) y si no, Rushbet/BetPlay. Sin cuota real no sale.
Las de abajo (soñador, escalonada, mixta y techo) ya no se arman; quedan en el historial.

**Parlay soñador (9-nov):** una combinada larga por jornada con cuota total entre 50 y 200 (`index.json` →
`dream` = `{jornada: parlay}`), armada por `build_site.py` con las patas más probables (player props con cuota a los
dos lados, prob. ≥ 55%, EV ≥ 0, sin jugadores en duda ni rookies): como mucho 2 por partido y solo si en la muestra
`sims/<id>.bin` no se estorban; como mucho la mitad de las patas al Under; se elige la de mayor prob. conjunta. Sale sola en la etapa `morning` (y se rehace en
`pregame` si se re-simulan todos los partidos aún sin jugar); `results` la liquida con 1 unidad por jornada (si una
pata se anula, cuenta la cuota de las demás). Para rehacerla sin re-simular nada:
`python nba/build_site.py ninguno --dream HOY`.

**Líneas escalonadas "X+" (9-nov):** cada partido trae `ladders` = `{jugador: {team, stat: [[k, prob, cuota mínima,
(cuota casa, EV)], ...]}}` (k+ = Over k−0.5; prob. corrida en logit igual que la mezcla con la casa movió la línea
principal) y la web las muestra en "Líneas escalonadas (X+)". Sale sola en `morning`/`pregame`; para una jornada ya
publicada sin cambiar picks: `python nba/build_site.py <fecha> --ladder-only`. Las cuotas reales de esas líneas solo
llegan de Rushbet/BetPlay (`nba/fuentes/fetch_co.py` en el PC): `merge_props` escribe `alt_lines` en el slate
(`{jugador: {stat: [[línea, over, under|null], ...]}}`), `build_slate.py` las pasa al partido y `build_site.py` las
convierte en `alt_bets` (las de un solo lado se quitan el margen con el de la línea principal). Nunca son pick con
valor: solo entran en los SGP y en el soñador.

**Historial de jugadores (% Últ. 10 / H2H):** `datos/gamelogs/nba/leaguegamelog_P_<temporada>.csv` son los game logs
oficiales de nba.com (todas las filas de jugador de temporada regular, con FGM/FGA, 3PM/3PA, FTM/FTA). Desde la nube
stats.nba.com no responde: se bajan desde el PC de Nicolas con Claude in Chrome (fetch a `stats.nba.com/stats/leaguegamelog`
desde una página de nba.com/stats) y se suben a GitHub. Los días posteriores al CSV salen de `datos/results/`, así que no hace
falta bajarlos cada día. Para refrescar los % de una jornada ya publicada sin re-simular ni cambiar picks:
`python nba/build_site.py <fecha> --hr-only`.

**Insumos de la jornada desde los game logs (2-nov):** si el CSV de la temporada actual llega hasta AYER,
`python nba/fuentes/build_raw.py HOY --h2h AWAY@HOME ...` escribe `datos/raw/HOY/cur.csv`, `datos/raw/HOY/prior.csv`,
`datos/db/raw/HOY/team_pergame.csv` y `opp_pergame.csv` (formato B-Ref) y añade a `datos/h2h/<temporada anterior>.json` los
cruces que falten, sin WebFetch a basketball-reference. Si el CSV va atrasado, avisa: entonces se sigue con B-Ref.

## Publicación (Cloudflare Pages, desde 15-nov)

- **Datos y web van por separado (22-dic).** `docs/data/` lo sube a R2 (bucket `ncdata`) la acción "Datos a R2" con cada
  cambio en main, y la web lo lee de ahí: una revisión de bajas o cuotas no gasta un build de Cloudflare (500 al mes).
  Solo un cambio de `docs/` fuera de `docs/data/` pide build. Para saber si un dato salió, mirar esa acción (dice
  `origen=r2 ... igual a main=si`), no el check "Actualizar NCData Predictor".
- Repo: `NCDataPredictor/nba-predictor` (antes `ncerva1/nba-predictor`, transferido el 15-nov).
- Cloudflare Pages publica la carpeta `docs/` de `main` en cada push (sin comando de build). Dirección:
  `https://nba-predictor-9hf.pages.dev/` (más adelante, dominio propio); cada partido en `#<id>`.
- **Aviso "ya están los picks del día" (18-nov):** `nba/build_site.py ... --stage morning` añade a `docs/data/avisos.json`
  un aviso por jornada en cuanto hay picks con valor o soñadora en partidos por empezar (si la mañana sale sin props,
  lo deja para la siguiente corrida de mañana; nunca repite). La acción de merge automático lo manda al mergear
  (ver abajo); a mano, si hiciera falta: `python nba/avisos.py send --before <sha de main antes del merge>`
  (misma idempotency_key que la acción de GitHub: no duplica).
- **Merge automático de las rutinas (2-dic):** las sesiones ya NO mergean. Los PRs de resultados, picks de la
  mañana y revisiones de bajas/cuotas llevan la etiqueta `auto-merge`, que se pone justo después de crear el PR:
  `gh api repos/NCDataPredictor/nba-predictor/issues/<N>/labels -f "labels[]=auto-merge"`. La acción
  `.github/workflows/automerge.yml` lo mergea con squash, pide el redespliegue de Cloudflare y manda los avisos
  nuevos de `docs/data/avisos.json`. Si el PR choca con main, comenta en el PR: rebasar y hacer push (se mergea
  sola). Comprobar con `gh api repos/NCDataPredictor/nba-predictor/pulls/<N> --jq .merged`. Los cambios de
  modelo o de la web que Nicolas debe revisar NO llevan la etiqueta.
- Los enlaces de los avisos usan `docs/data/push.json` → `"site"`. Si cambia la dirección, actualízala ahí y
  en OneSignal (Settings → Push & In-App → Web → Site URL).
- `migracion/redireccion-github-io/index.html` es la página para la dirección vieja de github.io: redirige a la
  nueva y le pasa lo guardado en el navegador (`#migrar=...`, la web nueva lo importa y une Mis picks/Mi combinada).

## Ver en local
```
cd docs && python -m http.server 8000   # abrir http://localhost:8000
```

## Cuotas de varias casas
Guarda las cuotas del día en `datos/odds/<fecha>.json` (formato: `{"games": {"AWAY@HOME": {"books": [{"book": "FanDuel", "spread_away": [4.5, -110], "spread_home": [-4.5, -110], "total": [233.5, -108, -112], "ml_away": 154, "ml_home": -180}]}}}`).
Desde el 12-nov (modelo 1.5.1) las cuotas de props se pasan al margen de una casa colombiana tipo Betano (`localize_odds`, `CO_OVERROUND` = 1.08): no hace falta hacer nada a mano. Si algún día un partido trae las props de una casa colombiana real, poner `"prop_odds_region": "CO"` en su datos/games/*.json para que no se ajusten.
`build_site.py` usa la línea más repetida entre las casas, promedia sus cuotas y muestra la mejor casa para cada apuesta. Si un partido no aparece en ese archivo, usa el `market` del JSON del partido (y -110 si falta la cuota).

### Casas de Colombia (Rushbet, BetPlay)
`python nba/fuentes/fetch_co.py <fecha>` descarga sus cuotas de la API de Kambi (solo responde desde una conexión normal,
no desde la nube: correrlo en el PC), guarda `datos/odds/co/<fecha>.json` y las mezcla en `datos/odds/<fecha>.json` con
`"region": "CO"`. La web las marca con la etiqueta CO y muestra la mejor opción en Colombia de cada apuesta.
Después, `python nba/build_site.py <fecha>`.

### Misma prop en Betano y en EE. UU. (desde el 20-nov)
Cada jornada, además de las props que usa el slate, guarda las de la **otra** fuente con el mismo formato que
`prop_lines` (`{jugador: {stat: [línea, over, under]}}`, cuotas americanas):
- si el slate usa Betano (`"prop_odds_region": "CO"`), las de scoresandodds en `datos/odds/props/<fecha>_US.json`;
- si usa scoresandodds, las de Betano (cuando se puedan leer desde el Chrome del PC) en `datos/odds/props/<fecha>_CO.json`.
No cambian los picks: sirven para medir con `python nba/fuentes/compare_books.py <fechas>` si Betano paga más que el precio
justo (sin margen) del mercado de EE. UU. Si una fuente no tiene props ese día, no pasa nada: se guarda lo que haya.

### Errores de cuota
`build_site.odds_errors` marca en cada prop `err` (desde el 2-dic reglas R = Under de robos y S = Under de
suplentes; A/B/C apagadas; `price_errors` añade P = Betano paga más que lo justo de EE. UU.) y `err_cap` elige
hasta 10 por jornada (2 por jugador). Aparte, `streak_obs`/`obs_cap` marcan hasta 8 "rachas en observación"
(`obs_bets`, récord `obs_*`; no son picks). Van en `err_bets` del índice y la portada los muestra con su récord propio.

### Tracking de asistencias y rebotes (modelo 1.8.2, desde el 4-dic)
`datos/tracking/<fecha>.csv` (player_id,player,team,g10,min10,ast10,pa10,reb10,rc10,g,min,ast,pa,reb,rc) con asistencias
potenciales y oportunidades de rebote de nba.com (leaguedashptstats Passing/Rebounding, PerMode=Totals, LastNGames=10
y 0). Solo responde desde el PC: se baja cada mañana antes de las 10:30 (Bogotá). `tracking.py` mezcla 50/50 las
tasas de asistencias y rebotes del modelo con las de tracking; si falta el archivo del día usa el último que haya.

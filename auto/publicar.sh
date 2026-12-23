#!/usr/bin/env bash
# Sube a main lo que dejó una rutina automática (GitHub Actions), sin PR ni sesión de Claude.
# Uso: auto/publicar.sh "mensaje del commit" ruta1 [ruta2 ...]
# - commit como "NCData autopiloto"; si main avanzó mientras tanto, rebase y reintento (hasta 4 veces)
# - si el rebase choca (p. ej. un PR que también rehízo docs/data/index.json): descarta el commit, deja la carpeta igual
#   a main y termina con código 3, para que quien llama rehaga su trabajo sobre lo nuevo (23-dic)
# - si cambió docs/data/: sube los datos a R2 aquí mismo, antes de los avisos (22-dic). No basta datos-r2.yml: lo que
#   lanza el reloj con el token de Actions no dispara otras acciones. Si R2 falla 3 veces, termina en error sin avisar.
# - si cambió docs/ fuera de docs/data/: pide el redespliegue de ncdatapredictor.pages.dev (/nba) con CF_DEPLOY_HOOK_NCDATA
#   (el push con el token de Actions no dispara ncdata.yml ni avisos.yml); Cloudflare Pages (nba-predictor-9hf)
#   publica solo con cada push
# - si cambió docs/data/avisos.json: manda los avisos nuevos (ONESIGNAL_REST_API_KEY)
set -euo pipefail
MSG="$1"; shift
git config user.name "NCData autopiloto"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A -- "$@"
if git diff --cached --quiet; then echo "Nada que publicar."; exit 0; fi
BEFORE=$(git rev-parse HEAD)
git commit -qm "$MSG"
for i in 1 2 3 4; do
  if git push -q origin HEAD:main; then break; fi
  [ "$i" = 4 ] && { echo "::error::No se pudo subir a main"; exit 1; }
  sleep $((i * 5))
  if ! git pull -q --rebase origin main; then
    git rebase --abort 2>/dev/null || true
    git fetch -q origin main && git reset -q --hard origin/main
    echo "::warning::Choca con lo que acaba de llegar a main: hay que rehacerlo sobre lo nuevo."; exit 3
  fi
  BEFORE=$(git rev-parse HEAD~1)
done
echo "Publicado: $(git rev-parse HEAD)"
if ! git diff --quiet "$BEFORE" HEAD -- docs/data; then
  if [ -n "${R2_ACCESS_KEY_ID:-}" ]; then
    for i in 1 2 3; do
      if pip install -q boto3==1.45.6 && python auto/subir_r2.py; then echo "Datos en R2: ya se ven en la web."; break; fi
      [ "$i" = 3 ] && { echo "::error::Los datos quedaron en main pero no en R2: la web sigue con los anteriores. Correr la acción \"Datos a R2\"."; exit 1; }
      sleep $((i * 10))
    done
  else
    echo "::warning::Sin claves de R2: los datos no se subieron a la web."
  fi
fi
if ! git diff --quiet "$BEFORE" HEAD -- docs ':(exclude)docs/data'; then
  if [ -n "${HOOK:-}" ]; then
    curl -fsS -X POST "$HOOK" > /dev/null && echo "Redespliegue pedido (/nba)." || echo "::warning::El deploy hook de Cloudflare falló"
  else
    echo "Sin CF_DEPLOY_HOOK_NCDATA: no se pide redespliegue de /nba."
  fi
fi
if ! git diff --quiet "$BEFORE" HEAD -- docs/data/avisos.json; then
  python nba/avisos.py send --before "$BEFORE" || echo "::warning::Falló el envío de avisos"
fi

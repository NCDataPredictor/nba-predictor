#!/usr/bin/env bash
# Sube a main lo que dejó una rutina automática (GitHub Actions), sin PR ni sesión de Claude.
# Uso: auto/publicar.sh "mensaje del commit" ruta1 [ruta2 ...]
# - commit como "NCData autopiloto"; si main avanzó mientras tanto, rebase y reintento (hasta 4 veces)
# - PUBLICAR=0: guarda en main sin pedir build ni mandar avisos (el commit lleva la marca "[sin publicar]", que
#   ncdata.yml respeta; lo publica el siguiente build). PUBLICAR=1: pide el build aunque docs/ no cambie en este commit.
# - si cambió docs/: pide el redespliegue de ncdatapredictor.pages.dev (/nba) con CF_DEPLOY_HOOK_NCDATA
#   (el push con el token de Actions no dispara ncdata.yml ni avisos.yml); Cloudflare Pages (nba-predictor-9hf)
#   publica solo con cada push
# - si cambió docs/data/avisos.json: manda los avisos nuevos (ONESIGNAL_REST_API_KEY)
set -euo pipefail
MSG="$1"; shift
[ "${PUBLICAR:-}" = 0 ] && MSG="$MSG [sin publicar]"
git config user.name "NCData autopiloto"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A -- "$@"
if git diff --cached --quiet; then echo "Nada que publicar."; exit 0; fi
BEFORE=$(git rev-parse HEAD)
git commit -qm "$MSG"
for i in 1 2 3 4; do
  if git push -q origin HEAD:main; then break; fi
  [ "$i" = 4 ] && { echo "::error::No se pudo subir a main"; exit 1; }
  sleep $((i * 5)); git pull -q --rebase origin main
  BEFORE=$(git rev-parse HEAD~1)
done
echo "Publicado: $(git rev-parse HEAD)"
if [ "${PUBLICAR:-}" = 0 ]; then echo "Guardado sin publicar."; exit 0; fi
if [ "${PUBLICAR:-}" = 1 ] || ! git diff --quiet "$BEFORE" HEAD -- docs; then
  if [ -n "${HOOK:-}" ]; then
    curl -fsS -X POST "$HOOK" > /dev/null && echo "Redespliegue pedido (/nba)." || echo "::warning::El deploy hook de Cloudflare falló"
  else
    echo "Sin CF_DEPLOY_HOOK_NCDATA: no se pide redespliegue de /nba."
  fi
fi
if ! git diff --quiet "$BEFORE" HEAD -- docs/data/avisos.json; then
  python nba/avisos.py send --before "$BEFORE" || echo "::warning::Falló el envío de avisos"
fi

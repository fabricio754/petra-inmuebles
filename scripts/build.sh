#!/bin/bash
# Build Command de Render: bash scripts/build.sh
# petra-comun es un repo privado: la llave GH_TOKEN_COMUN (solo lectura, en el
# grupo petra-shared-secrets) se usa solo durante pip y no queda en ningún archivo.
set -euo pipefail
if [ -n "${GH_TOKEN_COMUN:-}" ]; then
  export GIT_CONFIG_COUNT=1
  export GIT_CONFIG_KEY_0="url.https://x-access-token:${GH_TOKEN_COMUN}@github.com/fabricio754/petra-comun.insteadOf"
  export GIT_CONFIG_VALUE_0="https://github.com/fabricio754/petra-comun"
else
  echo "AVISO: falta GH_TOKEN_COMUN; no se podrá instalar petra-comun"
fi
pip install -r requirements.txt
unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
playwright install chromium

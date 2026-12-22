#!/usr/bin/env bash
# Pruebas de seguridad, con un resumen por categoría (docs/security.md).
#
#   bash scripts/security.sh                   # todas
#   bash scripts/security.sh deps secrets      # solo algunas
#
# deps       dependencias de cada uv.lock con vulnerabilidades altas o críticas que ya tienen corrección
# code       análisis estático de seguridad del código Python (reglas S de Ruff)
# secrets    credenciales en todo el historial de Git
# workflows  configuración insegura de GitHub Actions
# images     imágenes de docker-compose.yml; informa sin fallar: su corrección depende de cada fabricante
# attacks    fuzzing, mensajes hostiles y abuso de reglas contra los servicios reales (requiere make up)
#
# Requiere docker y uv. Las herramientas están fijadas por digest: la misma versión aquí y en CI.
set -uo pipefail
cd "$(dirname "$0")/.."

OSV=ghcr.io/google/osv-scanner:v2.8.0@sha256:ac5adadd5ad1bedcb2b09b68f7955084237754dbcc2cb77220fdb05d3d71cb7e
GITLEAKS=ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f
TRIVY=ghcr.io/aquasecurity/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
ZIZMOR=ghcr.io/zizmorcore/zizmor:1.33.1@sha256:ecd3ffe6158de1322e05a044ed43749bee12b1dccb7e1a7859bc6ac4b2a1c516

# En Git Bash, docker necesita la ruta de Windows y que no se traduzcan las del contenedor.
export MSYS_NO_PATHCONV=1
ROOT=$(pwd -W 2>/dev/null || pwd)
PROJECTS="backend/orders-inventory backend/audit-catalog e2e"

in_container() {
  docker run --rm -v "$ROOT:/repo:ro" -w /repo "$@"
}

scan_deps() {
  local lockfiles=() lock report
  while IFS= read -r lock; do lockfiles+=(-L "$lock"); done \
    < <(git ls-files --cached --others --exclude-standard -- '*uv.lock' '*package-lock.json')
  report=$(in_container "$OSV" scan source --config osv-scanner.toml --format json "${lockfiles[@]}")
  # 1: encontró vulnerabilidades, y decide osv_gate.py. Más de 1: no pudo analizar.
  [ $? -le 1 ] || return 1
  uv run --no-project python scripts/osv_gate.py <<< "$report"
}

scan_code() {
  local project status=0
  for project in $PROJECTS; do
    (cd "$project" && uv run --no-env-file ruff check --select S --ignore S101 .) || status=1
  done
  return $status
}

scan_secrets() {
  in_container "$GITLEAKS" git /repo --redact --no-banner
}

scan_workflows() {
  in_container "$ZIZMOR" --offline --min-severity medium .github/workflows
}

scan_images() {
  # En un PR, que Docker Hub o la base de Trivy rechacen la descarga es un aviso; fuera de él, falla.
  local image attempt scanned status=0
  for image in $(sed -n 's/^ *image: *//p' docker-compose.yml); do
    scanned=0
    for attempt in 1 2 3; do
      docker run --rm -v orderflow-trivy-cache:/root/.cache/trivy "$TRIVY" \
        image --image-src remote --quiet --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed \
        --table-mode summary "$image" && scanned=1 && break
      sleep $((attempt * 5))
    done
    if [ $scanned = 0 ]; then
      echo "AVISO: Trivy no pudo analizar $image"
      [ "${GITHUB_EVENT_NAME:-}" = pull_request ] || status=1
    fi
  done
  return $status
}

scan_attacks() {
  local env_file=()
  [ -f .env ] && env_file=(--env-file ../.env)
  (cd e2e && uv run "${env_file[@]}" pytest -m security)
}

selected=("$@")
[ $# -gt 0 ] || selected=(deps code secrets workflows images attacks)
summary="" failed=0
for category in "${selected[@]}"; do
  if ! declare -F "scan_$category" > /dev/null; then
    echo "Categoría desconocida: $category" >&2
    exit 2
  fi
  echo "==> $category"
  if "scan_$category"; then verdict=ok; else verdict=FALLA failed=1; fi
  summary+=$(printf '%-10s %s' "$category" "$verdict")$'\n'
done
printf '\n==> Resumen de seguridad\n%s' "$summary"
exit $failed

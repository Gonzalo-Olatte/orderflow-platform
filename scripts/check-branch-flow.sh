#!/usr/bin/env bash
# Valida que un Pull Request respete el flujo de ramas de OrderFlow.
# Uso: scripts/check-branch-flow.sh <rama-destino> <rama-origen>
#
#   master       <- QA | hotfix/<id>-<slug>
#   QA           <- development | master            (master: devolver un hotfix)
#   development  <- feature/<id>-<slug> | fix/<id>-<slug> | QA   (QA: devolver un hotfix)
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "Uso: $0 <rama-destino> <rama-origen>" >&2
  exit 2
fi

base="$1"
head="$2"
task='[0-9a-z]{6,}-[a-z0-9]+(-[a-z0-9]+)*'

allowed() {
  case "$base" in
    master)
      [[ "$head" == "QA" || "$head" =~ ^hotfix/${task}$ ]] ;;
    QA)
      [[ "$head" == "development" || "$head" == "master" ]] ;;
    development)
      [[ "$head" == "QA" || "$head" =~ ^(feature|fix)/${task}$ ]] ;;
    *)
      return 0 ;;  # las ramas no protegidas no tienen restricción de origen
  esac
}

if allowed; then
  echo "OK: '$head' -> '$base' respeta el flujo de ramas."
else
  echo "::error::'$head' no puede abrir un PR hacia '$base'. Flujo permitido:"
  echo "  master      <- QA | hotfix/<clickup-id>-<slug>"
  echo "  QA          <- development | master (devolver un hotfix)"
  echo "  development <- feature/<clickup-id>-<slug> | fix/<clickup-id>-<slug> | QA (devolver un hotfix)"
  exit 1
fi

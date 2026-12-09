#!/usr/bin/env bash
# Mutation testing del dominio de un servicio: falla si algún mutante no muere.
#
# Uso: scripts/check-mutation.sh <carpeta-del-servicio>
#
# `mutmut run` termina con código 0 aunque sobrevivan mutantes, por eso el resultado se
# decide con `mutmut results`, que solo lista los mutantes que no murieron.
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Uso: $0 <carpeta-del-servicio>" >&2
  exit 2
fi

cd "$1"
uv run mutmut run
uv run mutmut export-cicd-stats
cat mutants/mutmut-cicd-stats.json
echo

pending="$(uv run mutmut results)"
if [[ -n "$pending" ]]; then
  echo "Mutantes que no murieron:"
  echo "$pending"
  while read -r name _; do
    uv run mutmut show "${name%:}"
  done <<< "$pending"
  exit 1
fi
echo "Todos los mutantes murieron."

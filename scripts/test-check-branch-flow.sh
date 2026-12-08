#!/usr/bin/env bash
# Pruebas de scripts/check-branch-flow.sh: cada caso indica destino, origen y resultado esperado.
set -uo pipefail

script="$(dirname "$0")/check-branch-flow.sh"
failures=0

expect() {
  local result="$1" base="$2" head="$3"
  if "$script" "$base" "$head" >/dev/null 2>&1; then actual=allow; else actual=deny; fi
  if [[ "$actual" == "$result" ]]; then
    printf '  ok    %-5s %-12s <- %s\n' "$result" "$base" "$head"
  else
    printf '  FALLA %-5s %-12s <- %s (obtuvo %s)\n' "$result" "$base" "$head" "$actual"
    failures=$((failures + 1))
  fi
}

expect allow master      QA
expect allow master      hotfix/1dffe4jbt9z-corregir-stock
expect deny  master      development
expect deny  master      feature/1dffe4jbt7f-dominio
expect deny  master      hotfix/sin-id
expect deny  master      hotfix/1dffe4jbt9z-Corregir

expect allow QA          development
expect allow QA          master
expect deny  QA          feature/1dffe4jbt7f-dominio
expect deny  QA          hotfix/1dffe4jbt9z-corregir-stock

expect allow development feature/1dffe4jbt7f-dominio-product-stock
expect allow development fix/1dffe4jbyz1-rama-de-origen
expect allow development QA
expect deny  development master
expect deny  development hotfix/1dffe4jbt9z-corregir-stock
expect deny  development mi-rama
expect deny  development feature/sin_id
expect deny  development feature/1dffe4jbt7f-

expect allow feature/x   cualquier-rama

if "$script" master >/dev/null 2>&1; then
  echo "  FALLA sin argumentos debería terminar con error"; failures=$((failures + 1))
else
  echo "  ok    uso incorrecto termina con error"
fi

if [[ $failures -gt 0 ]]; then
  echo "$failures caso(s) fallaron"
  exit 1
fi
echo "Todos los casos pasaron"

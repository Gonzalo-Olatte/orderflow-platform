"""Decide si las vulnerabilidades que encontró OSV-Scanner detienen el CI.

Lee su informe JSON por la entrada estándar y falla si alguna es alta o crítica (CVSS 7 o más) y ya
tiene una versión corregida. Una sin puntaje cuenta como alta: puede ser un paquete malicioso. Las
demás se muestran sin fallar. Las aceptadas van en ``osv-scanner.toml``, con motivo y vencimiento.
"""

import json
import sys

HIGH = 7.0


def has_fix(vulnerability, package):
    return any(
        "fixed" in event
        for affected in vulnerability.get("affected", [])
        if affected.get("package", {}).get("name") == package
        for version_range in affected.get("ranges", [])
        for event in version_range.get("events", [])
    )


def findings(report):
    """(bloquea, archivo, paquete, versión, ids, puntaje, tiene corrección) por vulnerabilidad."""
    for result in report.get("results") or []:
        for found in result.get("packages", []):
            package = found["package"]
            by_id = {item["id"]: item for item in found.get("vulnerabilities", [])}
            for group in found.get("groups", []):
                score = group.get("max_severity") or ""
                malicious = any(name.startswith("MAL-") for name in group["ids"])
                fix = any(has_fix(by_id[name], package["name"]) for name in group["ids"])
                high = not score or float(score) >= HIGH
                yield (
                    malicious or (high and fix),
                    result["source"]["path"],
                    package["name"],
                    package["version"],
                    ", ".join(group["ids"]),
                    score or "sin puntaje",
                    fix,
                )


def main():
    found = list(findings(json.load(sys.stdin)))
    for blocks, path, name, version, ids, score, fix in found:
        verdict = "BLOQUEA" if blocks else "aviso"
        correction = "con corrección" if fix else "sin corrección"
        print(f"{verdict:<8} {name} {version} · {ids} · CVSS {score} · {correction} · {path}")
    print(f"Dependencias: {len(found)} vulnerabilidades conocidas")
    return 1 if any(blocks for blocks, *_ in found) else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env bash
# Badge de cobertura del README (udesa-x#220).
#
#   coverage-badge.sh render <porcentaje> <salida.svg>
#       Genera el SVG. Verde desde 85% (el piso del gate), rojo por debajo.
#
#   coverage-badge.sh publish <porcentaje>
#       Publica el SVG como único commit de la rama `badges`, junto con el SHA
#       medido (GITHUB_SHA). No toca el working tree ni `main`. Si la rama ya
#       muestra un commit más nuevo de main, no la pisa: con dos pushes seguidos,
#       la corrida vieja puede terminar después que la nueva.
#       Requiere un checkout con historial completo y permiso contents: write.
set -euo pipefail
export LC_ALL=C # punto decimal en printf y awk, sin importar el locale

branch=badges
tmp=

render() {
  local pct value label=coverage color='#e05d44'
  # Solo un número decimal: printf aceptaría '"Unknown"' (lo que reporta Vitest
  # sin líneas medidas) como el código ASCII de la U, es decir 85.
  if ! [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; then
    echo "porcentaje inválido: '$1'" >&2
    return 1
  fi
  # Mismo redondeo a dos decimales con el que Jest, Vitest y pytest-cov
  # informan el total.
  pct=$(printf '%.2f' "$1")
  value="${pct}%"
  if awk -v p="$pct" 'BEGIN { exit !(p >= 85) }'; then
    color='#4c1'
  fi

  # Ancho aproximado del texto en Verdana 11px: 7px por carácter más 10px de margen.
  local label_width=$((${#label} * 7 + 10))
  local value_width=$((${#value} * 7 + 10))
  local width=$((label_width + value_width))

  cat >"$2" <<SVG
<svg xmlns="http://www.w3.org/2000/svg" width="$width" height="20" role="img" aria-label="$label: $value">
  <title>$label: $value</title>
  <rect width="$label_width" height="20" fill="#555"/>
  <rect x="$label_width" width="$value_width" height="20" fill="$color"/>
  <g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11">
    <text x="$((label_width / 2))" y="14">$label</text>
    <text x="$((label_width + value_width / 2))" y="14">$value</text>
  </g>
</svg>
SVG
}

publish() {
  local sha=${GITHUB_SHA:?GITHUB_SHA indica qué commit se midió}
  local published
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  render "$1" "$tmp/coverage.svg"

  # Si no se puede leer la rama, no se puede saber si ya muestra un commit más
  # nuevo: falla en vez de pisarla. ls-remote devuelve 2 si la rama no existe.
  local found=0
  git ls-remote --exit-code origin "refs/heads/$branch" >/dev/null || found=$?
  if [ "$found" -ne 0 ] && [ "$found" -ne 2 ]; then
    echo "No se pudo leer la rama $branch de origin." >&2
    return 1
  fi
  if [ "$found" -eq 0 ]; then
    git fetch --quiet origin "refs/heads/$branch"
    published=$(git show FETCH_HEAD:source-sha 2>/dev/null || true)
    if [ -n "$published" ] && [ "$published" != "$sha" ] &&
      git merge-base --is-ancestor "$sha" "$published" 2>/dev/null; then
      echo "La rama $branch ya muestra ${published:0:7}, posterior a ${sha:0:7}: no se actualiza."
      return 0
    fi
  fi

  echo "$sha" >"$tmp/source-sha"
  local svg_blob sha_blob tree commit
  svg_blob=$(git hash-object -w "$tmp/coverage.svg")
  sha_blob=$(git hash-object -w "$tmp/source-sha")
  tree=$(printf '100644 blob %s\tcoverage.svg\n100644 blob %s\tsource-sha\n' "$svg_blob" "$sha_blob" | git mktree)
  commit=$(git -c user.name='github-actions[bot]' \
    -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
    commit-tree "$tree" -m "Badge de cobertura de ${sha:0:7}")
  git push --quiet --force origin "$commit:refs/heads/$branch"
  echo "Badge publicado en $branch: $(printf '%.2f' "$1")% de ${sha:0:7}."
}

case "${1:-}" in
  render) render "${2:?porcentaje}" "${3:?salida.svg}" ;;
  publish) publish "${2:?porcentaje}" ;;
  *)
    echo "uso: $0 render <porcentaje> <salida.svg> | publish <porcentaje>" >&2
    exit 2
    ;;
esac

#!/usr/bin/env bash
# Tests de coverage-badge.sh (udesa-x#220). Corre en CI en cada PR, sin red:
# publica contra un repositorio bare temporal, nunca contra origin.
# Uso: .github/scripts/coverage-badge.test.sh
set -uo pipefail
export LC_ALL=C

script="$(cd "$(dirname "$0")" && pwd)/coverage-badge.sh"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.com
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.com
failures=0

check() { # check <descripción> <comando...>
  local name=$1
  shift
  if "$@" >/dev/null 2>&1; then
    echo "ok   - $name"
  else
    echo "FAIL - $name"
    failures=$((failures + 1))
  fi
}
fails() { ! "$@"; }
svg_has() { grep -qF "$2" "$1"; }
renders() { # renders <porcentaje> <texto esperado> <color esperado>
  "$script" render "$1" "$tmp/badge.svg" && svg_has "$tmp/badge.svg" ">coverage: $2<" &&
    svg_has "$tmp/badge.svg" "fill=\"$3\""
}

green='#4c1' red='#e05d44'
check "render redondea a dos decimales" renders 96.2567 '96.26%' "$green"
check "render: 85 es verde (piso del gate)" renders 85 '85.00%' "$green"
check "render: 84.99 es rojo" renders 84.99 '84.99%' "$red"
check "render: 100" renders 100 '100.00%' "$green"
for bad in '' abc '"Unknown"' Unknown '85%' '85,5' '-1' '1e2' null; do
  check "render rechaza '$bad'" fails "$script" render "$bad" "$tmp/bad.svg"
done
check "sin subcomando termina con error" fails "$script"

# publish contra un bare local: c1 < c2 < c3 en la historia de main.
git init -q --bare "$tmp/remote.git"
git clone -q "$tmp/remote.git" "$tmp/work" 2>/dev/null
cd "$tmp/work" || exit 1
for n in 1 2 3; do git commit -q --allow-empty -m "c$n"; done
c1=$(git rev-parse HEAD~2) c2=$(git rev-parse HEAD~1) c3=$(git rev-parse HEAD)
git push -q origin HEAD:refs/heads/main
publish() { GITHUB_SHA=$1 "$script" publish "$2"; }
shown() { git --git-dir="$tmp/remote.git" show "badges:$1"; }
shows() { [ "$(shown source-sha)" = "$1" ] && shown coverage.svg | grep -qF ">coverage: $2<"; }
single_commit() { [ "$(git --git-dir="$tmp/remote.git" rev-list --count badges)" = 1 ]; }
main_intact() { [ "$(git --git-dir="$tmp/remote.git" rev-parse main)" = "$c3" ]; }

check "publish crea la rama badges" publish "$c2" 90
check "badges muestra el valor y el commit medidos" shows "$c2" '90.00%'
check "un commit más nuevo reemplaza el badge" publish "$c3" 91
check "badges tiene un único commit" single_commit
check "una corrida vieja no pisa un badge más nuevo" publish "$c1" 50
check "el badge sigue mostrando el commit más nuevo" shows "$c3" '91.00%'
check "re-correr el mismo commit lo actualiza" publish "$c3" 92
check "publish no toca main" main_intact
check "publish no crea una rama local" test -z "$(git branch --list badges)"
check "publish no ensucia el working tree" test -z "$(git status --porcelain)"
check "publish sin GITHUB_SHA falla" fails env -u GITHUB_SHA "$script" publish 90
check "publish con un porcentaje inválido falla" fails publish "$c3" '"Unknown"'
check "el badge no cambia tras publicaciones fallidas" shows "$c3" '92.00%'

# Si no se puede leer badges, no se puede saber si hay un commit más nuevo:
# publish tiene que fallar en vez de pisar.
git remote set-url origin "$tmp/no-existe.git"
git remote set-url --push origin "$tmp/remote.git"
check "con la rama badges ilegible, publish falla" fails publish "$c1" 50
check "y no pisa el badge" shows "$c3" '92.00%'
git remote set-url origin "$tmp/remote.git"
git remote set-url --push origin "$tmp/remote.git"

git checkout -q --orphan rewritten
git commit -q --allow-empty -m "main reescrito"
check "con main reescrito (historia no relacionada) publica" publish "$(git rev-parse HEAD)" 88

if [ "$failures" -ne 0 ]; then
  echo "$failures test(s) fallaron"
  exit 1
fi
echo "coverage-badge.sh: todos los tests pasaron"

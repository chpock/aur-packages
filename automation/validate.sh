#!/usr/bin/env bash
set -euo pipefail

pkgbase=${1:?pkgbase required}
workdir=$(realpath -m "${2:?build directory required}")
repository=$PWD
export SRCDEST="$workdir/sources"
export BUILDDIR="$workdir/build"
export PKGDEST="$workdir/packages"

install_and_check() {
  local output=$1 packages=() elevate=()
  shift
  if (( EUID != 0 )); then elevate=(sudo); fi
  "${elevate[@]}" pacman -U --noconfirm "$@"
  pacman -Qpq "$@" > "$output"
  mapfile -t packages < "$output"
  pacman -Qkk "${packages[@]}"
}

# In CI the controller owns the validator, original recipe and decision. It
# installs only repository dependencies before any PKGBUILD code can run.
if [[ ${3:-} == --ci ]]; then
  [[ $EUID == 0 && ! -e $workdir ]] || exit 1
  install -d -o builder -g builder "$workdir"
  dependencies=()
  while read -r field equals value; do
    case $field in
      depends|makedepends|checkdepends|depends_x86_64|makedepends_x86_64|checkdepends_x86_64)
        name=${value%%[<=>]*}
        [[ $equals == = && $name =~ ^[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]*$ ]] || exit 1
        dependencies+=("$name") ;;
    esac
  done < /opt/checked/recipe/.SRCINFO
  if (( ${#dependencies[@]} )); then
    pacman -S --needed --asdeps --noconfirm -- "${dependencies[@]}"
  fi
  # No sudo or runner environment in makepkg, namcap or the archive checks.
  runuser -u builder -- env -i HOME=/home/builder PATH=/usr/bin LANG=C.UTF-8 \
    bash "$0" "$pkgbase" "$workdir" --build-only
  install_and_check /root/package-names "$PKGDEST"/*.pkg.tar.*
  exit 0
fi

mkdir -p "$SRCDEST" "$BUILDDIR" "$PKGDEST"
if [[ ${3:-} == --build-only ]]; then
  recipe_root=/opt/checked
  sync=()
else
  recipe_root=$workdir
  tar -cf "$workdir/recipe.tar" -C "$workdir" recipe
  sync=(--syncdeps)
fi
cd "$recipe_root/recipe"
makepkg --printsrcinfo > "$workdir/generated.SRCINFO"
diff -u .SRCINFO "$workdir/generated.SRCINFO"
makepkg --cleanbuild "${sync[@]}" --noconfirm
archives=("$PKGDEST"/*.pkg.tar.*)
[[ -f "${archives[0]}" ]] || { echo 'No package archives were built' >&2; exit 1; }

checker="$repository/automation/packages/$pkgbase/check.py"
policy="$repository/automation/packages/$pkgbase/namcap-exclude"
namcap_options=()
if [[ -f "$policy" ]]; then
  mapfile -t exclusions < <(grep -vE '^[[:space:]]*(#|$)' "$policy")
  # pydepends assumes global site-packages. Private runtimes need a mandatory
  # archive checker instead; no other namcap rule may be excluded here.
  if [[ ${#exclusions[@]} != 1 || ${exclusions[0]:-} != pydepends || ! -f "$checker" ]]; then
    echo 'Only pydepends may be replaced, and an archive check.py is required' >&2
    exit 1
  fi
  namcap_options=(-e pydepends)
fi

# namcap reports E: findings even when it exits successfully.
{
  if (( ${#namcap_options[@]} )); then
    echo 'namcap: replacing pydepends with the mandatory package archive check'
  fi
  namcap -m "${namcap_options[@]}" PKGBUILD "${archives[@]}"
} | tee "$workdir/namcap.log"
# Recipe findings use "PKGBUILD (pkgbase)" rather than the archive's single-word label.
if grep -Eq '^(PKGBUILD \([^)]*\)|[^[:space:]]+) E: ' "$workdir/namcap.log"; then
  echo 'namcap found packaging errors' >&2
  exit 1
fi
for archive in "${archives[@]}"; do
  if [[ -f "$checker" ]]; then
    python "$checker" "$archive" "$recipe_root/recipe"
  fi
done

if [[ ${3:-} != --build-only ]]; then
  install_and_check "$workdir/package-names" "${archives[@]}"
fi
tar -df "$recipe_root/recipe.tar" -C "$recipe_root"

#!/bin/bash
# Sign "Taset Neo.app" with one stable identity so macOS keeps its privacy permissions across updates.
#
# macOS remembers an Accessibility or Screen Recording grant by the app's *designated requirement*.
# An ad-hoc signature pins that requirement to the build's code hash, so every update looks like a
# new app and recording silently stops. Signed with the same certificate every time, the requirement
# is "identifier dev.taset.neo and certificate leaf = <that certificate>", which every build meets.
#
# Usage: sign-mac.sh APP [IDENTITY]
#   IDENTITY  a code-signing identity in the keychain (name or SHA-1); default $TASET_SIGN_IDENTITY.
#             Without one the app is signed ad hoc and the script says permissions will not survive.
# Optional: TASET_SIGN_KEYCHAIN names the keychain that holds the identity.
set -euo pipefail
app="${1:?usage: sign-mac.sh APP [IDENTITY]}"
identity="${2:-${TASET_SIGN_IDENTITY:-}}"
args=(--force --timestamp=none)
[ -n "${TASET_SIGN_KEYCHAIN:-}" ] && args+=(--keychain "$TASET_SIGN_KEYCHAIN")
if [ -z "$identity" ]; then
  echo "warning: no signing identity; signing ad hoc. macOS will ask for permission again after this update." >&2
  identity="-"
fi

sign() { codesign "${args[@]}" --sign "$identity" "$@"; }

# Inside out: every Mach-O file, then framework versions, then the app's executables and the bundle.
while IFS= read -r -d '' file; do
  if file -b "$file" | grep -q "Mach-O"; then sign "$file"; fi
done < <(find "$app/Contents/Frameworks" "$app/Contents/Resources" -type f -print0)
while IFS= read -r -d '' version; do
  sign "$version"
done < <(find "$app/Contents/Frameworks" -path "*.framework/Versions/*" -maxdepth 6 -type d \
           -not -name Current -not -path "*/Versions/*/*" -print0)
main="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$app/Contents/Info.plist")"
for exe in "$app/Contents/MacOS/"*; do
  [ "$(basename "$exe")" = "$main" ] || sign --identifier "dev.taset.neo.$(basename "$exe")" "$exe"
done
sign --identifier dev.taset.neo "$app"

codesign --verify --deep --strict "$app"
codesign -d -r- "$app" 2>&1 | sed -n 's/^designated => /designated requirement: /p'

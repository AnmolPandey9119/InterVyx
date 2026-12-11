#!/bin/sh
# OPTIONAL. Only needed if the free CDNs (jsDelivr / unpkg) are ever blocked at the college
# and you want to serve the in-browser C/C++/Java compilers from your own website.
#
#   sh tools/vendor_toolchains.sh            # creates vendor/npm/ (about 105 MB, mostly one 71 MB file)
#   then add this line to js/config.template.js:
#       window.INTERVYX_TOOLCHAIN_SOURCES = ['/vendor/npm'];
#   and commit the vendor/ folder.
#
# Warning: GitHub warns about files over 50 MB (hard limit 100 MB). The big file is 71 MB, so it
# is allowed but heavy. Most people never need this: the page already tries jsDelivr, then
# unpkg, and falls back to the server by itself when neither works.
set -e
CLANG=22.0.0-git20695-13
JAVA=0.1.0
WASI=0.4.2
OUT="${1:-vendor/npm}"
TMP="$(mktemp -d)"
( cd "$TMP" && npm init -y >/dev/null && npm install --no-save "@yowasp/clang@$CLANG" "@live-codes/java-wasm@$JAVA" "@bjorn3/browser_wasi_shim@$WASI" )
mkdir -p "$OUT/@yowasp" "$OUT/@live-codes" "$OUT/@bjorn3"
cp -r "$TMP/node_modules/@yowasp/clang"            "$OUT/@yowasp/clang@$CLANG"
cp -r "$TMP/node_modules/@live-codes/java-wasm"    "$OUT/@live-codes/java-wasm@$JAVA"
cp -r "$TMP/node_modules/@bjorn3/browser_wasi_shim" "$OUT/@bjorn3/browser_wasi_shim@$WASI"
rm -rf "$TMP"
echo "Done: $OUT"
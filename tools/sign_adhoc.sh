#!/bin/sh
# Sign a bare Mach-O outside the bundle, without inheriting the linker's
# signature or deriving an identifier from the enclosing app or its UUID.
set -eu
file=$1
work=$(mktemp -d)
trap 'rm -f "$work/code"; rmdir "$work"' EXIT
cp "$file" "$work/code"
codesign --remove-signature "$work/code"
codesign --force --sign - --identifier "surf.afk.farview.${file##*/}" "$work/code"
mv "$work/code" "$file"

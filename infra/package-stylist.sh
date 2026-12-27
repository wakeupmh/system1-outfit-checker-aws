#!/usr/bin/env bash
# Puts the stylist and its dependencies in one new directory, ready for Terraform to zip.
#   infra/package-stylist.sh arm64|x86_64 <new directory>
# pip fetches Lambda's wheels for that architecture, whatever machine this runs on, so no Docker is needed.
# It never deletes anything: a directory that exists already is an error. make package clears its own.
set -euo pipefail

infra="$(cd "$(dirname "$0")" && pwd)"
arch="${1:?architecture: arm64 or x86_64}"
out="${2:?a new directory to fill}"
case "$arch" in
  arm64) platform=aarch64 ;;
  x86_64) platform=x86_64 ;;
  *) echo "unknown architecture $arch" >&2; exit 1 ;;
esac

mkdir -p "$(dirname "$out")"
mkdir "$out" "$out/stylist"
"${PYTHON:-python3}" -m pip install --quiet --disable-pip-version-check --no-compile --only-binary=:all: \
  --python-version 3.13 --platform "manylinux2014_$platform" --platform "manylinux_2_28_$platform" \
  --target "$out" -r "$infra/../stylist/requirements.txt"
cp "$infra/../stylist/app.py" "$out/stylist/"

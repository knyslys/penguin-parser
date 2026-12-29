#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
APP_ID="io.github.knyslys.PenguinParser"
MANIFEST="${SCRIPT_DIR}/${APP_ID}.yml"
BUILD_DIR="${REPO_ROOT}/flatpak-build-dir"
REPO_DIR="${REPO_ROOT}/flatpak-repo"
BUNDLE_OUT="${REPO_ROOT}/penguin-parser-x86_64.flatpak"

if ! command -v flatpak-builder >/dev/null 2>&1; then
  echo "Error: flatpak-builder is not installed."
  echo "On Fedora, install it with: sudo dnf install flatpak-builder"
  exit 1
fi

echo "==> Ensuring Flathub remote and KDE 6.10 SDK / PySide6 BaseApp..."
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user -y flathub \
  org.kde.Platform//6.10 \
  org.kde.Sdk//6.10 \
  io.qt.PySide.BaseApp//6.10 \
  org.freedesktop.Sdk.Extension.node22//24.08 || true

echo "==> Building Flatpak from ${MANIFEST}..."
flatpak-builder --force-clean --user --repo="${REPO_DIR}" "${BUILD_DIR}" "${MANIFEST}"

echo "==> Exporting single-file bundle to ${BUNDLE_OUT}..."
flatpak build-bundle "${REPO_DIR}" "${BUNDLE_OUT}" "${APP_ID}" --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo

echo "==> Done! Install with:"
echo "    flatpak install --user ${BUNDLE_OUT}"

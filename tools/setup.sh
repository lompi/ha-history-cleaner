#!/usr/bin/env bash
set -euo pipefail
[[ $(uname -sm) == "Linux x86_64" ]]
mkdir -p .tools
download(){
  local archive
  archive=$(mktemp)
  curl -fsSL --retry 3 "https://github.com/$1" -o "$archive"
  echo "$2  $archive" | sha256sum -c -
  tar -xzf "$archive" -C .tools "$3"
  rm -f "$archive"
}
download rhysd/actionlint/releases/download/v1.7.9/actionlint_1.7.9_linux_amd64.tar.gz 233b280d05e100837f4af1433c7b40a5dcb306e3aa68fb4f17f8a7f45a7df7b4 actionlint
download gitleaks/gitleaks/releases/download/v8.28.0/gitleaks_8.28.0_linux_x64.tar.gz a65b5253807a68ac0cafa4414031fd740aeb55f54fb7e55f386acb52e6a840eb gitleaks
if command -v uv >/dev/null; then
  python3 -m venv --without-pip .venv
  uv pip install --python .venv/bin/python -r requirements.txt
else
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
fi
npm ci --ignore-scripts --no-audit --no-fund

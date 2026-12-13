#!/usr/bin/env bash
# Download and authenticate a release archive by its pinned SHA256.
set -euo pipefail
: "${1:?Pass a new temporary directory path for the distribution}"
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) os=osx-arm64; sha=d0fdb3ed463779d9e1fed44d2d7e9a0402a3dd88cbec6f65d71308274818e011 ;;
  Linux-x86_64) os=linux-amd64; sha=043cd2de1613a7e17a9bc8337b9b382c7901ed8d4d83dc88325b816bedd8f17f ;;
  *) echo "Supported hosts are macOS arm64 and Linux amd64" >&2; exit 1 ;;
esac
cd "$1"
curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --max-time 120 \
  "https://github.com/istio/istio/releases/download/1.31.5/istio-1.31.5-$os.tar.gz" -o release.tgz
"${PYTHON:-python3}" -B -c 'import hashlib,sys
if hashlib.sha256(open("release.tgz","rb").read()).hexdigest() != sys.argv[1]:
    raise SystemExit("Wrong Istio archive digest")' "$sha"
tar -xzf release.tgz

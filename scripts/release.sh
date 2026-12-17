#!/usr/bin/env bash
# Usage: ./scripts/release.sh 0.4.1
# Bumps manifest.json, checks CHANGELOG.md has an entry, commits, tags and pushes.
# GitHub Actions then runs the tests and publishes the release that HACS installs.
set -euo pipefail

VERSION="${1:?usage: $0 <version, e.g. 0.4.1>}"
VERSION="${VERSION#v}"
MANIFEST=custom_components/litter_watch/manifest.json

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Version must look like 1.2.3"; exit 1; }
git rev-parse "v$VERSION" >/dev/null 2>&1 && { echo "Tag v$VERSION already exists"; exit 1; }
grep -q "^## $VERSION" CHANGELOG.md || { echo "Add a '## $VERSION' section to CHANGELOG.md first"; exit 1; }

python3 - "$MANIFEST" "$VERSION" <<'PY'
import json, sys
path, version = sys.argv[1], sys.argv[2]
data = json.load(open(path))
data["version"] = version
open(path, "w").write(json.dumps(data, indent=2) + "\n")
PY

git add -A
git commit -m "Release v$VERSION"
git tag -a "v$VERSION" -m "v$VERSION"
git push
git push origin "v$VERSION"
echo "Pushed v$VERSION. GitHub Actions will test it and publish the release."

#!/usr/bin/env bash
# Cuts a release: picks the next version, points a tag at main's current commit
# and pushes it. Pushing that tag is the only thing that publishes an image, so
# this script is the whole release procedure. Run: scripts/release.sh
set -euo pipefail

fail() {
	printf '\n  %s\n\n' "$1" >&2
	exit 1
}

branch=$(git rev-parse --abbrev-ref HEAD)
[ "$branch" = main ] || fail "On $branch. Releases are cut from main."
[ -z "$(git status --porcelain)" ] || fail "Working tree is dirty. Commit or stash before releasing."

git fetch --quiet origin --tags

# A tag on a commit origin has never seen points at nothing anyone can fetch.
read -r ahead behind < <(git rev-list --left-right --count main...origin/main)
[ "$behind" -eq 0 ] || fail "main is $behind commit(s) behind origin/main. Pull first."

latest=$(git tag --list --sort=-v:refname | grep -E '^v?[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true)
if [ -n "$latest" ]; then
	IFS=. read -r major minor patch <<<"${latest#v}"
	bump_patch="$major.$minor.$((patch + 1))"
	bump_minor="$major.$((minor + 1)).0"
	bump_major="$((major + 1)).0.0"
	recommended=$bump_patch
else
	recommended=0.1.0
fi

printf '\n  main       %s  %s\n' "$(git rev-parse --short HEAD)" "$(git log -1 --format=%s)"
printf '  latest tag %s\n\n' "${latest:-none}"
if [ -n "$latest" ]; then
	printf '    patch  %s   (recommended)\n' "$bump_patch"
	printf '    minor  %s\n' "$bump_minor"
	printf '    major  %s\n\n' "$bump_major"
fi

answer=""
read -r -p "  Next version [$recommended]: " answer || true
version=${answer:-$recommended}
version=${version#v}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "\"$version\" is not a version of the form MAJOR.MINOR.PATCH."

tag="v$version"
if git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
	fail "$tag already exists. Releasing over a tag rewrites what it means."
fi

printf '\n  This will:\n'
[ "$ahead" -eq 0 ] || printf '    - push main to origin\n'
printf '    - tag %s and push it, which builds and publishes the image\n\n' "$tag"

# Declining is an answer, not a failure: exit clean.
confirm=""
read -r -p "  Release $tag? [y/N]: " confirm || true
case $confirm in
y | Y) ;;
*)
	printf '\n  Nothing was pushed.\n\n'
	exit 0
	;;
esac

git push --quiet origin main
git tag -a "$tag" -m "VexWave Analyser $version"
git push --quiet origin "$tag"

remote=$(git remote get-url origin)
remote=${remote%.git}
printf '\n  Pushed %s.\n\n' "$tag"
printf '  Build:  %s/actions\n' "$remote"
printf '  Image:  %s/pkgs/container/%s\n\n' "$remote" "${remote##*/}"

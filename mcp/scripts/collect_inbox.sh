#!/bin/bash
# Moves recipes from the local mcp-inbox/ folder into s3/markdown/. Called by release.sh from the
# repo root. An edited recipe comes with a .sha256 file, the hash of the version the edit replaced.
# If that is the local version, the edit is applied. Any other difference is a conflict: nothing is
# overwritten, and it exits 1 so release.sh won't sync.
sha256() {
    if command -v shasum > /dev/null; then
        shasum -a 256 < "$1" | cut -d ' ' -f 1;
    else
        sha256sum < "$1" | cut -d ' ' -f 1;
    fi
}

failed=false;
for file in mcp-inbox/*.md; do
    [ -e "$file" ] || continue;
    target="s3/markdown/$(basename "$file")";
    replaced="${file%.md}.sha256";
    if [ ! -e "$target" ]; then
        message="New recipe, remember to commit it: $target";
    elif cmp -s "$file" "$target"; then
        rm -f "$file" "$replaced";
        continue;
    elif [ -s "$replaced" ] && [ "$(cat "$replaced")" = "$(sha256 "$target")" ]; then
        message="Updated recipe, remember to commit it: $target";
    else
        echo "CONFLICT: $file differs from $target";
        failed=true;
        continue;
    fi
    if mv -f "$file" "$target"; then
        rm -f "$replaced";
        echo "$message";
    else
        failed=true;
    fi
done
for replaced in mcp-inbox/*.sha256; do
    [ -e "$replaced" ] || continue;
    [ -e "${replaced%.sha256}.md" ] || echo "WARNING: $replaced has no recipe beside it, ignoring it";
done
if $failed; then
    echo "Put what you want to keep in s3/markdown/, delete the mcp-inbox/ copy and its .sha256 file, then try again";
    exit 1;
fi

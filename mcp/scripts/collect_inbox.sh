#!/bin/bash
# Moves recipes from the local mcp-inbox/ folder into s3/markdown/. Called by release.sh from the
# repo root. Never overwrites a local recipe: if one differs, it exits 1 so release.sh won't sync.
failed=false;
for file in mcp-inbox/*.md; do
    [ -e "$file" ] || continue;
    target="s3/markdown/$(basename "$file")";
    if [ ! -e "$target" ]; then
        if mv "$file" "$target"; then
            echo "New recipe, remember to commit it: $target";
        else
            failed=true;
        fi
    elif cmp -s "$file" "$target"; then
        rm "$file";
    else
        echo "CONFLICT: $file differs from $target";
        failed=true;
    fi
done
if $failed; then
    echo "Put what you want to keep in s3/markdown/, delete the mcp-inbox/ copy, then try again";
    exit 1;
fi

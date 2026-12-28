#!/bin/bash
lambda=false;
s3=false;
mcp=false;
for flag in "$@"
do
    case "${flag}" in
        "l") lambda=true;;
        "s") s3=true;;
        "m") mcp=true;;
        "ls") s3=true;lambda=true;;
        "sl") s3=true;lambda=true;;
    esac
done
if $lambda; then
    echo "Lambda selected";
fi
if $s3; then
    echo "S3 selected";
fi
if $mcp; then
    echo "MCP selected";
fi
if ! $lambda && ! $s3 && ! $mcp; then
    echo "You can supply l, s, ls, or m (the MCP server), you supplied nothing, so I will do nothing";
    echo "";
    echo "./release.sh ls";
fi

if $lambda; then
    cd lambda/
    TIMESTAMP=$(date +%s)
    zip -vr ../lambda-release-${TIMESTAMP}.zip . -x "*.DS_Store"
    cd ../
    aws lambda update-function-code --function-name=ellisrecipes-generate --zip-file=fileb://lambda-release-${TIMESTAMP}.zip --no-cli-pager
fi

if $mcp; then
    TIMESTAMP=$(date +%s)
    (cd mcp/lambda/ && zip -vr ../../mcp-release-${TIMESTAMP}.zip . -x "*.DS_Store" -x "*__pycache__*")
    aws lambda update-function-code --region us-east-1 --function-name=ellisrecipes-mcp --zip-file=fileb://mcp-release-${TIMESTAMP}.zip --no-cli-pager
fi

if $s3; then
    # Recipes uploaded through the MCP server exist only in the bucket, and the sync below deletes
    # anything that isn't in s3/ here. So first move them from the bucket's inbox into s3/markdown/.
    if ! aws s3 mv s3://daniel-townsend-ellisrecipes/mcp-inbox/ mcp-inbox/ --recursive; then
        echo "Could not fetch the uploaded recipes, so I will not sync";
        exit 1;
    fi
    if ! mcp/scripts/collect_inbox.sh; then
        echo "Nothing was synced";
        exit 1;
    fi
    aws s3 sync s3 s3://daniel-townsend-ellisrecipes --exclude "*env.js" --exclude "*index.html" --exclude "search-index.json" --exclude "sitemap.xml" --exclude ".pages" --exclude "*.DS_Store" --exclude "mcp-inbox/*" --delete
fi

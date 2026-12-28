# Deployment steps: recipes MCP server

These steps set up `https://recipes.mcp.elliscode.com/mcp`, which lets ChatGPT and Claude upload and edit recipes. Run everything from the repo root with your own AWS credentials. It all goes in `us-east-1`.

Every AWS resource here is new and named `ellisrecipes-mcp`. The existing bucket, SMS queue and `*.mcp.elliscode.com` certificate are used but not changed.

Run the steps in one terminal session, since later steps use variables from earlier ones.

## 0. Variables and policy file

Use the same SMS queue as the SMS bridge (`SMS_SQS_QUEUE_URL` in that project's `deploy/env.json`).

```bash
export AWS_REGION=us-east-1
export ACCOUNT_ID=646933935516              # your account
export QUEUE_NAME=smsQueue       # the queue aws-lambda-twilio reads
export DOMAIN=recipes.mcp.elliscode.com

mkdir -p mcp/deploy/local
sed "s/ACCOUNT_ID/${ACCOUNT_ID}/g; s/YOUR-SMS-QUEUE-NAME/${QUEUE_NAME}/g" \
  mcp/deploy/iam-policy.json > mcp/deploy/local/iam-policy.json
```

## 1. DynamoDB table

Holds login codes and hashed tokens. Expired records delete themselves.

```bash
aws dynamodb create-table --table-name ellisrecipes-mcp \
  --attribute-definitions AttributeName=key1,AttributeType=S AttributeName=key2,AttributeType=S \
  --key-schema AttributeName=key1,KeyType=HASH AttributeName=key2,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST --no-cli-pager

aws dynamodb wait table-exists --table-name ellisrecipes-mcp

aws dynamodb update-time-to-live --table-name ellisrecipes-mcp \
  --time-to-live-specification Enabled=true,AttributeName=expiration --no-cli-pager
```

## 2. OAuth credentials

ChatGPT and Claude each get their own client ID and secret. This prints the two IDs, which aren't secret, and stores the two secrets in SSM without showing them:

```bash
for c in chatgpt claude; do
  echo "$c client ID: $(openssl rand -hex 16)"
  aws ssm put-parameter --name /ellisrecipes-mcp/$c-client-secret \
    --type SecureString --value "$(openssl rand -hex 32)" --overwrite --no-cli-pager
done
```

Keep the IDs for step 4. Re-running this replaces both secrets.

## 3. Lambda role

```bash
aws iam create-role --role-name ellisrecipes-mcp-lambda \
  --assume-role-policy-document file://mcp/deploy/lambda-trust.json --no-cli-pager
aws iam put-role-policy --role-name ellisrecipes-mcp-lambda \
  --policy-name ellisrecipes-mcp --policy-document file://mcp/deploy/local/iam-policy.json
```

In the bucket, the role can list, read and write recipes. It can't delete anything or touch the rest of the site.

## 4. Lambda function

Create `mcp/deploy/env.json` (gitignored) and fill in the queue URL, your 10-digit phone number in `ADMIN_PHONES`, and the two client IDs from step 2:

```bash
cp mcp/deploy/env.example.json mcp/deploy/env.json   # then edit it
```

Wait about 10 seconds after step 3 so the new role can be used, then:

```bash
(cd mcp/lambda && zip -r ../../mcp-release-initial.zip . -x "*__pycache__*" -x "*.DS_Store")

aws lambda create-function --function-name ellisrecipes-mcp \
  --runtime python3.14 --handler lambda_function.lambda_handler \
  --role arn:aws:iam::${ACCOUNT_ID}:role/ellisrecipes-mcp-lambda \
  --timeout 15 --memory-size 256 \
  --zip-file fileb://mcp-release-initial.zip \
  --environment file://mcp/deploy/env.json --no-cli-pager
```

## 5. HTTP API

```bash
export API_ID=$(aws apigatewayv2 create-api --name ellisrecipes-mcp --protocol-type HTTP \
  --target arn:aws:lambda:${AWS_REGION}:${ACCOUNT_ID}:function:ellisrecipes-mcp \
  --query ApiId --output text)
echo $API_ID

aws lambda add-permission --function-name ellisrecipes-mcp \
  --statement-id apigateway-invoke --action lambda:InvokeFunction \
  --principal apigateway.amazonaws.com \
  --source-arn "arn:aws:execute-api:${AWS_REGION}:${ACCOUNT_ID}:$API_ID/*/*" --no-cli-pager

# Rate limit: plenty for one person, caps abuse.
aws apigatewayv2 update-stage --api-id $API_ID --stage-name '$default' \
  --default-route-settings '{"ThrottlingBurstLimit":10,"ThrottlingRateLimit":5}' --no-cli-pager

curl -s https://$API_ID.execute-api.us-east-1.amazonaws.com/health     # {"status": "up"}
```

## 6. Domain: recipes.mcp.elliscode.com

You don't need a new certificate. The `*.mcp.elliscode.com` one that `chatgpt.mcp.elliscode.com` uses covers this name too.

### 6a. Create the domain in API Gateway

```bash
export CERT_ARN=$(aws acm list-certificates --region $AWS_REGION \
  --includes keyTypes=RSA_2048,EC_prime256v1 --certificate-statuses ISSUED \
  --query "CertificateSummaryList[?DomainName=='*.mcp.elliscode.com'].CertificateArn | [0]" --output text)
echo $CERT_ARN      # should be an ARN, not "None"

aws apigatewayv2 create-domain-name --domain-name $DOMAIN \
  --domain-name-configurations CertificateArn=$CERT_ARN,EndpointType=REGIONAL,SecurityPolicy=TLS_1_2 \
  --query 'DomainNameConfigurations[0].ApiGatewayDomainName' --output text --no-cli-pager

aws apigatewayv2 create-api-mapping --domain-name $DOMAIN \
  --api-id $API_ID --stage '$default' --no-cli-pager
```

`create-domain-name` prints a name like `d-abc123xyz.execute-api.us-east-1.amazonaws.com`. You need it next.

### 6b. Add the DNS record in Squarespace

Squarespace → **Domains** → `elliscode.com` → **DNS** → **DNS Settings** → **Custom records** → **Add record**:

| Field | Value |
|---|---|
| Host | `recipes.mcp` (Squarespace adds `.elliscode.com`) |
| Type | `CNAME` |
| TTL | default |
| Data | the `d-...` name from 6a, **not** the `$API_ID.execute-api...` address |

This is the only DNS change. Leave the existing `recipes` record alone, since it points to the website.

### 6c. Check it

DNS can take a few minutes.

```bash
dig +short $DOMAIN
curl -s https://$DOMAIN/health                                         # {"status": "up"}
curl -s https://$DOMAIN/.well-known/oauth-protected-resource           # "resource": "https://recipes.mcp.elliscode.com/mcp"
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://$DOMAIN/mcp   # 401, because you aren't logged in
```

### 6d. Turn off the default URL (optional)

```bash
aws apigatewayv2 update-api --api-id $API_ID --disable-execute-api-endpoint --no-cli-pager
```

## 7. Connect ChatGPT

Copy the secret to the clipboard:

```bash
aws ssm get-parameter --name /ellisrecipes-mcp/chatgpt-client-secret \
  --with-decryption --query Parameter.Value --output text | tr -d '\n' | pbcopy
```

1. On chatgpt.com: **Plugins → Add → Add custom MCP server**.
2. Name: `Ellis Recipes`. Server URL: `https://recipes.mcp.elliscode.com/mcp`. Authentication: **OAuth**.
3. Under **Advanced OAuth settings**, enter the ChatGPT client ID and the secret.
4. Connect, enter your phone number, then enter the texted code.

## 8. Connect Claude

```bash
aws ssm get-parameter --name /ellisrecipes-mcp/claude-client-secret \
  --with-decryption --query Parameter.Value --output text | tr -d '\n' | pbcopy
```

1. On claude.ai: **Settings → Connectors → Add custom connector**. The menu may be named slightly differently.
2. Name: `Ellis Recipes`. URL: `https://recipes.mcp.elliscode.com/mcp`.
3. Under **Advanced settings**, enter the Claude client ID and the secret.
4. Connect, enter your phone number, then enter the texted code.

**If either one shows "This redirect URI is not allowed"**, find the URI it used in the logs (`AUTHORIZE_REJECTED`). If it belongs to chatgpt.com, claude.ai or claude.com, add it to `CHATGPT_REDIRECT_URIS` or `CLAUDE_REDIRECT_URIS` in `mcp/deploy/env.json` (comma-separated) and apply it:

```bash
aws lambda update-function-configuration --function-name ellisrecipes-mcp \
  --environment file://mcp/deploy/env.json --no-cli-pager
```

## 9. Test it

1. In each app, ask for a simple recipe, then say *"upload that to my recipe site"*.
2. Open the link it gives you after about a minute.
3. Run `./release.sh s`. It should list the new recipe under `s3/markdown/` and leave it on the site. Commit the file.

To remove a test recipe, delete it from `s3/markdown/` after step 3 and run `./release.sh s` again. Deleting a file doesn't trigger a rebuild, so the recipe stays on the site until another recipe is saved or you run `ellisrecipes-generate` from the Lambda console (**Test** tab, any event).

## Operating it

- **Deploy code changes:** `./release.sh m`
- **Logs:** `aws logs tail /aws/lambda/ellisrecipes-mcp --follow`
- **Syncing the site:** always use `./release.sh s`. Running `aws s3 sync --delete` yourself skips the inbox step, and would delete uploaded recipes, undo edits, and delete the inbox copies of both.
- **Cut off access:** `uv run --no-project --python 3.14 --with boto3 python mcp/scripts/revoke.py chatgpt` (or `claude`, or `all`). Access also ends 120 days after you log in, and the app asks you to log in again.
- **Undo an edit:** before you release and commit it, the old version is in git. A recipe that was uploaded and then edited before you ever ran `./release.sh s` has no old version anywhere, unless you turn on versioning for the bucket (S3 console → the bucket → **Properties → Bucket Versioning**).

## Upgrading: add recipe editing (version 1.1.0)

If you set this up before `get_recipe` and `update_recipe` existed, do these in order.

1. **Permissions.** IAM console → **Roles** → `ellisrecipes-mcp-lambda` → the `ellisrecipes-mcp` policy → **Edit** → **JSON**. Replace the `WriteRecipes` statement with this one, which adds the last line of `Resource`:

   ```json
   {
     "Sid": "WriteRecipes",
     "Effect": "Allow",
     "Action": "s3:PutObject",
     "Resource": [
       "arn:aws:s3:::daniel-townsend-ellisrecipes/markdown/*.md",
       "arn:aws:s3:::daniel-townsend-ellisrecipes/mcp-inbox/*.md",
       "arn:aws:s3:::daniel-townsend-ellisrecipes/mcp-inbox/*.sha256"
     ]
   }
   ```

2. **Trigger.** Lambda console → `ellisrecipes-generate` → **Configuration → Triggers**. The S3 event type should be **All object create events** or **PUT**.
3. **Deploy both Lambdas.** `./release.sh l` makes the generator pick up recipes saved while it is running, and `./release.sh m` adds the tools.
4. **Refresh the tools.** In ChatGPT: **Plugins** → the plugin → **Settings** → **Refresh tools**, at the bottom. In Claude: **Plugins** → Ellis Recipes → the **...** menu. Then start a new chat.
5. **Test.** Ask for a small change to a recipe, check the site after about a minute, then run `./release.sh s`. It should print `Updated recipe, remember to commit it`, and `git diff` should show only that change.

## Upgrading: recipe pages (version 1.2.0)

Do these in order. The new site depends on step 1, so don't deploy before it.

1. **Generator permissions.** Lambda console → `ellisrecipes-generate` → **Configuration → Permissions** → click the role name. Its policies must allow at least this. If they already allow `s3:*` on the bucket, there is nothing to change.

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "ListSite",
         "Effect": "Allow",
         "Action": "s3:ListBucket",
         "Resource": "arn:aws:s3:::daniel-townsend-ellisrecipes"
       },
       {
         "Sid": "ReadSources",
         "Effect": "Allow",
         "Action": "s3:GetObject",
         "Resource": [
           "arn:aws:s3:::daniel-townsend-ellisrecipes/markdown/*",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/blog/*",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/.pages"
         ]
       },
       {
         "Sid": "WriteSite",
         "Effect": "Allow",
         "Action": ["s3:PutObject", "s3:DeleteObject"],
         "Resource": [
           "arn:aws:s3:::daniel-townsend-ellisrecipes/index.html",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/*/index.html",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/search-index.json",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/sitemap.xml",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/.pages",
           "arn:aws:s3:::daniel-townsend-ellisrecipes/.processing"
         ]
       }
     ]
   }
   ```

2. **Blog trigger.** On the same Lambda, **Configuration → Triggers → Add trigger → S3**: this bucket, **All object create events**, prefix `blog/`. Never add a trigger without a prefix: the Lambda writes to this bucket, so it would keep triggering itself.
3. **Deploy.** `./release.sh ls`. Recipes may not open for about a minute, until the new `index.html` has been generated.
4. **Check it.** Open https://recipes.elliscode.com/pastitsio/, and search the main page for an ingredient. If something is missing, look for `ERROR` in `aws logs tail /aws/lambda/ellisrecipes-generate --since 10m`.
5. **MCP server.** `./release.sh m`, then refresh the tools in ChatGPT and Claude as in step 4 of the previous upgrade. This stops an edit from removing a recipe's page.

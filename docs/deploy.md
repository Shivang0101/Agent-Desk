# Putting it on AWS

Not done yet (see [what is not proved yet](not-proved-yet.md)). These are the intended steps.

## What it costs

Smallest setup in Mumbai, list prices of December 2026, before tax and before the AI provider's bill:

| | Dollars a month |
|---|---|
| Four small containers (Fargate, ARM) | 21 |
| Their public addresses | 15 |
| Load balancer | 17 |
| Postgres, smallest, one zone, 20 GB | 18 |
| Valkey, smallest | 12 |
| Keys, secrets, private name | 3 |
| **Total** | **about 86** (12 cents an hour) |

`infra/deploy.sh stop` stops the containers and leaves about 50. `tofu destroy` stops everything. A budget warning goes
to your email at half of `monthly_budget_usd`.

## Once

You need an AWS account with a sign-in for the command line, OpenTofu, and this repository on GitHub.

1. **Make the state bucket.** `cd infra/state && tofu init && tofu apply`. Note the bucket's name.
2. **Fill in the settings.** Copy `infra/example.tfvars` to `infra/app.auto.tfvars`. For `github_repository`, look up the
   two numbers: `gh api repos/OWNER/REPO --jq '"\(.owner.login)@\(.owner.id)/\(.name)@\(.id)"'`
3. **Create everything.** In `infra`: `tofu init -backend-config=bucket=BUCKET -backend-config=region=ap-south-1`, then
   `tofu plan -out app.tfplan`, read it, then `tofu apply app.tfplan`. About 20 minutes; the database and CloudFront are
   slow. Confirm the email AWS sends for the alarms. Commit the `.terraform.lock.hcl` files it made.
4. **Enter the keys.** `tofu output secrets_to_enter`, then for each: `make aws-secret NAME=anthropic-api-key`
5. **Tell GitHub.** Enter each line of `tofu output github_settings` as a repository *variable*.
6. **Deploy.** Push to main, or run the `check` workflow again. The `deploy` workflow follows.
7. **Make your workspace.** With the variables of step 5 set in your shell:
   `infra/deploy.sh sha-COMMIT create-workspace`. The invitation link is in CloudWatch, group
   `/ecs/agent-desk-create-workspace`. Open it straight away; it works once.

## Every change after that

- **Code:** merge to main. Checks run, images are built and scanned, migrations run, services are replaced one by one. A
  service that does not become healthy goes back to the version before, and the deploy fails.
- **Infrastructure:** `tofu plan`, read, `tofu apply`, then push or re-run a deploy so that services pick up new settings.
- **Database:** add `migrations/sql/0006_....sql` and its small Python file. The old version is still running while a
  migration runs, so first add, and remove only in a later deploy.

## When something is wrong

| Sign | Look at |
|---|---|
| Alarm `work-failed` | CloudWatch group `/ecs/agent-desk-worker`, search for `gave up` or `job failed`. After the fix, use "Start DLQ redrive" on the failed queue |
| Alarm `work-waiting` | is the worker running? Its log, or the AI provider's status page |
| An agent paused itself | Admin, Alerts. It had too many refusals in a short time. Read its work before resuming |
| A payout is `unknown` for an hour | the bank statement, then record the outcome under Payments |
| A bad deploy | `infra/deploy.sh sha-EARLIER_COMMIT` |
| Lost or damaged data | RDS keeps 7 days: restore to a point in time into a new database, check it, then switch |

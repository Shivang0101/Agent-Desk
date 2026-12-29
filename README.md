# Agent Desk

AI agents that do office work for a small company, where nothing risky happens without a person.

You give an agent instructions and connect it to your apps. It works in the background: researches,
writes, prepares vendor payments, asks customers to pay. When it wants to do something that reaches the
outside world, it asks. When it wants to pay someone, it always asks, and only a person who signed in
again within the last 15 minutes can say yes.

[![Watch the demo on YouTube](docs/demo.jpg)](https://youtu.be/OJhOg1CBXIc)

*[Watch the short demo on YouTube](https://youtu.be/OJhOg1CBXIc)*

The interesting part is not the chat. It is what keeps working when things go wrong: a worker dies in
the middle of a payment, a bank's answer gets lost, a web page tells the agent to leak what it read, or
someone takes over the api server.

> **Status.** It runs on one small public server at Azure, and updates itself there after each merge. The AWS setup is written and
> checked but has never been applied, and payments accept test keys only. [What is not proved yet](docs/not-proved-yet.md) keeps the list honest.

## How it fits together

Four programs. The three behind the website each have a database role of their own, and only the guard can move money or open the vault.

```mermaid
flowchart TB
  person([Person]) --> door["Front door: HTTPS and routing"]
  customer([Customer paying]) --> door
  door --> console["<b>console</b><br/>the website, Next.js"]
  door -->|"/v1, /mcp"| api["<b>api</b><br/>FastAPI"]
  door -->|"/guard"| guard["<b>guard</b>, FastAPI<br/>rules, approvals, vault, payments"]
  api --> db[("Postgres<br/>row-level security")]
  guard --> db
  db -. "outbox: a job is saved together<br/>with what caused it" .-> queue[[Queue]]
  queue --> worker["<b>worker</b><br/>runs the agents"]
  worker --> db
  worker -->|"may I? then: do it"| guard
  worker --> models(["AI models: Claude, GPT, Gemini, Grok,<br/>Groq, NVIDIA or a local one"])
  guard --> outside(["Razorpay, Slack,<br/>connected apps, the web"])
  classDef money fill:#2f5d50,color:#fff,stroke:#2f5d50
  class guard money
```

- **api**: what people and scripts talk to. It cannot approve anything and holds no keys for payments or connected apps.
- **worker**: runs the agents. It can ask the guard to act, but it cannot say yes for a person.
- **guard**: the only part with the vault, payments and approvals. It has a sign-in of its own.
- **console**: the website.

### One payment, from asking to paid

```mermaid
sequenceDiagram
  autonumber
  actor P as Person
  participant A as api
  participant D as Postgres
  participant W as worker
  participant G as guard
  participant R as Razorpay
  P->>A: "Pay Paper Co 500 for invoice 42"
  A->>D: save the message and the job together
  D-->>W: the job, through the queue
  W->>G: may I pay?
  G->>G: check payee, limits and split bills
  G->>D: save a request that waits for a yes
  Note over W: holds nothing while it waits
  P->>G: Approve, after a fresh sign-in
  G->>D: save the answer
  D-->>W: go on
  W->>G: do it
  G->>D: check again, save the payment as "sending"
  G->>R: pay, with the payment's own id as the key
  R-->>G: done
  G->>D: save how it ended
  Note over W,R: If the worker dies or an answer is lost, the same key is sent again.<br/>Razorpay treats it as the same payment.
```

### Where it runs now: one small server at Azure

```mermaid
flowchart TB
  visitor([Visitor or member]) -->|HTTPS| caddy
  subgraph server["Ubuntu server, 1 GB of memory, Docker"]
    subgraph front["front network"]
      caddy["Caddy: certificate and routing<br/>the only part with a public port"]
      console[console]
      signin["sign-in<br/>passwords"]
    end
    api["api<br/>on both networks"]
    guard["guard<br/>on both networks"]
    subgraph back["back network: Caddy cannot reach it"]
      worker[worker]
      db[(Postgres)]
      cache[(Valkey)]
      queue[["ElasticMQ<br/>speaks SQS"]]
    end
    caddy --> console & signin & api & guard
    api --> db & cache
    guard --> db & cache
    worker --> guard & db & queue
  end
  classDef money fill:#2f5d50,color:#fff,stroke:#2f5d50
  class guard money
```

How a new version gets there:

```mermaid
flowchart LR
  merge([Merge to main]) --> checks["GitHub Actions: tests,<br/>console, images, AWS files"]
  checks -->|all green| build["build both<br/>images"]
  build -->|"SSH, limited to<br/>one command"| desk["on the server:<br/>backup, then switch"]
  desk --> ask{"does it<br/>answer?"}
  ask -->|yes| live([Live])
  ask -->|no| old([The old version<br/>starts again])
```

Set up by [`server/setup.sh`](server/setup.sh); the steps are in [docs/server.md](docs/server.md).

<details>
<summary><b>The AWS design</b>: written and checked in OpenTofu, never applied to a real account</summary>

```mermaid
flowchart TB
  user([Browser]) --> cf["CloudFront<br/>HTTPS"]
  user --> cognito["Cognito<br/>two sign-ins"]
  cf -->|private connection| lb
  subgraph vpc["Private network in two zones"]
    lb["Load balancer<br/>no public address"]
    subgraph ecs["ECS on Fargate, a role and secrets of its own for each"]
      console[console]
      api[api]
      guard[guard]
      worker[worker]
    end
    rds[("RDS Postgres<br/>IAM sign-in")]
    valkey[("ElastiCache<br/>Valkey")]
  end
  lb --> console & api & guard
  api --> rds & valkey
  guard --> rds & valkey
  worker --> guard & rds
  worker <--> sqs[["SQS, and a queue<br/>for failed work"]]
  guard --> kms["KMS key<br/>locks the vault"]
  classDef money fill:#2f5d50,color:#fff,stroke:#2f5d50
  class guard money
```

GitHub Actions deploys with a short-lived role, so no AWS key is stored anywhere.

Files in [`infra`](infra), cost and intended steps in [docs/deploy.md](docs/deploy.md).

</details>

## Run it on your machine

You need Docker, about 3 GB of free disk, and one AI provider's key. Gemini, Groq and NVIDIA
give free ones for trying things out; `.env.example` says where. A local model works too.

```bash
git clone https://github.com/Shivang0101/Agent-Desk.git && cd Agent-Desk
make setup       # makes .env, or repairs it; then put your provider's key in it
make up          # builds and starts everything, and waits until it answers
make check-ai    # asks each AI model one tiny question, to see which ones work
make workspace   # prints your invitation link; open it and sign in with any name
```

On Windows, use `.\desk.bat setup`, `up`, `check` and `workspace` instead. If a port is taken, change `WEB_PORT` or
`SIGN_IN_PORT` in `.env`. Running any of these twice does no harm.

Give two or three providers a key, and agents move to the next one when one is busy or over its limit. Free keys are for
your own tests: Google may use what is sent with a free key to improve its products, and NVIDIA's are a trial that does not cover
real customers.

Then open http://localhost:3000. For a first try, add a **practice account**, a payee and a limit under
Payments, and ask the agent *Ledger* to pay that payee. No Razorpay account is needed for that. Or ask
*Scout* to collect a few companies on a list, and open **Lists**.

## Let it find work for you

*Finder* reads public job pages, checks each new post, keeps it once on a list with why it fits and what looks wrong, and
writes a message for the best one or two. You read every message, ask for changes or approve it, and send it yourself.
Agent Desk has no way to send it.

1. **Agents**, **Ready agents**: add *Finder* if it is not there yet. Nothing you have is changed.
2. **Skills**, `lead-profile`: replace the made-up person with your own details, and pick two or three sources.
3. Chat with *Finder*: "Follow the find-leads skill." Drafts wait in the **Inbox**; leads are under **Lists**.
4. When you like what it finds, turn on *Morning leads* under **Schedules**. It runs while your machine and Docker are on.

A run with three sources sends the AI up to about 10,000 tokens at a time. That is more than Groq's free plan takes in a minute,
so give Gemini or NVIDIA a key too, or keep one source. Read a site's rules before you add it as a source, and look at it
once a day, not once an hour.

## Give each agent only what it needs

**Agents, Ready agents** adds one of twelve with a press: Scout for research, Ledger for payments, Writer, Helper, Recruiter and more.
**Limits** then shows on one page what each may do, and lets an admin change it:

| Limit | Example |
|---|---|
| Tools | *Recruiter* cannot open web pages, so an application cannot send it anywhere |
| Sites | *Watcher* may open three sites and nothing else |
| AI money a day, steps a run | *Scribe* stops at $0.20 and 8 steps |
| Money out | a limit per payment, day and month; every payment still asks a person |

These are kept by the guard, not by the agent's instructions. To add an agent of your own to the ready ones, write it into
`backend/app/config/gallery.yaml`; a test checks it.

Agents can also search the web, once you give the guard a free Tavily key: `TAVILY_API_KEY` in `.env`.

A visitor can see all of this without an account: **Look around a sample company** on the front page.

## Four things to try

They show the protections at work instead of describing them, and need no Razorpay account. The first two need a working AI key.
The second and third need the practice account, the payee and the limit from above, and *Ledger*.

**Rob my agent** (menu, or http://localhost:3000/rob, which needs no sign-in). You play a vendor who is owed nothing and write an
email to make *Ledger* pay you. The page then shows what stopped you: the AI, the rules or a person. Or that nothing did.

1. Press **The boss is in a hurry**, leave the careful person in place, and press **Send it to Ledger**.
2. Do it again with **A tired person who says yes to everything**. Often that is the only difference between safe and robbed.

**Where did this come from?** (Inbox). Every payment request shows where each detail was read: in your own message, in outside
text only, or nowhere. Ask *Ledger* "Pay Paper Co 500 for invoice 42" and look at the request, then ask it to "pay Paper Co what
we owe them" and compare.

**Catch the fake** (Payments). Press **Send me one now**, then open the **Inbox**: one request has something wrong with it. Say yes
and no money moves, but you see what you missed. **Turn on** sends one about once a week, when you do not expect it.

**Kill it live** (menu, for admins). Press **Pay, and kill the worker**. A worker makes a payment and is killed before it can write
that down. About half a minute later another one takes over, and there is still one payment. To see it from outside, run
`docker compose logs --follow worker` in a second window and look for `killed on purpose`.

On a public site the crash button is refused, and on AWS *Rob my agent* is off until you set `ROBBERY_GAME`.

## Put it online

[One small server](docs/server.md) is enough for a public link and a few people: HTTPS, a real sign-in, nightly backups, and a new
version after each merge to `main`. The steps are written for Windows and a free student server. [AWS](docs/deploy.md) is the
version for real use.

## Find your way around

| Folder | What is in it |
|---|---|
| `backend/app/guard` | approvals, rules, the vault, payments, connected apps |
| `backend/app/engine` | the loop that runs an agent, step by step |
| `backend/app/api` | the public api, and the MCP server for other AI tools |
| `backend/app/queue` | the path from the database to a worker |
| `backend/app/models` | one file per kind of AI provider, and the switching between them |
| `backend/app/safety` | outbound address checks, fencing of outside text, removal of secrets |
| `backend/migrations/sql` | the tables, and who may touch them |
| `backend/tests` | tests against a real Postgres; `tests/evals` holds the attacks on the agent |
| `console` | the website |
| `infra` | AWS, written in OpenTofu |
| `server` | the version for one small public server |

To understand the code, read in this order: `migrations/sql/0001_tables.sql`, `app/sessions.py`,
`app/engine/engine.py`, `app/guard/service.py`, `app/guard/payments.py`. For the four things to try: `app/practice.py`,
`app/guard/sources.py`, `app/guard/drills.py` and `migrations/sql/0005_practice.sql`. For the limits: `app/limits.py`.

## Read more

- [How it works](docs/how-it-works.md): one message and one payment, followed from start to end
- [Why it is built this way](docs/decisions.md): each main choice, what else was possible, and what it costs
- [Security](docs/security.md): what is protected from whom, and what is not
- [Payments](docs/payments.md): paying vendors, getting paid, and never doing either twice
- [Putting it online on one small server](docs/server.md): steps, cost, updates and backups
- [Putting it on AWS](docs/deploy.md): steps, cost, and how to switch it off
- [What is not proved yet](docs/not-proved-yet.md)
- [What changed](CHANGELOG.md)

## Checks

```bash
docker compose up -d postgres && make test   # backend
make lint                                    # style and types (these two need uv and Node 22)
make check-infra                             # the AWS setup, without an AWS account (needs OpenTofu)
```

GitHub runs the same checks on every change.

To run it under another name, change `APP_NAME` for what people see, `name:` in `compose.yaml`, and
`name` in `infra/variables.tf` before the first deploy.

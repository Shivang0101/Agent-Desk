# Why it is built this way

Each entry: the choice, the reason, what else was possible, and what it costs.

## What broke in the first long test

The longest crowd test runs 200 made-up people for 40 minutes on a copy with a pretend AI, and kills one part of the server after
another. The first run failed. Both faults are repaired, and the same test passed after that: nothing lost, nothing paid twice. The
numbers of both runs are kept in [`results`](../results).

### A queue that was killed forgot its work
28 answers came more than ten minutes late. The queue keeps its messages in memory, so after it was killed and started again it was
empty, and the slow safety net only noticed after ten minutes. *Repair:* the worker sees that the queue is a new one and at once
wakes again whatever nobody had begun. Waking something twice does no harm. *Lesson:* the database says what has to be done; the
queue may only speed it up.

### Adding up the day's cost got slower with every answer
At 17,000 recorded AI calls one step took 372 ms, work piled up, the memory filled, and the api was stopped four times. The day's start was
worked out again for every row. *Repair:* work it out once, and give the sum an index that holds all it needs: 9 ms at 46,000 rows.
*Lesson:* a short test does not find what grows.

## The choices

### A separate guard service
Agents read things strangers wrote. Sooner or later one will be talked into asking for something bad, so the part
that decides must not be the part that can be talked to. The guard is a small service with its own database role, its
own sign-in and the only copy of the keys. *Instead:* checks inside the api. Simpler, but then one bug in the largest
service opens everything. *Cost:* one more service, and two more calls for every action.

### Two sign-ins
The api and the guard accept tokens from two different sign-in clients. A taken-over api sees everyday tokens all day,
and none of them can approve a payment. People rarely notice: the second sign-in passes through by itself, and asks
for the password again only for money, people and rules. *Instead:* one token for both, or a shared key between the services. Then whoever
holds the api can approve, and the approval proves nothing.

### Python with FastAPI
The work is mostly waiting for databases and AI providers, which Python's `async` handles well, and the libraries for
AI work appear in Python first. *Instead:* Go would use less memory. That matters at a size this is not at.

### Postgres for nearly everything
Work, history, approvals, and search by meaning (pgvector) sit in one database, so they can change in one transaction,
and there is one thing to back up. *Instead:* a separate vector database. Worth it at millions of memories, not here.

### Row-level security, and plain SQL
The database enforces who sees what, not only the code. SQL is written by hand, because the rules, locks and
`SKIP LOCKED` queries that make this safe are easier to check as SQL than through a mapper. SQLAlchemy is used for
connections and transactions, Alembic for running the numbered files. *Cost:* a renamed column is found by tests, not
by an editor.

### An agent's session is a list of events
Nothing is updated; things are added, and replayed. That is what lets any worker continue after a crash, and it gives a
full record of what an agent did and why. *Cost:* long sessions are summarised so that they fit the model.

### SQS, fed by an outbox table
Saving to the database and sending to a queue are two steps, and a crash between them would lose or invent work. So
code only writes to `outbox`, in the same transaction as the change, and a loop passes it on. A job may arrive twice;
every handler copes. *Instead:* Celery with Redis, which can lose work when Redis restarts, or only Postgres as a queue,
which would also be fine at this size. SQS adds waiting, retries and a place for failed jobs without a server to run.

### Direct calls to AI providers
Two short files cover Claude and everyone who speaks OpenAI's format. The next provider in the list takes over when one
fails. *Instead:* a framework such as LangChain, which hides exactly the parts that matter here: what is sent, what it
costs, and what happens on failure. *Cost:* new provider features are added by hand.

### A model without a known price is charged at the highest price
Otherwise a new model looks free, and the daily limit never stops it.

### Private from admins too
An admin runs the workspace and still cannot open a colleague's conversation. People ask an assistant things that they would not ask with the boss
looking on, and an assistant that knows them is only useful if they tell it things. *Instead:* admins read everything, as in many company tools. *Cost:* an
admin who looks into a problem sees that something happened, not what was said, and has to ask the person.

### Documents are cut up in our own database
Words first, meaning when there is a key, and both lists put together by rank. *Instead:* a search service, or sending whole files to a model that takes them. The first is one more thing to run in 1 GB, and
the second costs the whole file for each question and works with some providers only. *Cost:* tables and pictures lose their layout, and scans cannot be read.

### A page name is checked, not trusted
Models invent sources that look right. What was read is in the events, so comparing is cheap and needs no second model. *Cost:* it proves that the page was read, not that the answer is right.

### Agents get the company's records by name only
An agent without limits may use every ordinary tool, but none that reads customers or tickets. Otherwise an update would have opened them to every agent that people had made before. *Cost:* an admin has to
name the tools once.

### The checker advises and never decides
A second model that may refuse gets blamed or switched off, and one that may approve is one more thing to fool. *Cost:* one more question to the AI for each risky request, and people may lean on it.

### Approved answers wait for a person to send them
There is no mailbox in Agent Desk. *Instead:* connecting one, which makes every mistake reach a customer at once. *Cost:* one more press, and the ticket says "sent" only because somebody said so.

### Waiting for a turn in the database, not in the queue
SQS can keep groups apart, but not say "two at a time for each person, more when nobody waits". So the queue only wakes workers, and Postgres decides who is
next. *Cost:* one more query each time a piece of work starts and ends.

### Live words that nobody depends on
Words are sent to the page while the AI writes them, and thrown away. The saved message is the answer. *Instead:* saving each piece, so that a page could pick up where it stopped, which would write to the database
hundreds of times for one answer. *Cost:* somebody who opens the page in the middle sees the text from the next third of a second on, and an update of the site breaks the stream for a moment. The page then asks every second and a half, as it did before 0.12.

### Jobs in Postgres, not in a workflow engine
Temporal and its like do this for a living. They are one more server to run, and this one has 1 GB. The agents' sessions already survive a crash, because they are replayed from events, so a job only has to start them in the right
order. *Cost:* steps cannot loop or branch, and a job has at most 30 of them.

### A change waits for its checks
Instructions are changed quickly, and what they break is seen days later by somebody else. *Instead:* change at once and warn afterwards, which is what most tools do. *Cost:* a change takes a
minute or more, and each check asks an AI two to six times. An agent without checks changes at once.

### Two of three, and a person above it
An AI that is right nine times out of ten would fail one honest change in ten if one wrong answer were enough. *Instead:* one try, or a score with a limit. *Cost:* an answer that is wrong one time in
three can still pass. And the AI that compares makes mistakes, so words that have to be in an answer are looked up without it, and a person can overrule it, with their name beside it.

### A check never acts
*Instead:* a second workspace with copies of everything, where agents may do as they like. It would show more, and would have to be kept like the real one. *Cost:* a check sees that an agent would ask
for a payment, not what it does after the payment was made.

### An agent in a room knows less than in a chat
It could be told to keep private things to itself. Models do not do that reliably, so it does not get them. *Cost:* "how many days of leave do I have?" is not answered in a room; ask it in your own chat.

### Valkey for what may be lost
It counts for the rate limits, because several servers must share one count, and it passes on live words. Nothing that must not be lost is in it. If it is down, each server counts for itself and answers come in one piece: no outage.
Valkey is the open-source continuation of Redis, and the smaller machine on AWS costs less with it.

### Next.js for the console
The most common choice for this kind of site. Pages here do little on the server, on purpose: tokens stay in the
browser and go straight to the api and the guard.

### One small server for the public link, next to the AWS setup
A link on a resume has to stay up all year, and 86 dollars a month is a lot for that. The same images run on one server with
Docker Compose. *Instead:* Vercel or a free container host. They have no place for a worker that runs all the time, or stop it when
nobody visits. *Cost:* one machine, so when it is down, the site is down. That is why the AWS setup stays.

### A sign-in page of our own, only on the small server
It speaks the same protocol as Cognito, so the api and the guard check tokens in the same way everywhere. It is about 200 lines, and
small because it does little: no sign-up and no mail, a second step for whoever wants one, and a link from an admin for a lost
password. *Instead:* Keycloak, which needs
more memory than the rest of the server, or an outside service, which is one more account. *Cost:* sign-in code of our own is risky,
and a password link is only as safe as the admin who makes it. On AWS, Cognito does this.

### GitHub sends versions to the server, over SSH
The server cannot build the images in 1 GB, so GitHub builds them after the checks and sends them. *Instead:* a registry that the server
watches. That needs one more password while the repository is private. *Cost:* port 22 is open, for keys only. GitHub's key can do
three things: ask what the server is, send a version, go back one.

### The database is not taken back with a version
Going back starts the older program on the newer tables. That works because a migration only adds. *Instead:* restoring the backup
from before the update, which would lose what people did since.

### Trying again continues the same session
*Instead:* start the task once more from the beginning. Simpler, but then the agent has forgotten that it already sent
the first email or asked for the payment. *Cost:* if the history itself is the problem, a new task is the better choice.

### Lists are rows with a key and free columns
Leads need a name and a website, suppliers a price. One table with a JSON column fits both, and the unique key does the
real work: nothing is kept twice. *Instead:* a table per use, or a spreadsheet connection. *Cost:* no sorting or
filtering by column in the database; download it for that.

### Razorpay, test keys only
One company covers paying vendors (RazorpayX) and getting paid (Checkout) in India. The code refuses live keys. Real
money needs more than code: agreements, reconciliation with the bank statement, and someone on call.

### Each game gets its own workspace
The walls between workspaces were there already and are tested the most, so a stranger's game uses them. *Instead:* one
shared demo workspace, or a pretend version of the agent. *Cost:* a few rows per game, deleted after two days. A shared one would
let one visitor see or spoil another's game, and a pretend one would prove nothing about the real agent.

### Visitors wait in a line in Postgres
With one AI key and 1 GB, three games can run at a time. A row per visitor and one function that lets the next ones in, under a lock, is
all it needs. *Instead:* saying "busy, try again", which is what 0.7 did, or a line in Valkey. *Cost:* the worker looks once a second.

### The guest tour is a recording
Visitors should see the whole product, and must not reach a real workspace. *Instead:* a shared guest account that may only look. That is
one wrong permission away from showing real work, and strangers would still ask the small server for data. *Cost:* the file is
recorded again when pages change (`RECORD_TOUR=1`), and a test fails when that was forgotten.

### An agent's limits live in the guard
Instructions can be talked round, so "you may not open web pages" in a prompt is a wish. In the guard it is a wall. *Instead:* only leaving a
tool out of what the AI sees, which is done as well, but the worker does that. *Cost:* one more table, and one more place to look when an
agent says it may not.

### Fake requests are not approvals with a mark
A mark is one forgotten `WHERE` away from paying a fake. In a table of their own, there is nothing to pay. *Cost:* the Inbox joins
two lists, and a test compares their shapes so that a fake cannot be told by a missing field.

## The bigger setup on AWS

Written and checked, never run on a real account. What runs today is the one small server.

### ECS Fargate
Four containers need to be kept running, updated without a gap, and rolled back when unhealthy. ECS does that with
nothing to operate. *Instead:* a cluster of our own, which adds a control plane, its own networking and its own permissions,
for problems this does not have.

### One AWS account, one environment, no NAT gateway
Containers sit in public subnets with firewall rules that let in only the load balancer. A NAT gateway gives the same
protection plus one fixed outgoing address, for about 30 dollars a month more; `use_nat_gateway = true` turns it on. A
second account for testing is the first thing to add when other people depend on this.

### CloudFront without a domain
Browsers allow the sign-in code only on https, and CloudFront gives a free https address. That is its only job for now.

### OpenTofu, in flat files
Everything on AWS is in `infra/*.tf`, one file per topic, with one module for the thing that repeats (a service). The
open-source fork of Terraform, same language. *Instead:* many small modules, better for several teams, harder to read.

### GitHub deploys versions, a person changes infrastructure
The GitHub role can push an image, run the migration and update a service. It cannot create anything or touch
permissions. Changes to `infra/` are applied from a laptop, after reading the plan. *Cost:* one manual step.

## Left out, on purpose

Several AWS accounts, a second region, a web firewall and gradual rollouts (later, when there is traffic to
protect), email, WhatsApp and Teams, voice, client libraries, and computers for agents to use.

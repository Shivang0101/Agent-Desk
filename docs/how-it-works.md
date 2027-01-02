# How it works

## One message, from start to end

1. The console sends `POST /v1/threads/{id}/messages` with a random `Idempotency-Key`, so a retry cannot post twice.
2. The api checks the token and the rate limits, then opens one database transaction as this member of this
   workspace. In that transaction it saves the message, adds a `user_message` event to the agent's session, and
   adds a row to `outbox`. All three are saved together or not at all.
3. The worker's relay loop reads `outbox` and puts the job on the queue.
4. A worker takes the job and then a **lease** on the session: a random token and an end time, written on the
   session's row. Only one worker holds a session, and an agent never has more leases than its limit.
5. The worker reads all events of the session and replays them (`fold` in `app/sessions.py`). That gives what the
   model should see and what still has to be done. Nothing else is remembered between steps.
6. It asks the model, saves the answer as an event, and carries out the tools the model asked for.
7. When the model answers without asking for a tool, the answer is saved as a message. The console, which holds
   a line open while an agent is working, shows it (see *Words as they are written*).

### Words as they are written

The worker asks the AI for a stream. About three times a second it sends what it has so far to Valkey, and the api passes it on to the pages that are open on this chat (`app/live.py`).

These words are only for the eye. Nothing is decided by them and nothing is saved from them: the answer is the message in the database, as before. That keeps the
hard part simple. When a word gets lost, the message still arrives. When an AI breaks off, the page is told to forget the unfinished text. When Valkey is down, the pages go back to asking every
one and a half seconds. The api checks again every 30 seconds whether the reader still may read, and at once when somebody was taken out of a room.

### When many people ask at once

The queue hands work out in the order it came. If that were all, one person who starts a hundred tasks would make everyone else wait for a
hundred tasks. So before a worker starts a session it asks whether there is room (`app/queue/leases.py`):

- one person has up to 5 pieces of work running, and only 2 while a colleague waits;
- a conversation gets one place more, so people can still talk while their own tasks run;
- an agent has up to 10 at a time, or what its page says.

Work without room keeps its place in the database (`sessions.queued_at`), not in the queue. When something ends, the next one is let in: first
from the person with the least going on, conversations before tasks, then by age. The chat says how many are before you, never whose they are.

A worker runs 24 pieces at the same time (`WORKER_SLOTS`), because nearly all of that time they wait for an AI.

### When a worker dies in the middle

The lease runs out after 20 seconds (a living worker renews it), another worker takes the session, replays the events and goes on.

- A model answer that was not saved is asked for again.
- Before a tool runs, `tool_started` is saved. If there is a start but no result, the tool is repeated only when
  repeating is harmless. Otherwise the agent is told that the outcome is not known.
- The message that wakes a worker can get lost as well. Sessions that should be moving but have not been looked at for ten
  minutes are woken again.
- The small server's queue keeps everything in memory. A worker asks every three seconds whether it is still the same queue. If not, it was restarted and is empty, and
  everything that was woken in the last quarter of an hour is woken again. The database always knows what is left to do; the queue only says it sooner.
- If the same session keeps crashing workers, it is given up after a few tries. The person gets a message, whoever was waiting
  for the result gets told, and the history stays.
- If the first worker was only slow and comes back, its lease token no longer matches, so its writes are refused.

### When an AI provider fails

The models stand in a list (`model_main` in `app/settings.py`), and the first one with a key answers. When it fails, the next
one is asked at once, with the same history, so a job can start with Gemini and end with Groq. A silent one counts as failed after the time
in `config/models.yaml`, and gets longer in the second round. One that has begun to write may go on. A model that is busy (too many
requests, a timeout, an error of its own) then rests: 30 seconds, or two minutes when it said nothing at all, twice as long each time it fails again, or as long as it
asked for. A wrong key rests for 15 minutes. Resting means standing at the end of the list, never being left out. Only when
every model failed does the agent wait and ask the busy ones again, up to twice. When nothing works, the
person gets one sentence that says what to do about it.

### Trying again

Background work that failed or was stopped has a **Try again** button. It continues the same session, with everything
that already happened in view, so the agent does not start from zero or ask to pay the same bill again.

## What an AI is given

A model reads everything again at every step, so a long conversation gets slower, dearer, and in the end refused. `app/engine/context.py`
makes each step fit the model that is asked: 30,000 tokens, or less where the provider takes less.

1. The instructions, the tools, the chosen memories, the last question and the newest step always go in.
2. Old tool results are shortened first. What mattered in them is in the agent's own words after them.
3. Then the oldest steps are left out. Their summary stays, and the agent can look them up with `search_chats`.
4. If that is not enough, the newest results are shortened too.

A question to a tool and its result always stay together. The history itself is never shortened. Under each answer, the page of the work
shows how many tokens each part took, what was left out, and which memories went in.

## What agents know about you

Each person has one memory (`app/memory.py`), not one for each agent: what you tell *Scout*, *Ledger* knows too. You read, correct and
delete it on the page *You*, add to it, or switch it off. Up to 20 go in with each question. With more, those are chosen that fit the
question, by meaning when a Gemini or OpenAI key is there, and by words otherwise.

Every agent believes what is in there, which makes it the best place to plant a lie. So once a piece of work has read outside text, its agent
can only propose something to remember, and you say yes or no.

## Teams, and questions for a manager

A team has a manager and a stand-in. Two things go to them: the tool `ask_manager`, for what is not yours to decide, and any tool that a rule
sends there ("Ask their manager"). Who answers is looked up when the question is shown and again when it is answered (`deciders` in
`0008_company.sql`): the manager, the stand-in while the manager is away, then any admin. So a waiting question moves by itself when a manager goes
on holiday. Nobody decides for themselves, except an owner who is alone. The one who answers sees the question and not the conversation behind it.

## An answer from a document

1. An admin uploads a file. The api saves the bytes and answers at once; the worker reads them (`app/extract.py`) in a program of its own that gets no keys, 400 MB
   and 30 seconds. A file made to break the reader breaks only that.
2. The text is cut into pieces of up to 900 characters, each with its page and heading, and all of them take the place of the old version in one step. Until then the old one answers.
3. `search_documents` looks for words, and for meaning as well when a Gemini or OpenAI key is there. Each piece comes with a name such as `[Leave policy, page 2]`.
4. When an answer names a page, the worker looks up whether this work, or an agent it asked, was really given that page. If it was, the name is a link. If not, the answer says so.

Everyone in the company can read every document, so do not upload what only some may know.

## Customers, tickets, tasks and leave

The rules for them stand once, in `app/records.py`. The pages use them through the api, and agents through tools that run in the guard (`app/guard/desk.py`). An agent gets these
tools only when its limits name them. Three things are also kept by Postgres (`0009_records.sql`), so a mistake in the code cannot skip them: an agent's answer to a customer
and a discount need an approval that allows exactly them, and only the guard can approve leave.

Leave goes to the manager, or the stand-in. While somebody is on approved leave, they count as away, so what waits for them moves on by itself.

## One request, several agents

*Front Desk* has the tool `ask_team`. Each part becomes a piece of work of its own, for another agent, with that agent's limits and tools; Front Desk waits until all have answered. One request can
be split into six parts, passed on three times and handed out twenty times in an hour, so agents cannot send each other round in circles. Nothing gets easier by asking a colleague: what any of them
read counts for all, so when Knowledge opened a page from outside, Front Desk has to ask before it sends something to a new site.

## A job that runs for days

A job is a row in `jobs` and a few in `job_steps`. No program stays awake for it. Every two seconds a worker looks which steps are due (`advance` in `app/jobs.py`) and starts them: for an
agent's step, one transaction writes "this step is being done", creates the agent's session and puts the work in the outbox. All of it happens or nothing does.

When the agent has finished, the transaction that saves its answer also marks the step as done. So there is no moment in which a crash could leave an answer without a finished step, or a finished step without an answer.
What happens inside a step is safe by the same rules as any other work: a tool that must not run twice does not.

- **Who plans.** An agent proposes with `plan_job`, and that always asks. Postgres refuses a job from an agent when no person allowed a plan of theirs, and the guard compares the plan with what was on the screen. A plan made by hand needs no second yes.
- **Whose hands.** Each step runs with the rights of the person whose job it is, never with more. A payment in a step still needs an approver.
- **People.** A person's step appears on their *Tasks* page. They see the job's plan, get a reminder once a day when it is late, and see what the steps before theirs came to, but nothing of the owner's chats.
- **When a step fails**, those after it wait and the owner is told. An agent that could not do its step says so, and that counts as failed, not as done.
- **Someone leaves.** The job goes to their manager, or to an admin. It stands still until the new owner lets it go on, because the yes was the other person's. Steps that waited for whoever left are shown as failed.

## A room for several people

A room is a chat with members. Each agent has one session for each person who calls it there, because an agent always works for somebody: with that person's rights, and on that person's share of the AI money.
What the others wrote is shown to it as text from other people, fenced like a web page, so a colleague cannot give your agent an order.

An answer in a room is read by everyone there. That is why an agent called from a room gets nothing private (`PRIVATE` in `app/tools.py`): no memory of the person, no earlier chats, no lists, own tasks or leave. The tools are not offered, and
the guard refuses them when the worker asks anyway.

An agent may call another one by name. After three such calls in a row a person has to say something, so that they cannot go on among themselves.

## A wrong answer becomes a check

`app/checks.py`. Somebody presses *This is wrong*, and a row in `checks` keeps the question and what makes an answer right.

1. Somebody changes the agent's instructions or models. If it has checks, the change becomes a row in `agent_drafts`, and the agent stays as it is.
2. A run starts. Each check becomes a piece of background work of its own, with the draft's instructions in place of the agent's. At most four at a time, so that people are not kept waiting.
3. The agent may look things up. For every other tool the guard answers "it would have": nothing is paid, sent, saved or asked. A trigger refuses an approval from such work even
   if the guard had a mistake.
4. The answer is compared. First by a program: words that have to be in it or must not be, tools that it had to use or must not. Then, only if somebody wrote what a right answer says, by a second AI.
5. One right answer passes. A wrong one is asked again, and then two of three have to be right, because an AI does not always say the same.
6. All passed: a function in Postgres puts the draft into use and gives it the next version number. It refuses unless every check that is on passed in a run of this very draft. One
   failed: the draft is *held*, and a person decides. No AI answered: held as well, since nobody knows.

A crash in the middle loses nothing. A run is rows, and any worker goes on with it.

## What the checker does

Before a person sees an answer to a customer, a message, a discount, a refund or a change in GitHub, a second model reads it with the ticket, the approved discounts and the passages of your documents that fit, and says "fine", "look again" or "wrong", and why
(`advise` in `app/guard/reviewer.py`). It can neither approve nor refuse, and when it fails, the request says that nobody checked. Next to it stands a check without an AI: a percentage or a refund that the
text promises is compared with what was approved.

## One action, from "may I?" to done

Tools that touch the outside world run in the guard. For each one the worker makes two calls.

**`/internal/decide`**: the guard works out one answer, from strongest rule to weakest.

1. Built-in rules: some things are never done, and payments, answers to customers, discounts and tasks for others always ask a person. The agent's own
   limits stand here too: a tool or a site outside them is refused, and what they say must be asked is asked.
2. Locked workspace rules, which nobody can loosen.
3. The person's own rules, and what they allowed earlier.
4. Ordinary workspace rules.
5. The default: reading is allowed, acting asks.

A second, small model may let a clearly wanted action through without asking, or refuse one that looks like it came
from a web page's hidden text. It never sees payments. If it fails, the answer is "ask".

One more rule stands apart. Once a session has read private data, opening a web address on a new site asks first,
because an address can carry data out.

**`/internal/execute`**: the guard looks up its *own* record of the decision and the approval. It does not believe
the worker's word that something was approved. It also checks that the arguments are the ones that were judged.

If the answer was "ask", the session waits. It costs nothing while it waits; no worker is held. The person's answer
adds an event and wakes the session.

## What it costs, and when it stops

Every model answer is saved with its price. A single run has a limit, and so has a workspace's day, which starts at
midnight in the workspace's time zone. Admins are told once when 80 percent of the day's budget is gone, while there is
time to raise it, and once when agents stop. With two people or more, each has a share of the day: 20 percent, or what an admin sets for
everybody or for one person. So nobody can use up everyone's.

## Lists

An agent can keep what it finds on a list (`app/lists.py`), for example leads. Each row has a key, usually a web address,
and is kept once; the answer to a save says which rows are new. So an agent that searches every morning can report only what
it had not found before. The list belongs to one person, who can open it, download it and delete it.

Asking whether twenty addresses are already on a list gives a short answer, even when the list holds thousands of rows.

## The lead finder

It is not a program of its own: it is an agent, two skills and a schedule in `app/config/examples.yaml`. One morning goes like this.

1. The schedule starts a session at 8, on the person's own clock.
2. The agent loads `find-leads` (what to do) and `lead-profile` (for whom, and where to look).
3. It fetches the sources. Job boards publish feeds of 100,000 characters and more; `app/guard/feeds.py` gives the agent the
   newest 15 entries, each field short. For a page that lists other pages, `links` shows where each one goes.
4. It asks which addresses are on the list already, and opens at most three new ones.
5. It saves all three, also those it skips, so that nobody checks them twice.
6. It shows a message with `draft_message`. That tool always waits for a person: no rule, earlier yes or automatic review can
   answer instead. A refusal with a note brings a new version. A yes keeps the message on the list `approved messages`.

Posts are outside text, so all that is said about it in [security.md](security.md) holds here. Even an agent that believes a
bad post can only write a message that you then read.

## Where a detail came from

When an agent asks to pay, the guard looks up where the payee, the amount and the purpose were read (`app/guard/sources.py`). It
searches what was recorded in this work and in the work that started it:

- the person's own messages, and the goals of tasks and schedules that a person wrote;
- the results of tools that the guard ran itself: web pages, connected apps, the practice inbox;
- lists, notes and skills. An agent can write those, and where it had the words from was not kept, so they prove nothing.

What one agent tells another does not count, or a stranger's words would become ours by being passed on. The AI is not asked.
A value that is found nowhere is shown as not found.

The bank account is different. It never comes from an agent: it is the one saved with the payee. So the question is who saved
it, and whether outside text had named that account, or the payee, before that. If so, the request says it in red.

The places are part of the request's fingerprint, so a yes counts only for the places that were shown.

## The practice workspace

*Rob my agent* and *Kill it live* (`app/practice.py`) run the same agent, guard, approvals and payment code as real work. Only
the workspace is different. A database function makes a new one for each game, with a pretend owner, two payees and practice
money, and marks it. No service may set or remove that mark, and a trigger refuses any real account inside a marked workspace.

The mark allows two things that exist nowhere else: the tool `read_inbox`, which returns the visitor's email, and the tired
approver, who says yes to everything. The result is read from the recorded calls, answers and payments, not from the AI's report.

In *Kill it live* the agent's one step is written in advance. The guard pays and keeps its own record. Then the worker ends itself
with `os._exit`, before it writes the result to the session. Its claim on the session runs out, another worker takes over and
asks the guard for the same call, and the guard answers from its record.

## The fake requests

*Catch the fake* (`app/guard/drills.py`) keeps its requests in a table of their own, `drills`. The Inbox shows them between the
real ones, in the same shape. A payment must point at a row of `approvals`, so Postgres refuses to pay a fake, whatever the
code does. An answer to a fake ends in `drills.answer`, before any payment code.

## The parts of the database

Every row belongs to a workspace, and Postgres itself filters by workspace (`0002_security.sql`), so a query that
forgets to filter still returns one workspace only. For the api it also filters by person (`0008_company.sql`): conversations, work,
memories, lists, schedules and requests are shown to the one they belong to, whatever role a colleague has. Each service signs in with its own role:

| Role | May | May not |
|---|---|---|
| `app_api` | read and write a member's own work | read a colleague's, answer approvals, read the vault, change limits, teams, or who is a member |
| `app_worker` | run sessions of every workspace | the same, and it cannot resume a paused agent |
| `app_guard` | decide, hold keys, pay | rewrite history |
| `app_owner` | change tables; used only by migrations | (not used by any running service) |

`events` and `audit_log` can be added to, never changed.

## Other AI tools can use the agents

`/mcp` speaks the Model Context Protocol. With an API key from the *You* page, another tool can list agents, start a
task and read the result. There is deliberately no tool for approving.

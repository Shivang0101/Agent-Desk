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
7. When the model answers without asking for a tool, the answer is saved as a message. The console, which looks
   every one and a half seconds while an agent is working, shows it.

### When a worker dies in the middle

The lease runs out after 20 seconds (a living worker renews it), another worker takes the session, replays the events and goes on.

- A model answer that was not saved is asked for again.
- Before a tool runs, `tool_started` is saved. If there is a start but no result, the tool is repeated only when
  repeating is harmless. Otherwise the agent is told that the outcome is not known.
- The message that wakes a worker can get lost as well. Sessions that should be moving but have not been looked at for ten
  minutes are woken again.
- If the same session keeps crashing workers, it is given up after a few tries. The person gets a message, whoever was waiting
  for the result gets told, and the history stays.
- If the first worker was only slow and comes back, its lease token no longer matches, so its writes are refused.

### When an AI provider fails

The models stand in a list (`model_main` in `app/settings.py`), and the first one with a key answers. When it fails, the next
one is asked at once, with the same history, so a job can start with Gemini and end with Groq. A silent one counts as failed after the time
in `config/models.yaml`, and gets longer in the second round. A model that is busy (too many
requests, a timeout, an error of its own) then rests: 30 seconds, twice as long each time it fails again, or as long as it
asked for. A wrong key rests for 15 minutes. Resting means standing at the end of the list, never being left out. Only when
every model failed does the agent wait and ask the busy ones again, up to twice. When nothing works, the
person gets one sentence that says what to do about it.

### Trying again

Background work that failed or was stopped has a **Try again** button. It continues the same session, with everything
that already happened in view, so the agent does not start from zero or ask to pay the same bill again.

## One action, from "may I?" to done

Tools that touch the outside world run in the guard. For each one the worker makes two calls.

**`/internal/decide`**: the guard works out one answer, from strongest rule to weakest.

1. Built-in rules: some things are never done, and payments always ask a person. The agent's own limits stand here too:
   a tool or a site outside them is refused.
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
time to raise it, and once when agents stop.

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
forgets to filter still returns one workspace only. Each service signs in with its own role:

| Role | May | May not |
|---|---|---|
| `app_api` | read and write a member's own work | answer approvals, read the vault, change limits, change who is a member |
| `app_worker` | run sessions of every workspace | the same, and it cannot resume a paused agent |
| `app_guard` | decide, hold keys, pay | rewrite history |
| `app_owner` | change tables; used only by migrations | (not used by any running service) |

`events` and `audit_log` can be added to, never changed.

## Other AI tools can use the agents

`/mcp` speaks the Model Context Protocol. With an API key from the *You* page, another tool can list agents, start a
task and read the result. There is deliberately no tool for approving.

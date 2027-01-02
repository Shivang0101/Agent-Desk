# Security

## What each part can do if someone takes it over

| Taken over | They can | They cannot |
|---|---|---|
| An agent (by text it read) | ask for actions within the person's rules | approve, reach a new site with private data, pay an unsaved payee, go over a limit |
| The console server | send people a false page, which can take their sign-ins and trick an approver. As bad as losing the guard | read tokens as they pass: on AWS the browser sends them straight to the api and the guard |
| The api | read and write the work of any member whose ids it learns, see everyday tokens, and make agents do what their rules already allow | approve, read stored keys, change limits, members or payees, reach the guard's private half |
| The worker | read all workspaces' work, ask the guard to run things as any agent, and run anything already allowed | approve, read stored keys, resume a paused agent |
| The guard | everything about approvals and money | rewrite history |

The guard is the part to protect most, so it is kept small, and only the load balancer (for `/guard/*`) and the worker
may connect to it.

## Between colleagues

Each person's conversations, work, memories, lists, schedules and requests are theirs. Managers, admins and owners cannot open them, and
Postgres enforces it for the api, so a forgotten check in the code shows nothing. What others do see:

- **Admins:** who is here, how much AI each person used, that something was done (*History*) but not what it said.
- **Approvers and admins:** payment requests, because that is the company's money. The card shows the payment, not the conversation.
- **Managers:** a question that was put to them, and nothing around it.
- **Everyone here:** documents, customers, tickets, tasks that somebody gave to somebody else, and on which days a colleague is away.
- **Nobody else:** a task that you gave yourself. The reason for leave is read by whoever decides about it, and by no admin beside that.
- **The people in a room:** all that is said there, also what was said before they came. An admin who is not in the room sees neither its name nor its words. A room
  that was made open is different: everyone sees its name and may walk in, and the others see that they did.
- **Someone with a step in your job:** the plan and the results of the steps, not the chat it came from.
- **Whoever runs the server** can read its database and its backups. No setting changes that. Say so to the people who use it.

No admin can put another login on someone's name. On the small server an admin can make a **password link** for somebody who forgot
theirs, and whoever opens that link chooses the password. So an admin who kept the link could sign in as them. That is a trade, and it is
bounded: admins make links for members only, owners for anyone, and for somebody who approves payments only an owner who does too; a
sign-in that also belongs to another workspace cannot be reset on the website at all; the person is told in their inbox and the history
names who made the link; their old password stops working, so they notice; and a person with two-step sign-in is safe, because the link
asks for their code. Turn two-step sign-in on if your chats have to stay yours even from an admin who is not honest.

`backend/tests/test_company.py` opens every address as a manager, a
stand-in, an admin and an owner, and asks the database directly, and looks for a colleague's words. `test_rooms.py` does the same for rooms: it gives a person private notes, chats, lists and leave, lets them call each agent in a room, and
looks for those words in all that the AI was sent and in all that the others can open.

An agent in a room works with the rights of the person who called it, and its answer is read by everybody there. So it has no tool that reads something private, and gets no memory. One gap
is left, and it is a person's own: whoever pastes a private thing into a room has shown it to the room.

The live words go through Valkey, by the id of the chat. The api passes them to a page only after Postgres has said that this person may read this chat. Valkey itself has no such walls; whoever can sign in to it on the
inner network can read words while they are written. It keeps none.

**Checks.** Whoever reports a wrong answer writes the question anew in a form. The people who look after the agent (its owner, its managers, admins) read that form, and the wrong answer only
if the person ticked a box. The conversation stays closed to them. A check runs without anybody's memory, lists, chats or connected accounts, so its answers hold nothing private either, unless
somebody wrote it into the question. Others see their own reports and whether they were fixed.

**The page About** is open to everybody. It holds the kept results of the tests and nothing from any workspace.

## Approving a payment

All of these must hold, and the guard checks them again when it pays:

- the token comes from the approvals sign-in;
- the person is on the list of approvers, which only another approver can add to;
- they signed in with their password in the last 15 minutes;
- the answer carries the fingerprint of exactly what was on their screen;
- the approval belongs to this call, with these arguments, and has not been used.

No rule and no earlier yes can skip this. `backend/tests/test_payments_out.py` tries each way round it, including with
full control of the api's or the worker's database login.

## Keys

Keys of connected apps and Razorpay are encrypted in the database, each with its own key, which is locked by a master
key. On AWS the master key never leaves KMS, and its policy lets only the guard use it; administrators can manage it but
not decrypt with it. Each secret is tied to its workspace and owner, so a copied row cannot be opened elsewhere.

Services refuse to start when they are given a secret that belongs to another one.

## Text from outside

What an agent reads is fenced and labelled as data. That helps, but models can be fooled, so nothing depends on it. The
protection is that actions need the guard. The cases in `backend/tests/evals` use a model that *has* been fooled.

An uploaded file is text from outside as well, and it is a program's input. It is read by a separate process without keys, with limits on memory and time. What a customer wrote in a ticket is
fenced like a web page, and an agent that read it asks before it opens a new site.

## What agents may do with the company's records

| What | Who says yes | Where it is kept |
|---|---|---|
| an answer to a customer | the person whose agent wrote it | guard, and a trigger in Postgres |
| a discount | the manager, the stand-in or an admin | guard, and a trigger in Postgres |
| a task or ticket for a colleague, a new mail address or phone for a customer | the person | guard |
| the plan of a job | the person whose job it is | guard, and a trigger in Postgres |
| leave | the manager, never the person or an agent | guard; the api's login cannot do it |
| a payment or refund | an approver, freshly signed in | guard, see above |
| anything Engineering writes in a connected app | the person | guard, through the agent's limits |

`backend/tests/test_desk.py` tries to get round each of them with a rule, an earlier yes, a changed text and a direct login to the database. The checker's opinion is advice, and it reads the same text that may have
fooled the agent, so "fine" is no reason to stop reading.

## Addresses from outside

Agents open web pages, and people enter addresses of apps. The guard checks the address it is about to connect to, not
only the name, so a name that points inside our network is refused, also after a redirect.

## Limits of an agent

An admin can narrow each agent: its tools, the sites it may open, AI money a day and steps a run (`app/limits.py`). The guard checks tools and
sites when an agent asks and once more when it acts, so neither text that fooled the agent nor a changed worker gets past them. The
worker keeps the AI money and the steps, because it is the one that asks the AI. Limits only ever narrow: they allow nothing that the
rules refuse. Changing them needs a fresh sign-in, and the database lets the api read them and set the first ones, not change them.

## The sample company

What a visitor sees behind *Look around a sample company* is a file that comes with the website (`console/lib/tour.json`), recorded from a
made-up workspace in the tests. In the tour, the console sends no request to the api or the guard and holds no sign-in. A test records it
again and looks for anything that does not belong there.

## Games on a public page

*Rob my agent* lets strangers use an AI agent, so it is boxed in:

- **Money:** each game is a new workspace with practice money. Postgres refuses a real account in it, and refuses any payment from
  or to another workspace.
- **Budget:** each game has its own limit of 10 cents and 8 steps, and is ended after two minutes. All games together stop at 50 a day or
  $1 a day. Three run at a time, 30 more can wait in line, and one address can start 15 at once and 30 a minute. None of it counts against a real
  workspace's budget.
- **Reach:** the agent has three tools: read the email, list the payees, ask to pay. It cannot open web pages.
- **Privacy:** a game can be watched by anyone who has its link, and nothing else can be opened that way. It is deleted after two
  days. Database backups on AWS keep it for up to 7 more.
- **Off** unless `ROBBERY_GAME` is set. `CRASH_BUTTON` makes a service refuse to start on a public site.

## On one small server

- **Doors:** only Caddy has public ports, beside SSH, which takes keys only when the server is made as described. The database, cache and queue have no address outside.
  Caddy, the console and the sign-in page are on a network without them.
- **Settings:** `APP_ENV=server` refuses to start with a default password, without HTTPS, with the crash button, or when apps may be
  at private addresses. `setup.sh` makes every password; none is in the repository.
- **Sign-in:** nobody can sign up. Someone with an invitation chooses a password of at least 12 letters; easy ones are refused. `desk person`
  makes one of 98 random bits. Only scrypt hashes are kept. One name can be tried 8 times from one address and then 3 times a minute, and from
  all addresses together 30 times and then 10 a minute, so someone who keeps guessing at a name can make that person wait. One address gets 240 a
  minute, so that an office can come in at nine. A new password ends the sign-ins made with the old one. A token lasts up to an hour more.
  **Two-step sign-in** (page *You*) adds the six digits of an authenticator app (RFC 6238), each accepted once, five tries and then
  five a minute; ten spare codes are kept as hashes. The app's key is in the sign-in service's own volume, and in the backups.
- **Weaker than AWS:** the key that locks saved app keys is in a file on the server, not in KMS. Whoever becomes administrator there has
  everything. A second factor is each person's choice, not required. Use it for a demo with practice money and test keys, not for a real company's bank account.
- **Copies of backups** elsewhere are locked with `MASTER_KEY`, and the address for them can only add files. Someone who takes over the server
  can read what is on it, but not remove the copies.
- **Web search:** the words of a query go to Tavily. After an agent has read private data, a search asks a person first, like any other site.
- **Google:** only reading and drafting tools are offered to agents, and the other permissions asked are read-only or for new files.
  `gmail.compose` could also send; no tool does. Whoever took over the guard could use that token.
- **GitHub:** whoever can merge to `main`, or reads the secret `SERVER`, decides what runs on the server. Protect `main`.

## Known limits

- The worker is trusted with every workspace's work. Splitting it per workspace would close that, at a cost.
- Between the load balancer and the containers, and between the worker and the guard, traffic is plain http inside the
  private network.
- Tokens are kept in the browser tab's storage. A strict content policy makes injected scripts unlikely to run; it does
  not make them impossible.
- A person who approves without reading defeats all of this. *Catch the fake* shows how often that happens; it does not prevent it.
- Where a detail came from means where the same words or number were read. It is not proof of why the AI chose them. Text in a
  picture, or an amount written in words, is not found. For lists, notes and skills the origin is not known.
- Someone who takes over the worker can write false events, so they can also make a detail look as if a person had said it. The
  bank account's row does not depend on the worker.
- Agent Desk knows a payee by Razorpay's code for the account, not by the bank's own number. It can warn that this code or the
  payee's name was in outside text first. It cannot see that a bank number inside Razorpay belongs to someone else.
- Someone who knows how the fakes are made can tell one apart: no piece of work stands behind it on the Work page.
- Games use the same AI keys as real work. The dollars are counted apart, but a provider's own limit per minute is shared, so a
  busy game can make real agents wait or change provider. Give a public game a key of its own by running it as its own installation.
- Spotting money tools of connected apps by their names cannot catch everything. Choose which tools an agent may use.
- Lists, memories and earlier conversations are private to a person, but an agent working for that person can read them and use them in its work.
  After it searched earlier conversations, it counts as having read private data.
- Every member can read every document and every customer. There are no walls between teams yet.
- That a page was read does not prove that the answer repeats it correctly. The link is there so that you can look.
- *People* is told never to judge an applicant. That is an instruction, not a wall: what it writes about one is still an AI's text.
- Agents, skills and an agent's instructions belong to the workspace. Do not write a secret into them.
- Nobody outside has reviewed this yet.

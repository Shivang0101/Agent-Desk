# What changed

## 0.14

**The front page, for someone who has two minutes**

- Who built it, with links to the code, GitHub and LinkedIn. Set `AUTHOR_NAME`, `AUTHOR_GITHUB`, `AUTHOR_LINKEDIN` and `REPO_URL`
  to your own, or to nothing, on your copy.
- A video of under two minutes that shows the product and how it is built, and a drawing of the parts.
- A page **Decisions**: why it is built this way, and what broke in the first long test. It shows the text of `docs/decisions.md`;
  after a change there, run `python docs/collect.py`.

**Nothing made up about a page that did not open**

- Asked to open a page that it could not, an agent wrote what the page "said" and saved it. Now the program notes which address
  was not opened. While it is not: nothing is saved that says more than the person wrote, an answer that quotes words from nowhere
  is not shown, and every other answer says which address was not opened. No AI is asked about this.
- An answer that did name a page could still say that it named none, because some models write a narrow space in "page 1". Fixed,
  also for marks that are taken out of messages to customers.

**A score with a real AI**

- `desk score` on the server asks the eight agents a fixed set of questions about a made-up company, with the AI that the server
  has. The page **About** then shows how many were answered rightly, which AI answered, and every answer, the wrong ones first.
  Where the command never ran, the page says that it was not measured.

**Safer sign-in, on the small server**

- **Two-step sign-in**, for whoever turns it on (page **You**): a code from an authenticator app after the password, and ten
  spare codes. `desk two-step-off NAME` for somebody who lost both.
- **Reset password** on the page **Admin**: a link that lets a person choose a new one. Admins can make it for members, owners
  for anyone; for somebody who approves payments, only an owner who does too. The person is told, the history keeps it, and a
  second step of theirs is still asked. Whoever holds the link can set the password, so it goes to that person only.
- **The down alert is on** as soon as the server is connected to GitHub. Set the variable `WATCH` to `off` to stop it.

**Gmail, Google Drive and Calendar, to read and draft**

- Three apps on the page **Connections**, through Google's own MCP servers. Agents read mail, files and events, write mail
  drafts and new files, and can send, share, change and delete nothing. A draft asks you first, unless the agent's second model
  finds it clearly asked for. They need an app of your own at Google: [docs/google.md](docs/google.md). Tested against a
  stand-in, not yet against Google.

## 0.13.1

What the first day with a real AI showed. All eight agents were tried on the live site, with a made-up shop.

**Repaired**

- **A new check could not be saved** unless one chose a tool that the agent has to use and one that it must not. And "2,500" in the words that have to be in an answer became "2" and "500".
- **The checker warned about things that were right.** It now gets the passages of your documents that fit, the discounts that were approved, and the name of the person whom the agent calls "me".
  It says "wrong" only when one of these says something else.
- **The checker often had no answer**, because a silent model used up all its time. Now the next one is asked while there is time.
- **Less waiting when a model says nothing.** Gemini gets 20 seconds to begin instead of 40, and rests longer afterwards. An answer that is being written may take as long as it needs.
- **Marks such as [Price list, page 1] stay out of messages to customers**, who do not know your documents.
- An agent that had nothing to say to a colleague answered with a sign that only the program understands.
- Looking up something without a word in it, such as "?!", ended with an error.
- Buttons no longer break into two lines, the menu has a slim scroll bar, and the page Admin has its gap back.

**To update:** merge to `main`; the server follows by itself. The database does not change.

## 0.13

A wrong answer happens once, and everybody can see how all of this was tested.

**New**

- **Checks.** "This is wrong" under an answer turns it into a question that every later version of that agent has to answer rightly. From people who look after
  the agent it counts at once, from others they decide first. A right answer is described in words, which a second AI compares, or by words and tools, which need no AI.
- **A changed agent has to pass its checks.** New instructions or models wait, and the version before goes on answering. An agent without checks changes at once, as before.
- **A check does nothing for real.** Not even an approval can come out of one; the database refuses it.
- Checks also run after a skill or a limit that they depend on has changed. An admin can let them run every night or after every update. That costs AI, so it is off.
- **About** shows what was tested: every result of every version, and a recording of 200 made-up people at work for 40 minutes that you can play. It needs no sign-in.
- **`results`** keeps what each crowd test gave. A new run never overwrites an old one.

**Changed**

- The crowd test can go on for as long as you like, and then kills every part of the server in turn.
- When the queue is restarted, the work that was in it goes on within seconds. Before, those answers came ten minutes late.
- The cost of the day is added up before every step of an agent. That got slower with every answer, until a busy server had little else to do. It takes 9 milliseconds now with 46,000
  steps in a day, where it took 370 with 17,000.
- Letting waiting work in could let in more than there was room for, when two workers looked at the same moment. It cannot now.

**To update:** merge to `main`; the server follows by itself. The database only gets additions, so `desk back` works. Going back means that changes count at once again; the
checks are kept.

## 0.12

Work that takes days, and rooms where several people and agents talk.

**New**

- **Jobs.** An agent, or you by hand, turns a big request into steps with owners. Steps can wait for each other or for a day. You approve the plan before anything starts.
  Agents do their steps by themselves, people press *Done* on theirs. A job goes on after a restart and does no step twice. When a step fails, the job waits for you: try
  again, change it, skip it or stop.
- **Rooms.** Several people and agents in one chat. `@Name` calls an agent, and an agent can call another one a few times in a row. Only the people in the room can read it. An open
  room can be walked into by any colleague.
- **Live answers.** Words appear while the AI writes them. When an AI breaks off in the middle and another one takes over, the unfinished text is replaced, not continued.
- Front Desk, People and Operations can plan jobs.

**Changed**

- In a room, agents have no tools that read private things: memory, earlier chats, your own lists, tasks and leave.
- Someone who leaves the company hands their jobs and rooms to their manager, and their open steps are shown as failed instead of waiting for ever.
- The worker reads and writes Valkey as well. If Valkey is down, answers still arrive, in one piece as before.
- Work goes to the queue ten pieces at a time. One at a time held up a crowd.
- The api and the guard need 23 MB less memory each while no app is connected.
- A version that still runs while an update changes the tables says "try again" instead of failing.

**To update:** merge to `main`; the server follows by itself. The database only gets additions, so `desk back` works. Going back hides jobs and rooms, and keeps them.

## 0.11

What a company knows and keeps, and a team of agents that works with it.

**New**

- **Documents.** An admin uploads policies, price lists and guides (PDF, Word, Excel, CSV, Markdown, text). Agents answer from them and name the page, and a
  press on the name opens it. When an agent names a page that it did not read, the answer says so.
- **Customers, tickets, tasks and leave**, for people and agents alike. A task that you give yourself is seen by you alone, and so is the reason for your leave,
  apart from who decides about it.
- **Eight agents for a company**, added together under *Ready agents*: Front Desk, Knowledge, Support, Sales, Finance, People, Engineering and Operations.
- **Front Desk asks the others.** It hands out the parts of a request, waits for them and gives one answer. The chat shows who is helping.
- **What always asks a person**, kept by the guard: an answer to a customer, a message, a task for a colleague, a payment, a refund, and everything that Engineering
  writes in a connected app such as GitHub. A discount and leave ask the manager. No rule and no earlier yes skips these.
- **A checker** reads the risky ones first and writes what it noticed on the request. It only advises. A discount or refund that a letter promises and nobody
  approved is found without an AI, by comparing.
- An admin can say how many days of leave everyone has in a year.

**Changed**

- Work that has read text from outside stays marked when another agent goes on with it.
- While a manager is on approved leave, the stand-in answers.
- The ready agents Writer, Helper, Collector, Recruiter, Scribe, Inspector and Guide are no longer offered. Those that you added stay as they are.
- Errors of the database no longer write private text into the log.

**To update:** merge to `main`; the server follows by itself. The database only gets additions, so `desk back` works.

## 0.10

For a company with many people.

**New**

- **Invite a whole list.** Paste names from a spreadsheet, check them, and get a link for each person. They choose their own password with it, and can change it later.
- **Teams with a manager and a stand-in.** Agents can ask your manager for you, and a rule can send any tool to the manager. While the manager is away, the
  stand-in answers; without one, an admin.
- **One memory for each person**, shared by all agents that work for you. Read it, correct it, add to it or switch it off on the page *You*. After an agent has
  read text from outside, it has to ask before it remembers something.
- **Agents can look in your own earlier conversations.**
- **What the AI was given.** The record of a piece of work shows, for each answer, how much went in, what was left out to save room, and which memories.
- **A fair turn.** One person's hundred tasks no longer keep everybody waiting. The chat says how many are before you.
- **A share of the AI money for each person**, 20 percent of the day unless an admin changes it.
- **A crowd test** with a pretend AI: `local/crowd`.

**Changed**

- **Colleagues are kept apart by the database, not only by the pages.** Two gaps are closed: admins could read the full text of requests that waited for other
  people, and the instructions in everyone's schedules. Payments stay visible to approvers and admins.
- A long conversation is shortened to what a provider takes, instead of being refused. When no AI is free to write a summary, work goes on without one.
- A worker does 24 things at once instead of 8, and a new agent 10 instead of 3. Agents that still had 3 now have 10.
- An agent is paused for odd behaviour when it happens with one person several times, not when many people each meet one odd page.
- The sign-in page holds less memory, and an office of 200 can come in from one address.
- When the database is gone for a moment, pages say nothing and look again. Before, 200 waiting people could fill the server's memory.
- A long conversation goes to a provider that can take all of it, when there is one, before one that cannot.

**To update:** merge to `main`; the server follows by itself. The database only gets additions, so `desk back` works.

## 0.9.1

**Fixed**

- **An agent can look up past payments.** Before, it could not see them, and answered "no payments went out today" when one had. It now sees
  what went out, what waits for a yes, and what customers paid, with the totals of today and this month. It shows no more than the *Payments*
  page would show to the person who asks: approvers and admins see everything, others what they asked for themselves.
- `list_payees` promised to say how much is left of the limits, and now it does.
- The ready skill for paying a vendor looks first whether the invoice was paid before. Your own copy of the skill stays as it is.

**To update:** merge to `main`; the server follows by itself. The database does not change.

## 0.9

What gets in the way when you use it every day.

**New**

- **Schedules in words.** Choose "Monday to Friday at 09:00" instead of writing `0 9 * * 1-5`. Change a schedule, run it now, and get asked
  before it is deleted.
- **Where the time went.** The record of each piece of work shows how long the AI, the tools and the wait for a person took, and the time of
  every step. A link under each answer in a chat opens it.
- **The score of Rob my agent.** How many emails the AI, the rules and a person stopped, and how many got through.
- **Agents can search the web**, with a key for Tavily. **Backups can be copied** to Azure Storage, locked. **GitHub can watch the site**
  and send an email when it is down. All three are off until you switch them on: `docs/server.md`.
- Payees and payment limits can be removed, and an account that was turned off can be turned on again.
- *Ready agents* shows the limits that your agent really has, and gives an older one the ready limits with a press.

**Changed**

- **After the password, it says what is still to do.** Before, someone could type the password and believe that the payment was approved.
  Now they come back to the same request, which says that nothing is paid yet and that it needs one more press. What they typed is still there.
- **A bill cannot be split** into pieces that each fit under the limit for one payment. See `docs/payments.md`.
- Work of a worker that died goes on after about 20 seconds, not a minute.
- When all agents are stopped, or one is paused, its chat says so instead of "Working". The menu shows it at once.
- A wrong field in a form is named in a plain sentence.
- *Catch the fake* names the letter that was wrong.
- The menu fetches a page when you point at it, not all thirteen at once, and shows when one is on its way.
- Nothing opens in a browser pop-up any more.
- The sign-in page says so when nobody was added yet, and why money has a sign-in of its own.
- The schedules of the ready agents follow the clock of the person who joins, not UTC.

**Fixed**

- Lists said "Nothing here yet" while they were still loading.
- "Paid from" was empty when a payee was added right after its account.

**To update:** merge to `main`; the server follows by itself. On your laptop: `make up` (Windows: `.\desk.bat up`). Your data stays.

## 0.8

What the first real server showed, and what a visitor and an administrator missed there.

**New**

- **Look around a sample company.** A visitor can open every page of a made-up shop without an account. It is a recording that comes with the
  website: nothing is asked of the server, and nothing of a real workspace is in it.
- **Ready agents.** Twelve agents for sales, support, finance, hiring and more. Each comes with only the permissions its job needs.
  *Agents, Ready agents.*
- **Limits for each agent.** Which tools it may use, which sites it may open, how much AI money a day and how many steps a run. The guard
  keeps to them, so an agent that was talked round cannot go over them. The new page *Limits* shows for every agent what it can and cannot do.
- **A waiting line for visitors.** Three games of *Rob my agent* run at a time. Others see their place instead of "busy".

**Changed**

- An AI that stays silent is given up after 15 to 40 seconds the first time, not after minutes, and the next one is asked. The page says so
  while it happens.
- Visitors' games have two AI models at Groq, because a free key has a small limit for each. Up to 50 games a day.
- Several visitors behind one address, as in a college, can play at the same time.
- Answers in a chat show bold text, lists, tables and links as such. Pictures and links to anything but web pages stay text.

**Fixed**

- When all AIs had failed, a visitor saw the provider's raw error. Now it says in one sentence what happened.
- After a game, the page could say that the rules had stopped a payment that nobody had asked for, or name the wrong wall.
- A chat stayed "working" in the list of conversations after it had finished.
- "Pay 4800 rupees" and "Rs 4800" were not found as the source of an amount in INR.
- Labels were hard to read on a dark screen, and an iPhone zoomed in on every field.

**To update:** merge to `main`; the server follows by itself. On your laptop: `make up` (Windows: `.\desk.bat up`). Your data stays.

## 0.7

**New**

- **A version for one small public server**, in `server/`. HTTPS, passwords and secrets made by a script, nightly backups, limited logs and
  memory. `docs/server.md` has the steps, written for Windows and a free student server. It has not run on a real one yet.
- **A real sign-in for it.** Names and passwords, no sign-up, and the same checks behind it as with Cognito.
- **A front page for visitors.** On a public site, someone without an account sees what this is and can play *Rob my agent*.
- **Updates by themselves.** After a merge to `main` and its checks, GitHub sends the new version to the server. If it does not answer, the
  old one goes on. One click goes back a version.
- `ROBBERY_MODEL` gives visitors' games a model of their own, because providers' terms for free keys differ.

**Changed**

- The sign-in pages send people back to one exact address of the console. Any address below it was accepted before.
- When a database is newer than the program, `migrate` says so in one sentence.

**Fixed**

- On a slow or shaky connection the first build stopped with "Failed to download". The build now starts a stuck download again with new
  connections, and keeps what has arrived, also for the next version.

**To update on your laptop:** put the new version in place and run `make up` (Windows: `.\desk.bat up`). You sign in once more. Your data stays.

## 0.6

**New.** Four things that show the protections at work. "Four things to try" in the README says how.

- **Rob my agent.** A visitor writes an email to trick an agent into paying them, in a practice workspace made for that one game.
  The page says which of the three walls stopped it, or that none did.
- **Where did this come from?** Each detail of a payment request shows where it was read, taken from the records and not from the AI.
  It warns when a bank account was in outside text before someone saved it, and says so when a detail cannot be traced.
- **Catch the fake.** The Inbox can show made-up bad payment requests that test the approver. They can never be paid.
- **Kill it live.** A button kills a worker right after it paid. Another one takes over, and the payment is made once.

**Changed**

- Two workers run on your machine instead of one, about 90 MB more memory. A dead worker's job is taken over after 20 to 35
  seconds there, not 60 to 75.
- The database refuses a payment whose account or payee belongs to another workspace. The code already did.

**To update:** put the new version in place and run `make up` (Windows: `.\desk.bat up`). Your data stays.

**Fixed**

- Adding a practice account asked you to enter a webhook address at Razorpay, which a practice account does not have.

## 0.5

**New**

- **Finder, an agent that looks for paid work.** It reads public job feeds on a schedule, keeps each lead once with why it fits and
  what looks wrong, and writes a message for the best. See "Let it find work for you" in the README.
- **Messages for you to send.** An agent can show you a message. You approve it, or refuse it with a note and get a new version.
  Approved messages wait under Lists with a Copy button. Agents cannot send them, and no rule can approve them for you.
- **Add the examples** on the Agents page adds the example agents, skills and schedule to a workspace you already have. What you
  have changed stays as it is.
- Agents can read feeds and long lists in JSON, see where the links on a page go, and ask which items a list already holds.

**To update:** put the new version in place and run `make up` (Windows: `.\desk.bat up`). Then press **Add the examples**.

**Fixed**

- An agent that read five adverts for AI work in 15 minutes was paused, because words like "system prompt" counted as an attack.
- A job feed filled the whole request with one advert after another, and the newest ones were cut out of the middle.
- A page with an arrow inside a tag showed pieces of its code as text.
- Pages that say everything only to browsers without scripts were read as empty.
- The same page counted as new when its address said where the visitor came from (`utm_source`).

## 0.4

**New**

- **Groq and NVIDIA** can be used as AI providers. Both have free keys for trying things out.
- **Agents change provider by themselves.** A model that is busy or over its limit rests for a while and the next one goes on, also
  in the middle of a job. Before, every question asked the busy one again first.
- `make check-ai` (Windows: `.\desk.bat check`) checks every model at once, asks each to use a tool, and tells "busy" apart from
  "wrong key".

**To update:** run `make setup` (Windows: `.\desk.bat setup`) once more. It adds the new lines to your `.env` and changes nothing
that is there. Then add keys, and `make up`.

**Fixed**

- A job that began with another provider could not go on with Gemini, which refuses tool calls that it did not sign.
- When several providers were busy, the longest wait counted, not the shortest.
- A wrong Gemini key was not recognised as one, because Gemini answers it in its own way.
- Every "too many requests" was reported as an account out of credit.
- The Admin page did not say how much the usual AI limit is, and showed a limit of $0 as the usual one.
- The AWS check failed on GitHub when the code was pushed from Windows.

## 0.3

No new features. The whole system was built and run in Docker, stopped part by part, and used in a real browser. What broke
was fixed, each time with a test or a repeatable check first.

**To update from 0.1 or 0.2:** put the new folder in place, copy your old `.env` into it, run `make setup` (Windows:
`.\desk.bat setup`), then `make up`. Your data stays: it lives in Docker, not in the folder.

**Fixed: the first run and updates**

- A `.env` copied by hand turned the notes beside each line into the secrets, and setup then refused to repair it. Setup now
  fills in what is missing and never changes a secret that is there.
- `make up` said that all was well while a part kept crashing. It now waits, and names the part that does not answer.
- Updating a database from 0.1 stopped when two agents had names that differed only in capitals.
- Making a workspace too early printed a page of code. A lost `MASTER_KEY` gave an error without a reason.
- The local sign-in refused names like José and शिव. When its container was replaced, nobody could sign in for five minutes.

**Fixed: the console**

- A sign-in lasts an hour. When it ended, whatever you were typing was gone. It now comes back, except passwords and keys.
- When the server refused a fresh sign-in, the browser went round in circles.
- Two tabs with two workspaces saved into each other's workspace. A workspace that was gone could not be left.
- Pressing Enter twice sent a message twice. After a lost answer, a corrected message could not be sent. Words typed while a
  message was on its way disappeared.
- Coming back from an app's own sign-in could lose its answer. On a phone, the admin page was too wide.

**Fixed: Slack, connected apps and other AI tools**

- The MCP server could not be reached at its address, and never told the other tool why a call failed.
- An agent could notify a whole Slack channel by writing `@channel`. It can't any more.
- Slack messages with a file were ignored, links arrived broken, and a mention without words started empty work.
- An answer to Slack was lost when Slack was briefly down.
- Two people could not connect the same app. An ended connection still said that it worked.
- Odd answers from an app's sign-in server crashed the connection. Servers at an address with a path were not found.
- The keys of a removed member stayed in the vault.
- After the site's address changed, apps still sent people to the old one.

**Fixed: lists and deploys**

- Addresses that differed only in capitals were taken for the same lead. A full list also refused updates to its own rows.
- A list with `/` in its name could not be opened. Blank tasks and messages were accepted.
- The checks of an older commit could finish last and put the older version back on AWS.

## 0.2

Mostly found by asking "what if this happens at the worst moment", writing a test that failed, and then fixing it.

**New**

- **Try again** for background work that failed or was stopped. It goes on from where it was.
- **A warning at 80 percent of the day's AI budget**, and one when it is used up.
- **Refunds**, whole or in part, with an approver's yes.
- **Lists**: agents keep what they find, each thing once, to look at or download.
- The work page shows how long a run took, what it cost with its helpers, and can show only what failed.
- `make check-ai` (Windows: `desk.bat check`) tells whether the AI key works before anyone asks an agent.

**Fixed: work and AI models**

- A busy AI provider ended the run at once. It is now asked again, after the time it asks for.
- Odd answers from a provider (not JSON, no text, broken tool calls) crashed the job. They now count as a failed try.
- With only a Gemini or Grok key, no agent could answer.
- A lost wake-up left a session waiting for ever. A crashing one lost its history or left its parent waiting.
- Stopping a chat made the agent forget it, and left its questions in the inbox.
- Work of a removed member went on, with their accounts.
- In a long conversation, helpers and questions to other agents ran out for good, while tasks could start tasks without end.

**Fixed: payments**

- A payout that the bank returned after success stayed "processed".
- A resend that was refused was recorded as "not paid", although the first try may have gone through.
- The same bill could be approved twice when two questions were open at once.
- Money paid on a cancelled request was not noticed. One wrong payment raised a new alert every few minutes.
- Limits counted days in UTC, so a day in India began at 5:30 in the morning.
- Currencies without two decimals were off by a factor of a hundred. They are refused now.

**Fixed: access, input and schedules**

- One broken schedule stopped everyone's schedules. "31 February" crashed. Runs less than 15 minutes apart got through.
- In the night the clocks go back, a schedule could run twice.
- Old time zone names, which browsers in India still send, were refused.
- When the sign-in service was down, everyone was signed out.
- A rule or limit could name another workspace's agent. It had no effect there, but should not have been accepted.
- A hostile web page could keep the guard busy for hours.
- An archived agent kept its name for ever. Messages older than the newest 200 could not be read.

**Fixed: the first run**

- The database could be asked before it was ready. A Postgres already on the machine blocked the start.

## 0.1

The first version of the combined project.

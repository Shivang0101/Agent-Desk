# What changed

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

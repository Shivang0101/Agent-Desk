# What is not proved yet

Kept up to date so that nobody, including the author, claims more than was shown. When something is proved, move it to the
second list and say how it was shown.

- **AWS.** The setup passes its format, type and pretend-AWS checks, and the deploy script was tried against a stand-in. It
  has never been applied to a real account.
- **Parts of the small server.** Not shown there: going back a version, a restore, an Arm processor, and many visitors at once. These ran
  in Docker on a machine here, set up by the server's own script.
- **Whether 1 GB is enough for a crowd.** Here, all parts within 650 MB, about what Ubuntu leaves free, served 20 visitors who played at
  once and nothing was stopped. The real server has had single visitors only.
- **Razorpay.** Tested against a stand-in written from their documentation, not with real test keys. That
  includes refunds and their webhooks.
- **How good real AI models are at the work.** The tests use scripted answers. On the real server, Groq's and Gemini's models answered and
  used their tools in a few tries. How good the leads are that an agent collects is not known. Run the attack cases against a real model with
  `EVAL_LIVE=1` (see `backend/tests/test_evals.py`).
- **Web search on AWS.** It is not wired up in the AWS setup. On the small server it works.
- **The copy of backups elsewhere, and the watch.** The copy was made, locked, opened and restored here against a stand-in for Azure's
  storage. The watch ran here by hand; GitHub has not run it.
- **NVIDIA.** With a real key its models did not answer. Leave the key out, or see what `make check-ai` says.
- **The ready agents.** Their permissions are tested. How well each does its job with a real model was tried for *Scout* and *Ledger* only.
- **The lead finder with real job sites.** A whole morning ran in Docker and in a browser, against made-up pages in the shape of
  the three sources and with a stand-in that follows the skill by fixed rules. The feed reader also read real feeds from PyPI
  and npm. Not shown: that the three job sites answer this program, how well a real model chooses, and whether it spots a
  scam. Read the posts yourself. No warning means only that none was found.
- **How often a real AI falls for an email.** *Rob my agent* was played about a dozen times against real models on the public server. That says
  little: the same email can go another way the next time.
- **Whether the fake requests make people more careful.** They work as built. Nobody was tested with them.
- **The new screens on Windows.** Version 0.3 ran there. The two workers of 0.6 were tried in Docker on Linux only.
- **Slack and connected apps.** Tested against stand-ins.
- **Load.** Nothing was measured on the real server. Say no numbers until there are some.

## Shown since version 0.3

- **Web search with a real key.** On the public server, *Scout* searched through Tavily three times. It found the newest versions of Python and
  Node.js with the right links, and once read the wrong date from the page.
- **From 0.8 to 0.9, and back.** On a pretend server, with data. Everything was there each time.
- **A worker killed in the middle of a visitor's game.** The game ended after about 30 seconds, with one payment.
- **The small public server.** Since 28 December 2026 it runs on an Azure server with 1 GB. Version 0.7 was the first: made by its script from Windows, a real
  certificate, and the first version sent by GitHub over SSH. A visitor's game, a sign-in, a payment, a refund and a stop of all agents
  worked there in a browser.
- **From 0.7 to 0.8, and back.** On a pretend server, a 0.7 with data was updated, taken back and updated again. Everything was there each
  time, and the site paused for about 12 seconds.
- **A worker killed for real.** In Docker, with two workers, the one that had just paid was killed in the middle, six times in all, also
  while other chats were running and also when it was the only worker left. Each time there was one payment, and the work went on
  after about half a minute. Both workers were also killed at once during a game, and it finished.
- **From 0.5 to 0.6.** A running 0.5 with a payment waiting for its answer was updated. The payment was approved and made afterwards.
- **Windows.** Version 0.3 was set up, started and signed in to on a Windows laptop, and reached Gemini.
- **GitHub's checks.** The backend tests, the console build and both images, built for the processor that AWS uses, passed there.
- **The images and `compose.yaml`.** Both images were built and all eight services ran together on Linux, from a folder with
  spaces in its name. A chat, an approval, a payment, a checkout, a refund and a list went through.
- **Stopping any part.** The database, cache, queue, guard and sign-in were each stopped or frozen while work was going on, and
  then everything at once. Messages were answered after the part came back.
- **Updating.** A running 0.2 with data was updated, and stopped in the middle once. The data was there afterwards.
- **A small laptop.** All eight services together used about 550 MB of memory; the second worker of 0.6 adds about 90. The images take 2 to 3 GB of disk.
- **Postgres 17.** All backend tests ran on it.
- **The console in a browser.** Every page was opened in Chromium at desktop and phone width, and the awkward cases in the
  changelog were repeated on the version before and on this one.

# What is not proved yet

Kept up to date so that nobody, including the author, claims more than was shown. When something is proved, move it to the
second list and say how it was shown.

- **AWS.** The setup passes its format, type and pretend-AWS checks, and the deploy script was tried against a stand-in. It
  has never been applied to a real account.
- **The small public server.** Everything in `server/` ran in Docker on a machine here, set up by its own script for a made-up address:
  a visitor's game, a sign-in, a payment, updates, broken updates, going back, backup and restore. Not shown: a real server, a real
  certificate, SSH from GitHub, the Azure steps, `desk.bat server` on Windows, and an Arm processor.
- **Whether 1 GB is enough.** All parts together ran with 650 MB and nothing was stopped, also with six games, 400 page views and a
  backup at once. With 500 MB, parts were stopped for lack of memory. A server with 1 GB has about 650 MB left beside Ubuntu, so it should
  just fit, with 2 GB of disk as reserve. Only the real server shows it.
- **Razorpay.** Tested against a stand-in written from their documentation, not with real test keys. That
  includes refunds and their webhooks.
- **Real AI models.** Agents were tested with scripted answers; busy and broken providers were imitated. How good the leads
  are that an agent collects is not known. Run the attack cases against a real model with
  `EVAL_LIVE=1` (see `backend/tests/test_evals.py`).
- **Groq and NVIDIA.** Added from their documentation of 26 December 2026 and tested with imitated answers. Whether each model
  name and its tools work with a real key is what `make check-ai` shows.
- **The lead finder with real job sites.** A whole morning ran in Docker and in a browser, against made-up pages in the shape of
  the three sources and with a stand-in that follows the skill by fixed rules. The feed reader also read real feeds from PyPI
  and npm. Not shown: that the three job sites answer this program, how well a real model chooses, and whether it spots a
  scam. Read the posts yourself. No warning means only that none was found.
- **Rob my agent with a real AI.** It was played in a browser with a stand-in that believes most emails, so the walls behind the AI
  are shown and the AI itself is not. How often a real model falls for an email is not known, and one game says little: the same
  email can go another way the next time.
- **Whether the fake requests make people more careful.** They work as built. Nobody was tested with them.
- **The new screens on Windows.** Version 0.3 ran there. The two workers of 0.6 were tried in Docker on Linux only.
- **Slack and connected apps.** Tested against stand-ins.
- **Load.** Nothing was measured. Say no numbers until there are some.

## Shown since version 0.3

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

# What is not proved yet

Kept up to date so that nobody, including the author, claims more than was shown. When something is proved, move it to the
second list and say how it was shown.

- **AWS.** The setup passes its format, type and pretend-AWS checks, and the deploy script was tried against a stand-in. It
  has never been applied to a real account.
- **Parts of the small server.** Not shown there: going back a version, a restore, an Arm processor, and many visitors at once. These ran
  in Docker on a machine here, set up by the server's own script.
- **A crowd on the real server.** The crowd test below ran on a machine here, with the server's own setup and limits. The real server has had
  single visitors only, and its processor is another one.
- **A crowd with a real AI.** The test's AI always answers after about two seconds. A free key would stop such a crowd within minutes.
- **How good the company agents are with a real AI.** All eight did one job each on the live site, on 2 January 2027, with Gemini and Groq on free keys and a made-up shop. That shows that they work, not how
  often they are right; `desk score` measures that, and the page About shows what it found. In the first round a small model left out that delivery was free. With three at once, the free limits were reached and weaker models answered.
- **Live answers from real AI providers.** The way each kind of provider sends words is tested with answers in the shape of their documentation, not with real keys. If one refuses to
  stream, the answer comes in one piece, which is tested too.
- **How good a real AI's plans are.** The tests use scripted plans. Whether *Front Desk* chooses sensible steps, owners and days was not measured. Read the plan before you start it.
- **A job over real days.** The tests move the clock forward. No job here has really waited over a weekend.
- **GitHub for *Engineering*.** That each write asks is tested with a stand-in for GitHub's connector. A real one was not connected.
- **Documents from real companies.** The reader was tested with small files made for it, and with broken and hostile ones. It cannot read scans.
- **Documents found by their meaning.** Tested with made-up vectors, like the memories. Without a Gemini or OpenAI key, words are compared, so a question in other words than the
  document's can miss.
- **Holidays.** Leave counts Monday to Friday. Public holidays, half days and shifts are not known.
- **How well a real AI judges an answer.** The checks were tested with scripted verdicts. How often a real one calls a right answer wrong was not measured. Words that have to be in an answer
  need no AI, so use them for numbers and dates.
- **Checks of longer talks.** A check is one question. What goes wrong in the fifth message of a chat, or because of somebody's memory, cannot be checked yet.
- **The pages on a real phone.** All were seen in Chrome on a computer on 2 January 2027, also squeezed to the width of a phone. Nobody has held a phone with them yet.
- **Memories found by their meaning.** The search was tested with made-up vectors, not with Gemini's or OpenAI's. Without them, words are compared.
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
- **Gmail, Drive and Calendar.** Which tools are offered and how the sign-in is asked are tested against a stand-in. Nobody has signed in at Google with it yet.
- **Two-step sign-in with a real app.** The codes match the standard's own example. No phone app has been connected to the live site yet.
- **Slack and connected apps.** Tested against stand-ins.
- **Load on the real server.** Nothing was measured there. The numbers below are from a machine here.

## Shown since version 0.3

- **200 people for 40 minutes (0.13).** Again 650 MB, two processors and the pretend AI. Everyone asks, reads for a minute or two and asks again, in chats and 40 rooms. Every two and a half
  minutes one part of the server is killed and started again: the worker, the database, the api, the guard, the cache, the queue, the sign-in, the website and the front door. 16 kills in all.

  | Minutes | Answers | In a chat: half within | 19 of 20 within | Longest | In a room: half within | Most memory |
  |---|---|---|---|---|---|---|
  | 40 | 6,672 | 5 s | 30 s | 126 s | 5 s | 623 MB |

  With everyone at once, as in the tests before: 50 people, half within 6 s, 547 MB. 200 people with two kills, half within 39 s, 598 MB; with 0.12 that was 58 s.

  Nothing was lost, nobody saw a word of another person, and 30 payments that were approved by two presses at once went out once. Meanwhile the owner changed *Knowledge* 69 times. All 35 bad
  changes were held back by its six checks, all 34 good ones came into use, and none of the 200 people ever got an answer from a bad one. A change took 24 seconds in the middle, and three
  minutes at the most. A check that asked for a payment paid nothing.
- **What the first 40 minutes found.** They failed. The queue keeps everything in memory, so when it was killed, 28 answers came more than ten minutes late. And the cost of the day was added up in a way
  that got slower with each answer, until the database was busy with little else, the memory was full, and the api was stopped four times. Both are repaired, and the numbers above are from after that.
  The failed run is kept in `results/while-building`.
- **A crowd, with the setup of the small server.** `local/crowd` in December 2026: all parts within 650 MB, two processors, a pretend AI that
  takes two seconds, and two such questions for each answer. Everyone arrives in the same second and asks at the same time, and one person starts 30 to 100 tasks first.

  | People | Processor | Answer: half within | 19 of 20 within | Most memory |
  |---|---|---|---|---|
  | 10 | 2 | 6 s | 6 s | 555 MB |
  | 50 | 2 | 6 s | 11 s | 566 MB |
  | 200, worker and database killed in the middle | 2 | 31 s | 76 s | 591 MB |
  | 20, arriving within 30 s | 0.4 | 14 s | 23 s | 581 MB |
  | 50, arriving within a minute | 0.4 | 36 s | 44 s | 603 MB |

  The last two rows are for a B2ats v2 that used up its saved processor time: then it gets a fifth of its two processors. In every run nobody
  saw a word of another person, no question to the AI held the words of two people, no answer or task was lost, and each of 10 payments that
  were approved by two presses at once went out once.
- **A crowd that uses documents, tickets and leave (0.11).** The same setup with more work in it: a quarter asks *Front Desk*, which asks two more agents; the others ask *Knowledge*, *Support* or
  *Scout*. Some ask for leave or an answer to a customer, and every yes is pressed twice at once.

  | People | Questions to the AI | Answer: half within | 19 of 20 within | Most memory |
  |---|---|---|---|---|
  | 50 | 734 | 8 s | 20 s | 585 MB |
  | 200, worker and database killed in the middle | 2,180 | 38 s | 127 s | 596 MB |

  The worker asks the AI 24 things at a time, and with 200 people that is what they wait for. Nobody saw a word of another person: not in an own task, a reason for leave or a chat. Each payment, leave and answer
  happened once, nothing was lost, and each of the 300 answers from a document named a page that was really read.
- **A crowd with rooms and jobs (0.12).** The same setup, and more work again: rooms of five in which everyone calls *Knowledge* twice, 20 jobs with three steps for agents (one of them a payment) and one for a person,
  and every page listens for live answers.

  | People | Rooms | Questions to the AI | Answer: half within | 19 of 20 within | In a room: half within | Most memory |
  |---|---|---|---|---|---|---|
  | 50 | 10 | 954 | 8 s | 25 s | 9 s | 540 MB |
  | 200, worker and database killed in the middle | 40 | 3,080 | 58 s | 191 s | 51 s | 599 MB |

  Each room had a secret word and each person another one. Nobody saw a word of a room they were not in, and no question to the AI for a room held a person's private word. All 20 jobs ended, each of their 80 steps was begun once, and
  every payment was made once. 126 tries to open someone else's chat, room or job were refused. With 200 people the wait is for the AI: the worker asks 24 things at a time.
- **What it found.** 200 open pages filled the 650 MB, and the api and the guard were stopped for it. Nothing was lost, but people waited. Both now load the library for connected apps only when it is used, which saves 46 MB. Work also
  went to the queue one piece at a time, which kept a hundred pieces waiting for each other.
- **A job and a crash.** Tests stop the worker before a step, in the middle of it and right after the answer, and run several workers at once. Each time the step was done once and the job went on.
- **From 0.12 to 0.13, and back.** On a pretend server, with data, there and back and there again. A version of an agent that was held back was still held back afterwards, and a good one then passed. The site
  answered 14 seconds after the switch began, and no request failed. The tests of 0.12 pass on the new tables.
- **From 0.11 to 0.12, and back.** On a pretend server, with data, there and back and there again. A job that waited for a person was still waiting after the way back and forth, and ended after the last press. The site answered 16 seconds after
  the switch began. In the seconds before the switch, one request got an error, because the old version met a new column; the second try worked. From 0.12 on this is caught. The tests of 0.11 pass on the new tables.
- **What the crowd of 0.11 found.** The parts that Front Desk gives to others waited behind background work, the slowest for more than four minutes. They now count as conversation, and the slowest took 70 seconds.
- **From 0.10 to 0.11, and back.** On a pretend server, with data, there and back and there again. Nothing was lost, documents and tickets included, and the site answered 17 seconds after
  the switch began. The tests of 0.10 pass on the new tables; only the recorded tour differs, by one new field.
- **What the crowd of 0.10 found.** 200 people joining in one second filled the memory; so did a database that vanished while 200 people looked at their pages. An office
  behind one address was stopped at the door. 50 people waited 21 seconds for an answer that now takes 6. All of it is fixed in 0.10.
- **From 0.9.1 to 0.10, and back.** On a pretend server, with data, there and back and there again, with work and a payment at each stop. Nothing was
  lost, and the site answered again after 6 seconds in one try and 14 in another. The tests of 0.9.1 pass on the new tables.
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

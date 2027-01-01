# Results of the crowd tests

What `local/crowd` gave, one file for each run, as it was printed. A run adds a file with `--keep a-name` and refuses a name that is taken, so nothing
here is ever overwritten. Please do not edit them by hand.

- **How to read a name:** the version, then what was special. `0.12-200-people.json` is version 0.12 with 200 people.
- **What was tested on:** a copy with the setup of the small server (650 MB for all parts together, two processors), made-up people and a pretend AI that answers after about two
  seconds. Not the live site.
- **`0.11-numbers.json`** holds only the main numbers. The complete record of that day was not kept.
- **`while-building`** holds tries from the middle of the work: four on 0.10, and the first forty minutes with 0.13, which failed and led to two repairs. Each says what was wrong. The
  page *About* leaves them out of its table and tells what they found.
- **From 0.13 on** a file also has a recording: every second, or every five in a long run, how many people were in, how many answers there were, who waited and the memory.
- **`rounds.json`** is written by hand: what each version brought, what the crowd found, and how updating went.

`python results/collect.py` puts all of it into `console/lib/results.json`, which the page *About* shows. A backend test fails when somebody forgot that, or when a kept
result shows a leak or a loss.

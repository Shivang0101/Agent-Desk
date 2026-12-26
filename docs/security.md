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

## Addresses from outside

Agents open web pages, and people enter addresses of apps. The guard checks the address it is about to connect to, not
only the name, so a name that points inside our network is refused, also after a redirect.

## Known limits

- The worker is trusted with every workspace's work. Splitting it per workspace would close that, at a cost.
- Between the load balancer and the containers, and between the worker and the guard, traffic is plain http inside the
  private network.
- Tokens are kept in the browser tab's storage. A strict content policy makes injected scripts unlikely to run; it does
  not make them impossible.
- A person who approves without reading defeats all of this.
- Spotting money tools of connected apps by their names cannot catch everything. Choose which tools an agent may use.
- Lists and memories are private to a person, but an agent working for that person can read them and use them in its work.
- Nobody outside has reviewed this yet.

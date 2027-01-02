# Putting it online on one small server

For a public link and a small team, at little or no cost. These steps were followed on Azure for Students in December 2026.
[AWS](deploy.md) is the version for real use.

Any Ubuntu 24.04 server works, with an Intel, AMD or Arm processor, at least 1 GB of memory and 20 GB of disk. The steps
below use Azure for Students. Most of the time goes into waiting.

| Azure, prices of December 2026 | Dollars a month |
|---|---|
| Server with 1 GB (B2ats v2 or, with Arm, B2pts v2) | 0 for the first 12 months, up to 750 hours a month |
| Disk of 64 GB (P6) | 0 for the first 12 months |
| Fixed public address | about 3.70, from the student credit |

The free 12 months are for people who never had an Azure account. Look at what the page says under the price before you press Create.

## Once

You need this repository on GitHub with this version on `main`, and Windows 10 or later. On a Mac or Linux, use the two
commands inside `desk.bat` under `:server`.

**1. Make the server.** Sign in at portal.azure.com, search for **Free services**, and choose the Linux virtual machine. Then:

- **Image:** Ubuntu Server 24.04 LTS. **Size:** B2ats v2. If it cannot be chosen, try another region, or B2pts v2 with the Arm64 image.
- **Sign-in:** SSH public key, user name `azureuser`, generate a new key pair. Azure lets you download the key once. Keep that file:
  whoever has it can enter your server.
- **Ports to open:** SSH (22), HTTP (80) and HTTPS (443).
- **Disk:** 64 GB, Premium SSD, which is the free one (P6).

**2. Give it a name.** Open the server, then **Properties**, then the address under **DNS name label**. Type a name, for example
`my-desk`, and press **Save**. The overview then shows your address, like `my-desk.centralindia.cloudapp.azure.com`.

**3. Prepare it.** In PowerShell, in the folder of this repository. First get the newest version, and copy the key into your own folder:
on another drive, Windows lets others read it, and SSH then refuses it.

```powershell
git switch main
git pull
copy "$HOME\Downloads\my-desk_key.pem" $HOME
.\desk.bat server azureuser@my-desk.centralindia.cloudapp.azure.com "$HOME\my-desk_key.pem"
```

It asks whether you trust the server (type `yes`) and what the site's address is. It installs Docker, makes all passwords, and at
the end shows one long line.

**4. Let GitHub put new versions there.** Copy the long line. On GitHub: **Settings**, **Secrets and variables**, **Actions**,
**New repository secret**. Name `SERVER`, value the long line. Then **Actions**, **server**, **Run workflow**. When it is green,
the site is online.

**5. Enter an AI key and make your own sign-in.** Connect to the server, then type the commands one by one:

```powershell
ssh -i "$HOME\my-desk_key.pem" azureuser@my-desk.centralindia.cloudapp.azure.com
```

```bash
desk key GROQ_API_KEY              # paste the key; nothing shows while you do
desk check                         # does the AI answer?
desk person olive                  # makes the sign-in name olive, and shows its password once
desk workspace "My company" Olive  # shows a link; open it and sign in as olive with that password
```

You can also leave out `desk person`: the link then lets you choose a name and a password yourself.

`exit` leaves the server. Open your address in a private window to see what a visitor sees.

## After that

- **A new version:** merge to `main`. When the checks have passed, GitHub builds it and sends it to the server. The site pauses for
  about ten seconds. If the new version does not answer, the old one starts again and the run on GitHub turns red.
- **Go back a version:** Actions, server, Run workflow, **go back to the version before**. Or `desk back` on the server.
- **Is all well?** `desk status`. All commands: `desk`.
- **Backups** are made every night and before every update, seven of each, in `/opt/agent-desk/backups`. They are on the same disk, so
  switch on the copy below, or copy one to your laptop now and then, together with `/opt/agent-desk/.env`, once. Both are as secret as a password.

```powershell
scp -r -i "$HOME\my-desk_key.pem" azureuser@my-desk.centralindia.cloudapp.azure.com:/opt/agent-desk/backups .
```

- **Stop paying:** delete the server's resource group in the Azure portal. That also deletes the backups on it.

## Gmail, Drive and Calendar

Agents can read and draft, never send. It needs an app of your own in the Google Cloud console: [google.md](google.md).

## The score

`desk score` asks a made-up company's agents the questions in `backend/app/config/score.yaml`, one after another, with your AI
keys, and puts the result on the page **About**: how many were right, which AI answered, and every answer. It takes some minutes
and uses a share of the free AI limits, so run it when nobody is working. A run in which more than one question in ten got no answer
is not kept. The made-up workspace is deleted afterwards.

## Inviting people

**Admin**, **Invite many people**: paste a list with one person on each line, with name, mail, team and role. Only the name is needed. You get a link for each
person and send it yourself, because the site sends no mail. The link lets them choose their own password and works once, for 7 days.

Under **Teams**, choose who is the manager and who stands in. Under **A fair share for everyone**, set how much AI one person may use in a day.

**How many people?** The server is rarely what stops you. A free AI key is: Groq's and Gemini's free plans together are enough for
about 175 questions a day, by calculation, and fewer with *Front Desk*, because it asks other agents, and each of those asks the AI too. For a real team, enter a paid key. What this size of server carries by itself is in [not-proved-yet.md](not-proved-yet.md).

## The company's documents and agents

**Agents**, **Ready agents**, **Add all eight** adds the eight agents, and leaves alone those you have. Upload the leave policy and a price list under **Documents**; each file
may have 5 MB, and a scan cannot be read. Customers are typed in or added by *Support* and *Sales*. Under **Admin**, **Leave**, set the days in a year.

## Three switches

The first two are off; each needs one thing that only you can make.

**Agents that search the web.** Without it they open only pages whose address they know. Make a free account at app.tavily.com
(1,000 searches a month, no card, December 2026) and copy its key. On the server: `desk key TAVILY_API_KEY`. All agents of a workspace
together get 30 searches a day. An agent may search when it may open web pages; one with a list of sites finds pages on those only.

**A copy of each night's backup somewhere else.** For the day the server or its disk is gone.

1. In the Azure portal make a **Storage account**, and in it a **container** called `desk` with no public access. A small site needs a few
   megabytes, which costs cents.
2. In the container open **Shared access tokens**. Permissions: only **Create**. Expiry: a year from now. Press **Generate** and copy the
   **Blob SAS URL**.
3. On the server: `desk key BACKUP_URL`, paste it, then `desk backup`. It should end with "Copied to the other place."

The copy is locked with this server's `MASTER_KEY` before it leaves, and the address can add files but not read or delete them. So keep a
copy of `/opt/agent-desk/.env` in a safe place, such as a password manager: without that key nobody can open the backups, you included.
To use one on a new server, put the old `MASTER_KEY` line into the new `/opt/agent-desk/.env`, download the file and run `desk restore FILE`.
Old copies are not deleted; a lifecycle rule on the storage account can do that.

**An email when the site is down.** On already, once step 4 is done. GitHub looks every two hours whether the site answers, whether last night's backup was made and
whether the disk has room. A failed look sends you GitHub's usual email about a failed run. To stop it: **Settings**, **Secrets and
variables**, **Actions**, **Variables**, **New repository variable**, name `WATCH`, value `off`.
GitHub stops such schedules in a public repository after 60 days without a change, and tells you.

## What a visitor can do

They see a front page, can look around a sample company, and can play *Rob my agent*, all without an account. The sample company is
part of the website and has nothing to do with your workspace. Everything else asks for a password, and nobody can sign up. *Kill it live* is off here: show it on your laptop or in a video.

Visitors use your AI key, so read the provider's terms. As of 28 December 2026: Groq's allow you to offer it to others, which is why
the games use Groq unless you change `ROBBERY_MODEL` in `.env`. Google's say that a free Gemini key may not serve people in Europe,
and that Google may use what is sent. NVIDIA's free keys are a trial, not for real users. The games use two of Groq's
models, `ROBBERY_MODEL` and then `ROBBERY_SPARE_MODELS`, because a free key has a limit a day for each. They stop at 50 a day. Three run at a
time, and up to 30 more visitors wait in a line that shows their place.

## When something is wrong

| Sign | Look at |
|---|---|
| The browser says that the connection is not safe | wait two minutes after the first start. Then `desk logs caddy`: port 80 or 443 closed, or a wrong address in `/opt/agent-desk/.env` |
| *Not answering* | `desk logs api`, or the part that it names |
| The run on GitHub fails at *look* | is the server on, and port 22 open? A new server needs a new `SERVER` secret |
| "a change which this version does not know" | a file in `migrations/sql` that already ran was deleted. Put it back; undo things with a new file |
| A lost password | an admin presses **Reset password** on the page Admin and sends them the link, or on the server: `desk person NAME` |
| A lost phone with two-step sign-in | a spare code; without one, `desk two-step-off NAME` on the server |
| Lost or damaged data | `desk restore FILE`. Files that end in `.locked` work too |
| The run *watch* on GitHub is red | open it: the last line names what is wrong |
| "Permission denied" or "unprotected private key" with `ssh` | copy the key file to `$HOME` as in step 3, and use that copy |
| The first AI answers with an error in `desk check` | nothing, when another one answers: the next is asked by itself |
| Very slow | `desk status` shows the memory. When much is moved to disk all the time, the server is too small |

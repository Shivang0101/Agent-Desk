# Gmail, Google Drive and Google Calendar

Agents can read mail, files and the calendar, and write drafts. They cannot send mail, change or share a file, or change an event:
the program offers no such tool, whatever Google's server lists (`backend/app/guard/google.py`). One of Google's permissions,
`gmail.compose`, would also allow sending, because Google has none for drafts alone.

It uses Google's own MCP servers. **This has been tested against a stand-in, not against Google.**

## Once, for the site

Google does not let a program register itself, so you make an app of your own. It costs nothing.

1. In [console.cloud.google.com](https://console.cloud.google.com) make a project.
2. **APIs and services**, **Library**: enable *Gmail API*, *Google Drive API*, *Google Calendar API*, and the MCP servers of the
   three (`gmailmcp`, `drivemcp` and `calendarmcp.googleapis.com`).
3. **Google Auth Platform**: name the app, choose **External**, and under **Audience** add your own address as a test user.
4. **Data access**, add these scopes, each starting with `https://www.googleapis.com/auth/`: `gmail.readonly`, `gmail.compose`,
   `drive.readonly`, `drive.file`, `calendar.calendarlist.readonly`, `calendar.events.freebusy`, `calendar.events.readonly`.
5. **Clients**, **Create client**: a **Web application**, with the redirect address `https://YOUR-SITE/connectors`. If it offers
   "Use this client for an AI-powered agent", tick it. Copy the client ID and the secret.
6. On the server: `desk key GOOGLE_CLIENT_ID`, then `desk key GOOGLE_CLIENT_SECRET`. On your laptop, put both into `.env`.

Google's guide: [Configure the Google Workspace MCP servers](https://developers.google.com/workspace/guides/configure-mcp-servers).

## For each person

On the page **Connections** press **Gmail**, **Google Drive** or **Google Calendar**, and sign in at Google. Then add it to an
agent in the agent's settings. An agent that has limits also needs the tools named there, for example `mcp_gmail_*`.

Reading needs no yes. A draft or a new file asks you first. One exception: where an agent has *Let a second model check risky
actions* on (it is on for a new agent), that model may let a clearly asked-for draft through without asking. Switch it off on the
agent to be asked every time.

## What Google limits

While the app is in **Testing**, only the test users you added can sign in, Google warns that it is not verified, and **the sign-in
ends after seven days**: then press **Sign in again**. To offer it to other people without that, Google has to verify the app.

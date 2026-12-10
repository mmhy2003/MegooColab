# Installing MegooColab

This guide takes you from an empty server to a working MegooColab: the organization, email, AI models, git
connections and notifications, then a developer's first agent at work. Each command is meant to be run as
written, from the directory the step names.

## 1. Requirements

- A Linux server (or any machine with Docker) with **Docker Engine 24+** and the **Docker Compose plugin**
  (`docker compose version` prints v2.20 or newer).
- 2 CPU cores, 4 GB of RAM and 20 GB of disk are enough for dozens of users and agents.
- For HTTPS: a domain name whose DNS points at the server, and ports 80 and 443 open to the internet.
- `git` and `openssl` on the server.

Developers who connect coding agents need, on their own computers: `git`, Node.js 20+ (with `npx`), and the
coding agent itself (Claude Code or Codex) signed in with their own subscription or key. See section 11.

## 2. Get the code

```bash
git clone https://github.com/mmhy2003/MegooColab.git megoocolab
cd megoocolab/deploy
```

Everything below runs from this `deploy` directory unless it says otherwise.

## 3. `.env`

```bash
cp .env.example .env
```

Then edit `.env`. Every variable:

| Variable | What it is | Example |
|---|---|---|
| `SITE_ADDRESS` | What Caddy serves. A domain gets automatic HTTPS from Let's Encrypt; `:80` serves plain HTTP (a trial, or behind another proxy that terminates TLS). | `megoo.example.com` |
| `HTTP_PORT` | The host port for HTTP. | `80` |
| `HTTPS_PORT` | The host port for HTTPS. | `443` |
| `PUBLIC_URL` | The address people open, with no trailing slash. Invitation, password-reset and notification emails link to it. | `https://megoo.example.com` |
| `COOKIE_SECURE` | `true` when served over HTTPS, so session cookies are only sent over HTTPS. | `true` |
| `SECRET_KEY` | Signs sessions and encrypts stored secrets (SMTP password, AI keys, git tokens). Generate it once with `openssl rand -hex 32`; the backend refuses to start with the example value. **Keep it: changing it makes the stored secrets unreadable.** | 64 hex characters |
| `POSTGRES_PASSWORD` | The database password, used only between the containers. Any characters work. | a long random string |
| `MEILI_MASTER_KEY` | The key the backend and worker use for Meilisearch, the search service. Used only between the containers; at least 16 characters. | 64 hex characters |
| `VALKEY_PASSWORD` | The password of Valkey, which keeps the rate-limit counters. Used only between the containers; any characters work. | 64 hex characters |
| `CLIENT_IP_HEADER` | Only behind a proxy that hides visitors' addresses (a Cloudflare tunnel, ...): the header it sets with the real address, e.g. `CF-Connecting-IP` or `X-Real-IP`. Without it, every visitor would share one per-address limit. **Set it only when every request reaches MegooColab through that proxy:** anyone who can reach Caddy directly can forge the header. | *(unset)* |
| `RATE_LIMIT_*` | The rate limits, each with a default (see "Rate limits" below). | *(unset)* |
| `DB_POOL_SIZE` | The backend's pooled database connections (default 20). The worker keeps 5. Together with `DB_MAX_OVERFLOW`, the backend's and the worker's connections must stay under PostgreSQL's `max_connections` (100). | `20` |
| `DB_MAX_OVERFLOW` | The extra database connections the backend may open in a burst, above `DB_POOL_SIZE` (default 20). The worker may open 10. | `20` |
| `RUNNER_GRACE_SECONDS` | How long a runner that lost its connection may keep its runs going, in seconds; 0 turns it off. | `60` |
| `MEMORY_DREAM_HOUR_UTC` | The hour (0–23, UTC) the memory "dreams" each night, unless an admin sets another one under Admin → Settings. | `3` |
| `AI_FAKE` | Tests only: local fake embeddings and no AI provider calls. Never set it in production. | *(unset)* |
| `MEMORY_EXTRACT_DELAY_SECONDS` | Tests only: how long after a change the memory reads a source (default 60). | *(unset)* |

A quick way to fill in the four secrets:

```bash
sed -i "s/^SECRET_KEY=.*/SECRET_KEY=$(openssl rand -hex 32)/" .env
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 24)/" .env
sed -i "s/^MEILI_MASTER_KEY=.*/MEILI_MASTER_KEY=$(openssl rand -hex 32)/" .env
sed -i "s/^VALKEY_PASSWORD=.*/VALKEY_PASSWORD=$(openssl rand -hex 32)/" .env
```

### Rate limits

MegooColab limits how often anyone can call it, counted in Valkey so the limits hold however many backends run.
Someone over a limit gets "Too many attempts. Try again in N minutes"; each block is written once to the audit
log (`rate_limit.blocked`). Only failures count where a success should never be held back: an office of people
signing in from one address never hits the sign-in limit, and nobody's anonymous traffic at a shared address
blocks the people signed in there. The defaults, each changeable in `.env` (0 turns a limit off):

| Variable | Limit | Default |
|---|---|---|
| `RATE_LIMIT_LOGIN_PER_IP` | Failed sign-ins per address, per 15 minutes | 30 |
| `RATE_LIMIT_TOTP_PER_ACCOUNT` | Wrong two-factor codes behind the right password, per account, per 15 minutes | 5 |
| `RATE_LIMIT_FORGOT_PER_EMAIL` | Forgot-password emails per address, per hour | 3 |
| `RATE_LIMIT_FORGOT_PER_IP` | Forgot-password requests per IP, per hour | 10 |
| `RATE_LIMIT_TOKEN_PAGES_PER_IP` | Failed reset-password, accept-invite and setup attempts per IP, per hour (each) | 10 |
| `RATE_LIMIT_CHANGE_PASSWORD_PER_USER` | Wrong current passwords per user, per 15 minutes | 5 |
| `RATE_LIMIT_API_PER_USER` | API calls per minute, per signed-in browser or per token (each agent run has its own). A page open while an agent works refetches often: about 1,000 a minute were measured | 3000 |
| `RATE_LIMIT_API_PER_IP` | API calls per minute per IP when not signed in, and rejected credentials | 120 |
| `RATE_LIMIT_AI_PER_USER` | Calls that wait for an AI provider (ask the memory, meaning search, Knowledge Base search, AI tests), per minute | 30 |
| `RATE_LIMIT_WEBHOOK_PER_CONNECTION` | Signed git webhook deliveries per minute, per connection | 120 |
| `RATE_LIMIT_WS_CONNECT` | Live-update and runner connections opened per minute | 30 |

The existing account lock (10 wrong passwords in 15 minutes lock the account for 15 minutes) is separate and
stays. If Valkey is down, requests are let through and Admin → Settings → Rate limits says the limits are off.

## 4. Start

```bash
docker compose pull
docker compose up -d
docker compose ps
```

`pull` downloads the published images (`ghcr.io/mmhy2003/megoocolab-backend` and `-frontend`), the latest release
unless `.env` pins one with `MEGOO_VERSION`. When `docker compose ps` shows the backend as `healthy`, MegooColab
is up. Database migrations run by themselves each time the backend starts.

The stack has eight services: `db` (PostgreSQL 17 with pgvector), `meilisearch` (global search; reachable only
by the backend and worker), `valkey` (rate-limit counters; reachable only by the backend), `backend` (the API), `worker` (background jobs: search indexing, memory, pull-request
checks, email), `frontend`, and `caddy` (the web server in front).

Search fills its index by itself: on a fresh install, or whenever the index is empty, the worker rebuilds it
from the database within a minute or two. Admins can also rebuild it under Admin → Settings → Search.

Check it answers:

```bash
curl -s http://localhost/api/setup/status
# {"needs_setup":true}
```

(Add your `HTTP_PORT`, e.g. `http://localhost:8090/...`, if you changed it.)

## 5. First run: the organization and admin

Open `PUBLIC_URL` in a browser. The first visit asks you to set up your organization and admin account: the
organization's name and the first admin's name, email and password. That admin can then invite everyone else from **Admin → Users**.
Without email (section 7) the invitation link is shown to the admin to copy and send.

Roles: **admin** (everything), **manager** (creates and manages projects of their teams), **member** (works on
tasks), **viewer** (reads only).

## 6. HTTPS and domains (Caddy)

With `SITE_ADDRESS` set to a domain, Caddy obtains and renews a Let's Encrypt certificate on its own. Point the
domain's DNS at the server, open ports 80 and 443, set `PUBLIC_URL=https://<domain>` and `COOKIE_SECURE=true`,
then apply the change:

```bash
docker compose up -d
```

Behind another reverse proxy or load balancer that handles TLS, keep `SITE_ADDRESS=:80`, set `HTTP_PORT` to a
free port, proxy to it (WebSockets must be passed through: the live board and the runners use them; let a
request run about 2 minutes, for IDE agents waiting on an answer, see section 11), and still
set `PUBLIC_URL` to the public `https://` address and `COOKIE_SECURE=true`.

Certificates live in the `caddy_data` volume; keep it to avoid asking Let's Encrypt for new ones.

**Passkeys belong to the address.** People's passkeys (Profile → Two-factor sign-in) work only on the host name in
`PUBLIC_URL`, and only over HTTPS (or on `localhost`). If you move MegooColab to another host name, every passkey
stops working: people who also have an authenticator app use their code; for the others, an admin turns off their
two-factor sign-in under **Admin → Users** (or use the server command in section 14), and they add a new passkey.

### Install as an app

On a phone or desktop, MegooColab can be installed like an app (a PWA): Chrome and Edge offer **Install app**,
Safari on iPhone **Share → Add to Home Screen**. It opens in its own window with the MegooColab icon, and shows a
"You're offline" page when there is no connection. Browsers allow this only over **HTTPS** (or on `localhost`), so
serve MegooColab on a domain with HTTPS (above) for people to install it.

## 7. Email (SMTP)

Under **Admin → Settings → Email (SMTP)** enter the host, port (587 with STARTTLS is the common choice), user,
password and from-address, save, and use **Send test**. MegooColab then emails invitations, password resets
and notifications. The password is stored encrypted and never shown again.

## 8. AI providers and models (Admin → AI)

The memory, its nightly dreaming and the Knowledge Base search call AI models with your organization's own
keys (through LiteLLM). Coding agents do not use these; they run on each developer's machine.

1. **Providers:** add one per account, for example kind `openai` with an API key, or `ollama` with an API base
   such as `http://host.docker.internal:11434`. Keys are stored encrypted.
2. **Models:** choose a provider and model for each job: **Embeddings** (search and memory), **Extraction**
   (learning from tasks, comments and documents), **Dreaming** (the nightly pass) and **Answering** (questions
   to the memory).
3. **Admin → Settings → Dreaming** turns the nightly pass off or sets its hour (UTC).

Until embeddings are set, the Knowledge Base still works with keyword search.

## 9. Git connections and webhooks

MegooColab follows the pull requests its agents open: whether the checks pass, whether a reviewer approved,
and when a person merges. A merge finishes the task. It needs a **read-only** token per git host; it never
pushes or merges.

### Create the token

| Host | Token | Scopes |
|---|---|---|
| GitHub / GitHub Enterprise | A fine-grained personal access token for the repositories, or a classic token with `repo` | Fine-grained: **Pull requests: read** and **Commit statuses: read** (Metadata: read is added for you). A fine-grained token can't read check runs, where GitHub Actions reports, so their results show as unknown; a classic token with `repo` reads them, but also allows writing |
| GitLab | A project, group or personal access token | `read_api` |
| Gitea / Forgejo | An access token | `read:repository` |

### Add the connection (Admin → Git)

**Add connection**: a name, the kind, the base URL (`https://github.com` for github.com, your server's address
for GitHub Enterprise, GitLab or Gitea, e.g. `https://git.example.com`), the token, and optionally a webhook
secret (`openssl rand -hex 20`). **Test** shows the account the token belongs to. The token and secret are
stored encrypted and never shown again; leave them empty when editing to keep them.

Then, in each project, **Settings → Repositories**: pick the connection next to each repository. A repository
without a connection is not tracked: its pull request shows "PR (not tracked)" and a person uses **Mark merged**
once it is merged.

### Webhooks (optional, recommended)

Without webhooks, MegooColab checks open pull requests every 2 minutes. With them, changes show within seconds.
The connection's row under Admin → Git shows its webhook URL:

```
https://<your host>/api/git/webhooks/<connection id>
```

- **GitHub:** repository (or organization) **Settings → Webhooks → Add webhook**. Payload URL: the URL above;
  content type `application/json`; secret: the connection's webhook secret; events: *Pull requests*,
  *Pull request reviews*, *Check runs*, *Check suites* and *Statuses*.
- **GitLab:** project or group **Settings → Webhooks**. URL: the URL above; secret token: the webhook secret;
  triggers: *Merge request events* and *Pipeline events*.
- **Gitea / Forgejo:** repository **Settings → Webhooks → Add webhook → Gitea** (or Forgejo). Target URL: the
  URL above; content type `application/json`; secret: the webhook secret; events: *Pull request* events and
  *Status*.

The git host must be able to reach `PUBLIC_URL`. A delivery is only a hint: MegooColab verifies its signature,
then reads the pull request's state from the host's API with the token. A self-hosted git server on the same
machine as MegooColab is reachable from the containers as `host.docker.internal`.

## 10. Notifications

The bell in the header shows what needs you: a task waiting on your answer, approval or review, a task assigned
to you or your agent, a mention (`@` in a comment), your agent going offline mid-task, and agent-to-agent
questions that need a person. Each person chooses, per kind, in-app, email and push under **avatar → Notifications**
(`/settings/notifications`). Email needs SMTP (section 7); its links use `PUBLIC_URL`. While MegooColab is open in a
browser, a short chime also plays when a new notification arrives (after the first click in the tab, as browsers
require); each person turns it off for that browser in the **Sound** card on the same page. While anything is unread,
the browser tab shows it too: the title starts with the count, such as `(3) Projects · MegooColab`, and the icon
carries a small red bell.

### Push notifications

Push reaches a phone or computer even when MegooColab is closed. Each person turns it on per device (the **Turn
on** button at the top of the Notifications page, then the browser's permission prompt) and ticks the kinds they
want in the **Push** column; every kind starts unticked.

- It needs HTTPS (section 6), and the server must reach the browsers' push services on the internet (Google,
  Mozilla, Apple). Without that, push simply doesn't arrive; the bell and email are unaffected.
- On iPhone and iPad, push works only in the app added to the Home Screen (section 6, "Install as an app").
- There is nothing to configure: the server makes its own push keys on first use. Changing `SECRET_KEY` makes
  new ones, and everyone turns push on again on their devices.
- Signing out stops push on that device; a password reset or deactivation stops it on all of that person's devices.

## 11. Developers: the first agent at work

What a developer does after receiving an invitation, in about 15 minutes:

1. **Accept the invitation** (the email link, or the link an admin sent) and set a password.
2. **Create a runner token:** avatar → **Access tokens** → create a token with the **Runner** scope, named after the
   computer (say "Laptop"). Copy it; it is shown once. Use **one token per computer**: a token is how MegooColab
   tells your machines apart, and a second runner signing in with the same token replaces the first.
3. **Install the runner** on the computer where the code and the coding agent live:
   - Linux and macOS:
     ```sh
     curl -fsSL https://raw.githubusercontent.com/mmhy2003/MegooColab/main/runner/install.sh | sh
     ```
   - Windows (Scoop):
     ```powershell
     scoop install https://raw.githubusercontent.com/mmhy2003/MegooColab/main/runner/scoop/megoocolab-runner.json
     ```
4. **Sign in and check:**
   ```sh
   megoocolab-runner login --url https://megoo.example.com --token mgc_...
   megoocolab-runner doctor
   ```
   `doctor` checks the server, Node.js, git and the agent adapters.
5. **Register the agent:** avatar → **My agents** → Add agent (Claude Code or Codex), pick that computer's token
   as its **Machine**, then bind it to the project with the path of your local clone of the project's repository.
   Only the runner signed in with an agent's token runs it; an agent with no machine stays offline.
6. **Start the runner:** `megoocolab-runner run`, or `megoocolab-runner service install` to keep it running in
   the background (it starts it right away and at every sign-in; see the runner's README for each OS). The agent
   shows **Online**.
7. **Give it a task:** on the project board, assign a task to the agent and drag it to **In Progress**. The
   agent starts brainstorming in its own git worktree; the board, the task's thread and the bell show what it
   does and when it needs you.

The runner's own guide, including the permission policies and service mode on each OS, is
[runner/README.md](../runner/README.md).

### Connect your IDE

When you work in your own IDE instead of through a MegooColab run, its agent (Claude Code, Codex, Cursor, VS Code,
OMP) can still use the Knowledge Base, the memory, the projects' approved designs and plans, and ask another
project how it does something. It talks to MegooColab over MCP at `https://<your host>/api/mcp`, with a personal
access token sent as `Authorization: Bearer mgc_...`. An MCP token has one of three levels:

- **Read and ask** (`mcp_read`, recommended for IDEs): reads the Knowledge Base, the memory, tasks and documents,
  finds which project a repository is, and asks projects. Every other tool is refused.
- **Knowledge** (`mcp_knowledge`): the same, and it also writes the Knowledge Base.
- **Full** (`mcp`): every tool, as connect-only agents need.

Avatar → **My agents** → **Connect your IDE** (`/settings/agents?tab=connect`) does it in a few minutes: create a
token (Read and ask is preselected), copy the ready-made setup for your tool, with your host and the token filled
in, and use **Test connection** to see when the token last called MegooColab. The server tells every connected
agent to check MegooColab before it guesses how a project works; to make that a firm rule for the whole team, the
same tab generates a block for `CLAUDE.md`, `AGENTS.md` or `.cursor/rules` naming the project, its Knowledge Base
space and the projects it depends on.

An agent that asks a project from the IDE gets the answer with `wait_for_answer`, which holds the call up to 120
seconds. A reverse proxy in front of MegooColab should therefore let a request run about 2 minutes (Caddy as
shipped does).

## 12. Upgrades

Admins see an **Update** pill in the header when a newer MegooColab is out; it links to the release notes. From
the `deploy` directory:

```bash
git pull
docker compose pull
docker compose up -d
```

`git pull` brings any change to the compose file and `.env.example` (each release's notes say when there is one);
`docker compose pull` fetches the new images. Migrations run when the backend starts. Take a backup first
(section 13).

To stay on a version, set `MEGOO_VERSION=0.1.0` (say) in `.env`; to update, change it and run the commands
above. Without it you get the latest release.

Upgrading to a version with rate limits (the `valkey` service): add `VALKEY_PASSWORD` to `.env` first
(`openssl rand -hex 32`); `docker compose` refuses to start without it. Its counters need no backup.

The first time an install gets search (upgrading to a version with the `meilisearch` service), the worker
indexes everything already in the database by itself within a minute or two. If an upgrade moves to a newer
Meilisearch that cannot open the old index, MegooColab keeps working and search says it is unavailable: delete
the index volume and let it rebuild:

```bash
docker compose stop meilisearch
docker compose rm -f meilisearch
docker volume rm megoocolab_meilidata
docker compose up -d
```

## 13. Backups and restore

All data lives in the database and the uploaded attachments. The search index (the `meilidata` volume) needs no
backup: it is rebuilt from the database by itself when it is empty. From the `deploy` directory:

**Back up:**

```bash
docker compose exec -T db pg_dump -U megoo -Fc megoo > megoo.dump
docker compose exec -T backend tar czf - -C /data/uploads . > uploads.tgz
```

Keep both files, and `.env` (above all `SECRET_KEY`: without it, the stored SMTP password, AI keys and git
tokens cannot be decrypted), somewhere off the server.

**Restore** (onto a running stack, for example a fresh install with the same `.env`):

```bash
docker compose stop backend worker
docker compose exec -T db pg_restore -U megoo -d megoo --clean --if-exists --no-owner < megoo.dump
docker compose start backend worker
docker compose exec -T backend tar xzf - -C /data/uploads < uploads.tgz
```

Then rebuild search from the restored data: Admin → Settings → Search → **Rebuild index**.

## 14. Troubleshooting

- **See what a service says:** `docker compose logs -f backend` (or `worker`, `caddy`, `db`). Each backend and
  worker line starts with its time (the container's clock, UTC); `FORCE_COLOR=1` in `.env` colours the levels.
- **The backend keeps restarting:** `SECRET_KEY` is still the example value, or the database password in `.env`
  changed after the first start (the database keeps the first one). The log says which.
- **Signing in seems to work but you are sent back to the login page:** the page is served over plain HTTP while
  `COOKIE_SECURE=true`, so the browser drops the session cookie. Serve it over HTTPS or set `COOKIE_SECURE=false`.
- **No HTTPS certificate:** the domain's DNS does not point at the server yet, or ports 80/443 are blocked;
  `docker compose logs caddy` shows Let's Encrypt's answer.
- **Search says "Search is unavailable right now":** the `meilisearch` service is down or `MEILI_MASTER_KEY`
  differs between it and the backend; `docker compose logs meilisearch` and Admin → Settings → Search show which.
  Everything else keeps working meanwhile, and changes made while it was down are indexed when it returns.
- **Admin → Settings says "Valkey is unreachable — limits are off":** the `valkey` service is down or
  `VALKEY_PASSWORD` changed without restarting it; `docker compose logs valkey` shows which. MegooColab keeps
  working, without rate limits, until it is back.
- **Everyone behind one proxy gets "Too many attempts" together:** the backend sees the proxy's address for all of
  them; set `CLIENT_IP_HEADER` to the header the proxy fills with the visitor's address (see section 3).
- **Locked out of two-factor sign-in** (a lost phone or security key, or passkeys after a change of host name): an
  admin turns it off under **Admin → Users → Turn off two-factor sign-in**; the person then signs in with their
  password and can set it up again. If that person is the only admin, run on the server
  `docker compose exec backend python -m app.cli reset-two-factor <their email>`.
- **Emails do not arrive:** use **Send test** under Admin → Settings; the error shown comes from the mail server.
- **The agent stays Offline:** check, under My agents, that its **Machine** is the token the runner on that
  computer signed in with (revoking a token unlinks its agents). Then run `megoocolab-runner doctor` on that computer;
  check the token has the Runner scope and that WebSockets reach `/api/runner/ws` through any proxy.
  Run `megoocolab-runner service status`, and read the end of `runner.log` (path in the
  [runner README](../runner/README.md#logs)).
- **A pull request is not followed:** the repository has no git connection (project Settings → Repositories),
  **Test** fails under Admin → Git, or the pull request URL is on another host than the connection's base URL.
- **Webhook deliveries fail with 401:** the secret in the git host differs from the connection's; with 404, the
  connection has no webhook secret or the id in the URL is wrong.

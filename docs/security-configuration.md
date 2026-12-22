# Security configuration

Every setting below is an environment variable on the computer that runs Test Buddy (or a line in the `.env`
file Test Buddy reads at start-up, see [`.env.example`](../.env.example)). Variables already set in the environment
win over `.env`. Restart Test Buddy after a change. In `.env`, put comments on lines of their own: text after a value, also
after a `#`, becomes part of the value.

Test Buddy is safe by default **on your own computer**. Sharing it with a team (hosted mode) needs the settings in
[Hosted deployment](#hosted-deployment). Nothing here turns a protection off: the settings either name what you
trust (hosts, proxies, origins) or say which mode you run in.

- [Settings at a glance](#settings-at-a-glance)
- [Each setting](#each-setting)
- [Local development](#local-development)
- [Hosted deployment](#hosted-deployment)
- [Fixed rules (not configurable)](#fixed-rules-not-configurable)

## Settings at a glance

| Variable | Default | Needed |
|---|---|---|
| `TB_DEPLOYMENT` | `local` | hosted: yes (`hosted`) |
| `TB_ALLOWED_HOSTS` | empty | hosted: for any private test server |
| `TB_ALLOW_PRIVATE_NETWORK` | private network allowed (local mode) | no |
| `TB_TRUSTED_PROXIES` | empty: forwarded headers ignored | hosted behind HTTPS: yes |
| `TB_TRUSTED_ORIGINS` | empty: only the address the browser used | only if a proxy changes the address |
| `TB_LOAD_TEST_HOSTS` | empty | only to load-test a server without a test name |
| `TB_APPROVE_API_CHANGES` | not set: API changes need a person | no (unattended test servers only) |
| `TB_APPROVE_RISKY` | not set: risky steps are not run | no (exported tests, test environments only) |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | your computer's proxy settings | only where a company proxy is required |
| `TB_PLAN_VARIABLES` | empty: plans can read no variable | only if plans read passwords with `env:NAME` |
| `TB_PERFECTO_TOKEN` (or `PERFECTO_TOKEN`) | empty | only for Perfecto |
| `TB_DATABASE_URL` or `TB_DATABASE_URL_FILE` | empty: SQLite in the data folder | only for PostgreSQL (set one, not both) |
| `TB_POSTGRESQL_ALLOW_EXISTING_SQLITE` | not set: PostgreSQL is refused if a SQLite database exists | only for PostgreSQL |
| `TB_ENV_FILE` | `.env` in the folder Test Buddy starts from | no |

Secrets that integrations read (never put them in a plan, a chat, a ticket or a screenshot): `TB_PERFECTO_TOKEN`,
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `TB_JIRA_TOKEN`, `TB_SLACK_WEBHOOK`, `TB_TEAMS_WEBHOOK`,
`TB_DATABASE_URL` (it may hold a password), and the passwords your plans read with `env:NAME`.

A test plan can read only the variables you list in [`TB_PLAN_VARIABLES`](#tb_plan_variables), and never Test Buddy's own
secrets above. **Upgrading:** plans with `env:NAME` fail until their names are listed there.

## Each setting

### `TB_DEPLOYMENT`
- **Purpose:** where test traffic may go (API requests, redirects, every browser request).
- **Accepted values:** `local` or `hosted`, any case. **Any other value counts as `hosted`** (the stricter one).
- **Default:** `local`.
- **Required:** set `hosted` whenever more than one person uses the Test Buddy, or it runs on a server.
- **Security implications:**
  - `local`: this computer (localhost) and the private network (10.x, 172.16-31.x, 192.168.x, fc00::/7) are
    allowed, because testing a local or internal test server is normal.
  - `hosted`: only public internet addresses, plus `TB_ALLOWED_HOSTS`. This computer (the server itself) and the
    private network are refused, so a test cannot be used to reach the server's own services or your internal
    network. A Selenium Grid is refused (its browsers run elsewhere and cannot be checked), and the computer's proxy
    setting is not used for browsers.
  - Both modes: cloud metadata addresses are always refused (see [Fixed rules](#fixed-rules-not-configurable)).
- **Local:** leave it unset. **Hosted:** `TB_DEPLOYMENT=hosted`.
- **Common mistakes:** leaving it unset on a shared server (then the whole private network is reachable from any
  plan); a typo such as `host` (harmless: it is treated as `hosted`).

### `TB_ALLOWED_HOSTS`
- **Purpose:** destinations allowed even though the mode would refuse them, e.g. a private staging server in hosted
  mode.
- **Accepted values:** comma-separated entries, each one of
  - `api.staging.example.com`: that exact name
  - `*.internal.example.com`: any name ending in `.internal.example.com` (not `internal.example.com` itself)
  - `10.20.0.0/16`: any address in that network (IPv4 or IPv6)
  - `10.20.30.40`: that address
- **Default:** empty.
- **Required:** no. In hosted mode, for every private test server.
- **Security implications:** a listed name is allowed wherever it points (to any private address too), so list
  exact test servers whose names you control, not whole company domains or large networks. Each connection still
  goes to the address the name was checked against (no rebinding to a different one). **Cloud metadata addresses
  stay refused even when listed, and even when a listed name points to one.**
- **Local:** usually empty (the private network is already allowed). **Hosted:** only your test servers, e.g.
  `TB_ALLOWED_HOSTS=api.staging.example.com,10.20.30.40`.
- **Common mistakes:** listing `10.0.0.0/8`, `0.0.0.0/0` or `*.example.com` "to make it work" (this opens the
  private network or every company host to every plan); listing `localhost` or `127.0.0.1` on a shared server
  (this opens the server's own services, including Test Buddy itself).

### `TB_ALLOW_PRIVATE_NETWORK`
- **Purpose:** in **local mode only**, refuse the private network while keeping this computer allowed.
- **Accepted values:** `0`, `no`, `false`, `off` (or any value other than the ones below) refuse the private
  network; empty, `1`, `yes`, `true`, `on` allow it.
- **Default:** allowed (local mode).
- **Required:** no.
- **Security implications:** **ignored in hosted mode**: there the private network is always refused, and only
  `TB_ALLOWED_HOSTS` opens a private address. It cannot open anything in hosted mode.
- **Local:** unset, or `0` if this computer should not reach your company network during tests. **Hosted:** do
  not set it; use `TB_ALLOWED_HOSTS`.
- **Common mistakes:** setting `yes` on a hosted server and expecting private servers to work (they do not; list
  them in `TB_ALLOWED_HOSTS`).

### `TB_TRUSTED_PROXIES`
- **Purpose:** the reverse proxies (that handle HTTPS) whose `X-Forwarded-For` and `X-Forwarded-Proto` headers
  Test Buddy believes.
- **Accepted values:** comma-separated IP addresses or networks, e.g. `127.0.0.1` or `127.0.0.1,::1`.
- **Default:** empty: forwarded headers are ignored from everyone.
- **Required:** yes, when Test Buddy runs behind a reverse proxy.
- **Security implications:** only connections **from** a listed address may say "the real client is X" and "the
  browser used https". With it, and only then:
  - the session cookie is marked `Secure` and HSTS is sent (they need to know the browser used https);
  - login limits count each real person, not the proxy;
  - the first-account rule (see below) sees the real client.

  Without it behind a proxy, everyone appears to come from the proxy: login limits are shared by all users, the
  cookie is not `Secure`, no HSTS is sent, and, **if the proxy runs on the same computer, anyone who reaches the
  proxy counts as "this computer"** and could create the first admin account before you do.
- **Local:** leave it empty (no proxy). **Hosted:** the proxy's address as Test Buddy sees it; Test Buddy only
  listens on 127.0.0.1, so the proxy runs on the same computer: `TB_TRUSTED_PROXIES=127.0.0.1`.
- **Common mistakes:** `*` (this trusts every client: anyone can then fake their address and https, which undoes
  the protection; never use it); listing the public address of users or a whole network; setting it when there is
  no proxy (then any program on that address could fake the headers).

### `TB_TRUSTED_ORIGINS`
- **Purpose:** extra page addresses allowed to send changes to the API, when a proxy changes the address the
  browser used (the `Host`).
- **Accepted values:** comma-separated origins: scheme, host and port, no path, e.g.
  `https://testbuddy.example.com` or `https://testbuddy.example.com:8443`.
- **Default:** empty: only the address the browser itself used is accepted.
- **Required:** only if the proxy rewrites `Host` (most proxies can pass it on unchanged: prefer that).
- **Security implications:** a listed origin's pages are trusted not to attack Test Buddy (cross-site request
  forgery). The `X-TestBuddy` header, `SameSite=Strict` cookie and `Sec-Fetch-Site` checks still apply.
- **Local:** empty. **Hosted:** empty when the proxy keeps `Host`; otherwise the public address people open.
- **Common mistakes:** listing `http://` when people use `https://` (origins must match exactly); listing other
  websites.

### `TB_LOAD_TEST_HOSTS`
- **Purpose:** servers you run that may receive load tests although their names do not look like test servers.
- **Accepted values:** comma-separated exact host names.
- **Default:** empty: load tests only go to this computer, `.localhost` / `.test` / `.local` names, and names with
  a test label (staging, dev, test, qa, uat, sandbox, preview, demo).
- **Required:** no.
- **Security implications:** a load test sends many requests; listing a host you do not run can harm it. Load
  tests also follow `TB_DEPLOYMENT` and `TB_ALLOWED_HOSTS`.
- **Common mistakes:** listing a production or third-party site.

### `TB_APPROVE_API_CHANGES`
- **Purpose:** unattended runs (CI, the MCP server, exported Python API tests) may send API requests that can change
  data (POST, PUT, PATCH) without a person approving each one.
- **Accepted values:** `yes` (any case). Anything else: not approved. The command line uses
  `run --approve-api-changes` instead.
- **Default:** not set.
- **Security implications:** DELETE and steps whose words say pay, transfer, delete, order... stay blocked. Use it
  only against test servers.
- **Local / hosted:** do not set it on a shared Test Buddy; people approve in the page.

### `TB_APPROVE_RISKY`
- **Purpose:** exported tests (Python, Java, Cucumber, Maestro) run steps marked RISKY only with this set.
- **Accepted values:** `yes`. **Default:** not set: risky steps stop the exported test.
- **Security implications:** these steps pay, delete, transfer or order. Set it only in a test environment, in the
  environment where the exported tests run (not in Test Buddy's `.env`).

### `TB_PLAN_VARIABLES`
- **Purpose:** the environment variables test plans may read with `env:NAME` or `{{env:NAME}}` (also from `.env`, test
  data, imported plans, the recorders, the AI explorer, the command line and the MCP server).
- **Accepted values:** comma-separated exact names, e.g. `TB_WEB_PASSWORD,API_TOKEN`. Upper and lower case count; there
  are no patterns such as `*`.
- **Default:** empty: plans can read none. **Required:** only if your plans use `env:NAME`.
- **Security implications:**
  - Whoever may write and run plans can send a listed value to any server Test Buddy may reach. List only passwords and
    tokens of **test accounts**.
  - Test Buddy's own settings, and names of database, PostgreSQL (`PG...`), AI provider, Jira, Slack, Teams, Perfecto,
    CI, cloud and proxy settings, are refused even if listed, in upper or lower case. A secret of yours under another name
    is protected by not listing it.
  - A plan that names a variable it may not read stops before anything is opened or sent. The message is the same
    whether or not the variable exists.
  - It can only be set where Test Buddy starts, not in a plan or on the page.
  - Listed values are shown as `•••` in the text of results, reports, saved pages, live progress and bug reports.
    **Not hidden:** screenshots (a password shown on the screen is in the picture), and values the tested app
    changes, for example into base64.
  - The AI explorer sends screenshots to AI providers that can read images, so a listed password shown as readable
    text on the screen can reach the AI provider in them; do not show real or sensitive passwords while exploring.
  - Exported tests read variables on the computer that runs them, so this setting does not apply there.
- **Common mistakes:** listing the password but not setting its value; adding a name without restarting Test Buddy.

### `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`
- **Purpose:** the company proxy this computer must use (also read from the Windows and macOS proxy settings).
- **Behaviour:**
  - Browsers, local mode: Test Buddy checks each site name, then forwards through the company proxy (this
    computer's own addresses never go to it).
  - Browsers, hosted mode: never used; Test Buddy connects itself so every address can be checked.
  - API requests: used in both modes when set.
- **Security implications:** a proxy looks names up itself, so through it only the site **name** (and addresses
  written as numbers) can be checked, not where the name points. Cloud metadata addresses are refused either way.
- **Local:** set only if your company requires a proxy. **Hosted:** do not set a proxy on the server.

### `TB_PERFECTO_TOKEN` (or `PERFECTO_TOKEN`)
- **Purpose:** the Perfecto security token. Deliberately not a setting in the page: it is only read from the
  environment of the computer that runs Test Buddy.
- **Default:** empty. **Required:** only for Perfecto, together with `TB_CLOUD=perfecto` and `TB_PERFECTO_CLOUD`.
- **Security implications:** anyone with the token can use your company's Perfecto devices. Each person uses their
  own token; never commit it, paste it in a chat or put it in a plan.

### `TB_DATABASE_URL`, `TB_DATABASE_URL_FILE`
- **Purpose:** use a PostgreSQL database instead of SQLite. Everything about it: [postgresql.md](postgresql.md).
- **Accepted values:** `TB_DATABASE_URL`: an address, `postgresql://USER:PASSWORD@HOST:5432/DATABASE`.
  `TB_DATABASE_URL_FILE`: the path of a text file whose first non-empty line is that address (at most 4096 bytes).
- **Default:** both empty: SQLite. **Required:** only for PostgreSQL, and only one: with both set, Test Buddy does not
  start.
- **Security implications:** the address may hold a password; Test Buddy's messages never show it. The file also
  keeps it out of the environment. Test plans can read neither setting. Keep the file outside the repository, readable
  only by the user that runs Test Buddy. For a PostgreSQL server on another
  computer, use `sslmode=verify-full`.
- **Common mistakes:** expecting the SQLite data in PostgreSQL (it is not copied); setting it in Docker or a Windows
  install (they are SQLite-only, and Test Buddy then does not start).

### `TB_POSTGRESQL_ALLOW_EXISTING_SQLITE`
- **Purpose:** start on PostgreSQL although the data folder already has a SQLite database (`testbuddy.db`).
- **Accepted values:** `true` (any case). Anything else, also `1` or `yes`: not allowed.
- **Default:** not set: Test Buddy and its commands refuse to start, so nobody finds an empty Test Buddy by surprise.
- **Behaviour:** the SQLite data is not copied, changed or deleted, only not used. No effect without a PostgreSQL address.

### `TB_ENV_FILE`
- **Purpose:** a different `.env` file than the one in the folder Test Buddy starts from. Set it in the
  environment, not in a `.env` file.
- **Security implications:** that file holds keys: keep it outside the repository and readable only by you.

## Local development

Nothing is needed. The defaults fit one person on their own computer:

```dotenv
# TB_DEPLOYMENT is unset: local mode
# Local HTTP: open http://127.0.0.1:8765 (Test Buddy only listens on this computer)
# Browser automation: Playwright and Selenium are set up to go through Test Buddy's checking proxy
#   (tested: Selenium Chrome, Playwright Chromium and WebKit; see Fixed rules)
# localhost and the private network (your local and internal test servers) are allowed
# Emulators and phones: Appium on this computer, e.g. http://127.0.0.1:4723 in Devices & settings
```

Optional, stricter:

```dotenv
# keep tests on this computer and the internet only
TB_ALLOW_PRIVATE_NETWORK=0
```

Behind a company proxy (only if your company requires one):

```dotenv
HTTPS_PROXY=http://proxy.example.com:8080
NO_PROXY=localhost,127.0.0.1
```

## Docker

[docker.md](docker.md) runs Test Buddy in one container. What changes there:

- **No `.env` file is used.** The image never holds one. Docker Compose would read a `.env` in the repository folder
  for its own settings, so docker.md starts it with `--env-file` and an empty file of your own. Settings and
  secrets are given explicitly, in a Compose file kept outside the repository (docker.md, "Secrets and settings").
- **Secrets in the container are visible** to anyone who can use Docker on that computer (`docker inspect`), as
  for any environment variable in Docker.
- **Chromium's sandbox is off**, as in a normal install (Playwright's default). A web page that exploits Chromium
  could reach Test Buddy's data and environment variables inside the container (docker.md, "Security").
- **The first admin** is made inside the container with `--create-admin`. The setup page refuses visitors that
  arrive through Docker's network.
- **The port** is published on `127.0.0.1` only. Before publishing it anywhere else, follow
  [Hosted deployment](#hosted-deployment): `TB_DEPLOYMENT=hosted`, HTTPS through a reverse proxy, and
  `TB_TRUSTED_PROXIES` naming that proxy as the container sees it.
- **In local mode, "this computer"** is the container: `127.0.0.1` is the container itself, and Docker's networks
  count as the private network.
- **The database is SQLite only.** The image does not hold the PostgreSQL packages: with `TB_DATABASE_URL` or
  `TB_DATABASE_URL_FILE` set, Test Buddy does not start.

## Hosted deployment

For a Test Buddy shared by a team. Test Buddy listens only on `127.0.0.1` and has no HTTPS of its own: put a reverse
proxy that handles HTTPS (for example nginx or Caddy) on the same computer, in front of it.

```dotenv
# strict destinations: public internet only, plus the list below
TB_DEPLOYMENT=hosted
# your private test servers only, exact names
TB_ALLOWED_HOSTS=api.staging.example.com
# the reverse proxy on this computer, and nothing else
TB_TRUSTED_PROXIES=127.0.0.1
# only if the proxy changes the Host header:
# TB_TRUSTED_ORIGINS=https://testbuddy.example.com
```

Checklist:

1. **Create the first admin account before the proxy is reachable**, on the server itself (or with
   `TB_TRUSTED_PROXIES` set as above, so remote visitors are not "this computer").
2. **HTTPS:** the proxy listens on 443 with a valid certificate, redirects http to https, and passes on `Host`,
   `X-Forwarded-For` and `X-Forwarded-Proto`, e.g. for nginx:
   ```nginx
   location / {
       proxy_pass http://127.0.0.1:8765;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-For $remote_addr;
       proxy_set_header X-Forwarded-Proto $scheme;
   }
   ```
   Use `$remote_addr` (what the proxy saw), not `$proxy_add_x_forwarded_for`: a value the client sent must not be
   passed on.
3. **Secure session:** with the two settings above, the session cookie is `HttpOnly`, `SameSite=Strict` and
   `Secure`, and HSTS is sent. Check it once: in the browser's developer tools the `tb_session` cookie shows
   Secure, and the response headers include `Strict-Transport-Security`.
4. **Browsers:** use the browsers on the server (leave the Grid address empty): every browser request then goes
   through the checking proxy. A Selenium Grid is refused in hosted mode. Prefer Chrome (Selenium) or Chromium /
   WebKit (Playwright): those are the browsers the security tests cover (see Fixed rules).
5. **No proxy and no secrets in the server's environment** beyond what the team needs: no `HTTPS_PROXY`, no
   `TB_APPROVE_API_CHANGES`, no `TB_APPROVE_RISKY`.
6. **App files:** copy apps into `web/data/apps/shared/` or `web/data/apps/<project id>/`; nothing else on the
   server can be installed.
7. Keep `web/data/` (database, reports, apps) private and backed up. With PostgreSQL the database is not in it: back up both
   ([postgresql.md](postgresql.md#back-up-and-restore)).
8. **Python 3.12** for the server's `.venv` (recommended; 3.11 is the minimum, and `install.py` refuses anything older:
   see [requirements/README.md](../requirements/README.md)).

## Fixed rules (not configurable)

These hold in every mode and no setting changes them:

- Cloud metadata services are always refused: 169.254.169.254, 169.254.170.2, 169.254.169.253, 100.100.100.200,
  fd00:ec2::254, fd00:ec2::253, and names such as `metadata.google.internal`, `metadata.azure.com`,
  `instance-data`. They hand out the server's credentials. Listing them in `TB_ALLOWED_HOSTS` has no effect.
- Only `http://` and `https://` addresses; no user name or password inside an address.
- Every redirect is checked again (at most 5); passwords, tokens and cookies are not sent on to another site.
- Every browser Test Buddy starts is set up to send every request (pages, redirects, images, scripts, background
  calls) through Test Buddy's checking proxy; a name is looked up once and only checked addresses are connected
  to. **Tested** with real browsers: Selenium with Chrome, Playwright Chromium and Playwright WebKit.
  **Set up but not tested yet:** Selenium with Edge or Firefox, and Playwright Firefox. Prefer a tested browser
  on a shared Test Buddy.
- Logins: 5 wrong passwords lock an account for 15 minutes; 20 attempts per client in 15 minutes. Sessions end after
  12 hours without use and after 7 days at most.
- Every page has protective headers (content security policy, no framing, no MIME sniffing, no referrer).
- App files only from the app folders; run files only from their run folder.
- The first admin account can only be created from the computer that runs Test Buddy.
- Test Buddy's CI and `web\setup.ps1` install Python packages only from hashed lockfiles (`requirements/`): every
  file's hash is checked, only wheels are used, and CI fails on a missing, outdated or hand-edited lockfile. See
  [requirements/README.md](../requirements/README.md).
- Test Buddy needs **Python 3.11 or newer**; run a hosted one on **Python 3.12**. Python 3.9 and 3.10 are not supported:
  Python itself no longer gets security fixes there, and fixed releases of packages such as Pillow need Python 3.11+.

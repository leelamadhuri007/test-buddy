# Test Buddy in Docker

One container with the web app, the engine and Playwright's Chromium, built from the same hashed lockfile as the
Windows install. It keeps everything in a Docker volume and never touches the `web/data` folder of a normal
install.

**The normal install (`web\setup.ps1`) is unchanged and is still the way to test Android apps on your own
computer.** Use Docker for website and API tests, and as the first step towards hosting Test Buddy.

- [What you need](#what-you-need)
- [Start it](#start-it)
- [The first admin](#the-first-admin)
- [Secrets and settings](#secrets-and-settings)
- [Data and backups](#data-and-backups)
- [What works in the container](#what-works-in-the-container)
- [Security](#security)
- [Updating the base images](#updating-the-base-images)

## What you need

- **Docker** with Compose v2: Docker Engine on Linux, or Docker Desktop on Windows or a Mac. On Windows, Docker
  Desktop needs WSL 2 and hardware virtualisation.
- About **2 GB of memory** for the container (Chromium included) and about **1.5 GB of disk** for the image.

## Start it

First make the two files described in [Secrets and settings](#secrets-and-settings). With no secrets yet, make
only the empty file and leave out the secrets file's `-f`. Then, from the repository folder:

```sh
docker compose --env-file C:\Users\you\testbuddy-empty.env -f compose.yaml -f C:\Users\you\testbuddy-secrets.yaml up --build --detach
```

**In the rest of this guide, `docker compose` means the start of that command** (`docker compose --env-file ...
-f compose.yaml -f ...`), so that Compose never reads a `.env` file in the repository folder.

Open http://127.0.0.1:8765. The first start builds the image (several minutes). Stop it with `docker compose down`:
the data stays in the volume. `docker compose logs` shows what it printed.

The port is published on **this computer only** (`127.0.0.1:8765`). Making it reachable from other computers means
hosting it: read [Hosted deployment](security-configuration.md#hosted-deployment) first (HTTPS through a reverse
proxy, `TB_DEPLOYMENT=hosted`, `TB_TRUSTED_PROXIES`).

**Run one container only.** Test Buddy keeps its data in one SQLite file and runs tests inside its own process, so
two containers on the same volume would damage the data.

**SQLite only.** The image does not hold the packages for PostgreSQL. Do not set `TB_DATABASE_URL` or
`TB_DATABASE_URL_FILE` for the container: Test Buddy then does not start. PostgreSQL works only in a normal install on
Linux or macOS ([postgresql.md](postgresql.md)).

## The first admin

The page's "create the first account" only works on the computer that runs Test Buddy. A container's visitors arrive
through Docker's network, so the page refuses them, and the page stays that way on purpose. Make the first admin
inside the container instead. It asks for the password twice and uses the same rules as the page:

```sh
docker compose exec testbuddy python -m testbuddy_web --create-admin YOURNAME --data-dir /data
```

It only works while there are no accounts. Then log in on the page and add the other people there (Admin, People).
A forgotten password:

```sh
docker compose exec testbuddy python -m testbuddy_web --reset-password YOURNAME --data-dir /data
```

## Secrets and settings

`compose.yaml` contains **no secrets and nothing that could pull one in**: no `env_file`, no `${...}`, and no
variable without a value. A `.env` file is kept out of the image (`.dockerignore`).

**The `.env` file of a normal install.** On every `docker compose` command, Docker Compose itself reads a file named
`.env` in the folder of `compose.yaml` (the repository folder, where a normal install may keep its `.env`). It uses
it to fill `${...}` and for its own `COMPOSE_...` settings, such as the project name. None of it reaches the
container through `compose.yaml`, but Compose still reads it. To stop that, always give Compose an **empty** file of
your own instead, with `--env-file` (Compose then does not read `.env`; the Docker check in CI proves this with the
Compose version it runs).

**Secrets and settings** (the names are in [security-configuration.md](security-configuration.md)) go into a second
Compose file of your own. Docker Compose puts the values listed under `environment:` into the container as its
environment variables when it creates the container. Both files:

- are kept **outside the repository**, for example in `C:\Users\you\`, readable only by you. A file saved inside
  the repository could be sent to Docker when the image is built. `.dockerignore` also leaves out names such as
  `*secret*` and `*.env.yaml`, but do not rely on that;
- hold the values themselves, **never `${...}`** (Compose would fill it from elsewhere).

Make the empty file once, for example `C:\Users\you\testbuddy-empty.env` (an empty text file), and the secrets file,
for example `C:\Users\you\testbuddy-secrets.yaml`:

```yaml
services:
  testbuddy:
    environment:
      ANTHROPIC_API_KEY: "your key"
      TB_ALLOWED_HOSTS: api.staging.example.com
      SHOP_TEST_PASSWORD: "password of a test account"
      TB_PLAN_VARIABLES: SHOP_TEST_PASSWORD
```

`TB_PLAN_VARIABLES` lists the variables your test plans may read; leave out the last two lines if they need none.

Then use **every** `docker compose` command with both files, from the repository folder (up, down, logs, exec,
restart: the same start each time):

```sh
docker compose --env-file C:\Users\you\testbuddy-empty.env -f compose.yaml -f C:\Users\you\testbuddy-secrets.yaml up --build --detach
```

The command line holds only file names, never a secret, so the secret is not in your command history. Restart with
the same command after changing a value. Settings made on the page (Devices & settings) are kept in the database,
in the volume.

**Where a secret can still be seen.** This is how environment variables work in Docker, for any app:

- Docker keeps a container's environment variables with the container, in plain text. Anyone who can use Docker on
  this computer can read them with `docker inspect`, `docker compose ... exec testbuddy env` or
  `docker compose ... config` (which prints the merged files, values included: do not paste its output anywhere).
- The secrets file is plain text on disk, protected by your file permissions only.
- The image itself holds no secret: values are given when the container is created, not when the image is built.
  The Docker check in CI proves it with a fake secret.

Docker's own "secrets" (mounted as files) or a secrets manager would keep values out of `docker inspect`; Test
Buddy reads its secrets from environment variables, so that needs a later change.

## Stopping

`docker compose stop` (or `down`) asks Test Buddy to end as one Ctrl+C does in a normal install: running tests are asked
to stop, and they close their browsers and save their results. The difference is the time limit: after 75 seconds
(`stop_grace_period` in `compose.yaml`) **Docker ends the container by force**. Runs that had not ended by then are
shown as an error after the next start, never as *Stopped*. A normal install has no such limit.

With `docker stop` or `docker run` without Compose the limit is Docker's own 10 seconds: use `docker stop --time 75`.

## Data and backups

Everything Test Buddy keeps (the database, run reports and screenshots, app files) is in the Docker volume
`testbuddy_testbuddy-data`, mounted at `/data` in the container.

- **Back up:** stop it, then copy the volume into a file in the current folder:
  ```sh
  docker compose stop
  docker run --rm -v testbuddy_testbuddy-data:/data:ro -v "${PWD}:/backup" python:3.12-slim-bookworm tar czf /backup/testbuddy-data.tgz -C /data .
  docker compose start
  ```
  Keep the file private: it holds your accounts, plans and test results.
- **Restore** into an empty volume the same way, with `tar xzf` and the volume mounted without `:ro`.
- **Delete everything:** `docker compose down --volumes` removes the volume and all its data, for good.

App files for app tests go into the volume's `apps/shared/` or `apps/<project id>/` folders (`docker compose cp`),
as in a normal install.

## What works in the container

| | In Docker | Notes |
|---|---|---|
| Website tests (Playwright, Chromium) | ✅ | Through Test Buddy's checking proxy, as in a normal install |
| API tests | ✅ | |
| Accessibility and speed checks for websites | ✅ | |
| The demo shop | ✅ | `http://127.0.0.1:8765/demo-shop/`, served by the container itself |
| Playwright Firefox and WebKit, Selenium | ❌ | Not in the image (it holds Chromium only) |
| Android or iPhone app tests | ⚠️ | Only with Appium running outside the container: on Docker Desktop, set Devices & settings to `http://host.docker.internal:4723`. Or use a device cloud |
| Devices list, recorder and explorer with phones on your computer | ❌ | The container cannot see phones and emulators connected to your computer (adb) |

**Devices & settings** therefore shows *Websites* and *APIs* as **Ready**, and *Android apps* and *iPhone apps* as
**Needs setup**: that is normal in a container. With Appium outside the container or a device cloud, they show
**Can't check from here**.

Inside the container, `127.0.0.1` and `localhost` mean **the container**, not your computer. A test server on your
computer is `host.docker.internal` on Docker Desktop.

## Security

- **No secrets in the image.** `.dockerignore` lets in only `requirements/`, `engine/`, `web/backend/` and
  `web/frontend/`, and keeps `.env` files, `live.properties`, keys, files named like `*secret*` or `*credential*`,
  and `web/data` out even inside them. The Docker check in CI plants fake secrets in those places and fails if any
  reaches the image or the container, and checks every file of the app is still in the image.
- **Secrets in the container:** visible to anyone who can use Docker on the computer (see
  [Secrets and settings](#secrets-and-settings)).
- **Not root.** The app runs as user `testbuddy` (uid 10001). The container's files are read-only (`read_only`), all
  Linux capabilities are dropped, and nothing can gain privileges (`no-new-privileges`). Only `/data` (the volume)
  and `/tmp` (in memory) can be written.
- **This computer only.** The port is published on `127.0.0.1`. Inside the container the app listens on every
  address of the container (`--host 0.0.0.0`), which is needed for Docker to reach it. Outside a container it still
  listens on `127.0.0.1` only.
- **First admin:** made only inside the container (above). The page refuses visitors from elsewhere.
- **Login limits:** behind Docker, every visitor arrives from the same Docker address, so the limit per address
  (20 tries in 15 minutes) is shared by everyone. The limits per account are unchanged. A hosted Test Buddy sets
  `TB_TRUSTED_PROXIES` for its reverse proxy, so the real addresses are counted.
- **Chromium's sandbox is off, as in a normal install.** Playwright starts Chromium without Chromium's own sandbox
  unless asked otherwise (Playwright's `chromium_sandbox` option defaults to off), and Test Buddy does not ask, on
  any system. A web page that a test opens and that exploits a flaw in Chromium could then act as Test Buddy itself:
  - **inside the container**, it can read and change everything Test Buddy can: the database in `/data` (accounts,
    plans, results, settings), run reports and screenshots, app files, and Test Buddy's environment variables,
    which include any secrets given to the container;
  - **outside the container**, it is held back by the container: a non-root user, read-only files, no Linux
    capabilities, no new privileges, the port on this computer only. Docker is not a complete wall either: a flaw
    in Linux itself could still let it out.

  So only test websites you trust, and give the container only the secrets it needs. (Not in the image: the
  Selenium driver, which turns the sandbox off on Linux after a failed start.) Turning Chromium's own sandbox on is
  an open security decision for a later stage.
- **Pinned and checked:** the base images are pinned by digest; the Python packages come from the hashed lockfile
  (`requirements/install.py web`); the page's packages come from `package-lock.json` (`npm ci`). Playwright's
  Chromium download is not hash-checked (as in a normal install and in CI).

## Updating the base images

`Dockerfile` names `node:22-bookworm-slim` and `python:3.12-slim-bookworm` by their digest (`@sha256:...`), so a
build always uses the same base. To update, for example for security fixes:

1. Take the new digest from Docker Hub (the tag's page), and compare it with `docker buildx imagetools inspect
   python:3.12-slim-bookworm` (a second source).
2. Replace the digest in `Dockerfile` (the Python one appears twice), and let the Docker check in CI build and test
   it.

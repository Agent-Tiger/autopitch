# Security model

## Who can run what

**Current deployment: no cloud worker.** Only the owner can start runs. The visitor and cloud-worker rows below apply only if a cloud worker is deployed and `NEXT_PUBLIC_CLOUD_WORKER=1` is set.

| Actor | Can | Cannot |
|---|---|---|
| Anonymous visitor | Read published ideas and their outcome history | Start runs, see private ideas or any run |
| Signed-in user | Start free screens; start AI runs with their own API key; read their own runs and ideas; publish or unpublish their own ideas; cancel their own runs | Use the owner's Claude subscription; read other users' runs or private ideas; change anything else |
| Owner (`profiles.is_owner = true`) | Everything above, plus queue jobs for the local worker on their own computer | |
| Local worker | Claim jobs whose creator is an owner (enforced in `claim_job()` in SQL) | Receive anyone else's job |
| Cloud worker | Claim cloud jobs; decrypt that job's API key | Read keys after the job ends (they are deleted) |

The owner flag is set by hand in the database (`update profiles set is_owner = true where id = '...'`). Nothing in the app can set it.

## Visitor API keys

1. The key is checked against Anthropic's models endpoint, then encrypted on the web server with AES-256-GCM (`RUN_SECRET_KEY`, held only by the web server and the cloud worker).
2. The ciphertext is stored in `run_secrets`, which has row-level security on and no policies: only the service role can read it.
3. The cloud worker decrypts it in memory and passes it only to that job's engine process, together with a hard spend cap (`AUTOPITCH_HARD_BUDGET_USD`) that stops model calls when reached.
4. The row is deleted when the job ends, whatever the outcome. Unclaimed keys expire after two days.
5. The key never reaches model-written code (see below) and is never logged.

## Model-written code (`run_python`)

Research agents can run Python they write, with web text in their context, so prompt injection is assumed possible. Layers:

1. a separate interpreter in isolated mode with an **empty environment** (no API keys, tokens or provider keys);
2. a Python audit hook, installed before the code runs and not removable from Python: no sockets, subprocesses, `os.system`/`exec`/`spawn`, `ctypes`; writes only inside the working directory; reads only inside the workspace, the source cache and the Python install;
3. CPU, memory and file-size limits on Linux;
4. in the cloud, a container whose code is read-only and which holds no secrets on disk.

This is defence in depth, not a formal sandbox. Do not run the cloud worker on a machine that holds other secrets.

## Fetching

- Every fetch goes through one HTTP layer with an SSRF guard: only `http(s)`, only hosts that resolve to public addresses (loopback, private, link-local and cloud-metadata addresses are refused), checked again on every redirect.
- Hosts behind login walls or anti-bot challenges are blocked (`config.BLOCKED_HOSTS`). No credentials are ever used.
- Requests identify themselves with `AUTOPITCH_CONTACT`; a short, explicit list of market-data hosts gets a browser User-Agent (`config.BROWSER_UA_HOSTS`). `robots.txt` checking is off by default (`RESPECT_ROBOTS`); turn it on for a public deployment if you prefer.

## Secrets in this repository

None. `.env*` files are ignored; `.env.example` files hold placeholders. Rotate any key that was ever pasted into a chat or a commit.

<!-- The Setup prompt beside "Publish to my own Cloudflare (free)" in the dashboard's Settings. Paste it into Claude
Code, Codex or another coding agent on the Mac that runs the pipeline. -->
I want my Snoaper Model Wars Pipeline to publish my results on my own free Cloudflare account: a results page at a
workers.dev address, with no website of my own. Please set it up step by step, check that it works, and tell me
what's left for me to do.

{{common}}

## How it works

`mwp/cloudflare.py` does the whole setup, in four steps under Settings > Where results go > Publish to my own
Cloudflare (free). You can press them in the panel, or drive them through the dashboard's API:

- `curl -s {{dashboard}}/api/publish` shows each step's state (`node`, `signin`, `site`, `live`) and the step that's
  running (`job`). Add `?fresh=1` to ask Cloudflare again.
- This starts a step, one at a time: `signin`, `setup` or `test`. Then read `/api/publish` every few seconds until
  `job.running` is false, and check `job.error`.

  ```bash
  curl -s -X POST {{dashboard}}/api/publish/step -H 'X-MWP-Dashboard: 1' -H 'Content-Type: application/json' -d '{"step": "signin"}'
  ```

- Every step writes to `data/logs/cloudflare-setup.log`.

What the setup makes on my account:

- an R2 bucket and a D1 database, both called `model-wars-results`;
- the Worker in `site-worker/`, deployed as `model-wars-results` in standalone mode on my workers.dev address. It
  serves the upload API, a catalog (the rounds from the Settings > Prompts from catalog, with only my results), a
  results page at `/`, and each build at `/<run id>/`. Its rooms, where people play a build together, are Durable
  Objects (`docs/UPLOAD.md` says what they cost);
- an upload token, which goes into my Keychain. The Worker gets only its fingerprint.

Its Worker settings are written to `site-worker/wrangler.standalone.local.toml`, which Git ignores.

## What to do

1. **Choose it.** Post `{"publish": "cloudflare"}` to the settings API.
2. **Node.** Cloudflare's tool needs Node 20 or newer (`node --version`). If it's missing or too old, ask me before
   installing anything. The LTS version is at https://nodejs.org/en/download. Then check again with `?fresh=1`.
3. **Sign in.** Start `signin`. It opens Cloudflare's sign-in page in my browser. Tell me to approve it there (I can
   make a free account on that page), and wait. If I have more than one account, ask me which one, then post
   `{"id": "<its id>"}` to `{{dashboard}}/api/publish/account` with the same two headers.
4. **Set up.** Start `setup`. The first time, Cloudflare's tool downloads itself (about 280 MB). If it stops with
   either of these, it's mine to do in the Cloudflare dashboard (https://dash.cloudflare.com/). Tell me which, wait,
   then start `setup` again; whatever already exists is reused.
   - **Turn on R2.** The free plan is enough, but Cloudflare asks for a payment method.
   - **Pick my workers.dev address.** Opening Workers & Pages once does it.
5. **Test and turn on.** Start `test`. It checks my site answers with the token, then turns uploading on.
6. **Check it yourself.** `<my address>` is `cloudflare_url` in the settings.
   - `./mw upload status` says it's set up, to my workers.dev address.
   - `curl -sI <my address>/model-wars/catalog.json` gives 200 and an `x-model-wars-runs` header.
   - `curl -s -o /dev/null -w '%{http_code}' <my address>/api/model-wars/runs` gives 401: no token, refused.
   - The results page at `<my address>/` loads.
7. **Send what's waiting.** `./mw upload now` sends the finished runs waiting in `data/outbox/`. The worker also does
   this by itself after each run. Each run is read back and checked before its local copy is deleted.
   `./mw upload stored` lists what my site holds. Show me my results page with them on it.

## If something goes wrong

- Read `job.error` and `data/logs/cloudflare-setup.log`. Every step can be started again safely.
- `python3 tests/cloudflare_test.py` tests these steps against stand-ins, touching no Cloudflare account.
- Don't edit the Worker's code to get past an error. Tell me what failed, and what you'd change.

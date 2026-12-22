<!-- The Setup prompt beside "Publish to my own website" in the dashboard's Settings. Paste it into Claude Code, Codex
or another coding agent on the Mac that runs the pipeline. -->
I want my Snoaper Model Wars Pipeline to publish my results on my own website, the way snoaper.uk does. Finished runs
upload to a Cloudflare Worker on my domain, and my site's Model Wars page shows them with the rest. Please set it up
end to end, check it, and tell me what's left for me to do.

My website: <its address, and where its code is on this Mac or its Git repository>

{{common}}

## What has to be true first

Check each of these before you change anything, and tell me what you found.

- **My domain is on Cloudflare**, as a zone on my Cloudflare account, because the Worker attaches to routes on it.
  If it isn't, stop and tell me. Then the simpler choice is **Publish to my own Cloudflare (free)** in Settings: it
  needs no website, and my site can link to its results page.
- **My site serves a Model Wars catalog** at `/model-wars/catalog.json`, and has a page that shows it. The Worker
  adds my results to that catalog.
  - Its format is checked by `validateCatalog` in `site-worker/worker.js`, the same rules as snoaper.uk's page.
    `tests/site-catalog-sample.json` is a full example.
  - A run is listed only under a round whose prompt is exactly the one the run was given. The pipeline runs the round
    prompts from the catalog in Settings > Prompts from (`prompts_from`, snoaper.uk's by default) and copies them into
    `prompts/site/`. So my catalog's rounds need those same prompts, or my runs are stored but never listed. Either
    give my catalog the rounds I want to run, copied from the `prompts_from` catalog, or point `prompts_from` at my
    own catalog once it has rounds.
  - If my site has no catalog or page yet, read its code, propose how to add them in my site's own style, and ask me
    before you build them. The page reads the catalog and shows each round's results: model, effort, harness,
    machine, time, tokens, cost, age (from `completedAt`), the picture (`thumbnail`) and the play link (`url`).
- **Where my site's own files are served from.** This is `PAGES_ORIGIN`. The Worker fetches my site's own catalog
  from there, then adds my results. It must be an address the Worker's routes don't cover, or the Worker would ask
  itself. On Cloudflare Pages that's the project's `*.pages.dev` address.

## What to do

1. **Make my Worker settings.** Copy `site-worker/wrangler.toml` to `site-worker/wrangler.local.toml`, which Git
   ignores, and fill in every value marked "yours" there. Leave the template blank.
   - `routes`: my domain for `/api/model-wars/runs`, `/api/model-wars/runs/*` and `/model-wars/catalog.json`. Add
     the catalog route for `www.` too if my site uses it.
   - `SITE_ORIGIN`, `PAGES_ORIGIN` and `PLAY_ORIGIN`.
   - `database_id` (step 2) and `UPLOAD_TOKEN_SHA256` (step 4).

   Builds play on the Worker's own workers.dev address (`PLAY_ORIGIN`), never on my domain, so code a model wrote
   can't read my site's cookies or logins. Keep it that way.
2. **Make the storage.** In `site-worker/`, run the three commands below. Cloudflare's tool, wrangler, needs Node 20
   or newer. If it isn't signed in, `npx wrangler login` opens Cloudflare's page in my browser for me to approve. If
   Cloudflare asks to turn on R2 (it wants a payment method even on the free plan), that's mine to do: tell me.

   ```bash
   npx wrangler r2 bucket create model-wars-runs
   ```

   ```bash
   npx wrangler d1 create model-wars-runs
   ```

   ```bash
   npx wrangler d1 execute model-wars-runs --remote --file schema.sql
   ```

   The second command prints the database's id: it goes in `database_id`.
3. **Point the pipeline at my site.** Post this to the settings API, with my own addresses. Leave uploading off for
   now.

   ```json
   {"publish": "site", "upload_endpoint": "https://<my domain>/api/model-wars/runs", "upload_catalog": "https://<my domain>/model-wars/catalog.json", "site_page": "<my Model Wars page>"}
   ```

4. **Make the upload token.** This comes after step 3, because the token is kept for its upload address. In
   Settings > Upload token, press **Make a token**, or run `./mw upload set-token`. It goes into the Keychain and is
   never shown. Copy its fingerprint (`upload_token_sha256` in `data/settings.json`, also shown in Settings) into
   `UPLOAD_TOKEN_SHA256`.
5. **Deploy.** From `site-worker/`, run `npx wrangler deploy -c wrangler.local.toml`. If wrangler asks for a
   workers.dev name, ask me what I want. If the workers.dev address it prints differs from `PLAY_ORIGIN`, fix
   `PLAY_ORIGIN` and deploy again. If this Worker was deployed before it had rooms, read "Turning rooms on" in
   `docs/UPLOAD.md` first, and ask me: that deploy can't be rolled back.
6. **Check before turning it on.**
   - `curl -s -o /dev/null -w '%{http_code}' https://<my domain>/api/model-wars/runs` gives 401: refused without the
     token. 503 means `UPLOAD_TOKEN_SHA256` isn't set.
   - `curl -sI https://<my domain>/model-wars/catalog.json` gives 200 with `x-model-wars-runs: static` or
     `merged N`. With no results listed, its body is exactly my site's own catalog.
   - My Model Wars page still loads and looks as it did.
7. **Turn it on.** Post `{"upload_on": true}`. Then `./mw upload now` sends what's waiting in `data/outbox/`; the
   worker also does this by itself after each run. Each run is read back and checked, and its card must show in my
   live catalog, before the local copy is deleted. `./mw upload stored` lists what my site holds.
8. **Show me.** Check a result shows on my Model Wars page, with its picture and age.

## Keep in mind

- After any change to `site-worker/worker.js` or `mwp/upload.py`, run
  `/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/worker_test.mjs` and
  `python3 tests/upload_test.py`.
- Before any later redeploy, check `UPLOAD_TOKEN_SHA256` still matches the fingerprint in Settings, or uploads stop.
- `./mw upload unlist <run id>` takes a result off my site. Its files stay stored.

# Uploading to snoaper.uk

With publishing enabled the pipeline uploads checked, complete benchmark runs automatically, with no AI involved.
A run goes live as soon as it's stored and checked. [Intelligence wrapper trials](USAGE.md#trying-the-intelligence-wrapper)
stay on the Mac. The uploader refuses them even if a trial folder is copied into the outbox.

The site end is a Cloudflare Worker, `model-wars-runs`. Its source is in [site-worker/](../site-worker/). It sits beside the site and doesn't change the site's own code, repo or files.

| Piece | What it is |
|---|---|
| Worker `model-wars-runs` | the upload API, the catalog merge and the build host. Source: [site-worker/worker.js](../site-worker/worker.js) |
| R2 bucket `model-wars-runs` | every run's files, under `runs/{run_id}/` (`run.json`, `files/…`, `build/…`) |
| D1 database `model-wars-runs` | one row per run: whether it's listed, under which round, and its card. Schema: [site-worker/schema.sql](../site-worker/schema.sql) |
| `snoaper.uk/api/model-wars/runs*` | the upload API (two routes) |
| `snoaper.uk/model-wars/catalog.json`, and the same on `www` | the site's catalog with pipeline cards added (two routes) |
| `model-wars-runs.snoaper.workers.dev/{run_id}/` | each run's build, playable |
| `…/{run_id}/_rooms/{code}` on the same address | a room, where people play that build together: one Durable Object each, made as needed ([below](#rooms-playing-a-build-together)) |

## Why builds are on workers.dev

Model-made code runs on its own site, `model-wars-runs.snoaper.workers.dev`, not on snoaper.uk. There it can't read snoaper.uk's cookies or storage, so it can't see a visitor's Model Wars login or vote as them. Games can still use their own storage, which a sandboxed page on snoaper.uk couldn't.

## Rooms: playing a build together

Since 22 December 2026 a build can be played by up to eight people at once. All it needs is [site-worker/starters/rooms.js](../site-worker/starters/rooms.js), one script in the build's folder. [ROOMS.md](../site-worker/starters/ROOMS.md) is the guide a model gets with it.

The script opens a WebSocket beside the page it's on, at `…/{run_id}/_rooms/{code}`. The Worker hands it to the room `{run_id}:{code}`, a Durable Object ([room.js](../site-worker/room.js)) that keeps to the rules in [rooms-core.js](../site-worker/rooms-core.js). A room is only memory: nothing said or done in it is stored, and it's gone when the last player leaves.

| The Worker answers | When |
|---|---|
| `101`, and the player is in | a WebSocket for a run that's stored, from a build on this address |
| `426` | it isn't a WebSocket |
| `403` | it's from another site's page |
| `404` | there's no such run |
| `503` | this Worker has no rooms |

Whenever a page can't get into a room, its game is played alone.

### Turning rooms on

**Set up from Settings:** press **Set up** again, then **Test and turn on**, since Set up leaves uploading off until it's tested. What's stored is kept.

**With your own settings file:** a `wrangler.local.toml` made before 22 December 2026 needs these lines at its end. Then deploy as usual.

```toml
[[durable_objects.bindings]]
name = "ROOMS"
class_name = "Room"

[[migrations]]
tag = "rooms-1"
new_sqlite_classes = ["Room"]
```

**The first deploy with these lines can't be rolled back.** It makes the rooms' class, which Cloudflare calls a migration, and a Worker [can't be rolled back](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/) to any version from before one. Whatever goes wrong afterwards is put right by a new deploy:

- **Rooms off:** take out the `[[durable_objects.bindings]]` lines, keep `[[migrations]]`, and deploy. Builds still play, each player alone. Put the lines back to have rooms again.
- **Rooms gone for good:** take out the `[[durable_objects.bindings]]` lines, and `export { Room } from "./room.js";` in `index.js`. Keep the first migration, add this one after it, and deploy:

  ```toml
  [[migrations]]
  tag = "rooms-2"
  deleted_classes = ["Room"]
  ```

### What rooms cost

Cloudflare counts two things ([its prices](https://developers.cloudflare.com/durable-objects/platform/pricing/), read on 22 December 2026):

| | Free plan | Paid plan |
|---|---|---|
| Requests: one for each connection, and one for every 20 messages players send. What a room sends them is free | 100,000 a day | 1 million a month, then $0.15 a million |
| Time: 461 GB-s for each hour a room has anyone in it, however many they are | 13,000 GB-s a day: 28 hours of rooms | 400,000 GB-s a month: 868 hours of rooms, then $12.50 a million GB-s |

Eight players who move all the time send 158 messages a second (12 KB) and are sent 1,100 (97 KB, or 22 KB compressed). That was measured on 22 December 2026 with `rooms.js` and the Worker in local mode. It makes about 28,000 requests an hour, so:

| | Free plan | Paid plan, once its allowance is used up |
|---|---|---|
| Eight players moving all the time | 3½ hours a day | about 1 cent an hour |
| Two | 14 hours a day | about 0.7 cents an hour |
| Somebody alone, whose page sends only every two seconds | 28 hours a day | about 0.6 cents an hour |

When the free plan's day is used up, rooms stop until 00:00 UTC. Uploads, the catalog and the builds carry on, and games are played alone. A forgotten tab doesn't keep a room open for good: a page nobody is looking at is let go after a minute (ten if nobody else in the room is looking either), one that has stopped answering after five, and any page after two hours, until somebody touches it again. On the paid plan, Cloudflare can [warn you or stop](https://developers.cloudflare.com/durable-objects/platform/spend-management/) at an amount you set.

## The catalog

Every request for `/model-wars/catalog.json` goes through the Worker:

1. It fetches the site's own catalog from `snoaper-uk.pages.dev`.
2. It adds every listed pipeline card to its round, after the site's own results. Each card says when its run finished (`completedAt`), and the page shows its age from that; cards listed before that field existed get the time they were listed.
3. It checks the whole result with the same rules the page's `readCatalog` uses.

If anything fails, visitors get the site's catalog unchanged. The response header `x-model-wars-runs` says which they got: `static` or `merged N`.

The catalog routes are set to fail open, so if the Worker is ever over its daily limit, requests go straight to the site. With no cards listed, the catalog is byte-for-byte the site's own; that was checked on 19 December 2026.

## When a run is listed

A run is listed under a round only when its **task** is exactly that round's task, with the same sha256.

- A round's task is its prompt without the boundary paragraph ("This is an independent Model Wars run…"). The site's prompts carry that paragraph today; once it's taken off them, the task is the whole prompt, so runs match before and after.
- Every run is sent its task, then the pipeline's hidden instructions: the boundary paragraph, the workspace, and how to deliver (a self-contained index.html, ready to put online). Every model gets the same instructions; nobody needs to see them.
- `run.json` keeps the task (`prompt.task`, `prompt.task_sha256`) and the hash of everything sent (`prompt.sha256`).
- `mw prompts sync` copies every round's prompt into `prompts/site/<round>.md`. The daily run syncs them too.
- A run of any other task is still stored and playable, but not listed. The reason goes in the ledger.
- The Worker checks this as well and refuses any other card. Runs from before 19 December, which were sent a round's whole prompt, still match on the whole prompt.
- Since 19 December a build is played from index.html, or else its only HTML page at the top (job #1 named its game void.html).

The card is made from `run.json` by [mwp/listing.py](../mwp/listing.py):

| Card field | From |
|---|---|
| `id` | `mwp-` + the run id |
| `model` | the model's name, tidied (`qwen4:35b-a3b` → `Qwen4 35B-A3B`); override in `data/model-names.json` |
| `effort` | `effort.requested` (`xhigh` → `Extra High`) |
| `title` | the build's `<title>` |
| `kind` | the round's section (games → Game, …) |
| `url` | the build's play address on workers.dev |
| `seconds`, `tokens`, `costMicros` | `timing.elapsed_seconds`, `tokens.total`, `cost.api_equivalent_usd` × 1,000,000; `estimatedCost: true` |
| `buildMachine`, `harness` | `MAC-01`, `Codex → Ollama` or `Codex → exo` |
| `notes` | engine, weights, context, token breakdown and price basis |

| `thumbnail` | the build's screenshot (below) |

**Screenshots** (since 19 December). Once the build has been read back, `mwp/screenshot.py` photographs it at its
play address with `app/snap.swift`. The page loads in a WebKit view nobody sees, with no stored cookies and sound
muted. It's told it can be seen, so it goes on drawing when other windows cover it. The tool waits 4 seconds. If the page is still one flat colour (a game waiting for a key), it presses Space
and Enter, clicks the middle, and tries once more. The 960 × 540 JPEG is stored next to the build as
`_mwp-screenshot.jpg`, read back from the play address, and becomes the card's `thumbnail`. The build itself isn't
changed. A missing picture never stops a listing: the card goes up without one, the receipt says why, and
`mw upload screenshots` adds it later. That command also gave the first four cards their pictures.
`mw upload recheck RUN_ID` takes a listed card's picture and runs its round's checks again, and changes nothing else on
it: for when the tool was wrong, not the build. The model under
test doesn't take the screenshot: its sandbox has no access to the screen, and access to the screen would let it
see the desktop.

## Publishing your own results

Publishing is optional: by default every result stays on your Mac. To publish, open **Settings**, then under
**Where results go** pick one.

Beside each choice, **Setup prompt** copies full instructions for a coding agent (Claude Code, Codex or another) to
set that choice up and check it. It's filled in with this Mac's pipeline folder and what's set now, never a token, a
fingerprint or an account id. The words are in [docs/setup-prompts/](setup-prompts/), and
`python3 tests/setup_prompts_test.py` checks that every file and command they name exists.

**My own Cloudflare (free).** No website needed. Follow the four steps in the panel:

1. **Install Node.** Cloudflare's setup tool, wrangler, runs on Node. The panel checks for it.
2. **Sign in to Cloudflare.** Cloudflare's own sign-in page opens in your browser; approve it there.
3. **Set up your results site.** The pipeline does the setup on your account:
   - makes an R2 bucket and a D1 database, both called `model-wars-results`;
   - deploys the Worker in standalone mode on your free workers.dev address;
   - makes an upload token, which goes into your Keychain. The Worker gets only its fingerprint.

   The Worker serves your results page, the catalog (snoaper.uk's rounds, with only your results) and every build.
   Its settings file is `site-worker/wrangler.standalone.local.toml`, made for you and kept out of Git.
4. **Test and turn on uploading.** Checks your site answers with the token, then turns uploading on.

Each step can be pressed again: what already exists is reused. Two things only you can do, if Cloudflare asks:

- **Turn on R2 in the Cloudflare dashboard.** The free plan is enough, but Cloudflare asks for a payment method.
- **Pick your workers.dev address.** Open Workers & Pages in the dashboard once.

The panel says when either is needed and links to the dashboard.

**My own website.** This is for a site on your own domain, as snoaper.uk does: the Worker adds your results to your
site's own catalog.

1. Fill in every value marked "yours" in [site-worker/wrangler.toml](../site-worker/wrangler.toml).
2. In `site-worker/`, make the storage:

   ```bash
   npx wrangler r2 bucket create model-wars-runs
   ```

   ```bash
   npx wrangler d1 create model-wars-runs
   ```

   ```bash
   npx wrangler d1 execute model-wars-runs --remote --file schema.sql
   ```

3. In Settings, fill in the upload address, catalog and results page.
4. Under Upload token, press **Make a token**. Copy its fingerprint into `UPLOAD_TOKEN_SHA256`.
5. Deploy with `npx wrangler deploy`, then tick **Send finished runs to my site**.

If macOS ever asks whether the pipeline may use the Keychain item, choose **Always Allow**, so the 06:00 run isn't
stopped by the question.

## Requests

Every request carries `Authorization: Bearer <token>`. The Worker compares the token's sha256 with `UPLOAD_TOKEN_SHA256`. A wrong token gets `401`.

| Request | Body | The Worker | Reply |
|---|---|---|---|
| `PUT …/{run_id}/files/{name}` | the file; header `x-content-sha256` | stores it in R2. R2 itself refuses bytes that don't match the hash | `{"name", "sha256", "bytes"}` |
| `PUT …/{run_id}/build/{path}` | one build file; header `x-content-sha256` | the same, under `build/` | `{"name", "sha256", "bytes"}` |
| `PUT …/{run_id}` | `run.json`; header `x-content-sha256` | checks the hash, stores the record, and adds the run's row | `{"run_id", "stored_at", "play_url", "preview_url"}` |
| `PUT …/{run_id}/listing` | `{"round", "result"}` | checks the run's prompt is exactly the round's, and the card passes the site's rules, then lists it at once (`?dry_run=1` checks only) | `{"run_id", "round", "result_id", "published_at"}` |
| `DELETE …/{run_id}/listing` | | takes the card off the site; the files stay | `{"run_id", "unpublished_at"}` |
| `GET …/{run_id}`, `…/files/{name}`, `…/build/{path}`, `…/listing` | | returns what's stored | |
| `GET …` | | lists the runs stored, newest first | `{"runs": […]}` |

Re-sending a run replaces it, so a failed upload is simply tried again on the next worker run.

## What the pipeline checks before deleting its own copy

1. Before sending anything: every bundle file and every build file matches its hash in `run.json`, and no build path is unsafe.
2. Each `PUT` reply gives back the sha256 the pipeline sent.
3. The record read back matches every field sent, and every file and build file read back matches its sha256.
4. The build loads from its play address, byte for byte.
5. If the run is listed: the live catalog at snoaper.uk shows the card, with every field as sent.

Before any of this, a run must be complete: a stalled, timed-out or failed run is never sent (decided 19 December 2026). The worker keeps it in `data/not-sent/` and marks its job failed with the reason, and the uploader refuses it too.

Only when all of these hold does the pipeline delete the local bundle, then write a ledger line with the site's reply, the play address and the listing. If anything fails, nothing is deleted, the bundle stays in `data/outbox/`, and you get a notification.

## Tests

- `python3 tests/upload_test.py` runs the pipeline's upload against [tests/mock_site.py](../tests/mock_site.py), a stand-in for the Worker. It uses made-up bundles and covers 51 checks, including settings: listed, not listed, changed round prompt, card missing from the catalog, corrupt storage, wrong token, unsafe paths, unlisting and `set-token`.
- `python3 tests/cloudflare_test.py` runs the four publishing steps against stand-ins for Cloudflare's tool and the Keychain: 26 checks, touching no Cloudflare account.
- `jsc -m tests/worker_test.mjs` runs the Worker's catalog rules, path checks, result dates, standalone mode and the way into a room in macOS's own JavaScript engine: 45 checks. `jsc` is at `/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc`.
- `jsc -m tests/rooms_core_test.mjs` tests the rules of a room. `jsc -m tests/rooms_client_test.mjs` plays the real `rooms.js` against the real `room.js` over a pretend network that can be slow, cut or gone, and `jsc -m tests/rooms_guide_test.mjs` does the same with the samples in ROOMS.md, as printed.

## Redeploying the Worker

[site-worker/wrangler.toml](../site-worker/wrangler.toml) is a blank template. snoaper.uk's own settings are kept on
our build Mac only, in `site-worker/wrangler.local.toml`, which Git ignores. Deploy with
`npx wrangler deploy -c wrangler.local.toml`. The Worker's entry for wrangler is
[site-worker/index.js](../site-worker/index.js), which exports only the request handler and the rooms' class. Before any
redeploy, check that `UPLOAD_TOKEN_SHA256` matches the fingerprint in Settings, or the redeploy switches uploads off.
The first deploy with rooms can't be rolled back: read [Turning rooms on](#turning-rooms-on) before it.

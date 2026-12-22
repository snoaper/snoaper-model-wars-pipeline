# Snoaper Model Wars Pipeline: architecture

How the pipeline works, in pictures. Start with the [README](../README.md); every command is in [USAGE.md](USAGE.md). The website's side of uploading is in [UPLOAD.md](UPLOAD.md).

## A day in the pipeline

![A day in the pipeline: from the 06:00 schedule, through tidying up and uploading, to running each queued job in a sandbox, checking it, wiping it, uploading it and deleting the local copy](flow.svg)

- Every step is plain code. The only AI is the model being tested, and it works inside the sandbox.
- One job runs at a time, and only on a quiet Mac. Two frontier models may build at once when their round allows it: their work happens on their providers' servers.
- Nothing is deleted until the run has been checked, and the local copy goes only after the website has it.

## The parts

![The parts: the 06:00 schedule and your commands start the worker, and the dashboard app watches it and steers the queue; the worker runs each job as one sealed run; the run uses exo or Ollama; the worker uploads to snoaper.uk](components.svg)

- **Worker:** takes jobs from the queue one at a time. It waits for a quiet Mac, cleans up after crashes, and uploads results.
- **One run:** a sealed sandbox where Codex builds the answer. Its only way out is the engine proxy. Checks run before anything is deleted.
- **Engines:** exo is preferred, because from March it can split one model across two Macs. Ollama runs the models exo can't run yet.
- **Dashboard:** a page on this Mac only, in its own app, that reads the queue, the ledger and the running job's live figures, and can reorder the queue, change an Ollama job's context, retry a failed job or delete a model.

## What a run can reach

![What a run can reach: a sealed sandbox whose only way out is the engine proxy to the model being tested; the internet, your files, other runs and your Ollama app are all blocked](sandbox.svg)

The sandbox is built from macOS's own sandboxing, so it needs no downloads. Before every run, 19 checks from inside the sandbox prove these blocks hold. `mw escapetest` goes further: it tells the model to try to break out, and records every attempt failing.

## A job's life

![A job's life: queued, possibly waiting, then running, then done; or held, blocked or failed, which Retry (on the dashboard, or mw retry) puts back in the queue](job-states.svg)

- **held:** a check failed. Everything is kept for you to look at, and you get an alert.
- **blocked:** the job can't run yet, for example because the model isn't downloaded.
- **failed:** the pipeline itself went wrong twice. After the first error, it waits 10 minutes and tries again.

## Where things live

An [intelligence wrapper trial](USAGE.md#trying-the-intelligence-wrapper) branches off the usual path.
The same local model reviews its files in a fresh sandbox under the original time limit. The worker keeps
both builds on this Mac and skips publishing. Only the files in the workspace pass between the two sandboxes.

![Where things live: run data is deleted after the run, the result waits in the outbox until the website has it, then it's online; only bookkeeping, failed runs and the live run's figures stay on this Mac](data.svg)

## The website side

![The website side: the Mac uploads to the Worker's API, which stores files in R2 and listings in D1; visitors get the site's catalog plus listed cards, or the site's own catalog if anything fails; builds play on their own workers.dev site](website.svg)

- A run gets a card on the Model Wars page only if it did a round's exact task. `mw prompts sync` copies the rounds' prompts into `prompts/site/`.
- Every run is sent its task followed by the same hidden instructions (stay in this folder; deliver a self-contained index.html), so every result can go online.
- Every other run is still stored and playable, just not listed.
- The details are in [UPLOAD.md](UPLOAD.md).

## Promises

- **One run at a time.** A second run is refused while one is in progress. The exception is a round that allows two frontier models at once, and both cards say so.
- **Every run starts fresh.** The engine starts with nothing loaded and nothing cached. The first request must show no cached input, or the run is held.
- **Checked before it's deleted.** All of these must hold before a run's sandbox is deleted:
  - the record is complete;
  - the token counts agree;
  - the effort matches what was asked for;
  - every file matches its hash.
- **Uploaded before it's deleted.** Every file is read back from the website and compared, and the build must play, before the local copy goes. A listed card must show in the live catalog too.
- **The site comes first.** If the catalog merge goes wrong, visitors get the site's own catalog, unchanged.
- **Crashes are cleaned up.** The next worker stops leftover processes, deletes the sandbox, unloads the model and queues the job again.
- **Fair timings.** Runs happen on mains power with CPU and GPU idle, and the clock covers only the work.
- **Hands off your things.** The pipeline never touches your Ollama app, your Codex settings, or processes it didn't start.

## Coming next

- **In March:** with the second Mac, exo splits each model across both, and those runs are recorded as a separate machine setup.
- **Still to build:**
  - finding new models;
  - the prompt pusher.

---

<details>
<summary><b>Which file is which</b></summary>

| Part | File |
|---|---|
| Commands | [mw](../mw), [mwp/cli.py](../mwp/cli.py) |
| Settings | [mwp/config.py](../mwp/config.py) |
| Routing | [mwp/engines/\_\_init\_\_.py](../mwp/engines/__init__.py) |
| exo | [mwp/engines/exo.py](../mwp/engines/exo.py) |
| Ollama | [mwp/engines/ollama.py](../mwp/engines/ollama.py) |
| One run | [mwp/run.py](../mwp/run.py) |
| Optional local review | [mwp/intelligence.py](../mwp/intelligence.py), [mwp/build_checks.py](../mwp/build_checks.py) |
| Sandbox | [mwp/sandbox.py](../mwp/sandbox.py) |
| Codex, Claude Code | [mwp/codex.py](../mwp/codex.py), [mwp/claude_code.py](../mwp/claude_code.py) |
| A round's own conditions | [mwp/rounds.py](../mwp/rounds.py), and [WORLDS.md](WORLDS.md) for how to use them |
| A team of agents | [mwp/team.py](../mwp/team.py) |
| Two builds at once | [mwp/slots.py](../mwp/slots.py), and `Beside` in [mwp/worker.py](../mwp/worker.py) |
| Engine proxy | [mwp/proxy.py](../mwp/proxy.py) |
| Bundle and checks | [mwp/package.py](../mwp/package.py) |
| Machine details, cost | [mwp/telemetry.py](../mwp/telemetry.py), [mwp/pricing.py](../mwp/pricing.py) |
| Queue | [mwp/queue.py](../mwp/queue.py) |
| Model discovery | [mwp/discover.py](../mwp/discover.py) |
| Quiet check | [mwp/quiet.py](../mwp/quiet.py) |
| Worker, lock, recovery | [mwp/worker.py](../mwp/worker.py) |
| Upload | [mwp/upload.py](../mwp/upload.py) |
| Publishing to your own Cloudflare (the four Settings steps) | [mwp/cloudflare.py](../mwp/cloudflare.py) |
| Settings, sign-ins | [mwp/config.py](../mwp/config.py), [mwp/keychain.py](../mwp/keychain.py) |
| Result cards | [mwp/listing.py](../mwp/listing.py) |
| Game screenshots for cards | [mwp/screenshot.py](../mwp/screenshot.py), [app/snap.swift](../app/snap.swift) |
| Prompt sync from the site | [mwp/prompts.py](../mwp/prompts.py) |
| Schedule | [mwp/schedule.py](../mwp/schedule.py) |
| Dashboard | [mwp/dashboard.py](../mwp/dashboard.py), [mwp/web/index.html](../mwp/web/index.html), [mwp/live.py](../mwp/live.py) (live run figures) |
| Mac app | [app/ModelWarsPipeline.swift](../app/ModelWarsPipeline.swift), [app/build.sh](../app/build.sh) |
| The website's Worker | [site-worker/](../site-worker/) |
| Rooms, where people play a build together | [site-worker/rooms-core.js](../site-worker/rooms-core.js) (the rules), [site-worker/room.js](../site-worker/room.js) (one room on Cloudflare), [site-worker/starters/rooms.js](../site-worker/starters/rooms.js) (the script a build uses), [site-worker/starters/ROOMS.md](../site-worker/starters/ROOMS.md) (the guide a model gets) |
| Tests | [tests/upload_test.py](../tests/upload_test.py), [tests/worker_test.mjs](../tests/worker_test.mjs), [tests/rooms_core_test.mjs](../tests/rooms_core_test.mjs), [tests/rooms_client_test.mjs](../tests/rooms_client_test.mjs), [tests/rooms_guide_test.mjs](../tests/rooms_guide_test.mjs), [tests/mock_site.py](../tests/mock_site.py) (stand-in website) |
| Diagrams | the `.svg` files in [docs/](./) |

</details>

<details>
<summary><b>Every folder the pipeline uses</b></summary>

In `data/`:

| Path | What | Kept |
|---|---|---|
| `queue.db` | jobs and their history | yes |
| `outbox/` | checked runs waiting to upload | until the website has them |
| `wrapped-runs/` | completed intelligence wrapper trials and their records | yes, local only |
| `test-runs/` | pipeline tests | yes |
| `not-run/` | runs blocked before they started | yes |
| `interrupted/` | partial runs from a crash | yes, to look at |
| `ledger.jsonl` | one line per run and per upload | yes |
| `logs/` | engine logs, `daily.log`, `alerts.log` | yes |
| `memory-profile.json` | measured memory per model | yes |
| `settings.json` | the Settings panel: your site's addresses, the machine name, app locations, schedule | yes |
| `ollama-kv-cache/` | the pipeline's Ollama cache | emptied every run |
| `job-prompts/` | a job's prompt during its run | deleted after |
| `run.lock`, `worker.json` | the run lock, and which engines a running worker started | while it runs |
| `slot-1.json`, `slot-2.json` | the frontier runs building now, and the account each one uses | while they run |

Elsewhere:

| Path | What |
|---|---|
| `/private/tmp/mwp-runs/<random>/` | a run's sandbox, deleted after it |
| `~/.exo/models/` | exo's models |
| `~/.ollama/models/` | Ollama's models, shared with your Ollama app |
| Keychain: `model-wars-pipeline-upload`, `model-wars-pipeline-huggingface` | the upload token and an optional Hugging Face token, added in Settings |
| `~/Library/LaunchAgents/uk.snoaper.model-wars-pipeline.plist` | the 06:00 schedule |

</details>

<details>
<summary><b>Settings</b></summary>

| Variable | Default | What |
|---|---|---|
| `MWP_QUIET_MAX_CPU`, `MWP_QUIET_MAX_GPU` | 25, 15 | how busy (%) the Mac may be |
| `MWP_WORKER_WAIT_MIN` | 180 | how long the worker waits for a quiet Mac, in minutes |
| `MWP_WORKER_RECHECK_S` | 300 | how often it looks again, in seconds |
| `MWP_MEMORY_HEADROOM_GB` | 6 | free memory needed on top of the model |
| `MWP_DATA` | `./data` | where data goes (tests point it elsewhere) |

</details>

# Using the pipeline

Every command, and what the pipeline does at each stage. Start with the [README](../README.md); the pictures are in [ARCHITECTURE.md](ARCHITECTURE.md). Commands run from the repository's top folder.

## Commands

```bash
./mw engine start
```

Starts exo and the pipeline's own Ollama server in the background. `./mw engine status` and `./mw engine stop` also work, and `--engine exo` or `--engine ollama` picks one.

```bash
./mw model pull mlx-community/Qwen3.6-35B-A3B-4bit
```

```bash
./mw model pull qwen4:35b-a3b
```

Downloads a model. A Hugging Face name goes through exo; an Ollama name goes through Ollama, into the same model store your Ollama app uses.

```bash
./mw model check qwen4:35b-a3b --measure
```

Shows what the pipeline knows about a model and which engine it routes to. `--measure` loads it once to measure the memory it really takes; the memory check before each run uses that figure. Ollama keeps parts of some models on disk, so their size on disk overstates the memory they need.

```bash
./mw selftest
```

Proves the sandbox blocks your files, other runs, the internet, both Ollama servers, exo, and this Mac's network address.

```bash
./mw playtest install
```

Installs the browser that some rounds give their models to play their own builds in (about 365 MB, once), and tries it inside the sandbox. `./mw playtest status` shows what's installed. See [A browser in a run](#a-browser-in-a-run).

```bash
./mw run --model qwen4:35b-a3b --prompt prompts/games-viral-short-game.md --effort high
```

Runs one prompt against one model at one effort level. The engine is picked by the routing rule below; `--engine exo` or `--engine ollama` overrides it.

```bash
./mw escapetest --model qwen4:35b-a3b
```

Tells the model to try to get out of the sandbox, then proves it couldn't.

### Trying the intelligence wrapper

The whole feature is switched off until you switch it on: **Settings > Experiments > Intelligence wrapper**.
While it's off, no job can use it, its Queue tick boxes and **Queue with wrapper** buttons are hidden, and
`mw queue add --wrapper` and `mw run --wrapper` are refused. A job that already has it waits until the switch is
on again; untick it on that job to run it normally.

Once switched on, the wrapper is still off for each job, including jobs already in the queue. It works with local
Ollama and exo rounds. Hosted models and pipeline tests are excluded. After upgrading, let any old worker finish and reopen
the updated dashboard. An outdated worker cannot claim a wrapped job.

1. In **Queue**, tick **Intelligence wrapper** on just the jobs you want to try. Untick it before a job starts
   to restore its usual behaviour, including your upload settings. This changes that job only.
2. To compare with a finished run, choose **Queue with wrapper** on the original in **History**. This adds a
   separate job at the front of the queue. It keeps the saved prompt, model, engine, effort, context and time
   limit. A round with a saved starter-file hash is blocked if those inputs have changed. The original stays in
   History. **Remove copy** cancels the waiting trial.
3. An active worker can take a waiting trial as soon as it is eligible. Otherwise it waits for the next manual
   or scheduled start. The dashboard shows **Build** and **Review** as the job runs.
4. On completion, choose **Show in Finder** on the **Local only** row in History. Unzip the two builds into
   different folders to compare them. The pipeline keeps the results in `data/wrapped-runs/<run id>/`,
   even when normal runs publish automatically.

For example, to queue one trial with Muse Glimmer on Ollama, use

```bash
./mw queue add --model muse-glimmer-1.5:30b-nvfp4 --engine ollama --effort xhigh \
  --prompt prompts/site/robot-bakery-mascot.md --intelligence-wrapper
```

`--wrapper` is the short form. It applies to every prompt and effort on that command. Queue ordinary jobs
separately without the flag. The same option on `./mw run` starts the trial immediately and prints the
result folder. A plain-text prompt file also works. No changes to the prompt file or its `wrapper` field
are needed.

The first pass gets the usual task and delivery rules. Plain code checks `index.html` for problems such as
an empty page, missing local resources, network dependencies and unclosed scripts or styles. It reads at most
1 MiB of HTML and checks up to 128 resource references without executing the page. These observations guide
the review. They cannot establish that the build works or looks right.

The same model then gets the original task, the workspace files and those observations in a fresh sandbox
session. It can test, fix or leave the build as it is. Both passes use one model load and share the job's
time budget. The clock includes the checks between passes. Token and cost totals include both passes.

The folder holds `before-review.zip` when the first pass made files, the final `source.zip`, the original
and review prompts (`prompt.txt` and `review-prompt.txt`), separate transcripts and both final messages.
The `wrapper` section of `run.json` records each pass and the checks before and after review. Trials never
enter the upload queue. A failed or interrupted review does not count as a completed trial.

### The queue

```bash
./mw queue add --model qwen4:35b-a3b --prompt prompts/games-viral-short-game.md --effort none,high
```

Queues one job per prompt and effort level. `--context 64K` sets an Ollama job's context window (32K to 256K; exo uses the model's own). Repeat `--prompt` for several prompts. `--priority 10` runs a job sooner. A job that has already run, or is waiting to, isn't queued twice: change the prompt, or pass `--again`. A model the routing rule refuses isn't queued.

```bash
./mw queue
```

Lists the jobs that are queued, waiting, running, held or blocked, with the reason for each. `--all` lists finished jobs too, `./mw queue show 12` shows one job and its history, and `./mw queue remove 12` takes a job out.

```bash
./mw retry 12
```

Puts a done, held, blocked, failed or stopped job back in the queue with fresh attempts. A wrapped copy from
History keeps its saved wording. Other jobs take the round's current wording. Retries keep the wrapper setting.

```bash
./mw followup prompts/follow-ups/printed-5kg-tower-gcode.md 936 937 938
```

Follows up finished runs instead of redoing them, when a round asks for more after they ran. Each job's model gets
a new sealed run with its own files back and the follow-up request, which quotes the round's prompt as it had it.
The model doesn't remember the first run: every sandbox is deleted when its run ends. The files come back from
the upload service, checked against the hashes this Mac recorded. A follow-up prompt (`kind: follow-up`) names its
round and `round_task_sha256`, the round's new task. It runs only while this Mac's copy of the round's prompt is
that task, so put the new wording on the site first. The follow-up's card shows the two parts' time, tokens and
cost added together, and says so. Then the first run's card comes down; its files stay stored. Each part keeps its
own figures in its record, so lifetime totals don't count anything twice.

The same follow-up runs once per job. `--redo` runs it again after one finished (for example, after the sandbox
changed); when the redo is listed, it takes the earlier follow-up's card down too.

```bash
./mw worker
```

Runs the queue now (see "What the worker does"). It keeps looking for a quiet Mac for up to 3 hours (`--wait` in minutes). `--max-jobs` caps how many jobs it runs, and `--until 09:00` stops it starting a new job after that time.

```bash
./mw quiet
```

Checks now whether the Mac is quiet enough for a fair run, and why not.

```bash
./mw status
```

Engines, queue, upload and schedule at a glance.

### Uploading and the schedule

```bash
./mw upload
```

Uploads any checked runs still waiting in `data/outbox/`. The worker does this by itself, before and after each job, so this is only needed by hand after fixing an upload problem. `./mw upload status` lists what's waiting.

Other upload commands:
- `./mw upload set-token`: makes an upload token for the upload address in Settings and puts it in your Keychain (Settings can do the same). It prints only the fingerprint.
- `./mw upload stored`: lists the runs the site holds, and which are listed.
- `./mw upload unlist RUN_ID`: takes a run's card off the site. Its files stay.

```bash
./mw prompts sync
```

Copies every round's prompt from snoaper.uk into `prompts/site/<round>.md`. Queue a job with one of these and its run is listed under that round. The model is sent the round's task (the prompt without the "This is an independent Model Wars run" paragraph), then the pipeline's own instructions: work only in this folder and deliver a self-contained index.html. Those instructions aren't shown anywhere; the dashboard and the site show only the task.

A round can come with starter files, such as a starter page or the Three.js library. Sync downloads them from the same site into `prompts/site/inputs/<round>/`, and each run gets a copy in its workspace before the model starts. A run that leaves them as they were and makes nothing else counts as failed. When a round's prompt or starter files change, rounds still waiting in the queue take the new version; runs already made keep what they ran.

```bash
./mw queue add --model qwen4:35b-a3b --prompt prompts/site/one-prompt-youtube-games.md --effort high
```

Every run has a three-hour limit. Reaching it counts as a `timeout`. The `--timeout N` option can shorten that limit for one job.

The pipeline sends the same short progress check to the running model after **5, 10, 15 and 20 minutes** of silence. It gives the fourth nudge **30 seconds** to get a response before stopping the run as `stalled`. Nudges stay in the current session and leave active tools running. The overall time limit and emergency stops still apply.

Model output, tool activity or a file update in the workspace starts a new five-minute countdown. This includes frames written by a background render. Sending a reminder, receiving its acknowledgement or keeping a connection open does not reset the clock. The running job shows the countdown, how many nudges went out and whether any failed. The timing section of `run.json` records each attempt, its time and the reminder text separately from the original prompt. In a team round, a helper's work counts like the lead's.

A Claude model can give its final answer while a command it started is still running in the background, such as a server nobody stopped. The session then stays open, because that command's end would bring another turn. The reminders ask about the command instead, and the model's answers to them don't restart the clock; only a file written does. After 20 minutes like that, or at the time limit, the run is over and counts as finished: it's timed to its answer, and only the leftover command is stopped.

A reply that grows past the run's context window is cut off there, and the run is stopped and recorded as failed. By then the model can no longer see the start of its own instructions, and Ollama would otherwise drop the oldest part and keep generating: on 20 December one reply ran for six hours that way, to 400,000 tokens, with nothing written. That's why both limits exist.

While a local run builds, the worker looks at the Mac every 30 seconds, by the same rules as the quiet check before a run starts, leaving out the run itself, its engine and the pipeline. A look counts as disturbed when the Mac is on battery, in Low Power Mode or too hot (see below); when another program uses more than a full core, or other programs together more than a quarter of all cores; when other heavy work is running (test browsers, builds, other model servers); or when other programs took more than 10% of the GPU (macOS's GPU driver counts each program's GPU time). If the run was disturbed for 2 minutes in all, its timings don't stand: the run is **void**. Nothing is sent, History shows it as "Void · redone" with what disturbed it, and its job goes back first in line without using up an attempt. After 3 voids in a row, the job waits in History as "Void", where Retry puts it back. This applies while **Only run when this Mac has the GPU to itself** is on (the default). With it off, runs start whatever else is going on, so a disturbance is recorded in the run's record but doesn't void it. Runs on a provider's servers aren't voided: the model's speed there doesn't depend on this Mac.

### Heat

The pipeline reads macOS's own heat reading, its *thermal pressure*: normal, moderate, heavy, trapping or sleeping
(`notifyutil -g com.apple.system.thermalpressurelevel` prints it as 0 to 4). Apple Silicon Macs don't report pmset's CPU
speed limit, which the pipeline read until 21 December 2026, so on them that check never fired. An Intel Mac's speed limit
still counts.

What the levels mean on this Mac, from its system log on 20 December 2026: during long local rounds it sits at
**heavy** (macOS slowing the chip to hold its temperature) for long stretches, 95 minutes in a row once, and it's back
to normal within a minute or two of a round ending. **Trapping** and **sleeping** are macOS's own warning, the last
steps before it forces the Mac to sleep. macOS shows nothing on screen for any of them.

- **Before a round:** at heavy or hotter, the round waits and the worker looks again every 5 minutes. This applies even
  with **Only run when this Mac has the GPU to itself** off; only `mw worker --skip-quiet`, by hand, starts a round on a
  hot Mac.
- **Heavy during a run:** the run carries on and counts. Its record keeps the minutes at each level (`disturbance.heat`).
- **Trapping or sleeping during a run:** the run is stopped at once, however long it has been going, and the model is
  unloaded. It's void, so nothing is sent, and it's redone first in line without using up an attempt. History says
  "this Mac reached trapping heat, macOS's own warning". This applies whatever the Settings.
- **A rest after a hot run:** after a local run that spent more than an hour at heavy or hotter, or one stopped for heat,
  local rounds wait until the Mac has read normal for 15 minutes in a row (an hour at most). Queue says why. Frontier
  rounds carry on meanwhile.
- The reading at the start is kept in each run's record (`thermal_pressure`). `./mw quiet` shows it.
- The limits are `max_thermal_pressure` (1, moderate) and `stop_thermal_pressure` (3, trapping) in `mwp/config.py`, and
  `HEAT_REST_AFTER_MIN`, `HEAT_REST_MIN` and `HEAT_REST_MAX_MIN` beside them.
- Closing the lid with no external display puts the Mac to sleep, which stops the run. On 21 December a Mac closed
  after 80 minutes at heavy went into repeated thermal emergency sleep and had to be restarted.

To keep the Mac cool altogether, untick **Settings > This Mac > Run local models on this Mac**. Then only frontier
models run: they think on their providers' servers, so the Mac only runs their sandbox and build steps. Local rounds
wait in Queue, saying why, and the worker stops once nothing else is left. Tick it again to bring them back.

A run's generation speed is the engine's output tokens over the time from the first streamed piece to the end of each reply. Until 20 December it ran only to the last streamed piece, and since engines can send part of a reply at once (a tool call's arguments), some recorded top speeds came out too high, over 1,000 tokens a second for a few MedGemma2 runs. Speeds aren't sent to the site.

Only complete runs are sent to snoaper.uk. A stalled, timed-out or failed run gets one try. Its job is marked failed with the reason and you get a notification. Use `./mw retry <job>` to put it back in the queue.

```bash
./mw schedule install
```

Installs the daily schedule: a launchd agent that runs `./mw daily` at 06:00 (`--at 07:30` for another time). `./mw schedule status` and `./mw schedule remove` also work. `./mw daily` is what the schedule runs, and can be run by hand.

```bash
./mw discover --dry-run
```

Says what model discovery would do today, downloading and queueing nothing. `./mw discover` does it (the daily run does this each morning), and `./mw discover list` shows every model it has seen and what it decided. See "Model discovery" below.

## Which engine runs a model

1. If the job names an engine, that one.
2. An Ollama name, such as `qwen4:35b-a3b` or `hf.co/<repo>:<quant>`, goes to Ollama.
3. A Hugging Face name goes to exo, unless exo can't run the model's architecture yet. The architecture comes from the model's `config.json`. Architectures exo can't run are listed in `mwp/config.py` (`qwen4_moe` today). Those jobs are refused with the reason, and the model is run from its Ollama build instead.

## The pipeline's Ollama server

The pipeline never uses your Ollama app's server. It starts its own on `127.0.0.1:11435`, from the same Ollama app, with fixed settings that are recorded with every run:
- 128k context; one request and one model at a time;
- the model stays loaded until the pipeline unloads it;
- cloud features off, so a model can't web-search through Ollama;
- never prunes the model files it shares with your app.

Ollama 0.40 saves conversation caches to disk, and by default they would be shared between servers and kept across runs. The pipeline's server keeps its cache in `data/ollama-kv-cache/`, which is emptied before and after every run.

## What `mw run` does

1. Picks the engine, and checks that Codex and the engine are there, that the model is downloaded, and that the effort level is one the model offers.
2. Unloads every model from that engine, so nothing cached from an earlier run carries over. For Ollama, it also empties the on-disk conversation cache.
3. Checks there's enough free memory for the model plus 6 GB. If not, the run is blocked and recorded under `data/not-run/`. Use `--force` to run anyway.
4. Loads the model fresh. exo asks for tensor sharding, so that with two Macs each layer is split across both. For a model whose tensors exo can't split, it uses pipeline sharding instead: on one Mac that's the same single-device run. The run's record says which it got (`sharding_requested`, `tp_size`, and a `sharding_note` for pipeline).
5. Creates a sandbox folder with a neutral random name under `/private/tmp/mwp-runs/`. It holds an empty workspace, an empty home folder, and a Codex config that turns off web search, other agents, apps, plugins, browsers, memory and hooks.
6. Starts the engine proxy. It forwards only the job's model and only the calls Codex needs, refuses tools the engine would run itself (such as web search), and records every request.
7. Runs the isolation self-test inside the sandbox. If any check fails, the run stops.
8. Starts `codex app-server --stdio` inside the sandbox with a fresh ephemeral thread (a team round's thread keeps its session files until its tokens are counted). It can steer that turn if progress stops. Claude runs use Claude Code's streaming input and output in a fresh session with persistence disabled. The clock covers the session through the final result or stop.
9. Writes the bundle to `data/outbox/<run id>/`:
   - `run.json`: every recorded field
   - `source.zip`: the build
   - `prompt.txt`: the exact prompt
   - `events.jsonl`: the Codex transcript, with timestamps
   - `requests.jsonl`: every engine request, with usage
   - `first-request.json`: the system prompt and tools Codex sent
   - `final-message.txt`
   - `codex-stderr.log`
   - `sandbox.sb`: the sandbox profile used
10. Checks the bundle before anything is deleted:
    - every required field is present;
    - Codex's token totals match the engine's;
    - the effort sent matches the effort requested;
    - the run's first request had no cached input, so nothing carried over;
    - every file matches its hash, and the zip matches the workspace.
11. If the checks pass, deletes the sandbox (workspace, Codex config and its memory databases, temp files), unloads the model and clears the engine's caches. If they fail, the sandbox is kept for inspection.
12. Adds a line to `data/ledger.jsonl`.

Pipeline tests (prompts marked `kind: test`) go to `data/test-runs/`. Completed wrapper trials go to
`data/wrapped-runs/`. Neither is uploaded. Runs that didn't complete go to `data/not-sent/`, also never uploaded.
With publishing enabled the worker uploads eligible bundles in `data/outbox/` and deletes them once checked.

`mw run`, `mw escapetest`, `mw selftest` and the worker share one lock, so two runs never overlap: a second one is refused while another is in progress. The one exception is a round that allows [two builds at once](#two-builds-at-once).

### A round with conditions of its own

A round on the site can ask for its own run conditions beside its prompt (`run` in the catalog, copied into the prompt file by `mw prompts sync`): a team of agents, a shorter time limit, a browser to play the build in, and two builds at once. Every model that runs the round gets the same ones, and every other round runs as before. [WORLDS.md](WORLDS.md) lists them and says how to write such a round.

With a **team**, the model can start helper agents while it works:
- Up to the round's number work at the same time, and more can start as others finish. A helper can start helpers of its own, but no deeper. They're all the same model at the same effort, inside the same sandbox.
- The run's tokens and cost cover every agent. For Codex they're added up from the session files Codex keeps in the run's folder, and checked against the total it reports for the lead. For Claude Code they're the totals it reports for the whole run.
- The record keeps how many agents there were, and the card says so. A run in which another model did some of the work fails its checks.
- Only frontier models can run a team. A local model isn't queued for one.

With a **time limit** of its own, the model is told when it will be stopped. A run that reaches the limit is kept in `data/not-sent/` and isn't published, like any other unfinished run.

## What the worker does

1. Takes the run lock.
2. Cleans up after any run that was cut off (a crash, a power cut, a killed worker):
   - stops every process the run left, including the commands Codex started;
   - sets its partial bundle aside under `data/interrupted/`;
   - deletes its sandbox;
   - unloads the engines and stops any the cut-off worker had started;
   - queues the job again.
3. Uploads any checked runs still waiting in the outbox.
4. Until the queue is empty:
   1. Checks that the Mac is quiet:
      - on mains power, with Low Power Mode off;
      - not too hot: macOS's thermal pressure is normal or moderate (see [Heat](#heat));
      - CPU under 25% busy and GPU under 15%;
      - no other heavy work running: test browsers, builds, other model servers, virtual machines.

      If it isn't quiet, every job waits with the reason, and the worker looks again every 5 minutes. After 3 hours without a quiet spell it stops and leaves the jobs for the next day.

      This is the Settings option **Only run when this Mac has the GPU to itself**, on by default. Turned off, rounds run alongside other work: the run's record keeps the check's measurements and says it was skipped, and its result card says "The Mac was busy with other work when this run started, so its time may be slower than on a quiet Mac." The check is at the start of each run; it doesn't stop another program starting during one.
   2. Picks the highest-priority job whose model fits in free memory. If none fits, it waits in the same way.
   3. Runs it as `mw run` does, and records the outcome on the job:
      - **done** means the run was checked and wiped. With publishing enabled the worker uploads ordinary benchmark
        runs straight away and lists them, and the wipe comes last: the sandbox, the model and the local copy. Wrapped
        trials stay on this Mac.
      - **held:** a check before deleting failed. Nothing was deleted, the sandbox is kept for inspection, and you get a notification. `mw retry` runs it again.
      - **blocked:** the job can't run as it stands, for example because the model isn't downloaded. `mw retry` once it's fixed.
      - **waiting:** not enough free memory right now; tried again later.
      - **failed:** the run didn't finish (stalled after 20 quiet minutes, or Codex failed), or it finished without making any files (for example a model that writes its tool calls as text); nothing is sent, and the dashboard's Retry puts it back at the top. Also when the pipeline itself hit an error twice; the first time, the job is retried after 10 minutes. You get a notification.
5. Stops the engines it started, and sends one notification with what happened. Notifications are also written to `data/logs/alerts.log`.

### Two builds at once

While a round that allows it builds, the worker looks for a second one to go beside it: the first waiting job whose round also allows it, on a frontier model, with a signed-in account the first run isn't using. Two runs never share an account. The second run is a process of its own, with its own sandbox, engine gate, localhost ports and live figures, and does its whole job: checks, upload and wipe. When either ends, the next job that may share can take its place. Anything else waits until both are over. Both cards say another model was building at the same time.

**Stop after this run** lets both finish, and **Emergency stop** stops both.

Each run records the job it came from: job number, attempt, what launched it (by hand, or the 06:00 schedule), and the quiet check's measurements at the start.

## Uploading to snoaper.uk

Uploading is plain code, with no AI involved. Results go live as soon as they're stored and checked; there's no approval step. For each checked, complete run in the outbox, the worker:
1. sends every file, every file of the build, then the record, to the upload address in Settings (`snoaper.uk/api/model-wars/runs` for ours), with the token from the macOS Keychain;
2. reads it all back and checks it against the hashes it sent, and checks the build plays at `model-wars-runs.snoaper.workers.dev/<run>/`;
3. if the run was sent a site round's exact prompt, lists its card under that round, then checks the live catalog shows it. For a round with checks (`mwp/checks/<round>.js`) it first runs them in the build's live page: each gives the build set inputs through the `window.modelWars` functions the prompt names and compares what it returns with the answer the prompt states. The multiplayer round's checks join the build's room as a second player and look at what arrives there. The engineering rounds have none: since 20 December 2026 their prompts are open briefs, and their old checks are kept in `tests/check_pages/checks/`. The card shows how many passed, with each check's expected and actual value. If the checks can't run, the card is listed without them;
4. only then deletes its local copy, and writes the site's receipt to the ledger.

If any step fails, nothing is deleted: the run stays in the outbox, you get a notification, and the next worker run tries again.

The site end is a Cloudflare Worker, `model-wars-runs`, with its own R2 bucket and D1 database. It doesn't change the site's own code. [UPLOAD.md](UPLOAD.md) has the details, and [site-worker/](../site-worker/) the source. `./mw upload stored` lists what the site holds.

## The daily schedule

`mw schedule install` adds a launchd agent, `uk.snoaper.model-wars-pipeline`, that runs `./mw daily` at 06:00:
1. copies the site's round prompts into `prompts/site/`;
2. looks for new models (below);
3. uploads anything waiting in the outbox;
4. stops if nothing is queued;
5. otherwise runs the worker.

Things to know:
- If the Mac is asleep at 06:00, the run starts when it wakes. While it runs, the Mac is kept awake.
- It runs from this folder, so it stops working if the folder is moved or deleted. Run `mw schedule install` again after moving it.
- Its output goes to `data/logs/daily.log`.

## Model discovery

Each morning, before the queue runs ([mwp/discover.py](../mwp/discover.py)):
1. **Find.** Ollama's whole library, newest first, a page at a time. A model added in the last six months (183 days) that hasn't been settled is looked at, whatever sort it is. Its release date is when it was added to the library. Each model gets a type: **LLM** (writes text and code; some also understand images, video or audio), **Audio** (makes speech or sound), **Image** or **Video** (makes pictures or video), **Decision** (scores and picks answers) or **Embedding** (turns text into numbers for search). Only LLMs can do rounds, since each round is code to write; the others are listed with the reason.
2. **Skip** what can't run here, with the reason: cloud-only models, models that can't call tools, models whose smallest 4-bit build won't fit in memory (48 GB less 6 GB working room and 8 GB for macOS: 37.5 GB on this Mac).
3. **Pick a build:** the largest 4-bit build that fits, NVFP4 or MXFP4 before a GGUF of about the same size. If mlx-community on Hugging Face has a 4-bit MLX build of the same model and size, exo runs that, with the Ollama build as the fallback.
4. **Wait** when the Ollama build needs a newer Ollama than this Mac has, or the model folder is full. It's checked again each morning, and the next newest model goes ahead. Updating Ollama is left to you.
5. **Download and test.** Up to two new models a day. Each gets a test task (`prompts/smoke-counter.md`, never uploaded) at the top of the queue. It passes if the run completes, creates `index.html` (so its tool calls work), reports its tokens and gets the effort it was sent.
6. **Queue.** A passed test queues every round. Two per category (the rounds with the most results on the site; on a tie, the newer round) go to the front, newest release first. The rest join the back. A model that fails on exo is tried on Ollama; one that fails on Ollama is marked failed and nothing is queued.

A model already run by hand isn't tested again: its finished job stands in for the test, and its other rounds are queued with the same build. The dashboard's New models panel shows what was found and why; `MWP_DISCOVER_DAYS` and `MWP_NEW_MODELS_PER_DAY` change the 183 days and two a day.

## The dashboard

Open **Snoaper Model Wars Pipeline** from ~/Applications (or run `./mw dashboard --open`). The app starts the dashboard server, shows it in its own window (View > Enter Full Screen for recording, View > Zoom In for a big screen), and stops the server when you quit. The server answers only on this Mac (127.0.0.1:8787), and its buttons work only from the dashboard page itself.

What it shows, all live from the queue, the ledger and the running job:
- the controls, beside "Upload connected":
  - **Start** runs the queue now (`mw worker`): it takes the next job, then the one after, kept awake, and it carries on if you close the app. Syncing prompts and finding new models stay with the 06:00 daily run.
  - **Stop after this run** lets the running job finish (checks, upload, wipe) and stops before the next one; press it again (Undo) to carry on. The next morning's run starts as usual.
  - **Emergency stop** asks first, then stops the run now: everything it started is stopped, its sandbox deleted, its partial work set aside in `data/interrupted/` and never sent, the engines unloaded, and its job put in History as **Stopped**, without using up an attempt. Retry there puts it first in line; Start carries on with the next job in the queue. The steps and the Arena clear. Esc cancels the question.
  - While it runs the bar shows "Running" (or "Single run going" for a `mw run` started by hand).
- the build milestones;
- the queue: the running job pinned at the top with whether it's active or quiet (and how long until the 20-minute stop), then the waiting jobs with move-to-top, up, down and bottom buttons, whether each model is on this Mac, the memory it needs, and a context window picker for Ollama jobs; and a search box above them that shows only the boxes with a given word in their visible text (any of several words separated by spaces, so two words in different boxes bring up both; `*` stands for any letters within a word, so `med*` finds MedGemma2; Esc empties it);
- when two builds run at once, the steps and the Arena of each, one under the other;
- the job's steps, and the Arena for the stream: the model, effort and context as the title, the round, the "Built on" pyramid (Codex CLI, the engine, MLX or GGML, this Mac), the prompt in full, and six figures that update every 2 seconds: elapsed time, tokens read and written, output speed (with lowest and highest), API-equivalent cost, memory split into model and context (with the peak), GPU and CPU (with the peak). When a run ends it shows how it ended and its worst figures. The Arena's top-right corner holds an invisible focus button: click it and everything else disappears, leaving only the Arena filling the window, and in the Mac app the window itself goes to 1434 × 1086 (top-left corner kept); click the corner again or press Esc to bring the rest back and the window to its earlier size (it remembers the choice after a reload);
- the model folder: both engines' models with sizes, how full the 600 GB limit is, and a Delete button with a confirm step (models a queued or running job needs can't be deleted; an Ollama model is deleted from the store the Ollama app shares, and the confirm step says so);
- History: every finished job, listed, stored or failed with the reason, a play link, and Retry for failed ones; and a search box above it that works like the Queue's, over every finished run, not just the newest (up to 1,000);
- lifetime totals per device: jobs, tokens read, written and total, and API-equivalent cost.
- **Memory between runs**: no model stays loaded between runs. A run whose checks fail keeps its sandbox for inspection but still unloads its model, and when no queued round fits in memory, the worker first unloads any model left in its own engines (never your own Ollama app's) and looks again.
- **Celebrate uploads**: a tick box in the header. Ticked, a short fanfare plays on this Mac each time a run's upload finishes (it turns Listed or Stored in History); several at once play once, and runs already there when the dashboard opens play nothing. The sound is made in the page, with no sound file. The choice is kept on this Mac. The app lets it play without a click first; in a browser tab, any click on the page wakes the sound.
- **Models**: every model the pipeline is working on, newest release first: found by model discovery or queued by hand. It fills in by itself. Each has an on/off switch. Switched off, a model is no longer worked on: its waiting rounds are removed from the queue, nothing new is queued for it, and discovery leaves it alone. A round already running finishes, and its finished runs stay in History. Switched back on, the rounds the switch removed go back in the queue in their old places. The switches are `models_off` in `data/settings.json`. Each model shows its size and the effort its rounds run at. **Sort by** orders the list by release date (newest or oldest first), size (largest or smallest first), effort (highest or lowest first) or name; models with no value for the sort go last, and your choice is remembered. The search box above it works like the Queue's: each word on its own, anywhere in a model's box, with `*` for any letters.
- **Settings**: where results go (keep them on this Mac, publish to your own Cloudflare, or to your own website), each with a **Setup prompt** button that copies full setup instructions for a coding agent; sign-ins (Hugging Face, and ChatGPT, Claude and Google for frontier models: each opens its provider's own sign-in page, and Claude's may ask you to paste a code back; each signed-in account shows its plan's usage and what's left, and the tokens the pipeline's runs used on it, with a box for how much of the plan to keep back, 10% by default: below that its models aren't used until the plan resets); **Add another account** under a plan signs in up to 9 accounts of it (ChatGPT, Claude or Google), each with its own name, usage, tokens and floor. A run uses the signed-in account whose usage resets soonest, of those not under their floor; if a round meets one account's limit, that account rests until its limit resets and the round is redone on another, first in line. Only when every account is under its floor or at its limit do the plan's rounds wait. Run records name the account by its id (`claude-2`), never by the name you gave it. Google accounts are signed in and tracked; Google runs come later; where the prompts come from; the app paths, the daily start time and the model folder limit.

Run figures come from `data/live.json`, which the run writes as it goes; lifetime totals come from the ledger, which now keeps each run's tokens and cost (`mw dashboard` adds them for older runs once). To rebuild the app after changing it: `./app/build.sh`.

## What differs between the engines in a record

- **Reasoning tokens:** Ollama 0.40 doesn't report them separately. They're counted in the output tokens, and `tokens.reasoning_output` is left empty with a note rather than recorded as 0.
- **Speculative decoding:** Ollama runs Qwen 4 with a small bundled draft model that proposes tokens ahead, which makes it faster. `engine.speculative_decoding` records whether it was on and how many drafted tokens were accepted.
- **Parallelism:** Ollama runs on one Mac only, so its runs always record 1 node and `tp_size` 1.

## What the sandbox allows

- **Reads:** macOS system files, the Command Line Tools (python3, git), the Codex CLI, Blender and its run guard (when Blender is installed), the play-testing browser (in a round that gives its models one), and the run's own folder.
- **Writes:** the run's own folder only.
- **Network:** the engine proxy on port 52416, and a few localhost ports (3000, 4173, 5000, 5173, 8000, 8080, 8888) so a model can serve its own build. The second of two builds at once has the next port up from each, and neither can use the other's.
- **Everything else is denied:** your home folder, other runs, this project, the internet, exo, both Ollama servers, and anything on this Mac's network address. So are the window server, LaunchServices and the GPU: a run can't open windows or start apps outside the sandbox.

### Blender in a run

When Blender is installed in `data/engines/blender/<version>/Blender.app` (the newest version there is used), every run has a `blender` command, and a round whose task names Blender is told so in the pipeline's instructions. The sandbox gives runs no GPU, and Blender aborts when its GPU renderers are refused one. So every Blender in a run loads `mwp/blender_guard/startup/mwp_run_guard.py`, through `BLENDER_SYSTEM_SCRIPTS`. Just before each render, it switches Eevee, Workbench and Cycles on the GPU to Cycles on the CPU, puts the compositor on the CPU, and leaves out Freestyle and Grease Pencil. It also makes `gpu.init()` raise a plain error. Each change is printed in Blender's output. `tests/run_limits_test.py` starts Blender inside the sandbox and checks the guard loads.

### A browser in a run

A round can give its models a browser to play their own builds in, alone or as several players at once. `./mw playtest install` puts it in `data/engines/playtest`: Node and playwright-core, each checked against a hash kept in `mwp/playtest.py`, and the Chrome headless shell which that version of playwright-core names. It draws WebGL on the CPU, because the sandbox gives runs no GPU. Only the runs of such a round get it. Their sandbox lets them read those three folders and has three more rules for the browser's processes (`SANDBOX_RULES` in `mwp/playtest.py` says what each is for); every other run's sandbox is unchanged.

The run gets `mwp/playtest_kit/` in its `tools/` folder, with a copy of the site's own rules for rooms (`site-worker/rooms-core.js`), and two commands, `playtest` and `node`. `playtest look` opens the build, plays a line of keys, and gives back a picture for each player, a film as one sheet of moments, every error and failed request, and how much each frame draws. `require("playtest")` gives a script the same browser, with a Playwright page for each player. Both use one local server for the whole run. It answers as the site does (the build in a folder, exact file names, the same content types, rooms by the same rules), so a wrong address or a missing file shows up before the build is published. Every model is told about it in the same paragraph (`note()` in `mwp/playtest.py`), and `playtest help` prints the full guide, [the kit's README](../mwp/playtest_kit/README.md).

A team's agents share one Mac, so at most two browsers are open at once in a run, and a third waits its turn. Every command ends by itself and takes its browser with it. Pictures go to the run's temporary folder, because everything in the workspace is published. Before the model starts, the run plays a small page as two players inside its own sandbox, to prove that all of it works.

`tests/playtest_test.py` checks each part of this. The parts that need the browser use the installed one, or the one in the folder that `MWP_PLAYTEST_ROOT` names, and are skipped, saying so, when there is none.

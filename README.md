# Snoaper Model Wars Pipeline

The pipeline behind the local-model results on [Model Wars](https://snoaper.uk/model-wars/). It runs the same prompt
against AI models on a Mac, measures each run, and publishes the result with its full record. It's open source so
anyone can see exactly how a result was made, or run the same test themselves and compare.

New here? Start with the [two-minute introduction](docs/INTRODUCTION.md).

## How it works

The pipeline runs every morning at 06:00, or when you press Start on the dashboard. First it looks for new models:
every model added to Ollama's library in the last six months, newest release first. Each gets a type (LLM, Audio,
Image, Video, Decision or Embedding); only LLMs that can call tools and fit this Mac can do rounds. It downloads up to two a
day (an MLX build for exo when Hugging Face has one, otherwise Ollama's), gives each a short test task, and when the
test passes queues every round for it: two rounds per category go to the front, the rest to the back. Then for each
job in the queue (one model, one prompt, one effort level), it:

1. **Waits for a quiet Mac:** on mains power, CPU and GPU idle, nothing heavy running, so timings are fair. (Settings:
   **Only run when this Mac has the GPU to itself**, on by default. Off, rounds run anyway and their cards say the Mac
   was busy.)
2. **Loads the model fresh** on exo or, for models exo can't run, Ollama. Every model is unloaded and every cache
   cleared first, so nothing carries over from an earlier run.
3. **Seals a sandbox.** Codex CLI runs in a macOS sandbox with an empty workspace. Its only way out is a proxy to the
   local model, which records every request. 19 checks prove the sandbox holds before each run.
4. **Builds.** The model gets the round's prompt plus fixed delivery rules, and builds a self-contained `index.html`.
5. **Checks the run.** The record must be complete, Codex's token counts must match the engine's, the first request
   must show no cached input, and every file must match its hash.
6. **Uploads** the build and its record to snoaper.uk, reads everything back to check it, and lists it. This is plain
   code: there's no AI in it and no approval step.
7. **Wipes** last: the sandbox, the caches, the loaded model and the local copy. If the upload didn't finish, the
   local copy stays in the outbox and is sent on the next worker run; a run that isn't sent is wiped after its checks.

After 5, 10, 15 and 20 minutes without progress, the pipeline nudges the model in the same session.
Model output, tool activity or a workspace file update restarts the countdown. A renderer writing frames can
keep working. If the last nudge gets no response within 30 seconds, the run stops as stalled.

A run that fails, stalls or reaches its limit (3 hours, or its round's own) is never published. It's recorded with the reason, and
the pipeline moves on to the next job. A local run that other work on the Mac slowed down is void: nothing is sent,
and it's redone first in line. A live dashboard, in its own Mac app, shows the queue and the running job.

There are diagrams of all this in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Validate our results

The pipeline is public so anyone can check a Model Wars result from a local model, or run the same test on their
own machine and compare. Everything that decides a run is in this repository:

- **The prompt.** Each round's task, exactly as shown on [snoaper.uk/model-wars](https://snoaper.uk/model-wars/), is
  in `prompts/site/`. The pipeline adds two things the page doesn't show. One is the isolation rules in
  `isolation-block.txt`. The other is the delivery rules (`DELIVERY` in `mwp/run.py`): a self-contained `index.html`,
  no build step and no external requests. `compose_prompt` in `mwp/run.py` puts them together. Every model gets the
  same text, word for word.
- **The harness.** Codex CLI uses an ephemeral thread and Claude Code uses a session with persistence disabled.
  See `mwp/codex.py`, `mwp/claude_code.py` and `mwp/watchdog.py` for the session and reminder logic.
  The effort and context size are on each card.
- **The engines.** exo (Apple MLX) or Ollama, chosen as described in "Which engine runs a model" in [docs/USAGE.md](docs/USAGE.md). The model
  id, weights and quantisation are in each card's run details.
- **The sandbox.** `mwp/sandbox.py` holds the macOS sandbox profile. A run can only see its own workspace, and it has
  no network except the local engine.
- **The measurements.** Tokens come from the engine's own usage figures, which `mwp/proxy.py` records for every
  request. Output speed per request is output tokens divided by the time between the first and last streamed token,
  for requests of at least 20 tokens over at least 1 second. Elapsed time runs from when the prompt is sent to Codex
  until Codex reports the turn finished (`mwp/codex.py`).
- **The API-equivalent cost.** These runs cost nothing: they run locally. The figure is what the same tokens would cost
  at the model's OpenRouter list price, with cached input at the cached price (`mwp/pricing.py`). A model is only
  priced on an exact name match, never a guess. Cards that say "not priced" had no listing.
- **The machine.** `MAC-01` on the cards is a MacBook Pro with an M5 Max and 48 GB of unified memory.

To reproduce a run, install Codex CLI and exo or Ollama, then run `./mw run` (see Quick start) with the same model, round,
effort and context size. Leave uploading off. Compare your build, tokens and timing with the card's run details.
Speed and timing vary with hardware. The tokens and the build should be close to ours.

## What you need

- A Mac with Apple silicon. The sandbox uses macOS's own sandboxing. It was built and tested on macOS 26.
- Python 3.9 or later. The pipeline uses only the standard library, so there's nothing to install.
- [Codex CLI](https://github.com/openai/codex).
- [exo](https://github.com/exo-explore/exo), [Ollama](https://ollama.com), or both.
- For the dashboard app and the screenshot tool: the Xcode Command Line Tools (Swift).
- Optional, for the rounds that ask for it: [Blender](https://www.blender.org/download/) for Apple silicon, copied from its
  disk image to `data/engines/blender/<version>/Blender.app`. Runs then have a `blender` command (see
  [USAGE.md](docs/USAGE.md#blender-in-a-run)).
- Optional, for the rounds that give their models a browser: `./mw playtest install` (365 MB, see
  [USAGE.md](docs/USAGE.md#a-browser-in-a-run)).

## Quick start

```bash
./mw engine start
```

```bash
./mw model pull qwen4:35b-a3b
```

```bash
./mw selftest
```

```bash
./mw run --model qwen4:35b-a3b --prompt prompts/site/one-prompt-youtube-games.md --effort high
```

These commands start the engines, download a model, prove the sandbox holds, then run one round's prompt against the
model. The result and its full record land in `data/outbox/<run id>/`. `./mw run` never uploads anything. Every other
command, the queue and the dashboard are in [docs/USAGE.md](docs/USAGE.md).

## Try the intelligence wrapper on one prompt

The wrapper is switched off: first switch it on in **Settings > Experiments**. Then, in **Queue**, tick
**Intelligence wrapper** on a waiting local job. To compare
against a finished job, choose **Queue with wrapper** in **History**. The original result stays where it is.

The selected model builds once. The pipeline checks the page for common problems, then asks the **same local
model** to inspect, test and correct its work. Both passes share the original time limit. No second AI is involved
and the model is unchanged. The review can cost more time and tokens and can miss mistakes.

Wrapped trials stay on this Mac, even with publishing enabled. In **History**, choose **Show in Finder** and
compare `before-review.zip` with `source.zip`. See [the usage guide](docs/USAGE.md#trying-the-intelligence-wrapper)
for the CLI flags, upgrade notes and what the checks cover.

## Settings

The dashboard app, **Snoaper Model Wars Pipeline** (build it with `./app/build.sh`), has a **Settings** button. Set
everything there:

- **Where results go.** Publishing is optional. Pick one of three:
  - **Keep results on this Mac.** This is the default: nothing is uploaded.
  - **Publish to my own Cloudflare (free).** Follow four numbered steps in the panel, each with its own button:
    1. Install Node.
    2. Sign in to Cloudflare in your browser.
    3. Set up your results site.
    4. Test and turn on uploading.

    Your results get their own page on a free workers.dev address, and there's nothing to copy or paste.
  - **Publish to my own website.** This is for your own website on Cloudflare, the way snoaper.uk does it. See
    [docs/UPLOAD.md](docs/UPLOAD.md).

  Beside each choice, **Setup prompt** copies full instructions for Claude Code, Codex or another coding agent to set
  that choice up on your Mac, filled in with your pipeline's folder and what's set now. Nothing secret goes in it.
  The words are in [docs/setup-prompts/](docs/setup-prompts/).
- **Models** (its own button, beside Settings). Every model the pipeline is working on, filled in by itself. Switch one
  off and it's no longer worked on: its rounds are removed from the queue and nothing new is queued for it. Its
  finished runs stay in History. Switch it back on and the rounds return.
- **Sign-ins.** A Hugging Face token is optional; you only need it to download models that need a Hugging Face
  account. Tokens, like the upload token, go straight into the macOS Keychain. They're never written to a file and
  never shown again. **ChatGPT, Claude and Google** sign in with your own subscriptions, through each provider's own
  sign-in page, so frontier models can play the rounds too (see Frontier models below).

### Frontier models

Sign in under Settings > Sign-ins and the morning's model discovery finds the newest models your plan offers (released
in the last six months, newest first, release dates from OpenRouter), gives each the same test task, then queues its
rounds. Nothing is downloaded: the model runs on its provider's servers.

- **ChatGPT** runs through Codex CLI, signed in with ChatGPT. The sign-in is kept in the pipeline's own Codex folder
  (data/frontier/chatgpt/codex-home), not your ~/.codex. Each run gets a copy, deleted the moment it ends; a sign-in
  Codex refreshed during the run is kept for the next one.
- **Claude** runs through Claude Code (the copy the Claude app keeps), signed in with Claude Code's one-year sign-in
  for scripts. It's kept in the Keychain and handed to Claude Code through a one-time pipe, so it's never in the
  run's environment or in the shell commands it runs. Claude Code gets the same tools as Codex: a shell, reading and
  editing files. No web search or fetch, other agents, skills, MCP servers or saved sessions.
- **Google** (Antigravity CLI) can be signed in; its runs come once the pipeline knows where Antigravity keeps its
  sign-in.

Each run is in the same sandbox as a local model's, and its only way out is the pipeline's **gate**: an HTTPS proxy on
localhost that lets it reach its provider's own hosts (chatgpt.com and auth.openai.com; api.anthropic.com) on port
443 and refuses everything else. The gate never sees what's sent (it's encrypted end to end), only where to and how
much, and the run's record lists every connection. The self-test before each run checks the provider is reachable
through the gate and another site isn't.

A frontier run's tokens are the CLI's own report at the end of the run (there's no engine on this Mac to count them,
and the gate can't see inside the encrypted traffic). Its cost is the API-equivalent at list price, and says no API
money was spent: for Claude, the figure Claude Code works out from Anthropic's own prices; for ChatGPT, OpenRouter's
list price, as with local models. Speed, memory and GPU aren't shown for these runs: the model runs on its
provider's servers, not this Mac. Before anything is kept, each run's build and
files are checked for a sign-in: if one turns up, the run fails, those files are deleted and nothing is sent. The
upload checks again. When a plan's usage limit is reached, the job and the rest of that plan's jobs wait until it
resets; if the provider refuses the sign-in, they wait and the dashboard asks you to sign in again.

**Usage in Settings.** Each signed-in account shows what its plan has used and has left, and the tokens the
pipeline's runs used on it today, in the last 7 days and in all:

- **ChatGPT**: the plan, each usage window (share used, share left, when it resets) and the credit balance, read
  from Codex when Settings opens (kept five minutes; **Refresh** reads it again).
- **Claude**: the weekly window for all models, and any limit the model that ran has to itself. Claude Code
  reports these during each Claude run, so they're as of the last one: the pipeline's run-only sign-in can't read
  Anthropic's usage page.
- **Google**: Antigravity's own quota report, once signed in.
- **Hugging Face**: the account, its plan, and the token's name and access. Hugging Face doesn't let a token read
  its credit balance, so there's a link to the billing page.

Nothing secret is shown: no sign-in, token or account id.

**Keep at least … % of the plan left** (under each subscription, 10% unless changed): before a frontier job starts,
the worker checks its plan's usage. When any window has less left than that, the plan's models aren't used: their
jobs wait until that window resets (only that model's jobs, for a limit the model has to itself). 0 uses all of it.
Claude's reading is from its last run, so a window that has reset since doesn't count.
- **Prompts, apps, schedule.** Where the round prompts come from (snoaper.uk's, so your results compare with ours),
  where Codex, exo and Ollama are installed, the daily start time and the model folder limit.

Settings are saved in `data/settings.json`, which stays on your Mac.

## What's in this repository

| Path | What it is |
|---|---|
| `mw` | the command line: `./mw --help` |
| `mwp/` | the pipeline: runs, queue, worker, checks, pricing, upload, settings and the dashboard server |
| `mwp/engines/` | exo and Ollama |
| `mwp/web/` | the dashboard page |
| `mwp/blender_guard/` | the start-up script every Blender in a run loads, so its renders use Cycles on the CPU (runs have no GPU) |
| `mwp/playtest_kit/` | what a model plays its own build with, in a round that gives it a browser: the `playtest` command, a test server with rooms, and a module for its scripts |
| `app/` | the Mac app around the dashboard, the screenshot tool for game cards and the check tool for round checks (Swift) |
| `mwp/checks/` | automatic checks for a round, run in the build's page once it's online. The multiplayer round has them: a second player joins, and what one does must reach the other. The old engineering checks are kept in `tests/check_pages/checks/` (see [USAGE.md](docs/USAGE.md#uploading-to-snoaperuk)) |
| `prompts/site/` | each Model Wars round's prompt, copied from snoaper.uk by `./mw prompts sync`, with its starter files in `inputs/` |
| `isolation-block.txt` | the isolation rules added after every prompt |
| `site-worker/` | the Cloudflare Worker that receives uploads, lists result cards, holds the rooms where people play a build together and, set up from Settings, serves your own results page |
| `tests/` | tests for model discovery, the Models switches, the upload, the publishing steps, the setup prompts, starter files, the round checks, the Worker and the rooms |
| `docs/` | the details: [USAGE.md](docs/USAGE.md) (every command and stage), [ARCHITECTURE.md](docs/ARCHITECTURE.md) (diagrams), [UPLOAD.md](docs/UPLOAD.md) (how results reach the site), [setup-prompts/](docs/setup-prompts/) (the Setup prompts in Settings) |

`data/` holds this machine's runs, queue and ledger. It's made on first use and isn't in the repository.

## Tests

The wrapper tests use temporary data and simulated model replies. The integration test uses the Mac sandbox.

```bash
python3 tests/build_checks_test.py
python3 tests/wrapper_switch_test.py
python3 tests/wrapper_queue_test.py
python3 tests/wrapper_dashboard_test.py
python3 tests/wrapper_run_test.py
python3 tests/wrapper_integration_test.py
```

```bash
python3 tests/discover_test.py
```

```bash
python3 tests/upload_test.py
```

```bash
python3 tests/cloudflare_test.py
```

```bash
python3 tests/setup_prompts_test.py
```

```bash
python3 tests/models_test.py
```

```bash
python3 tests/inputs_test.py
```

```bash
python3 tests/checks_test.py
```

```bash
python3 tests/stopped_run_test.py
```

```bash
python3 tests/stop_and_start_test.py
```

```bash
python3 tests/frontier_run_test.py
```

```bash
python3 tests/usage_test.py
```

```bash
python3 tests/run_limits_test.py
```

```bash
python3 tests/void_run_test.py
```

```bash
python3 tests/heat_test.py
```

```bash
python3 tests/local_pause_test.py
```

```bash
python3 tests/queue_search_test.py
```

```bash
python3 tests/history_search_test.py
```

```bash
python3 tests/follow_up_test.py
```

```bash
python3 tests/exo_sharding_test.py
```

```bash
python3 tests/accounts_test.py
```

```bash
python3 tests/models_sort_test.py
```

```bash
python3 tests/leftover_models_test.py
```

```bash
python3 tests/celebrate_test.py
```

```bash
/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/worker_test.mjs
```

```bash
/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/rooms_core_test.mjs
```

```bash
/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/rooms_client_test.mjs
```

```bash
/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/rooms_guide_test.mjs
```

## Licence

MIT. See [LICENSE](LICENSE).

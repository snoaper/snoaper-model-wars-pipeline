# Meet the pipeline (the two-minute version)

The Snoaper Model Wars Pipeline is a referee for AI models that never sleeps in. Every morning at 06:00 it finds new
models, gives them all the same job, times them with a very strict stopwatch, and pins what they built on
[snoaper.uk/model-wars](https://snoaper.uk/model-wars/), with the receipts.

**1. The talent scout.** It reads Ollama's library for models released in the last six months, newest first, and
politely turns away anything that can't play. That means models that can't call tools, models too big for the Mac's
48 GB, models that only run in the cloud, and models that aren't chatty LLMs at all (sorry, embedding models).
Up to two newcomers a day are downloaded and sit an entrance exam: build an `index.html` and say DONE. Pass, and all
37 rounds are queued.

**2. The fair-play rules.** A round is one model, one prompt, one effort level.
- It waits for a quiet Mac: on mains power, with the CPU and GPU idle. No sprinting while the Mac renders cat videos.
- The model loads fresh on exo, or on Ollama for models exo can't run. Every cache is wiped first, so no déjà vu.
- Codex CLI drives it inside a locked macOS sandbox. The only door is a proxy to the model, and the proxy writes down
  every word. 19 checks rattle the bars before each run.
- Every model gets the same prompt, word for word, and must build one self-contained `index.html`.

ChatGPT and Claude models play the same rounds through their own agents (Codex and Claude Code). The pipeline keeps
some of each plan spare (10% unless you say otherwise) and uses whichever signed-in account resets soonest.

**3. The referee.** The record must be complete, the token counts must match the engine's, there must be no cached
head start, and every file must match its hash. A quiet run gets a nudge every five minutes. New output, tool
activity or a file update restarts the countdown. After the fourth unanswered nudge, the run has 30 seconds to
show progress. The three-hour limit still applies. If other work on the Mac
slows a run down for 2 minutes, the run is void and redone first in line. No "the dog ate my GPU".

**4. The trophy cabinet.** Plain code, with no AI and no approval step, uploads the build and its record, reads it
all back to check it, and lists it under its round. The sandbox and the model are wiped. Tick **Celebrate uploads** on
the dashboard and your Mac plays a fanfare. You've earned it, and so has the model.

Want the long version? [How it works](../README.md#how-it-works), the [diagrams](ARCHITECTURE.md) and
[day-to-day use](USAGE.md).

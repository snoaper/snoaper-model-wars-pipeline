<!-- The Setup prompt beside "Keep results on this Mac" in the dashboard's Settings. Paste it into Claude Code, Codex
or another coding agent on the Mac that runs the pipeline. -->
I want my Snoaper Model Wars Pipeline to keep every result on this Mac and upload nothing. Please set it up that
way, check that nothing can be sent, and show me where my results are and how to look at them.

{{common}}

## What to do

1. **Choose it.** Post `{"publish": "off"}` to the settings API above. That also switches uploading off. Then
   `./mw upload status` should start `upload: not set up: uploading is off`.
2. **Check that nothing is sent.** The worker uploads a finished run only when `configured()` in `mwp/upload.py`
   says yes, and that needs uploading on. Read `_upload_status` in `mwp/worker.py` and confirm it. With publishing
   off, each finished run stays in `data/outbox/`, and its job in the dashboard says "waiting in the outbox".
   The pipeline still reads from the internet: the round prompts (from the catalog in Settings > Prompts from,
   snoaper.uk's by default) and new models (from ollama.com and Hugging Face). No result leaves this Mac.
3. **Show me where my results are:**
   - `data/outbox/<run id>/`: one folder per finished run. `run.json` has every recorded figure, `source.zip` is
     what the model built, `prompt.txt` is exactly what it was sent. The rest are listed in `docs/USAGE.md`, under
     "What `mw run` does".
   - `data/ledger.jsonl`: one line per run.
   - `data/test-runs/`: the pipeline's own test tasks. `data/not-sent/`: runs that didn't complete.
   - The dashboard's history lists every run with its time, tokens, speed, memory and cost.
4. **Tell me how to play a build.** Unzip its `source.zip` into a new folder outside the pipeline's folder, and open
   its `index.html` from the file in a private browser window. A model wrote that code, so treat it as untrusted:
   don't serve it from a server on localhost or 127.0.0.1, where its page could reach this Mac's engine APIs.
5. **Check the daily run.** `./mw schedule status` says whether the 06:00 run is installed (`./mw schedule install`
   puts it in). It finds new models, runs the queue and keeps everything here.
6. **Tell me two things to keep in mind:**
   - `data/` isn't in Git, so a backup of the pipeline's folder is the only other copy of my results.
   - If I later choose to publish, everything still waiting in `data/outbox/` is uploaded, and each local copy is
     deleted once the site has it stored and checked (`docs/UPLOAD.md`). To keep local copies as well, back up
     `data/outbox/` before switching.

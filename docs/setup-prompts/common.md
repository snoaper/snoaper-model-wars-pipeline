<!-- The part every setup prompt shares. mwp/setup_prompts.py puts it where a prompt says {{common}}, fills in
{{folder}}, {{dashboard}}, {{repo}} and {{now}}, and leaves these comments out. -->
## About the pipeline

- It's in this folder on my Mac: `{{folder}}`
- Its source is public: {{repo}}
- It runs AI models on this Mac (Codex CLI on exo or Ollama), one job at a time, in a sandbox, and records every run.
- Before you change anything, read `README.md`, `docs/USAGE.md` and `docs/UPLOAD.md`. `./mw --help` lists the commands.
- The dashboard is at {{dashboard}}/. The Snoaper Model Wars Pipeline app shows the same page. Its **Settings**
  button has **Where results go**, with the three choices: keep results on this Mac, publish to my own Cloudflare,
  or publish to my own website.
- Settings are kept in `data/settings.json`. Change them through the dashboard's API, which checks them the same way
  the Settings panel does:

  ```bash
  curl -s -X POST {{dashboard}}/api/settings -H 'X-MWP-Dashboard: 1' -H 'Content-Type: application/json' -d '{"publish": "off"}'
  ```

  `curl -s {{dashboard}}/api/settings` shows them. Changing where results go always switches uploading off; it's
  turned on again by that choice's own last step.

What's set now on this Mac:

{{now}}

## Rules

- Never print, copy, log or ask me for a token or password. The upload token lives only in the macOS Keychain. Only
  its fingerprint (a sha256) is ever shown, and that's all a Worker needs.
- Never put a token, an account id or a database id in a file Git tracks. `data/` and `site-worker/*.local.toml`
  stay on this Mac (see `.gitignore`).
- Don't change the run sandbox or its checks (`mwp/sandbox.py`, `mwp/proxy.py`, `isolation-block.txt`). Don't stop
  a run that's going: `./mw status` says whether one is. A settings change applies from the next run.
- Sign-ins, approvals, one-time codes, payment details and anything that costs money are mine to do. Tell me exactly
  what to press, then wait. If macOS asks whether the pipeline may use a Keychain item, that's mine to answer too
  (**Always Allow** keeps the daily run from stopping at the question).
- If you change code, run the tests listed under "Tests" in `README.md`, and `./mw selftest`. Tell me what passed.
- When you're done, tell me in plain words what's set up, what you checked, and anything left for me to do.

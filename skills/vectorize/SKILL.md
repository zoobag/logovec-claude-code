---
name: vectorize
description: Vectorize logos and raster graphics with the Logovec API and save print-ready SVG, PDF or AI files with Pantone spot colors. Use when the user wants to vectorize or trace a logo, image or scan (PNG, JPG, WebP, GIF, BMP, TIFF, HEIC, PDF, AI), convert a raster graphic to SVG, PDF, AI or another vector format, prepare a print file with spot colors, set or match Pantone colors, change the colors or the width of a vectorized logo, check Logovec credits, or connect (log in to) a Logovec account.
compatibility: Claude Code with network access to logovec.com and python3 (3.9 or newer). Needs a Logovec account, connected with the login command in the browser or with an API key in the environment variable LOGOVEC_KEY. Does not work in claude.ai or Claude API skills, which cannot reach logovec.com.
allowed-tools:
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" status *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" login *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" samples *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" estimate *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" preview *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" job *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" pantone *)'
  - 'Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" export *)'
---

# Logovec: vectorize logos and graphics

The script `scripts/logovec.py` talks to the Logovec REST API (`https://logovec.com/v1`). It
uploads the image itself, waits for the result and saves the files on disk. You only read its
JSON output. Answer the user in their language.

## How to run the script

Always run exactly this form, one command per Bash call:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/logovec.py" <command> [arguments]
```

- No `cd`, pipes, redirects, `&&`, `;` or environment variables in front. Otherwise the command
  no longer matches the pre-approved free commands and the user gets extra permission prompts.
- The output is one JSON object. With `"ok": false`, read `error.code`, `error.detail` and
  `error.hint`. Exit code 0 means success, 1 an error of the API, network or job, 2 a usage
  error (wrong call, missing key, confirmation needed), 130 an interruption.
- Keep the default `--timeout` (90 seconds). It ends the command before the Bash tool's 2-minute
  limit; a longer job answers `timeout` with `job_id` and you continue with the command in
  `error.hint`.

## Rules

1. **Never open images yourself**, neither the input image nor the preview or the result files:
   no Read tool, no other viewer. The script uploads and downloads them. Only when the user
   explicitly asks you to look at a result may you open it, and first tell them that the image
   is then sent to Anthropic as part of the conversation.
2. **Never show, store or ask for the API key.** Do not ask the user to paste it into the chat
   and do not write it into any file. Never read, print, copy or change the files
   `credentials.json` and `pending-login.json` (in `~/.config/logovec`,
   `$XDG_CONFIG_HOME/logovec` or `%APPDATA%\logovec`) or `~/.claude/settings.json`, not even to
   check them: `status` tells the mode, `key_prefix` and `key_source`, and the script never
   prints the key. If the key is missing, offer the login (see Login); `LOGOVEC_KEY` is the
   alternative the user sets up themselves. On `credentials_insecure`, pass on the hint and
   never change the file's permissions yourself. Never open the login page with a browser tool and
   never confirm a code for the user: only the user confirms, in their own browser.
3. **Start with `status`**, then use **`preview`** by default: it is free up to 200 previews and
   color estimates per day. Show the palette and the path of the preview PNG; the user opens the
   PNG themselves.
4. **Costs need an explicit yes.** In live mode `vectorize` and `unlock` cost 1 credit (no
   charge if the same image was already unlocked in the account and its result has not
   expired), `paid-preview` and `paid-estimate` cost credits beyond the free allowance (see
   below). Before running them, tell the user the cost and the available credits from
   `status`, ask, and only after a clear yes repeat the command with `--yes`. Never add `--yes`
   on your own. A yes covers only what the user agreed to (the named images and their cost);
   ask again for anything else. The same applies when a command answers
   `confirmation_required`.
5. **Pantone names are non-binding suggestions.** Mark estimated names as estimates
   (`spot_name_source: "estimated"`, every entry of `pantone_suggestions`) and recommend
   checking them against a physical color guide or a proof before printing. Names the user
   gives (`"customer"`) go into the files as they are.
6. **Test keys** (`mode: "test"`) never cost anything, but give vector files only for the
   sample images (`samples`); own images give a preview and palette only. Say so instead of
   retrying. Jobs of a test key cannot be unlocked with a live key (the live key gets
   `not_found`); after switching to a live key, run `preview` again and unlock that job.
7. **After `timeout` or `interrupted`, never start a new job** with other options. Continue with
   the `job … --wait --download` command from `error.hint` (free). Running exactly the same
   command again is also safe: it finds the same job within 24 hours and does not charge twice.
8. Delete jobs only when the user asks (`delete`).

## Workflow

1. `status`: mode (test or live), credits, free previews left. On `key_missing`, offer the
   login (see Login).
2. `preview <image> [options]`: pass formats, width, colors and other options already here if
   the user named them, because `unlock` keeps the settings of the preview.
3. Present the result: a short table of the palette (`id`, `hex`, `area_pct`, `spot_name` with
   its source, the best Pantone suggestion with `delta_e` and `level`), `image_kind`,
   `quality.score`, the preview path from `downloads`, the job id and that a preview expires
   after 24 hours.
4. Files wanted:
   - Live key: ask as in rule 4, then `unlock <job> --yes --out <out_dir of the preview>`.
   - If the user wants files without a preview and has already confirmed the cost:
     `vectorize <image> --yes [options]`.
   - Test key: explain rule 6; offer `samples --download all` to try the full flow.
5. Changes after unlocking are free: `export <job> ...` (colors, Pantone names, formats, width,
   color output). Pass `--out` with the same folder.
6. Report the saved paths from `downloads`, `credits_charged` and any `warnings`.

## Login

The login connects this computer to the user's Logovec account in the browser and saves a new
API key in the credentials file. The key never appears in the output.

1. Ask whether to connect now. By default it creates a live key (uses credits only with the
   user's yes, rule 4); with `--test` a free test key (files only for the sample images).
   `--name NAME` names the key in the account (default "Claude Code").
2. Run `login` (or `login --test`). It ends at once with `user_code`, `verification_uri_complete`,
   `verification_uri` and `expires_at`, and opens the browser if it can (`browser_opened`).
3. The user does not see the output of the script (the tool output is collapsed). So first
   write, as plain text in your reply: the link `verification_uri_complete` and the code
   `user_code`. Ask them to check that the page in the browser shows the same code and to
   confirm only if they started this login themselves. If `browser_opened` is false, they open
   the link themselves (another device works too) or go to `verification_uri` and type the code.
   If they sign in on that page with the email link, they type the code there again.
4. Only after that text, run `login --wait`. The first call waits up to 10 seconds, later ones
   up to 90. On `authorization_pending`, write the link and the code again as plain text, then
   run `login --wait` again, until `status` is `logged_in` or the code expires (`expires_at`,
   10 minutes). Do not start a new `login` while the code is still valid.
5. On `logged_in`, tell the user the mode, the key name, `key_prefix` and, as a plain fact,
   `approved_by` (the account that confirmed the code), so they can check it is theirs; you
   cannot know their address, so do not guess. Then run `status`. Only if the user says it is
   not their account, someone else confirmed the code: offer `logout` at once. On
   `access_denied`, `expired_token` or `invalid_grant` the login is over; offer a new `login`
   and ask first.
6. A `warnings` entry says when `LOGOVEC_KEY` is set: it takes precedence over the credentials
   file until the user removes it and restarts Claude Code. Tell the user. A key an earlier
   `login` saved is revoked after the new login (`previous_key`); a key the user wrote into
   the file by hand stays valid, and a warning says so.
7. Run `logout` only when the user asks: it revokes the saved key at Logovec and deletes the
   credentials file. With a key from `LOGOVEC_KEY` only it changes nothing; pass on its `hint`.

## Commands

| Command | Costs | Purpose |
| --- | --- | --- |
| `status` | free | Mode, credits, plan, free previews, links |
| `login [--test] [--name NAME] [--no-browser]` | free | Starts the login in the browser; ends at once with link and code |
| `login --wait` | free | Waits up to 10 s (first call) or 90 s for the confirmation and saves the key; repeat while `authorization_pending` |
| `logout` | free | Revokes the saved key and deletes the credentials file (only when the user asks) |
| `samples [--download NAME\|all] [--out DIR]` | free, no key | Sample images that give full files with a test key |
| `estimate <image> [--pantone-library L]` | free up to 200/day | Palette with three Pantone suggestions per color, no vector file |
| `preview <image> [options]` | free up to 200/day | Preview PNG (raster) and palette; saved as `<name>_preview.png` |
| `vectorize <image> [options] --yes` | 1 credit (live) | Full result; downloads all files |
| `unlock <job> --yes` | 1 credit (live) | Turns a preview into the full result and downloads the files |
| `paid-preview <image> [options] --yes`, `paid-estimate <image> --yes` | credits beyond 200/day (live) | Like `preview` and `estimate`, only after the user agreed to pay |
| `export <job> [changes]` | free | New colors, names, formats or width for an unlocked job |
| `job <job> [--wait] [--download]` | free | Status, palette and files of a job |
| `pantone <query> [--pantone-library L] [--limit N]` | free | Search Pantone names, e.g. `286` or `warm red` |
| `delete <job>` | free | Deletes the job and its files at Logovec right away |

`<image>` is a local file or an http(s) URL that Logovec downloads itself. Files are saved in
`<name>-logovec/` next to the image (for job commands in the working directory) or in `--out`.
Existing files are never overwritten; new ones get `-2`, `-3` and so on, and a file that is
already there with the same content is reused.

`preview` and `estimate` never charge on purpose: once the free 200 per day are used up (the
allowance is shared by all live keys of the account), they stop with `confirmation_required`.
Beyond that a live key pays 1 credit per started block of 10 calls. Ask the user, and only after
a clear yes run the same arguments with `paid-preview` or `paid-estimate` plus `--yes`. A
`warnings` entry tells you when only a few free calls are left; mention it.

## Options of `preview`, `paid-preview` and `vectorize`

| Option | Values (API default) |
| --- | --- |
| `--formats` | `svg`, `pdf`, `ai`, `zip`, comma-separated (`pdf,svg`); ZIP holds SVG, PDF, AI and a color report |
| `--color SPEC` | Given color, up to 16, repeatable: `"#2244AA"`, `"#FFFFFF=White"` (hex with spot name), `"PANTONE 286 C"` or `286c`, `"PANTONE 286 C=#2244AA"` (own screen color) |
| `--color-strategy` | `exact` (only the given colors) or `anchor` (given colors replace the nearest, the rest is estimated) |
| `--color-output` | `spot` (every color a spot color), `cmyk` or `rgb` (only named colors as spot colors) |
| `--pantone-library` | `coated` or `uncoated` |
| `--max-colors` | 1 to 64 (auto) |
| `--detail` | `low`, `medium`, `high` (`medium`) |
| `--layering` | `stacked` or `cutout` (no overlap) |
| `--background` | `auto` (white becomes transparent unless the image already has transparency), `transparent`, `keep`, `white_ink` (white as its own ink) |
| `--text` | Only PDF and AI with text: `outline` (text to outlines) or `keep` |
| `--width-mm` | Width of PDF and AI, 5 to 10000 mm (100) |
| `--solid-gradients` | Gradients as solid areas, for plotters and screen printing |
| `--filename` | Name of the downloads without extension |
| `--metadata KEY=VALUE` | Own reference such as an order number, repeatable |
| `--timeout` | Seconds to wait in total (90); keep the default |
| `--out` | Folder for the downloads |
| `--yes` | Only `vectorize`, `paid-preview`: confirms a cost the user has agreed to |

A PDF or AI with text or vectors stays vector: the result is a print file (PDF/X-4, CMYK) with
text converted to outlines. SVG is not available for it; use `pdf`, `ai` or `zip`.

## Options of `export`

Palette ids (`c1`, `c2`, …) come from the job's palette.

| Option | Effect |
| --- | --- |
| `--recolor c1=#RRGGBB` | New color; the same color for two ids merges them |
| `--pantone c1=NAME` | Pantone name from the library, e.g. `c1=286C`; sets color and name |
| `--spot-name c1=NAME` | Free spot color name; `c1=` (empty) removes the name |
| `--remove c2` | Deletes the color; what lies beneath becomes visible |
| `--formats`, `--width-mm`, `--color-output`, `--pantone-library` | As above |
| `--solid-gradients` / `--no-solid-gradients` | Switch solid gradients on or off |

## Errors and what to do

| `error.code` | What to do |
| --- | --- |
| `key_missing` | Offer the login (see Login); `LOGOVEC_KEY` is the alternative (Setup) |
| `key_invalid`, `unauthorized`, `key_revoked` | Follow `hint`: a key from the credentials file needs a new `login`, a key from `LOGOVEC_KEY` a new key in the variable |
| `credentials_invalid` | The credentials file is damaged; offer a new `login` (replaces it) or `logout` (deletes it) |
| `authorization_pending` | The user has not confirmed yet; show link and code again and run `login --wait` again |
| `access_denied`, `expired_token`, `invalid_grant` | The login is over (denied, expired or already used); offer a new `login` |
| `login_not_started`, `login_invalid` | No login is running; start with `login` |
| `invalid_response` | The API answered unexpectedly; tell the user and do not work around it |
| `api_host_not_allowed` | `LOGOVEC_API_URL` points to another host; tell the user, never work around it |
| `confirmation_required` | Tell the cost and balance, ask, then run the command named in `hint` with `--yes` |
| `insufficient_credits` | Credits are bought at the link in `hint` (business customers only); a preview stays free |
| `test_mode_restricted` | Test keys give files only for the sample images |
| `free_quota_exceeded` | The test key's 200 free calls for today are used up; do not retry before `resets_at` in `status` |
| `rate_limited` | Wait `retry_after_s` seconds, then try again once |
| `too_many_jobs` | Five jobs are running; wait for one with `job <job> --wait`, then try again |
| `timeout`, `interrupted` | The job may still be running; run the command in `hint` (rule 7) |
| `unknown_pantone` | Offer the names in `suggestions` or search with `pantone` |
| `unsupported_image`, `too_large`, `file_not_found` | PNG, JPG, WebP, GIF, BMP, TIFF, HEIC, PDF or AI up to 25 MB |
| `font_missing` | The PDF needs embedded fonts or text as outlines (font name in `detail`) |
| `vector_unsupported`, `too_many_pages`, `too_many_images` | Follow `hint`: one page only, or export the logo as PNG and vectorize that |
| `unavailable` | As a file warning: the format does not exist for this job (use pdf, ai or zip). From `export`: upload the image again |
| `job_not_unlocked` | Unlock the preview first (costs, see rule 4) |
| `not_found` | Wrong or expired job (previews 24 hours, results 30 days) or other key mode (rule 6) |
| `estimate_timeout` | Try once more after a few seconds; it counts towards the free allowance again |
| `network_blocked`, `network_error` | The sandbox or network blocks logovec.com; see Setup |
| `write_failed` | Choose a writable folder with `--out`; for `login` follow `hint` (the sandbox may block `~/.config/logovec`) |

## Setup

1. Connect the account with the login (see Login): you run `login`, the user confirms in the
   browser.
2. Alternative for servers and CI, which the user sets up themselves (never do it for them):
   create an API key at the page in `links.api_keys` of `status` (or in `hint`), a test key to
   try it for free or a live key for own images, and set it as `LOGOVEC_KEY`, either in the
   shell profile (`export LOGOVEC_KEY=...` in `~/.zshrc` or `~/.bashrc`) or in
   `~/.claude/settings.json` under `"env"`. Then restart Claude Code.
3. With the Claude Code sandbox on, the user allows `logovec.com` under
   `sandbox.network.allowedDomains` in `~/.claude/settings.json`, and for the login writing to
   `~/.config/logovec` under `sandbox.filesystem.allowWrite`, or runs the login once in a
   terminal (command in `hint` of `write_failed`).
4. Credits are sold to businesses only, at the page in `links.buy_credits` of `status`.

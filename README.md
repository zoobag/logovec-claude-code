# Logovec for Claude Code

[Deutsch](README.de.md)

Vectorize logos and raster graphics with [Logovec](https://logovec.com) right from Claude Code:
print-ready SVG, PDF and AI files with Pantone spot colors, a width in millimeters and free
color changes. This repository is a Claude Code plugin and its marketplace at the same time.

Ask Claude for example:

- "Vectorize `logo.png` as PDF and SVG, 80 mm wide."
- "Which Pantone colors does `badge.jpg` have?"
- "Make `c2` PANTONE 186 C and export the logo as AI."

Claude first creates a free preview and shows you the palette; vector files cost one credit and
Claude asks you before spending it.

## Requirements

- Claude Code (terminal, desktop app or IDE) with internet access to `logovec.com`.
- `python3`, version 3.9 or newer. Most Linux systems have it. On macOS it comes with the Xcode
  Command Line Tools (`xcode-select --install`; without them `python3` only opens an installer)
  or from [python.org](https://www.python.org/downloads/). On Windows (not tested yet),
  install Python and make sure `python3` runs in Claude Code's shell.
- A Logovec account. Claude connects it in the browser; no key to copy.

## Install

In a Claude Code session:

```text
/plugin marketplace add zoobag/logovec-claude-code
/plugin install logovec@logovec
```

Or from the shell:

```bash
claude plugin marketplace add zoobag/logovec-claude-code
claude plugin install logovec@logovec
```

Then run `/reload-plugins` or start a new session. The skill is called `/logovec:vectorize`;
Claude also uses it on its own when you ask for a vectorization.

Updates: `claude plugin update logovec@logovec` or `/plugin` → Installed → Update now. The
plugin has a fixed version number, so an update arrives with a new version. Auto-update is off by
default for third-party marketplaces; switch it on under `/plugin` → Marketplaces.

## Connect your account

Ask Claude "Connect Logovec", or just start with a vectorization. Claude runs the login:

1. Your browser opens the Logovec page for the login, and Claude shows you the link and a code
   (the link also works on another device). Sign in there if needed; if you sign in with the
   email link, type the code from the chat on the page.
2. Check that the page shows the same code as Claude in the chat, for example `BCDF-GHJK`, and
   confirm. Only confirm a login you started yourself. The application name on the page is
   chosen by the program and not verified.
3. Claude waits for the confirmation and saves a new API key in
   `~/.config/logovec/credentials.json` (`$XDG_CONFIG_HOME/logovec/` if set to an absolute path,
   on Windows `%APPDATA%\logovec\credentials.json`), readable only by you. The key never appears
   in the chat. Claude tells you which account confirmed the code (`a…@example.com`); if that is
   not you, log out right away. Logovec also emails you about every key created this way.

The key is called "Claude Code" in [Account → API keys](https://logovec.com/en/account/api) and
can be revoked there at any time. By default the login creates a **live key** for your own
images, which uses credits. For a free try ask for a **test key** ("connect Logovec with a test
key"): vector files then only for the sample images, your own images give a preview and palette.

To disconnect, ask Claude to log out of Logovec: `logout` revokes the key and deletes the file.
Claude is told to ask you first; whether Claude Code itself asks depends on your permission
mode (not in auto mode or with broad allow rules). Logging in again revokes the key an earlier
login saved; a key you wrote into the file yourself stays valid.

The login also works in a terminal without Claude:

```bash
python3 skills/vectorize/scripts/logovec.py login          # prints link and code, opens the browser
python3 skills/vectorize/scripts/logovec.py login --wait   # waits up to 10 s, then 90 s; repeat until done
```

### Alternative: API key in `LOGOVEC_KEY` (servers, CI)

Where no browser is at hand, set a key yourself:

1. Sign in at [logovec.com](https://logovec.com) and open
   [Account → API keys](https://logovec.com/en/account/api).
2. Create a key:
   - **Test key** (`lv_test_…`): free, for trying it out. Vector files only for the sample
     images; your own images give a preview and palette.
   - **Live key** (`lv_live_…`): for your own images, uses credits.
3. Set the key as the environment variable `LOGOVEC_KEY`, in one of two ways:
   - In your shell profile (`~/.zshrc` or `~/.bashrc`):

     ```bash
     export LOGOVEC_KEY="lv_live_..."
     ```

   - Or in your user settings `~/.claude/settings.json`:

     ```json
     {
       "env": { "LOGOVEC_KEY": "lv_live_..." }
     }
     ```

     Use the user settings only, never a project's `.claude/settings.json` that gets committed.
4. Restart Claude Code and ask "Logovec status".

`LOGOVEC_KEY` takes precedence over the credentials file. Never paste a key into the chat;
Claude is told not to ask for it and not to read the credentials file.

Optional: `LOGOVEC_API_URL` changes the API address (default `https://logovec.com/v1`); it may
only point to `logovec.com` or `localhost`, because a project can set
environment variables too and must not redirect your key. The credentials file has the fields
`api_key` and, when not the default, `base_url` (any https address, since key and address come
from the same file); you may also write it yourself, but keep it private (`chmod 600`): the
script ignores a credentials file that other users can read or that belongs to someone else
(`credentials_insecure`), just as a relative `XDG_CONFIG_HOME`, so that a project cannot slip
in its own file.
`LOGOVEC_NO_BROWSER=1` keeps the login from opening a browser.

## Sandbox

If you use the Claude Code sandbox, allow `logovec.com` in `~/.claude/settings.json`, and
writing to `~/.config/logovec` for the login:

```json
{
  "sandbox": {
    "network": { "allowedDomains": ["logovec.com"] },
    "filesystem": { "allowWrite": ["~/.config/logovec"] }
  }
}
```

Instead of the second entry you can run the login once in a terminal (see above).
`logovec.com` is the only host the plugin needs, for the login, the API and the downloads.
Files are saved in a folder `<name>-logovec/` next to the image, or where `--out` points. The
sandbox lets Claude write in the working directory; for other places allow them or use `--out`.

## Costs

- **Test keys** never cost anything.
- **Previews and color estimates** are free up to 200 per day, shared by all live keys of your
  account. Beyond that, a live key pays 1 credit per started block of 10 calls; the script then
  stops and Claude asks first.
- **Full result** (`vectorize` or `unlock`): 1 credit per image, with all formats, color changes
  and downloads for 30 days. The same image costs nothing again while its result is valid. Failed
  jobs cost nothing.
- **Changes** to colors, formats or width (`export`) are free.
- Claude asks before every credit. The skill pre-approves only the free commands, and only in
  the turn in which it is invoked, so depending on your permission mode Claude Code also asks
  before `vectorize`, `unlock`, `paid-preview` and `paid-estimate`. In auto mode, with a broad
  allow rule such as `Bash(python3 *)` or with permission checks turned off it does not; then
  only Claude's own question protects your credits. In later turns Claude Code may also ask
  before the free commands.
- An interrupted or timed-out command never costs twice: the same command finds the same job
  again within 24 hours.
- Credits are sold to businesses only, with net prices:
  [logovec.com/en/credits](https://logovec.com/en/credits).

## Privacy

- The script `logovec.py` sends your image directly from your computer to Logovec, whose
  servers are in the EU. It does not go through Claude or Anthropic; Claude only sees the
  script's text output (palette, file paths, job status).
- Claude does not open your images on its own. If you ask Claude to look at a result, the image
  is sent to Anthropic as part of the conversation.
- With an image URL, Logovec downloads the image from that address.
- Logovec keeps previews and the results of test keys for 24 hours, results of live keys for
  30 days; ask Claude to delete a job to remove it at once. Details: [privacy policy](https://logovec.com/en/privacy).
- The key only goes to `logovec.com` as an `Authorization` header, never to download links, and
  is never printed. The login sends no key; it sends the key name ("Claude Code" or your
  `--name`) and the mode. Besides the image with its file name (not the folder) and your
  settings, the script sends only the user agent `logovec-claude-plugin/<version>` and your
  language (German or English).

## Where it works

Only in Claude Code with internet access. It does not work in claude.ai or in skills on the
Claude API: they run in an environment that cannot reach `logovec.com`.

## Use the skill without the plugin

Copy the folder `skills/vectorize` to `~/.claude/skills/vectorize` (for all projects) or to
`.claude/skills/vectorize` in a project:

```bash
git clone https://github.com/zoobag/logovec-claude-code.git logovec-claude
cp -R logovec-claude/skills/vectorize ~/.claude/skills/vectorize
```

The skill is then called `/vectorize`. Updates are manual: copy the folder again.

## The script on its own

`skills/vectorize/scripts/logovec.py` also works in a terminal. Every command prints one JSON
object; the exit code is 0 on success, 1 for an error of the API, network or job and 2 for a
usage error.

| Command | Purpose |
| --- | --- |
| `status` | Mode, credits, free previews |
| `login [--test] [--name NAME] [--no-browser]` | Start the login in the browser; prints link and code |
| `login --wait` | Wait up to 90 s for the confirmation and save the key |
| `logout` | Revoke the saved key and delete the credentials file |
| `samples [--download all]` | Sample images for test keys |
| `estimate <image>` | Palette with Pantone suggestions (free, never charges) |
| `preview <image> [options]` | Preview PNG and palette (free, never charges) |
| `paid-preview`, `paid-estimate` … `--yes` | The same beyond the free 200 per day (credits with a live key) |
| `vectorize <image> [options] --yes` | Full result (1 credit with a live key) |
| `unlock <job> --yes` | Turn a preview into the full result (1 credit with a live key) |
| `export <job> [changes]` | Change colors, names, formats or width (free) |
| `job <job> [--wait] [--download]` | Status and files of a job |
| `pantone <query>` | Search Pantone names |
| `delete <job>` | Delete a job and its files at Logovec |

`python3 skills/vectorize/scripts/logovec.py <command> --help` lists all options. Pantone names
and suggestions are non-binding; check them against a physical color guide or a proof before
printing. PANTONE® is a registered trademark of Pantone LLC.

## Development

```bash
claude --plugin-dir .                                         # load the plugin for one session
claude plugin validate . --strict                             # check plugin and skill
claude plugin validate .claude-plugin/marketplace.json --strict
python3 -m pytest tests                                       # tests against a local fake API
uvx ruff check . && uvx ruff format --check .                 # lint and format
uvx --with pytest mypy --strict skills tests                  # types
```

The tests need pytest and nothing else and run on Linux and macOS;
`LOGOVEC_TEST_PYTHON=/usr/bin/python3` runs the commands with another Python. They never open a
browser and write the credentials file only below a temporary `XDG_CONFIG_HOME`. For a test server on
your own machine set `LOGOVEC_API_URL=http://localhost:<port>/v1`, and for the login also
`XDG_CONFIG_HOME` to a test folder, so that your real login stays untouched.

The plugin is developed in Logovec's main repository and copied here for each release, so changes
made only here would be overwritten. Please report bugs and ideas as a GitHub issue or to
info@logovec.com.

## License

MIT, see [LICENSE](LICENSE). The license covers this plugin, not the Logovec service: using the
API is subject to the [terms](https://logovec.com/en/terms).

CODEX POOL PROFILES
===================

Download the portable archive for your OS and CPU from the latest release.
  https://github.com/DavidVoitenko/codex-pool-profiles/releases/latest

Read the full guides in 15 languages.
  https://github.com/DavidVoitenko/codex-pool-profiles/tree/main/src/codex_pool_profiles/guides

A local desktop manager for your Codex CLI and OpenAI API project profiles.
It is an independent project. OpenAI operates the official Codex client and API.

Open the app
------------
Download the archive for your operating system and CPU from GitHub Releases,
extract it, and open the codex-pool executable. On macOS you can open
Start.command from the extracted archive. A graphical session opens your default
browser. If the browser does not open, use codex-pool panel-link in the same
profile directory to get a private browser URL. Keep that link on this device.
In a portable archive, run commands from its directory as ./codex-pool on macOS
or Linux, and .\codex-pool.exe in Windows PowerShell. Use another terminal while
the panel is running. The panel and profile database work without a provider account.

On a Mac with Apple Silicon, choose macos-arm64. On an Intel Mac, choose
macos-x64. On Linux, x86_64 maps to x64 and aarch64 maps to arm64. On Windows,
use the System type shown in Settings to choose Windows x64 or Windows ARM64.

Check the downloaded archive against its .sha256 file on the release page.
Replace FILE with the chosen archive name.

  shasum -a 256 FILE
  sha256sum FILE
  Get-FileHash FILE -Algorithm SHA256

The commands above are for macOS, Linux and Windows PowerShell respectively.

For the source build, use Python 3.11 or later in a virtual environment:

  git clone https://github.com/DavidVoitenko/codex-pool-profiles.git
  cd codex-pool-profiles
  python -m pip install .
  codex-pool serve --open

The source launchers are Start.cmd (Windows), Start.command (macOS), and
Start.sh (Linux). On Linux you can run ./Start.sh in a terminal if the file
manager does not launch scripts on click. Portable binaries are provided
without a Windows publisher signature or Apple notarization. Follow local OS
rules for running downloaded software.

Codex sign-in and interactive use
---------------------------------
Install the official Codex CLI from https://learn.chatgpt.com/docs/cli before
using Sign in. Create a profile and choose Sign in to open its official browser
flow. Codex stores credentials for its separate CODEX_HOME through the system
keyring. Availability depends on the system keyring and installed CLI. Check
sign-in status after completing the flow.

Use these commands for an interactive terminal profile:

  codex-pool add personal --label Personal
  codex-pool login personal
  codex-pool status personal
  codex-pool run personal

On macOS the app checks standard Homebrew locations, then PATH. To select a
different official executable, start with --codex-path pointing to it. The app can also take that path from CODEX_POOL_CLI.
The --device-auth option uses the official device flow from an interactive
terminal, subject to your account or organization settings. Stop and reopen an
existing panel to apply a different port, executable path or environment. After
reopening, run connection again to retrieve the current local API token.

Use a custom profile directory
-------------------------------
Replace PRIVATE_DIR with a folder outside the source checkout. Global
options such as --data-dir, --port and --codex-path come before the
subcommand. Use --open after serve.

  codex-pool --data-dir "PRIVATE_DIR" --port 0 serve --open
  codex-pool --data-dir "PRIVATE_DIR" panel-link
  codex-pool --data-dir "PRIVATE_DIR" connection

The public app keeps its own profile store. Use official sign-in for each
selected profile. Keep database and credential files outside shared folders,
source checkouts and archives. The source and portable archives include
examples/response.json. A wheel installation uses your own request files.

Connect an API client
---------------------
A ChatGPT sign-in and an OpenAI Platform project API key are separate. Set a
session key in the panel for the chosen profile, or configure the name of an
environment variable that contains its project key. A session key stays in
memory until it is cleared or the server stops. API client authentication uses
a separate local bearer token.

  codex-pool connection

Use the returned base_url and api_key in your local client. Every request needs
X-Codex-Pool-Profile with a profile ID you chose. With your current port and
local token, list available models:

  curl http://127.0.0.1:PORT/v1/models -H "Authorization: Bearer LOCAL_TOKEN" -H "X-Codex-Pool-Profile: personal"

Choose a model from that response and replace the example model ID before a
Responses API request. This request may incur OpenAI Platform charges:

  curl http://127.0.0.1:PORT/v1/responses -H "Authorization: Bearer LOCAL_TOKEN" -H "X-Codex-Pool-Profile: personal" -H "Content-Type: application/json" --data-binary "@examples/response.json"

In Windows PowerShell, use curl.exe for these examples. The gateway returns
non-streaming JSON, forwards errors such as 429 for the selected project, and
keeps the selection for the complete request. Authorization is for a trusted
local client. Keep the token and local endpoint on this device. The default
profile directory belongs to this application. Use a private local folder when
overriding it with --data-dir, and pass that option before the subcommand. On
Windows, connection tokens are stored with user-scoped DPAPI protection. Stop
the previous instance before opening an updated binary. Stop the panel from the browser or with Ctrl+C in its terminal.

Languages and checks
--------------------
Run codex-pool guide ru to read the Russian quick start. The panel and quick
starts support en, ru, uk, es, pt, de, fr, it, pl, nl, sv, tr, hi, fil, and id.
Run python -m unittest discover -s tests for offline tests.

OpenAI service terms: https://openai.com/policies/services-agreement/
Codex sign-in: https://learn.chatgpt.com/docs/auth
API keys: https://developers.openai.com/api/docs/guides/api-keys

MIT license. Published by Davyd Voitenko.

The GitHub Actions python-source artifact is the distribution tarball. Its
filesystem ownership and timestamps are normalized before upload.

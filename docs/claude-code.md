# Automatic visual checks in Claude Code

Install the ViewTrace hook in a LiveSpec project when you want Claude Code to compare the running application after each tool call that changes its visual inputs. LiveSpec records which design was approved and ViewTrace compares against that revision. Use a rendered export from any design tool supported by the [reference import workflow](../README.md#review-your-application).

## Prepare the project

1. Follow [the normal ViewTrace workflow](../README.md#review-your-application) to prepare the cases and render the approved reference. Use the same profile for the reference and the product.
2. In the feature spec's `## Screens` table, link the actual approved PNG with a spec-relative Markdown link. Set `Revision` to its SHA-256 and `Approval` to the record that covers it. Each rendered case must match its screen, state, variant and profile. Use `default` or leave the variant blank for the default variant.
3. Make an isolated app server command that prints a newline-terminated JSON object with `url` (its loopback origin) and `build` (its independently computed build identity) as its first stdout line. The server must serve that identity in `X-ViewTrace-Build`. See [the fixture server](../examples/folder/product/server.py) and [the web runner guide](../runners/web/README.md#product-scenario).

Use a trusted project and a test server with synthetic data. Installation authorizes the command arrays in the configuration to run locally when Claude Code changes a watched file.

## Activate locally

Save a config such as `visual-hook.json` in the project. Set the paths and commands for your application.

```json
{
  "schema_version": 1,
  "spec": ".specs/features/001-checkout/spec.md",
  "watch": ["src/**/*.tsx", "src/**/*.css", "public/**/*.svg", "scripts/visual-server.py"],
  "server": ["python3", "-u", "scripts/visual-server.py"],
  "browser": ["viewtrace-web"],
  "prepared": "visual/prepared",
  "rendered": "visual/rendered",
  "scenario": "visual/scenario.json",
  "profile": "visual/profile.json"
}
```

- Paths and watch patterns are relative to the project root. Watch the inputs that affect the rendered interface and omit outputs, caches and evidence.
- Commands run from the project root as argument arrays. Use full executable paths where Claude Code has a different environment from your shell. For a custom Playwright cache, use `["env", "PLAYWRIGHT_BROWSERS_PATH=/path/to/cache", "/path/to/viewtrace-web"]`.
- See [Claude Code's local settings guide](https://code.claude.com/docs/en/settings) for the settings scope. Keep `.claude/settings.local.json` out of version control.

Run from the LiveSpec project root with your installed ViewTrace CLI.

```sh
viewtrace claude-code install --config visual-hook.json
```

Open a new local Claude Code session at that root. The command installs three project-local entries alongside existing hook settings. Reinstalling the same configuration leaves the settings unchanged. After editing the config, run install again to authorize the revised commands and inputs.

## Inspect or disable

After Claude Code modifies watched inputs through Edit, Write or Bash, it receives the ViewTrace verdict and report path. Filesystem edits outside Claude Code do not trigger this hook. Keep visual edits in one Claude Code session at a time. If another capture is already running, the hook reports that the check is unavailable. If an approval is withdrawn, no capture runs. If an approved image or rendered reference is missing or changed, Claude Code receives an error. Accept a new reference through the LiveSpec approval workflow before verifying against it.

Reports are stored under `${XDG_STATE_HOME:-$HOME/.local/state}/viewtrace/claude-code`. Each capture has its own output directory and can be replayed with [ViewTrace verify](../README.md#review-your-application).

```sh
viewtrace claude-code uninstall
```

Uninstall removes the ViewTrace entries and preserves other Claude Code settings and prior reports. Restart Claude Code to reload the settings.

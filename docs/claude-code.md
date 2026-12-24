# Automatic visual checks in Claude Code

Install the ViewTrace hook once in your Claude Code user settings when you want Claude Code to compare the running application after each tool call that changes its visual inputs. LiveSpec records which design was approved when it is present. For a standalone project, a version 2 configuration points to a local Markdown approval document with the same Screens table and checksums. ViewTrace compares against the approved revision. Use a rendered export from any design tool supported by the [reference import workflow](../README.md#review-your-application).

## Prepare the project

1. Follow [the normal ViewTrace workflow](../README.md#review-your-application) to prepare the cases and render the approved reference. Use the same profile for the reference and the product.
2. In the feature spec or standalone approval document's `## Screens` table, link the actual approved PNG with a spec-relative Markdown link. Set `Revision` to its SHA-256 and `Approval` to the record that covers it. Each rendered case must match its screen, state, variant and profile. Use `default` or leave the variant blank for the default variant.
3. Make an isolated app server command that prints a newline-terminated JSON object with `url` (its loopback origin) and `build` (its independently computed build identity) as its first stdout line. The server must serve that identity in `X-ViewTrace-Build`. See [the fixture server](../examples/folder/product/server.py) and [the web runner guide](../runners/web/README.md#product-scenario).

Use a trusted project and a test server with synthetic data. Project registration authorizes the command arrays in the configuration to run locally when Claude Code changes a watched file.

## Install once and register visual configurations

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

Install the hook once, from any directory. The same hook handles all registered projects.

```sh
viewtrace claude-code install-global
# From each trusted project root, as part of preparing its approved visual reference:
viewtrace claude-code register --config visual-hook.json
```

Open a new Claude Code session at any registered root. The global installation adds one handler for each of the three tool lifecycle events in the user settings. Each project registration only stores the configuration path and digest in the user registry; it does not install a hook. Unregistered projects are ignored. Registration also removes previous ViewTrace project-local entries. After editing the configuration, register it again to authorize the revised commands and inputs.

## Cover multiple views and profiles in one project

For a project with several visual scenarios, register a single version 2 configuration. Each
check owns its reference approvals, prepared cases, scenario and render profile. The scenario
may contain more than one view or state when the runner supports it. The same configuration
can combine independent runners and profiles.

```json
{
  "schema_version": 2,
  "watch": ["src/shared/**/*", "src/styles.css", "package.json"],
  "checks": [
    {
      "id": "checkout",
      "spec": ".specs/features/001-checkout/spec.md",
      "watch": ["src/checkout/**/*"],
      "server": ["python3", "-u", "scripts/visual-server.py"],
      "browser": ["viewtrace-web"],
      "prepared": "visual/checkout/prepared",
      "rendered": "visual/checkout/rendered",
      "scenario": "visual/checkout/scenario.json",
      "profile": "visual/checkout/profile.json"
    },
    {
      "id": "account",
      "spec": ".specs/features/002-account/spec.md",
      "watch": ["src/account/**/*"],
      "server": ["python3", "-u", "scripts/visual-server.py"],
      "browser": ["viewtrace-web"],
      "prepared": "visual/account/prepared",
      "rendered": "visual/account/rendered",
      "scenario": "visual/account/scenario.json",
      "profile": "visual/account/profile.json"
    }
  ]
}
```

- A change matching a check's own watch patterns triggers that check. Shared watch patterns
  at the top level trigger every check. Include transitive visual dependencies in the relevant
  patterns, or use a broad shared pattern when dependencies cannot safely be narrowed.
- Check IDs must be unique. For another screen, state or device profile, add its prepared
  cases and approved captures as another check when it requires its own scenario or profile.
  Review the configuration and run the same register command after changes.
- The hook reports each selected check independently, including unavailable or incomplete
  checks. A failed check does not discard the other selected results. Compare within each
  case using its tolerance in the prepared case manifest.
- Each check uses an isolated server and capture with bounded timeouts. The global hook has a bounded timeout for the maximum supported check count. Use tight per-group watch patterns
  and bundle compatible cases to avoid unnecessary captures.
- Existing version 1 configurations remain valid. Registering version 2 preserves unrelated Claude Code hooks.

## Inspect or disable

After Claude Code modifies watched inputs through Edit, Write or Bash, it receives the ViewTrace verdict and report path. Filesystem edits outside Claude Code do not trigger this hook. Keep visual edits in one Claude Code session at a time. If another capture is already running, the hook reports that the check is unavailable. If an approval is withdrawn, no capture runs. If an approved image or rendered reference is missing or changed, Claude Code receives an error. Accept a new reference through the project’s approval workflow before verifying against it.

Reports are stored under `${XDG_STATE_HOME:-$HOME/.local/state}/viewtrace/claude-code`. Each capture has its own output directory and can be replayed with [ViewTrace verify](../README.md#review-your-application).

```sh
viewtrace claude-code unregister
# To disable ViewTrace across all projects:
viewtrace claude-code uninstall-global
```

Global uninstall removes the ViewTrace entries and preserves other Claude Code settings and prior reports. Restart Claude Code to reload the settings.

The legacy project-local installation remains available with `viewtrace claude-code install --config visual-hook.json` after unregistering the project. Its matching removal command is `viewtrace claude-code uninstall`.

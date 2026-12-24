# ViewTrace

ViewTrace checks whether a web application looks and behaves as expected. Define a usage contract, provide an approved design reference, and capture the running product independently. ViewTrace reports differences per case and lets you replay the report from the saved evidence.

## What it checks

| Check | Evidence |
| --- | --- |
| Behavior | Browser actions and independently observed service responses or readbacks |
| Structure | Visible elements, roles and text |
| Geometry | Element bounds and computed styles |
| Image | Screenshots compared at the same viewport and scale |

Use local HTML or PNG references, or saved Claude Design exports. A PNG supplies image evidence only. The Python CLI prepares cases and compares saved observations. The separate Playwright runner captures web evidence from a local application and checks the build identity it actually serves. Both tools can be used on their own or as part of a [LiveSpec review](examples/livespec/claude-design.md).

## Try it locally

The Python CLI requires Python 3.12 or later and [uv](https://docs.astral.sh/uv/). Use a local filesystem on macOS or Linux for artifact output. The browser runner guide uses Node.js 22.23.3 and a pinned headless Chromium build.

```bash
git clone https://github.com/julien-m/viewtrace.git
cd viewtrace
uv sync --locked
export PATH="$PWD/.venv/bin:$PATH"
viewtrace --help
```

To collect browser evidence, follow [the web runner installation guide](runners/web/README.md) in the same shell so both executables are on `PATH`. Then run [the folder submission example](examples/folder/README.md) from the repository root to see a passing case, a missing service effect with matching visuals, and a spacing change with working behavior.

## Review your application

1. Describe the workflow in a usage contract and approve a reference for each case. Run `viewtrace validate --contract CONTRACT`, then `viewtrace prepare --contract CONTRACT --cases CASES --out PREPARED`.
2. Import your reference with `viewtrace import files --source EXPORT --map MAP --out REFERENCE`. Use [the Claude Design guide](docs/claude-design.md) to import a saved export instead.
3. Follow [the capture guide](runners/web/README.md) to collect the rendered reference and running product at the same profile. The product test server provides `X-ViewTrace-Build` on its main document responses.
4. Run `viewtrace compare --prepared PREPARED --reference RENDERED --actual ACTUAL --out REPORT`. Open `REPORT/report.md` to inspect per-case results and the paired images.
5. Run `viewtrace verify --report REPORT/report.json --prepared PREPARED --reference RENDERED --actual ACTUAL` to recompute the report. Link the evidence and the approved revision from your project review.

Read [the file formats](docs/formats.md) for mappings, profiles and evidence manifests. Output directories need an existing parent. Add `--json` to a leaf command for machine-readable output. Exit codes are `0` for satisfied checks, `1` for measured differences, `2` for invalid or incomplete inputs, and `3` for an internal failure.

## Run automatically in Claude Code

Install the optional user-wide hook once and register each trusted project configuration to run ViewTrace after Claude Code changes your visual inputs. It supports multiple views, scenarios and profiles across registered projects, with per-check approved references and watch patterns. Follow [the installation guide](docs/claude-code.md) to prepare the scenario, enable the hook and inspect the reports.

## Migrate a contract

Run `viewtrace import penflow-v2 --source ORIGINAL --out IMPORTED` to create a usage contract, a semantic projection and a record of the transformation. Keep the original and its historical verification available during migration. Read [the provenance record](PROVENANCE.md) for the reused schemas and fixture.

## License

ViewTrace is available under the [MIT License](LICENSE). Read [the provenance record](PROVENANCE.md) for upstream notices. Keep private designs, captures and product data outside the repository.

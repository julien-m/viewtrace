# ViewTrace file formats

Supply JSON in UTF-8. Screens, states, cases, semantic IDs, revisions, and profiles identify distinct things. The absolute path belongs to the local invocation. Identical digest strings refer to identical file bytes.

| Document | Writer | Meaning |
|---|---|---|
| `usage-contract.json` | Product team or legacy importer | Screen and action graph, actors, guards, outcomes, and requirement links |
| `cases.json` | Product team | Expected identities, required checks, independent service outcomes, and tolerances |
| `prepared.json` | `viewtrace prepare` | Validated expected cases with the contract digest |
| `reference.json` | Design file importer | Approved revision and mapping with an inventory of imported bytes |
| `rendered.json` | Browser runner or raster importer | Observations from reference files |
| `actual.json` | Browser runner | Observations from the identified product build and runnable scenario |
| `report.json`, `report.md` | `viewtrace compare` | Results, evidence, and file identities for each selected case |

## Profiles and cases

A browser profile records `id`, viewport dimensions, device pixel ratio, locale, color scheme, fonts and dataset. Use the same profile bytes for both captures. A case has its own `id`, `journey`, `step`, `screen`, `state`, `variant` and `profile`. The profile digest comes from the actual profile file. Supply the requirements, semantic node IDs, expected outcomes, and tolerances before capturing the product.

Use [the example inputs generator](../examples/folder/write_inputs.py) to inspect a complete case. The expected effects use service response or independent readback records. The test runner receives the scenario and selectors. The comparer's expectations stay in the prepared file.

For live product captures, configure the local test server to include `X-ViewTrace-Build` on its main document responses. Derive the value from the deployed artifact or revision. The runner checks it against `--build` before taking actions and records the observed value in `actual.json`. Read [the browser runner guide](../runners/web/README.md) for the capture contract.

## Local reference mapping

Supply `schema_version: 1`, `reference_revision`, `approval`, and `cases`. In each case set `id`, `screen`, `state`, `variant`, `profile`, and a canonical relative `entry` path to HTML or PNG. For DOM capture, set `selectors` as a map from semantic IDs to reference selectors. A selector may differ from the product selector used for the same semantic ID. The importer inventories and hashes the copied source folder. The browser runner verifies it before rendering. Keep HTML, CSS, fonts, and images together in that source folder.

For a PNG add `profile_sha256` and `environment` with `browser_version`, `viewport`, `dpr`, `locale`, `color_scheme`, `fonts`, and `dataset`. Use the metadata measured when the image was exported. Supply a separate PNG for each selected state. Use an image-only case or mark DOM checks optional. PNGs are checked against the declared viewport multiplied by the device pixel ratio.

## Reviewing the result

Compare all requested cases and inspect the behavior, structure, geometry, and image outcomes individually. Absence of a required capability produces an incomplete result. A new prepared plan, export, browser profile or product capture requires a new report. Preserve the files referenced by a report so `verify` can recompute it. Version 2 reports bind the side-by-side PNG as well as the original and delta images. The verifier can still replay version 1 reports with their original evidence. Approval is recorded by the project reviewer.

## Archive inputs and capture scope

Read [the Claude Design guide](claude-design.md) for private ZIP handling and offline resource bindings. The map uses the same case selection as ordinary local files. For web views, the two capture scenarios can request a full page or a selector scope. Bounds for a selected region use the region's origin. The PNG dimensions remain physical pixels as reported by Chromium.

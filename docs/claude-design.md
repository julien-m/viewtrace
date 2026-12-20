# Use a Claude Design export

Pick the artifact, view, export format, and revision approved for your local project. Claude Design offers ZIP and standalone HTML exports. Claude Code documents the artifact and design-system workflows separately. [Claude Design export guide](https://support.claude.com/fr/articles/14604416-commencer-avec-claude-design) · [Claude Code artifact documentation](https://code.claude.com/docs/en/artifacts)

Use an HTML or PNG export saved locally. Use ZIP for related assets or several views. Select each entry explicitly in the reference map. A PNG supplies raster evidence with its measured profile. Editable source and PDF remain available as design context. To render a source-code export, first obtain a separately approved ready-to-render bundle.

```bash
viewtrace import claude-design --source "$export" --map "$mapping" --out "$reference"
viewtrace-web capture-reference --input "$reference" --profile "$profile" --out "$rendered"
```

Read [the mapping reference](formats.md) before creating the map. The original bundle and mapping are stored under the local result's private directory. The receipt binds the input bytes to a normalized inventory and neutral manifest. A repeat with the same approved mapping and identical content verifies and reuses the result. Import an approved revision with changed content into a new result directory. Use the revision in the prepared cases to bind the new comparison.

Publish on a local macOS or Linux filesystem that supports exclusive directory rename. ViewTrace keeps an owner-only `.NAME.viewtrace.lock` file next to the named output. Leave that file in place. The operating system releases the lock when the writer exits, so an interrupted import can be retried at the same path. If another writer is active, wait for that process to finish and retry. A forced exit can leave a private staging directory beside the output. Remove only a staging directory you have identified as belonging to an exited import.

## Render a selected view

Use a distinct map entry per screen and state. A DOM selector must resolve to one element. For a single reusable control, set `capture_selector` on both reference and product scenarios. For a complete scrollable view, use `full_page: true` on both. Match the profile and record why the capture scope is suitable. The report lists the original images, their pixel delta and the paired view.

For approved public dependencies such as fonts, include the original export with the retrieved static files in a local ZIP. In the mapping, list each dependency in `offline_resources` with its exact HTTPS `url` and relative asset `path`. Include the URLs used by a mapped CSS file as well. ViewTrace records the assets and supplies those bytes locally in the reference browser. A request outside the permitted local inputs stops that capture. The retained original HTML stays available in the private bundle.

Include the built JavaScript chunks used by the selected view. ViewTrace follows quoted imports and re-exports in built modules, including compact syntax and direct quoted dynamic imports. It checks each discovered module for further dependencies. Dependency discovery reads the export without installing packages or running build scripts. A computed specifier can request resources the import could not discover. The browser requires those requests to succeed from the approved offline inputs before it records capture evidence.

## Run the alignment loop with your coding agent

1. Give the agent the approved import receipt, the report, allowed product files, and the commands that produce a fresh build and scenario capture. The agent can be Qwen or another coding agent available in your environment.
2. Start from any failed product behavior or incomplete evidence. When those checks pass, use the visual findings to locate the shared component or parent layout that caused the drift.
3. Correct the product, rebuild, and rerun the same scenario with the same reference revision, profile, data and thresholds. Verify the fresh report. Inspect both affected and neighboring states, including the original consumer of a shared component.
4. Save the build identity and report for each attempt. Stop after three changes for the same cause, an unchanged divergence, a failed product behavior, or a request that needs a new design decision. Link the final result and remaining discrepancies to the project review.

Keep the reference and thresholds pinned during this loop. A new approved design revision starts a new comparison with freshly prepared cases.

## Opt in from a project review

Read [the LiveSpec hook example](../examples/livespec/claude-design.md) before using it. In the project's designated hook configuration, activate it only for the chosen project and commands. Resolve `livespec hooks resolve --event before --command plan` in the intended environment to confirm the effective instructions. Keep existing project preferences available for rollback. Use the import command once the local export is ready. Remove the pilot hook and resolve again to disable it while preserving captured evidence.

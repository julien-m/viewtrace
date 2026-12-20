# ViewTrace Web

Standalone command-line application using npm and strict TypeScript. Playwright 1.59.1 drives its pinned Chromium build. The package does not install the Python comparator.

## Install locally

Use Node.js 22.23.3 to build the package from source and run its tests. From the repository root, build and install the browser runner in a separate directory. Keep using the same shell to run the capture and folder examples.

```bash
cd runners/web
npm ci
npm exec -- playwright install chromium --only-shell
runner_home=$(mktemp -d)
npm pack --pack-destination "$runner_home"
npm install --prefix "$runner_home" "$runner_home/viewtrace-web-0.1.0.tgz"
export PATH="$runner_home/node_modules/.bin:$PATH"
cd ../..
viewtrace-web --help
```

Set `PLAYWRIGHT_BROWSERS_PATH` on both install and capture to use a shared or isolated browser cache. `capture-reference` with raster-only input does not launch Chromium.

```console
viewtrace-web capture-reference --input imported-reference --profile profile.json --out rendered
viewtrace-web capture-product --url http://127.0.0.1:8000 --build build-42 --scenario scenario.json --profile profile.json --out actual
```

Each output directory must be new and have an existing parent. The command stages and publishes `rendered.json` or `actual.json` and one hashed PNG per case. Add `--json` to write the same manifest to stdout. Exit `0` means the output was captured. Exit `2` means invalid input or capture unavailable. Exit `3` means another execution or filesystem error. Diagnostics go to stderr.

If an interrupted process leaves an output lock, retry with a new output directory. The lock protects that destination from concurrent captures.

## Profile

```json
{
  "schema_version": 1,
  "id": "desktop",
  "viewport": {"width": 960, "height": 600},
  "dpr": 1,
  "locale": "en-US",
  "color_scheme": "light",
  "fonts": ["sans-serif"],
  "dataset": "example-v1"
}
```

Use the same profile bytes for both captures. `fonts` lists font families expected to be available in the Chromium environment. An empty list skips this check. Font availability does not identify which font drew every glyph. `dataset` names the test data that the caller set up. The profile uses UTC, reduced motion, font readiness and two animation frames before capture. The runner decodes visible `<img>` elements and hides the caret in screenshots. Use `ready` and `settled` to identify asynchronous readiness in the page.

A reference directory contains `reference.json` and inventoried assets under `files/`. Each case points to its own HTML or PNG entry and maps semantic IDs to CSS selectors specific to that reference. Selectors match in the top-level DOM. Missing or hidden elements are omitted. Multiple matches are an error. For PNG, the case must declare `profile_sha256` and `environment` from the raster source. Its dimensions and decoded PNG must agree with the profile. The output preserves the exact PNG source bytes and omits unavailable DOM measurements. HTML is served from the verified inventory on a temporary loopback HTTP origin. All referenced resources must be included in that inventory.

A same-origin request for a missing asset, including a relative stylesheet or dynamically imported module, fails the capture before publication.

Reference manifests can explicitly bind a stylesheet, font or image URL to verified local bytes:

```json
{
  "offline_resources": [
    {"url": "https://assets.example/design.css?rev=1", "path": "files/styles/design.css"}
  ]
}
```

Add the entry to the manifest's `files` inventory with its SHA-256. Use the exact HTTPS URL as serialized by the browser, including its query and without credentials or a fragment. Bindings fulfill static GET and HEAD requests from the reference context. The browser sends no request to the named host. Unlisted URLs, external navigation and WebSockets block the capture. Apply corresponding bindings to each external font or image requested by a cached stylesheet.

## Capture scope

An HTML reference or product case can set `full_page: true` for a scrolling document, or `capture_selector` to capture a CSS-selected region. The selector must match exactly one visible element. These options preserve the configured viewport and DPR and report the PNG's physical `image.width` and `image.height`. Node bounds use page coordinates for a full-page screenshot and the selected element's border box as the origin for a region. The default viewport capture continues to use viewport-relative node bounds.

## Product scenario

```json
{
  "schema_version": 1,
  "cases": [
    {
      "id": "create-folder",
      "screen": "confirmation",
      "state": "confirmed",
      "variant": "default",
      "url": "/folders/new",
      "ready": "[data-test='folder-form']",
      "settled": "[data-test='confirmation']",
      "selectors": {"heading": "[data-test='confirmation-heading']"},
      "actions": [
        {"type": "fill", "selector": "input[name='name']", "value": "Example folder"},
        {"type": "press", "selector": "input[name='name']", "key": "Enter"}
      ],
      "observe": {
        "responses": [
          {"id": "create", "method": "POST", "path": "/api/folders", "fields": {"id": "/id"}}
        ],
        "readbacks": [
          {"id": "saved", "path": "/api/test-effects", "fields": {"count": "/createdCount"}}
        ]
      }
    }
  ]
}
```

`ready`, `settled` and `observe` are optional. Actions additionally support `click`, `double_click` and `wait_for` with `state` set to `visible`, `hidden`, `attached` or `detached`. The runner creates a fresh browser context for each case. The URL provides one local origin on `127.0.0.1`, `[::1]` or `localhost`, and `url` within a scenario is an absolute path on that origin. The runner blocks cross-origin requests, cross-origin redirects, WebSockets and service workers. Use a test app and synthetic values.

Each successful top-level document response must carry one `X-ViewTrace-Build` header with the identity of the build served at that origin. Derive the value from the deployed revision or build assets independently of the capture command. Pass that identity as `--build`. The runner checks it before executing each case and checks subsequent document navigations, including the final response after local redirects. A missing, duplicate or mismatched identity fails the capture before publication, including cases with no actions. `actual.json` records the build observed in Chromium and the exact scenario digest.

Observation rules match an HTTP method and exact pathname on the local service. Fields map evidence keys to JSON Pointers in real response bodies. Events contain `type`, `id`, `status` and `values`. Response events follow observed HTTP response order. Readbacks then make independent GET requests carrying only applicable same-origin browser cookies, reject redirects and append events in scenario order. An empty `fields` object records status alone. Missing field pointers are absent from `values`. A durable readback lets the comparator verify effects or their absence independently of a visible message. Supply only synthetic response fields because selected values become evidence.

## Verify the runner

Run `npm run check`, `npm run typecheck`, `npm test` and `npm run build`. The integration tests use real Chromium and disposable local HTTP fixtures. The measured DOM fields report viewport-relative CSS pixels, Chromium accessibility roles, visible text or accessible labels, and computed CSS strings. The runner was implemented against ViewTrace's capture interface. The published Penflow web adapter was consulted for behavior and no source was copied.

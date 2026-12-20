import { createHash, randomUUID } from "node:crypto";
import {
	mkdir,
	mkdtemp,
	readdir,
	readFile,
	rm,
	symlink,
	writeFile,
} from "node:fs/promises";
import { createServer, type RequestListener } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PNG } from "pngjs";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { captureProduct, captureReference } from "../src/capture.js";

const digest = (data: string | Buffer) =>
	createHash("sha256").update(data).digest("hex");
const profile = {
	schema_version: 1,
	id: "desktop",
	viewport: { width: 380, height: 240 },
	dpr: 1,
	locale: "en-US",
	color_scheme: "light",
	fonts: ["sans-serif"],
	dataset: "synthetic",
};
const identity = {
	id: "a-case",
	screen: "form",
	state: "visible",
	variant: "default",
};
const selector = "h1";
const title = "Folder details";
const caseLimit = 10_000;
const productBuild = "fixture-build";
const productHeaders = {
	"content-type": "text/html",
	"x-viewtrace-build": productBuild,
};

let root: string;
const stop: Array<() => Promise<void>> = [];
const profilePath = () => join(root, "profile.json");
const output = () => join(root, "output");
const store = async (path: string, value: unknown) =>
	writeFile(path, JSON.stringify(value));

beforeEach(async () => {
	root = await mkdtemp(join(tmpdir(), "viewtrace-browser-test-"));
	await store(profilePath(), profile);
});

afterEach(async () => {
	await Promise.all(stop.splice(0).map((close) => close()));
	await rm(root, { force: true, recursive: true });
});

const startService = async (
	handler: RequestListener,
	onConnect?: () => void,
): Promise<string> => {
	const server = createServer(handler);
	if (onConnect) server.on("connection", onConnect);
	await new Promise<void>((resolve, reject) => {
		server.once("error", reject);
		server.listen(0, "127.0.0.1", resolve);
	});
	stop.push(async () => {
		server.closeAllConnections();
		await new Promise<void>((resolve) => server.close(() => resolve()));
	});
	const address = server.address();
	if (!address || typeof address === "string")
		throw new Error("Missing test service address.");
	return `http://127.0.0.1:${address.port}`;
};

const stage = async (
	files: Readonly<Record<string, string | Buffer>>,
	item: object,
	offline?: Array<{ url: string; path: string }>,
) => {
	const input = join(root, "reference");
	const payload = join(input, "files");
	await mkdir(payload, { recursive: true });
	for (const [name, bytes] of Object.entries(files))
		await writeFile(join(payload, name), bytes);
	await store(join(input, "reference.json"), {
		schema_version: 1,
		reference_revision: "reference-v1",
		approval: "local-test",
		offline_resources: offline,
		cases: [
			{
				...identity,
				profile: profile.id,
				selectors: { title: selector },
				...item,
			},
		],
		files: Object.entries(files).map(([name, bytes]) => ({
			path: `files/${name}`,
			sha256: digest(bytes),
		})),
	});
	return input;
};

const html = `<!doctype html><link rel="stylesheet" href="layout.css"><h1>${title}</h1>`;
const css =
	"h1 { margin-left: 13px; font-size: 22px; color: rgb(20, 33, 45); }";

const productOptions = async (url: string, overrides: object = {}) => {
	const scenario = join(root, "scenario.json");
	await store(scenario, {
		schema_version: 1,
		cases: [
			{
				...identity,
				url: "/",
				selectors: { title: selector },
				actions: [],
				...overrides,
			},
		],
	});
	return {
		url,
		build: productBuild,
		scenario,
		profile: profilePath(),
		out: output(),
	};
};

const jsonReply = (data: unknown): string => JSON.stringify(data);

describe("independent reference capture", () => {
	it(
		"measures rendered HTML using only verified local assets",
		async () => {
			const input = await stage(
				{ "index.html": html, "layout.css": css },
				{ entry: "index.html" },
			);
			const result = await captureReference({
				input,
				profile: profilePath(),
				out: output(),
			});
			const item = result.cases[0];
			expect(item).toMatchObject({
				nodes: {
					title: {
						role: "heading",
						text: title,
						styles: { "font-size": "22px", color: "rgb(20, 33, 45)" },
					},
				},
			});
			if (!item) throw new Error("Missing measured case.");
			const image = await readFile(join(output(), item.image.path));
			expect(digest(image)).toBe(item.image.sha256);
			expect(PNG.sync.read(image)).toMatchObject(profile.viewport);
			await expect(
				captureReference({ input, profile: profilePath(), out: output() }),
			).rejects.toThrow("already exists");
		},
		caseLimit,
	);

	it.each([
		{
			resource: "relative CSS",
			document: html,
			message: "outside the verified reference inventory",
		},
		{
			resource: "dynamic module chunk",
			document: `<!doctype html><h1>${title}</h1><script type="module">await import('./chunk.mjs').catch(() => {});</script>`,
			message: "outside the verified reference inventory",
		},
		{
			resource: "explicit favicon URL used as an image",
			document: `<!doctype html><h1>${title}</h1><img hidden src="/favicon.ico">`,
			message: "could not load an explicit favicon",
		},
	])(
		"rejects missing $resource without publishing reference evidence",
		async ({ document, message }) => {
			const input = await stage(
				{ "index.html": document },
				{ entry: "index.html" },
			);
			await expect(
				captureReference({ input, profile: profilePath(), out: output() }),
			).rejects.toThrow(message);
			expect(await readdir(root)).not.toContain("output");
		},
		caseLimit,
	);

	it(
		"fulfills an exact HTTPS stylesheet from verified bytes and rejects a different query without opening a connection",
		async () => {
			let connections = 0;
			const trap = await startService(
				(_request, reply) => reply.end(),
				() => {
					connections++;
				},
			);
			const rootUrl = trap.replace("http:", "https:");
			const url = `${rootUrl}/theme?revision=one`;
			const source = (address: string) =>
				`<!doctype html><link rel="preconnect" href="${rootUrl}"><link rel="stylesheet" href="${address}"><h1>${title}</h1>`;
			const bindings = [{ url, path: "files/layout.css" }];
			const settings = { entry: "index.html", capture_selector: selector };
			const input = await stage(
				{ "index.html": source(url), "layout.css": css },
				settings,
				bindings,
			);
			const result = await captureReference({
				input,
				profile: profilePath(),
				out: output(),
			});
			const item = result.cases[0];
			if (!item) throw new Error("Missing measured case.");
			const png = PNG.sync.read(
				await readFile(join(output(), item.image.path)),
			);
			expect(item).toMatchObject({
				image: { width: png.width, height: png.height },
				nodes: {
					title: {
						bounds: { x: 0, y: 0 },
						styles: { "font-size": "22px", color: "rgb(20, 33, 45)" },
					},
				},
			});
			expect(png.height).toBeLessThan(profile.viewport.height);
			await stage(
				{
					"index.html": source(`${rootUrl}/theme?revision=two`),
					"layout.css": css,
				},
				settings,
				bindings,
			);
			const rejected = join(root, "rejected");
			await expect(
				captureReference({ input, profile: profilePath(), out: rejected }),
			).rejects.toThrow("outside the permitted HTTP origin");
			expect(await readdir(root)).not.toContain("rejected");
			expect(connections).toBe(0);
		},
		caseLimit,
	);

	it("rejects an offline binding to an unlisted or executable asset before adding it to a browser route", async () => {
		const url = "https://static.invalid/resource";
		const input = await stage({ "index.html": html }, { entry: "index.html" }, [
			{ url, path: "files/missing.css" },
		]);
		const options = { input, profile: profilePath(), out: output() };
		await expect(captureReference(options)).rejects.toThrow(
			"inventoried stylesheet, font or image",
		);
		await stage(
			{ "index.html": html, "config.js": "" },
			{ entry: "index.html" },
			[{ url, path: "files/config.js" }],
		);
		await expect(captureReference(options)).rejects.toThrow(
			"inventoried stylesheet, font or image",
		);
	}, 2_000);

	it("validates PNG profile bytes and forwards the unmodified raster", async () => {
		const { id: _id, schema_version: _version, ...settings } = profile;
		const pixels = new PNG({ ...profile.viewport });
		pixels.data.fill(255);
		const png = PNG.sync.write(pixels);
		const input = await stage(
			{ "image.png": png },
			{
				entry: "image.png",
				profile_sha256: digest(await readFile(profilePath())),
				environment: { ...settings, browser_version: "raster-test" },
			},
		);
		const result = await captureReference({
			input,
			profile: profilePath(),
			out: output(),
		});
		expect(result.cases[0]).toMatchObject({ image: { sha256: digest(png) } });
		expect(result.cases[0]).not.toHaveProperty("nodes");
	}, 2_000);

	it("rejects replaced and symlinked assets before publishing evidence", async () => {
		const input = await stage({ "index.html": html }, { entry: "index.html" });
		const asset = join(input, "files", "index.html");
		const options = { input, profile: profilePath(), out: output() };
		await writeFile(asset, `${html}changed`);
		await expect(captureReference(options)).rejects.toThrow("digest");
		const other = join(root, "external.html");
		await writeFile(other, html);
		await rm(asset);
		await symlink(other, asset);
		await expect(captureReference(options)).rejects.toThrow("symlinks");
		expect(await readdir(root)).not.toContain("output");
	}, 2_000);
});

describe("product evidence", () => {
	it.each([
		{ build: undefined, error: "missing the X-ViewTrace-Build header" },
		{ build: "older-build", error: "does not match the expected build" },
		{
			build: [productBuild, "older-build"],
			error: "multiple X-ViewTrace-Build headers",
		},
	])(
		"rejects a missing, stale or conflicting served build ($build) before product actions",
		async ({ build, error }) => {
			let actions = 0;
			const url = await startService((request, res) => {
				if (request.url === "/action") {
					actions++;
					res.end();
					return;
				}
				res.setHeader("content-type", "text/html");
				if (build) res.setHeader("x-viewtrace-build", build);
				res.end(
					`<h1>${title}</h1><form action="/action"><button>Save</button></form>`,
				);
			});
			const options = await productOptions(url, {
				actions: [{ type: "click", selector: "button" }],
			});
			await expect(captureProduct(options)).rejects.toThrow(error);
			expect(actions).toBe(0);
			expect(await readdir(root)).not.toContain("output");
		},
		caseLimit,
	);

	it(
		"records the served build for a zero-action product case",
		async () => {
			const url = await startService((_request, reply) =>
				reply.writeHead(200, productHeaders).end(`<h1>${title}</h1>`),
			);
			const captured = await captureProduct(await productOptions(url));
			const manifest = JSON.parse(
				await readFile(join(output(), "actual.json"), "utf8"),
			);
			expect(manifest.build).toBe(productBuild);
			expect(captured.cases).toHaveLength(1);
		},
		caseLimit,
	);

	it(
		"rejects a stale second scenario with zero actions and does not publish the first case",
		async () => {
			const url = await startService((request, res) => {
				res
					.writeHead(200, {
						...productHeaders,
						"x-viewtrace-build":
							request.url === "/" ? productBuild : "older-build",
					})
					.end(`<h1>${title}</h1>`);
			});
			const options = await productOptions(url);
			const item = { ...identity, selectors: { title: selector }, actions: [] };
			await store(options.scenario, {
				schema_version: 1,
				cases: [
					{ ...item, url: "/" },
					{ ...item, id: "second-case", url: "/second" },
				],
			});
			await expect(captureProduct(options)).rejects.toThrow(
				"Case 2. The product main document X-ViewTrace-Build header does not match the expected build.",
			);
			expect(await readdir(root)).toEqual(["profile.json", "scenario.json"]);
		},
		caseLimit,
	);

	it.each([false, true])(
		"checks the served build again after an action navigates to another document (same build: %s)",
		async (sameBuild) => {
			const url = await startService((request, res) => {
				if (request.url === "/") {
					res
						.writeHead(200, productHeaders)
						.end('<a href="/next">Continue</a>');
					return;
				}
				if (request.url === "/next") {
					res.writeHead(302, { location: "/document" }).end();
					return;
				}
				res
					.writeHead(200, {
						...productHeaders,
						"x-viewtrace-build": sameBuild ? productBuild : "older-build",
					})
					.end(`<h1>${title}</h1>`);
			});
			const options = await productOptions(url, {
				actions: [{ type: "click", selector: "a" }],
				settled: selector,
			});
			if (sameBuild) {
				const actual = await captureProduct(options);
				expect(actual.cases[0]?.nodes.title?.text).toBe(title);
			} else {
				await expect(captureProduct(options)).rejects.toThrow(
					"does not match the expected build",
				);
				expect(await readdir(root)).not.toContain("output");
			}
		},
		caseLimit,
	);

	it(
		"observes Enter, browser response, and an independent cookie-scoped persisted readback",
		async () => {
			const token = randomUUID();
			const service = randomUUID();
			const saved: Record<string, unknown> = {};
			const url = await startService(async (request, res) => {
				if (request.url === "/") {
					res.writeHead(200, {
						...productHeaders,
						"set-cookie": `fixture=${token}; HttpOnly; Path=/`,
					});
					res.end(`<!doctype html><h1>${title}</h1><form><input aria-label="Name" name="name"><button>Save</button></form><div id="status"></div>
<script>document.querySelector('form').addEventListener('submit',async e=>{e.preventDefault();await fetch('/save',{method:'POST',body:document.querySelector('input').value});document.querySelector('#status').textContent='Ready';});</script>`);
					return;
				}
				const cookie = request.headers.cookie;
				if (request.url === "/save" && request.method === "POST" && cookie) {
					const chunks: Buffer[] = [];
					for await (const chunk of request) chunks.push(chunk);
					saved[cookie] = Buffer.concat(chunks).toString();
					res
						.writeHead(201, { "content-type": "application/json" })
						.end(jsonReply({ service, ignored: token }));
					return;
				}
				res
					.writeHead(200, { "content-type": "application/json" })
					.end(
						jsonReply({ value: cookie ? saved[cookie] : null, ignored: token }),
					);
			});
			const name = `folder-${randomUUID()}`;
			const options = await productOptions(url, {
				selectors: { title: selector, input: "input" },
				actions: [
					{ type: "fill", selector: "input", value: name },
					{ type: "press", selector: "input", key: "Enter" },
				],
				settled: "#status:not(:empty)",
				observe: {
					responses: [
						{
							id: "save",
							path: "/save",
							method: "POST",
							fields: { service: "/service" },
						},
					],
					readbacks: [
						{ id: "stored", path: "/stored", fields: { value: "/value" } },
					],
				},
			});
			const captured = await captureProduct(options);
			expect(captured).toMatchObject({
				build: options.build,
				origin: url,
				cases: [
					{
						nodes: { input: { role: "textbox", text: "Name" } },
						events: [
							{
								type: "response",
								id: "save",
								status: 201,
								values: { service },
							},
							{
								type: "readback",
								id: "stored",
								status: 200,
								values: { value: name },
							},
						],
					},
				],
			});
			expect(JSON.stringify(captured)).not.toContain(token);
		},
		caseLimit,
	);

	it(
		"captures the full product document and reports its physical PNG dimensions",
		async () => {
			const documentHeight = profile.viewport.height * 2;
			const url = await startService((_request, reply) =>
				reply
					.writeHead(200, productHeaders)
					.end(
						`<!doctype html><style>body{margin:0}main{height:${documentHeight}px;display:flex;align-items:end}</style><main><h1>${title}</h1></main>`,
					),
			);
			const actual = await captureProduct(
				await productOptions(url, { full_page: true }),
			);
			const item = actual.cases[0];
			if (!item) throw new Error("Missing measured case.");
			const png = PNG.sync.read(
				await readFile(join(output(), item.image.path)),
			);
			expect(item.image).toMatchObject({
				width: profile.viewport.width,
				height: documentHeight,
			});
			expect(png.height).toBe(documentHeight);
			expect(item.nodes.title?.bounds.y).toBeGreaterThan(
				profile.viewport.height,
			);
		},
		caseLimit,
	);

	it(
		"blocks redirect to an unapproved local origin before the target receives a request",
		async () => {
			let received = 0;
			const other = await startService((_request, res) => {
				received++;
				res.end("target");
			});
			const original = await startService((_request, res) =>
				res.writeHead(302, { location: other }).end(),
			);
			await expect(
				captureProduct(await productOptions(original)),
			).rejects.toThrow("outside the permitted HTTP origin");
			expect(received).toBe(0);
			expect(await readdir(root)).toEqual(["profile.json", "scenario.json"]);
		},
		caseLimit,
	);

	it(
		"refuses an ambiguous visible selector instead of choosing a target",
		async () => {
			const url = await startService((_request, res) =>
				res
					.writeHead(200, productHeaders)
					.end(`<h1>${title}</h1><h1>${title}</h1>`),
			);
			await expect(captureProduct(await productOptions(url))).rejects.toThrow(
				"more than one node",
			);
		},
		caseLimit,
	);
});

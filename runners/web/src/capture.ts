import { lstat, realpath, writeFile } from "node:fs/promises";
import { dirname, extname, join, resolve } from "node:path";
import { isDeepStrictEqual } from "node:util";
import { PNG } from "pngjs";
import {
	atomicCapture,
	evidencePath,
	readBounded,
	readJson,
	sha256,
	writeImage,
} from "./artifacts.js";
import {
	act,
	inCase,
	navigate,
	observePage,
	watchProductBuild,
	withBrowser,
} from "./browser.js";
import {
	caseIdentity,
	type Environment,
	type ProductCase,
	pixelBudget,
	profileSchema,
	type ReferenceCase,
	referenceSchema,
	scenarioSchema,
} from "./contracts.js";
import { CaptureError } from "./errors.js";
import { bindOfflineResources, localProductUrl } from "./gateway.js";
import { watchService } from "./service-evidence.js";

const assetBudget = 100 * 1024 * 1024;
const profileLimit =
	"Raster metadata does not match the requested capture profile.";

/** Common CLI options. */
interface CaptureOptions {
	profile: string;
	out: string;
	json?: boolean;
}

/** Reference command options. */
export interface ReferenceOptions extends CaptureOptions {
	input: string;
}
/** Product command options. */
export interface ProductOptions extends CaptureOptions {
	url: string;
	build: string;
	scenario: string;
}

const assertUniqueIds = (cases: ReadonlyArray<{ id: string }>): void => {
	if (new Set(cases.map(({ id }) => id)).size !== cases.length)
		throw new CaptureError("The document contains duplicate IDs.");
};

const readProfile = async (path: string) => {
	const profile = await readJson(path, profileSchema, "Profile");
	if (!pixelBudget(profile.value))
		throw new CaptureError("The capture profile exceeds the pixel budget.");
	return profile;
};

const manifestRoot = async (path: string) => {
	try {
		const entry = await lstat(path);
		if (entry.isSymbolicLink() || !(entry.isDirectory() || entry.isFile()))
			throw new CaptureError(
				"The reference input must be a regular file or directory.",
			);
		const canonical = await realpath(path);
		return entry.isDirectory()
			? { root: canonical, file: join(canonical, "reference.json") }
			: { root: dirname(canonical), file: canonical };
	} catch (error) {
		if (error instanceof CaptureError) throw error;
		throw new CaptureError(
			"The input reference directory or manifest is unavailable.",
		);
	}
};

const inventory = async (
	root: string,
	files: ReadonlyArray<{ path: string; sha256: string }>,
) => {
	const assets = new Map<string, Buffer>();
	let remaining = assetBudget;
	for (const item of files) {
		if (!item.path.startsWith("files/"))
			throw new CaptureError("Reference assets must be under files/.");
		const name = item.path.slice("files/".length);
		if (assets.has(name))
			throw new CaptureError("The source inventory contains a duplicate path.");
		const bytes = await readBounded(
			await evidencePath(root, item.path),
			remaining,
		);
		if (sha256(bytes) !== item.sha256)
			throw new CaptureError(
				"An imported file digest does not match the inventory.",
			);
		remaining -= bytes.length;
		assets.set(name, bytes);
	}
	return assets;
};

const rasterSizeMatches = (
	{ width, height }: { width: number; height: number },
	{ viewport, dpr }: Environment,
) => {
	return (
		width === Math.round(viewport.width * dpr) &&
		height === Math.round(viewport.height * dpr)
	);
};

const verifyRaster = (bytes: Buffer, environment: Environment): void => {
	if (bytes.length < 24 || bytes.toString("ascii", 12, 16) !== "IHDR")
		throw new CaptureError("The reference entry is not a PNG image.");
	if (
		!rasterSizeMatches(
			{ width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20) },
			environment,
		)
	) {
		throw new CaptureError(
			"The PNG dimensions do not match the capture profile.",
		);
	}
	try {
		PNG.sync.read(bytes, { checkCRC: true });
	} catch {
		throw new CaptureError("The reference entry contains invalid PNG data.");
	}
};

const writeManifest = async <T>(
	directory: string,
	filename: string,
	value: T,
): Promise<T> => {
	await writeFile(
		join(directory, filename),
		`${JSON.stringify(value, null, 2)}\n`,
		{ flag: "wx", mode: 0o600 },
	);
	return value;
};

const captureCase = async <T>(
	index: number,
	operation: () => Promise<T>,
): Promise<T> => {
	try {
		return await operation();
	} catch (error) {
		if (error instanceof CaptureError)
			throw new CaptureError(`Case ${index + 1}. ${error.message}`);
		throw error;
	}
};

const isRaster = (item: ReferenceCase): boolean =>
	extname(item.entry).toLowerCase() === ".png";

/** Validate an import and write a rendered reference manifest with its original or newly captured PNGs. @throws CaptureError */
export const captureReference = async (options: ReferenceOptions) => {
	const [input, profile] = await Promise.all([
		manifestRoot(resolve(options.input)),
		readProfile(options.profile),
	]);
	const source = await readJson(
		input.file,
		referenceSchema,
		"Imported reference",
	);
	const { id, schema_version, ...settings } = profile.value;
	const refs = source.value.cases.filter((item) => item.profile === id);
	assertUniqueIds(source.value.cases);
	if (!refs.length)
		throw new CaptureError("No imported cases use the requested profile.");
	const assets = await inventory(input.root, source.value.files);
	const offline = bindOfflineResources(
		source.value.offline_resources ?? [],
		assets,
	);
	const cases = refs.map((item) => {
		const bytes = assets.get(item.entry);
		if (
			!bytes ||
			![".png", ".html", ".htm"].includes(extname(item.entry).toLowerCase())
		) {
			throw new CaptureError(
				"A reference case must point to an inventoried local HTML or PNG entry.",
			);
		}
		if (isRaster(item)) {
			if (item.full_page || item.capture_selector)
				throw new CaptureError(
					"A raster reference must already represent the intended viewport.",
				);
			const { environment, profile_sha256 } = item;
			if (!environment || profile_sha256 !== profile.digest)
				throw new CaptureError(profileLimit);
			const { browser_version: _version, ...rasterSettings } = environment;
			if (!isDeepStrictEqual(rasterSettings, settings))
				throw new CaptureError(profileLimit);
			verifyRaster(bytes, environment);
		}
		return { item, bytes };
	});
	return atomicCapture(options.out, input.root, async (directory) => {
		const complete = async (
			environment: Environment,
			renderHtml?: (item: ReferenceCase) => ReturnType<typeof observePage>,
		) => {
			const rendered = [];
			for (const [index, { item, bytes }] of cases.entries()) {
				const raster = isRaster(item);
				if (raster && !isDeepStrictEqual(item.environment, environment))
					throw new CaptureError(profileLimit);
				if (raster)
					rendered.push({
						...caseIdentity(item),
						image: await writeImage(directory, index, bytes),
					});
				else {
					if (!renderHtml) throw new Error("HTML capture requires Chromium.");
					const observed = await captureCase(index, () => renderHtml(item));
					rendered.push({
						...caseIdentity(item),
						image: {
							...(await writeImage(directory, index, observed.image.bytes)),
							...observed.image.dimensions,
						},
						nodes: observed.nodes,
					});
				}
			}
			return writeManifest(directory, "rendered.json", {
				schema_version,
				kind: "reference",
				profile: id,
				profile_sha256: profile.digest,
				environment,
				reference_revision: source.value.reference_revision,
				source_sha256: source.digest,
				captured_at: new Date().toISOString(),
				cases: rendered,
			});
		};
		const raster = cases[0]?.item.environment;
		if (cases.every(({ item }) => isRaster(item)) && raster)
			return complete(raster);
		return withBrowser(
			{ type: "reference", assets, offline },
			profile.value,
			async (runner) =>
				complete(runner.environment, async (item) =>
					inCase(runner, async (page) => {
						const relative = item.entry
							.split("/")
							.map(encodeURIComponent)
							.join("/");
						await navigate(page, `${runner.gateway.origin}/${relative}`);
						return observePage(page, runner.environment, item.selectors, item);
					}),
				),
		);
	});
};

const checkObservations = (item: ProductCase): void => {
	assertUniqueIds([
		...(item.observe?.responses ?? []),
		...(item.observe?.readbacks ?? []),
	]);
	if (
		item.observe?.responses &&
		new Set(
			item.observe.responses.map(({ method, path }) => `${method} ${path}`),
		).size !== item.observe.responses.length
	) {
		throw new CaptureError(
			"Response observation rules cannot claim the same method and path more than once.",
		);
	}
};

/** Exercise a local app and write independently observed UI and service evidence. @throws CaptureError */
export const captureProduct = async (options: ProductOptions) => {
	const url = localProductUrl(options.url);
	if (!/^[\w][\w.:@/+-]{0,199}$/u.test(options.build))
		throw new CaptureError(
			"Provide a non-empty build identifier without whitespace.",
		);
	const [profile, scenario] = await Promise.all([
		readProfile(options.profile),
		readJson(options.scenario, scenarioSchema, "Product scenario"),
	]);
	assertUniqueIds(scenario.value.cases);
	for (const item of scenario.value.cases) checkObservations(item);
	return atomicCapture(options.out, null, async (directory) =>
		withBrowser({ type: "product", url }, profile.value, async (runner) => {
			const cases = [];
			let observedBuild: string | undefined;
			for (const [index, item] of scenario.value.cases.entries()) {
				const measured = await captureCase(index, () =>
					inCase(runner, async (page) => {
						const verifyBuild = watchProductBuild(
							page,
							runner.gateway.origin,
							options.build,
						);
						const service = item.observe
							? watchService(page, runner.gateway, item.observe)
							: undefined;
						await navigate(page, new URL(item.url, url).href);
						await verifyBuild();
						if (item.ready)
							await page
								.locator(`css=${item.ready}`)
								.waitFor({ state: "visible" });
						for (const action of item.actions) {
							await verifyBuild();
							await act(page, action);
						}
						await verifyBuild();
						if (item.settled)
							await page
								.locator(`css=${item.settled}`)
								.waitFor({ state: "visible" });
						const { build, document } = await verifyBuild();
						const observed = await observePage(
							page,
							runner.environment,
							item.selectors,
							item,
						);
						const events = await service?.();
						if ((await verifyBuild()).document !== document)
							throw new CaptureError(
								"The product main document changed during capture.",
							);
						return { ...observed, events, build };
					}),
				);
				observedBuild = measured.build;
				cases.push({
					...caseIdentity(item),
					nodes: measured.nodes,
					events: measured.events,
					image: {
						...(await writeImage(directory, index, measured.image.bytes)),
						...measured.image.dimensions,
					},
				});
			}
			if (!observedBuild)
				throw new CaptureError("No product build was observed.");
			return writeManifest(directory, "actual.json", {
				schema_version: 1,
				kind: "product",
				captured_at: new Date().toISOString(),
				profile: profile.value.id,
				profile_sha256: profile.digest,
				environment: runner.environment,
				build: observedBuild,
				origin: runner.gateway.origin,
				scenario_sha256: scenario.digest,
				cases,
			});
		}),
	);
};

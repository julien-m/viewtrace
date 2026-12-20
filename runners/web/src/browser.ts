import {
	type Browser,
	type CDPSession,
	chromium,
	type Locator,
	type Page,
	type Request,
	type Response,
} from "playwright";
import {
	type Action,
	type Environment,
	type Profile,
	pixelBudget,
} from "./contracts.js";
import { CaptureError } from "./errors.js";
import {
	type Gateway,
	type StaticAsset,
	type Target,
	withGateway,
} from "./gateway.js";

const caseTimeout = 12_000;
const actionTimeout = 4_000;
const cssProperties = [
	"background-color",
	"border-color",
	"border-radius",
	"border-width",
	"color",
	"column-gap",
	"display",
	"flex-direction",
	"font-family",
	"font-size",
	"font-style",
	"font-weight",
	"letter-spacing",
	"line-height",
	"opacity",
	"padding-bottom",
	"padding-left",
	"padding-right",
	"padding-top",
	"row-gap",
	"text-align",
] as const;

/** A browser launcher for multiple isolated case profiles under one local origin. */
export interface CaptureBrowser {
	browser: Browser;
	gateway: Gateway;
	environment: Environment;
	offline?: ReadonlyMap<string, StaticAsset>;
}

/** Run against a temporary Chromium instance and close it before the output is published. @throws CaptureError */
export const withBrowser = async <T>(
	target: Target,
	profile: Profile,
	capture: (runner: CaptureBrowser) => Promise<T>,
): Promise<T> =>
	withGateway(target, async (gateway) => {
		const browser = await chromium
			.launch({
				headless: true,
				timeout: actionTimeout,
				// Chromium otherwise bypasses HTTP proxy settings for loopback addresses.
				proxy: { server: gateway.proxy, bypass: "<-loopback>" },
				args: [
					"--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
					"--disable-quic",
				],
			})
			.catch(() => {
				throw new CaptureError(
					"Chromium could not start. Install the pinned browser with Playwright and check its executable directory.",
				);
			});
		let result: T;
		try {
			const { viewport, dpr, locale, color_scheme, fonts, dataset } = profile;
			result = await capture({
				browser,
				gateway,
				offline: target.type === "reference" ? target.offline : undefined,
				environment: {
					browser_version: browser.version(),
					viewport,
					dpr,
					locale,
					color_scheme,
					fonts,
					dataset,
				},
			});
		} finally {
			await browser.close();
		}
		gateway.assertAllowed();
		return result;
	});

const watchReferenceIcon = async (page: Page, origin: string) => {
	const session = await page.context().newCDPSession(page);
	const defaultIcon = `${origin}/favicon.ico`;
	let fallbackRequested = false;
	let authoredRequest = false;
	// Playwright cancels URLs ending in /favicon.ico before the proxy sees them.
	// Chromium still reports whether the page itself initiated the request.
	session.on("Network.requestWillBeSent", ({ request, initiator }) => {
		if (!request.url.endsWith("/favicon.ico") || !/^https?:/u.test(request.url))
			return;
		if (request.url === defaultIcon && initiator.type === "other")
			fallbackRequested = true;
		else authoredRequest = true;
	});
	await session.send("Network.enable");
	return async () => {
		const declaresDefault =
			fallbackRequested &&
			(await page
				.locator('link[rel~="icon" i][href]')
				.evaluateAll(
					(links, url) =>
						links.some(
							(link) => link instanceof HTMLLinkElement && link.href === url,
						),
					defaultIcon,
				));
		if (authoredRequest || declaresDefault)
			throw new CaptureError(
				"The browser could not load an explicit favicon from the verified reference inventory.",
			);
	};
};

/** Open one isolated browser context with a finite case deadline. @throws CaptureError */
export const inCase = async <T>(
	runner: CaptureBrowser,
	capture: (page: Page) => Promise<T>,
): Promise<T> => {
	const { locale, viewport, dpr, color_scheme } = runner.environment;
	const context = await runner.browser.newContext({
		locale,
		viewport,
		deviceScaleFactor: dpr,
		colorScheme: color_scheme,
		timezoneId: "UTC",
		reducedMotion: "reduce",
		serviceWorkers: "block",
		acceptDownloads: false,
	});
	let timer: ReturnType<typeof setTimeout> | undefined;
	let extraPage = false;
	let blocked = false;
	const assertAllowed = () => {
		if (blocked)
			throw new CaptureError(
				"The browser attempted a connection outside the permitted HTTP origin.",
			);
		runner.gateway.assertAllowed();
	};
	try {
		await context.route("**/*", async (route) => {
			const request = route.request();
			if (new URL(request.url()).origin === runner.gateway.origin) {
				await route.continue();
				return;
			}
			const asset = runner.offline?.get(request.url());
			const method = request.method();
			if (
				asset &&
				!request.isNavigationRequest() &&
				(method === "GET" || method === "HEAD")
			) {
				// Use only verified local bytes. A fulfilled route never reaches the proxy or the remote origin.
				await route.fulfill({
					status: 200,
					contentType: asset.contentType,
					body: method === "HEAD" ? undefined : asset.body,
					headers: {
						"access-control-allow-origin": runner.gateway.origin,
						"x-content-type-options": "nosniff",
					},
				});
				return;
			}
			blocked = true;
			await route.abort();
		});
		await context.routeWebSocket("**/*", async (socket) => {
			blocked = true;
			await socket.close();
		});
		const page = await context.newPage();
		const verifyIcon =
			runner.offline && (await watchReferenceIcon(page, runner.gateway.origin));
		context.on("page", () => {
			extraPage = true;
		});
		page.setDefaultTimeout(actionTimeout);
		const result = await Promise.race([
			capture(page),
			new Promise<never>((_, reject) => {
				timer = setTimeout(
					() =>
						reject(
							new CaptureError(
								"The browser case exceeded its 12-second deadline.",
							),
						),
					caseTimeout,
				);
			}),
		]);
		assertAllowed();
		await verifyIcon?.();
		if (extraPage)
			throw new CaptureError("The scenario opened an additional browser page.");
		return result;
	} catch (error) {
		assertAllowed();
		if (error instanceof CaptureError) throw error;
		throw new CaptureError(
			"Chromium could not complete the capture. Check the browser installation and the case URL, selectors and readiness.",
		);
	} finally {
		clearTimeout(timer);
		await context.close();
	}
};

/** Open a page after installing network rules and demand a successful document response. @throws CaptureError */
export const navigate = async (page: Page, url: string): Promise<void> => {
	const response = await page.goto(url, { waitUntil: "load" });
	if (!response?.ok())
		throw new CaptureError(
			"The browser could not load a successful case document.",
		);
};

const productBuildHeader = "X-ViewTrace-Build";

/** Verify each main-document response against the expected build as the scenario runs. @throws CaptureError */
export const watchProductBuild = (
	page: Page,
	origin: string,
	expected: string,
) => {
	const isMainDocument = (request: Request): boolean =>
		request.isNavigationRequest() && request.frame() === page.mainFrame();
	let latestRequest: Request | undefined;
	let latestDocument: Response | undefined;
	let observedBuild: string | undefined;
	const unchecked: Response[] = [];
	page.on("request", (request) => {
		if (isMainDocument(request)) latestRequest = request;
	});
	page.on("response", (response) => {
		if (isMainDocument(response.request())) unchecked.push(response);
	});
	return async () => {
		for (const response of unchecked.splice(0)) {
			if (response.request().redirectedTo()) continue;
			if (!response.ok())
				throw new CaptureError(
					"The browser could not load a successful product document.",
				);
			const values = await response.headerValues(productBuildHeader);
			const [value] = values;
			// The proxy can coalesce repeated HTTP field lines into a comma-separated value.
			if (values.length > 1 || value?.includes(","))
				throw new CaptureError(
					`The product main document sent multiple ${productBuildHeader} headers.`,
				);
			if (!value)
				throw new CaptureError(
					`The product main document is missing the ${productBuildHeader} header.`,
				);
			if (value !== expected)
				throw new CaptureError(
					`The product main document ${productBuildHeader} header does not match the expected build.`,
				);
			observedBuild = value;
			latestDocument = response;
		}
		const currentUrl = new URL(page.url());
		if (
			!observedBuild ||
			!latestDocument ||
			latestDocument.request() !== latestRequest ||
			currentUrl.protocol !== "http:" ||
			currentUrl.origin !== origin
		)
			throw new CaptureError(
				"The product main document could not be tied to a verified build.",
			);
		return { build: observedBuild, document: latestDocument };
	};
};

/** Apply browser-native, strict CSS locator interactions. @throws Error */
export const act = async (page: Page, action: Action): Promise<void> => {
	const locator = page.locator(`css=${action.selector}`);
	switch (action.type) {
		case "fill":
			await locator.fill(action.value);
			break;
		case "click":
			await locator.click();
			break;
		case "double_click":
			await locator.dblclick();
			break;
		case "press":
			await locator.press(action.key);
			break;
		case "wait_for":
			await locator.waitFor({ state: action.state });
			break;
	}
};

/** Wait for fonts, decoded visible page images and painted frames before measuring. @throws CaptureError */
export const settle = async (
	page: Page,
	environment: Environment,
	fullPage = false,
): Promise<void> => {
	await page.mouse.move(0, 0);
	const ready = await page.evaluate(
		async ({ fonts, viewport, dpr, color_scheme, fullPage }) => {
			await document.fonts.ready;
			const visible = Array.from(document.images).filter((image) => {
				const bounds = image.getBoundingClientRect();
				return (
					bounds.width > 0 &&
					bounds.height > 0 &&
					(fullPage ||
						(bounds.top < window.innerHeight &&
							bounds.left < window.innerWidth))
				);
			});
			if (fullPage) for (const image of visible) image.loading = "eager";
			const decoded = await Promise.allSettled(
				visible.map((image) => image.decode()),
			);
			await new Promise<void>((resolve) =>
				requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
			);
			const canvas = document.createElement("canvas").getContext("2d");
			const sample = "ViewTrace mmWW 123";
			const generic = [
				"serif",
				"sans-serif",
				"monospace",
				"system-ui",
				"cursive",
				"fantasy",
			];
			const hasFont = (font: string): boolean => {
				if (generic.includes(font.toLowerCase())) return true;
				if (!canvas) return false;
				const family = `"${CSS.escape(font)}"`;
				return generic.slice(0, 3).some((fallback) => {
					canvas.font = `32px ${fallback}`;
					const baseline = canvas.measureText(sample).width;
					canvas.font = `32px ${family},${fallback}`;
					return (
						document.fonts.check(`32px ${family}`) &&
						canvas.measureText(sample).width !== baseline
					);
				});
			};
			return {
				images: decoded.every((result) => result.status === "fulfilled"),
				fonts: fonts.every(hasFont),
				profile:
					window.innerWidth === viewport.width &&
					window.innerHeight === viewport.height &&
					Math.abs(window.devicePixelRatio - dpr) < 0.00001 &&
					matchMedia(`(prefers-color-scheme: ${color_scheme})`).matches,
			};
		},
		{ ...environment, fullPage },
	);
	if (!ready.images)
		throw new CaptureError("A visible image could not be decoded.");
	if (!ready.fonts)
		throw new CaptureError(
			"A font family required by the capture profile was unavailable.",
		);
	if (!ready.profile)
		throw new CaptureError(
			"Chromium did not apply the requested capture profile.",
		);
};

/** The independently selected screenshot scope for one case. */
export interface CaptureScope {
	full_page?: boolean;
	capture_selector?: string;
}
/** Browser-produced PNG and, for explicit scopes, its observed physical dimensions. */
export interface ScopedImage {
	bytes: Buffer;
	dimensions?: { width: number; height: number };
}

const captureLocator = async (
	page: Page,
	selector: string,
): Promise<Locator> => {
	const locator = page.locator(`css=${selector}`);
	if ((await locator.count()) !== 1 || !(await locator.isVisible())) {
		throw new CaptureError(
			"The capture selector must match exactly one visible node.",
		);
	}
	await locator.scrollIntoViewIfNeeded();
	return locator;
};

/** Observe one browser capture scope after readiness, preserving physical size and CSS coordinates. @throws CaptureError */
export const observePage = async (
	page: Page,
	environment: Environment,
	selectors: Readonly<Record<string, string>>,
	scope: CaptureScope,
) => {
	const { capture_selector: selector, full_page: fullPage = false } = scope;
	const locator = selector ? await captureLocator(page, selector) : undefined;
	await settle(page, environment, fullPage);
	if (locator || fullPage) {
		const bounds = locator
			? await locator.boundingBox()
			: await page.evaluate(() => {
					const { documentElement: root, body } = document;
					return {
						width: Math.max(
							root.scrollWidth,
							root.clientWidth,
							body?.scrollWidth ?? 0,
						),
						height: Math.max(
							root.scrollHeight,
							root.clientHeight,
							body?.scrollHeight ?? 0,
						),
					};
				});
		if (!bounds || !pixelBudget({ viewport: bounds, dpr: environment.dpr })) {
			throw new CaptureError(
				"The requested screenshot scope is unavailable or exceeds the pixel budget.",
			);
		}
	}
	const nodes = await measure(page, selectors, scope);
	const options = { animations: "disabled", caret: "hide" } as const;
	const bytes = locator
		? await locator.screenshot(options)
		: await page.screenshot(fullPage ? { ...options, fullPage } : options);
	const image: ScopedImage =
		locator || fullPage
			? {
					bytes,
					dimensions: {
						width: bytes.readUInt32BE(16),
						height: bytes.readUInt32BE(20),
					},
				}
			: { bytes };
	return { nodes, image };
};

const nativeRole = async (
	session: CDPSession,
	root: number,
	selector: string,
	label: string,
) => {
	const { nodeId } = await session.send("DOM.querySelector", {
		nodeId: root,
		selector,
	});
	if (!nodeId)
		throw new CaptureError("The measured DOM changed during capture.");
	const {
		nodes: [node],
	} = await session.send("Accessibility.getPartialAXTree", {
		nodeId,
		fetchRelatives: false,
	});
	const role: unknown = node?.role?.value;
	const name: unknown = node?.name?.value;
	return {
		role: typeof role === "string" && role !== "none" ? role : "generic",
		text: label || (typeof name === "string" ? name : ""),
	};
};

/** Read single-match visible DOM nodes using CSS pixels and Chromium's accessibility roles. @throws CaptureError */
export const measure = async (
	page: Page,
	selectors: Readonly<Record<string, string>>,
	scope: CaptureScope,
) => {
	const raw = await page.evaluate(
		({ entries, properties, scope }) => {
			const root = scope.capture_selector
				? document
						.querySelector(scope.capture_selector)
						?.getBoundingClientRect()
				: null;
			const offsetX = root ? -root.x : scope.full_page ? window.scrollX : 0;
			const offsetY = root ? -root.y : scope.full_page ? window.scrollY : 0;
			return entries.map(([id, selector]) => {
				const selected = document.querySelectorAll(selector);
				if (selected.length > 1) return { ambiguous: true } as const;
				const el = selected[0];
				if (
					!el ||
					!el.checkVisibility({
						opacityProperty: true,
						visibilityProperty: true,
					})
				)
					return null;
				const { x, y, width, height } = el.getBoundingClientRect();
				if (width === 0 || height === 0) return null;
				const computed = getComputedStyle(el);
				const text =
					el instanceof HTMLElement ? el.innerText : (el.textContent ?? "");
				return {
					id,
					selector,
					text: text.trim(),
					bounds: { x: x + offsetX, y: y + offsetY, width, height },
					styles: Object.fromEntries(
						properties.map((property) => [
							property,
							computed.getPropertyValue(property),
						]),
					),
				};
			});
		},
		{ entries: Object.entries(selectors), properties: cssProperties, scope },
	);
	if (raw.some((entry) => entry && "ambiguous" in entry))
		throw new CaptureError("A semantic selector matched more than one node.");
	const session = await page.context().newCDPSession(page);
	try {
		const { root } = await session.send("DOM.getDocument");
		return Object.fromEntries(
			await Promise.all(
				raw.flatMap((entry) =>
					!entry || "ambiguous" in entry
						? []
						: [
								(async () => {
									const identity = await nativeRole(
										session,
										root.nodeId,
										entry.selector,
										entry.text,
									);
									return [
										entry.id,
										{ ...identity, bounds: entry.bounds, styles: entry.styles },
									] as const;
								})(),
							],
				),
			),
		);
	} finally {
		await session.detach();
	}
};

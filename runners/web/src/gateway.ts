import {
	createServer,
	type IncomingHttpHeaders,
	type IncomingMessage,
	request,
	type Server,
	type ServerResponse,
} from "node:http";
import { extname } from "node:path";
import type { OfflineResource } from "./contracts.js";
import { CaptureError } from "./errors.js";

const loopback = "127.0.0.1";
const upstreamTimeout = 8_000;

/** A browser target served directly from verified files or forwarded to one approved local service. */
export type Target =
	| {
			type: "reference";
			assets: ReadonlyMap<string, Buffer>;
			offline: ReadonlyMap<string, StaticAsset>;
	  }
	| { type: "product"; url: URL };
/** One short-lived browser network boundary. */
export type UpstreamObserver = (
	method: string,
	pathname: string,
	response: IncomingMessage,
) => void;

/** One short-lived browser network boundary. */
export interface Gateway {
	origin: string;
	proxy: string;
	assertAllowed: () => void;
	observeUpstream: (observer?: UpstreamObserver) => void;
}

/** Validate an explicit local application URL; the gateway connects to numeric loopback. @throws CaptureError */
export const localProductUrl = (value: string): URL => {
	let url: URL;
	try {
		url = new URL(value);
	} catch {
		throw new CaptureError("The product URL must be a local HTTP URL.");
	}
	if (
		url.protocol !== "http:" ||
		![loopback, "[::1]", "localhost"].includes(url.hostname) ||
		url.username ||
		url.password
	) {
		throw new CaptureError(
			"The product origin must be HTTP on 127.0.0.1, [::1], or localhost without credentials.",
		);
	}
	return url;
};

const contentTypes: Readonly<Record<string, string>> = {
	".html": "text/html; charset=utf-8",
	".htm": "text/html; charset=utf-8",
	".css": "text/css; charset=utf-8",
	".js": "text/javascript; charset=utf-8",
	".mjs": "text/javascript; charset=utf-8",
	".json": "application/json",
	".png": "image/png",
	".jpg": "image/jpeg",
	".jpeg": "image/jpeg",
	".webp": "image/webp",
	".svg": "image/svg+xml",
	".woff": "font/woff",
	".woff2": "font/woff2",
	".ttf": "font/ttf",
	".gif": "image/gif",
};

/** Verified static asset bytes and a runner-assigned content type. */
export interface StaticAsset {
	body: Buffer;
	contentType: string;
}

/** Resolve all HTTPS bindings against the already verified, immutable file inventory. @throws CaptureError */
export const bindOfflineResources = (
	bindings: readonly OfflineResource[],
	assets: ReadonlyMap<string, Buffer>,
): ReadonlyMap<string, StaticAsset> => {
	const files = new Map<string, StaticAsset>();
	for (const { url, path } of bindings) {
		if (files.has(url))
			throw new CaptureError(
				"The offline resource manifest contains a duplicate URL.",
			);
		const body = assets.get(path.slice("files/".length));
		const ext = extname(path).toLowerCase();
		const contentType = contentTypes[ext];
		if (
			!body ||
			!contentType ||
			(ext !== ".css" &&
				!contentType.startsWith("image/") &&
				!contentType.startsWith("font/"))
		) {
			throw new CaptureError(
				"Each offline URL must bind to an inventoried stylesheet, font or image.",
			);
		}
		files.set(url, { body, contentType });
	}
	return files;
};

const serveAsset = (
	assets: ReadonlyMap<string, Buffer>,
	url: URL,
	req: IncomingMessage,
	res: ServerResponse,
): boolean => {
	let path: string;
	try {
		path = decodeURIComponent(url.pathname.slice(1));
	} catch {
		res.writeHead(400).end();
		return false;
	}
	const body = assets.get(path);
	if (!body || (req.method !== "GET" && req.method !== "HEAD")) {
		res.writeHead(404).end();
		return false;
	}
	res.writeHead(200, {
		"content-type":
			contentTypes[extname(path).toLowerCase()] ?? "application/octet-stream",
		"content-length": body.length,
		"cache-control": "no-store",
	});
	res.end(req.method === "HEAD" ? undefined : body);
	return true;
};

const forward = (
	url: URL,
	req: IncomingMessage,
	res: ServerResponse,
	observe?: UpstreamObserver,
): void => {
	const hostname = url.hostname === "[::1]" ? "::1" : loopback;
	const headers: IncomingHttpHeaders = {
		...req.headers,
		host: url.host,
		"accept-encoding": "identity",
	};
	delete headers["proxy-authorization"];
	delete headers["proxy-connection"];
	const upstream = request(
		{
			hostname,
			port: url.port || 80,
			method: req.method,
			path: url.pathname + url.search,
			headers,
		},
		(response) => {
			res.writeHead(response.statusCode ?? 502, response.headers);
			observe?.(req.method ?? "", url.pathname, response);
			response.on("error", () => res.destroy());
			response.pipe(res);
		},
	);
	const timer = setTimeout(() => upstream.destroy(), upstreamTimeout);
	res.on("close", () => {
		clearTimeout(timer);
		upstream.destroy();
	});
	upstream.on("error", () => {
		if (res.headersSent) res.destroy();
		else res.writeHead(502).end();
	});
	req.on("error", () => upstream.destroy());
	req.pipe(upstream);
};

const listen = async (server: Server): Promise<string> =>
	new Promise((resolve, reject) => {
		server.once("error", reject);
		server.listen(0, loopback, () => {
			server.removeListener("error", reject);
			const socket = server.address();
			if (!socket || typeof socket === "string")
				reject(
					new CaptureError("The local network gateway has no TCP endpoint."),
				);
			else resolve(`http://${loopback}:${socket.port}`);
		});
	});

/** Run Chromium behind a fail-closed loopback proxy. Every redirect is checked as a new proxy request. @throws CaptureError */
export const withGateway = async <T>(
	target: Target,
	capture: (gateway: Gateway) => Promise<T>,
): Promise<T> => {
	let origin: string;
	let denied = false;
	let unservedReferenceRequest = false;
	let observer: UpstreamObserver | undefined;
	const server = createServer((req, res) => {
		let url: URL | undefined;
		try {
			// Proxied browser requests use absolute-form; origin-form is not part of this endpoint.
			url = new URL(req.url ?? "");
		} catch {
			res.writeHead(400).end();
			return;
		}
		if (url.origin !== origin || url.username || url.password) {
			denied = true;
			res.writeHead(403).end();
			return;
		}
		if (target.type === "reference") {
			if (!serveAsset(target.assets, url, req, res))
				unservedReferenceRequest = true;
		} else forward(url, req, res, observer);
	});
	server.on("connect", (_req, socket) => {
		denied = true;
		socket.destroy();
	});
	server.on("upgrade", (_req, socket) => {
		denied = true;
		socket.destroy();
	});
	try {
		const proxy = await listen(server);
		origin = target.type === "product" ? target.url.origin : proxy;
		return await capture({
			origin,
			proxy,
			observeUpstream: (next) => {
				observer = next;
			},
			assertAllowed: () => {
				if (denied)
					throw new CaptureError(
						"The browser attempted a connection outside the permitted HTTP origin.",
					);
				if (unservedReferenceRequest)
					throw new CaptureError(
						"The browser requested a resource outside the verified reference inventory or used an unsupported HTTP method.",
					);
			},
		});
	} finally {
		if (server.listening) {
			server.closeAllConnections();
			await new Promise<void>((resolve) => server.close(() => resolve()));
		}
	}
};

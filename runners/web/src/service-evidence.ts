import type { IncomingMessage } from "node:http";
import type { Page } from "playwright";
import type { ProductCase, Readback } from "./contracts.js";
import { CaptureError } from "./errors.js";
import type { Gateway } from "./gateway.js";

const maxBodyBytes = 256 * 1024;
const maxResponses = 64;

/** A recorded HTTP status and whitelisted projections from the response body. */
export interface ServiceEvent {
	type: "response" | "readback";
	id: string;
	status: number;
	values: Record<string, unknown>;
}

const selectFields = (
	bytes: Buffer,
	fields: Readback["fields"],
): Record<string, unknown> => {
	if (!Object.keys(fields).length) return {};
	if (bytes.length > maxBodyBytes)
		throw new CaptureError(
			"A service observation exceeds the body size limit.",
		);
	let data: unknown;
	try {
		data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
	} catch {
		throw new CaptureError(
			"A configured service observation did not return UTF-8 JSON.",
		);
	}
	const selected: Array<[string, unknown]> = [];
	for (const [key, pointer] of Object.entries(fields)) {
		let value = data;
		for (const segment of pointer ? pointer.slice(1).split("/") : []) {
			const name = segment.replaceAll("~1", "/").replaceAll("~0", "~");
			if (Array.isArray(value)) {
				value = /^(0|[1-9]\d*)$/u.test(name) ? value[Number(name)] : undefined;
			} else {
				value =
					value !== null &&
					typeof value === "object" &&
					Object.hasOwn(value, name)
						? // The own-property check establishes a valid key without traversing prototypes.
							(value as Record<string, unknown>)[name]
						: undefined;
			}
		}
		if (value !== undefined) selected.push([key, value]);
	}
	return Object.fromEntries(selected);
};

interface ObservedResponse {
	status: number;
	spec: Readback;
	body: Promise<Buffer | null>;
}

const readResponse = async (
	response: IncomingMessage,
	spec: Readback,
): Promise<Buffer | null> => {
	if (!Object.keys(spec.fields).length) return Buffer.alloc(0);
	const chunks: Buffer[] = [];
	let size = 0;
	return new Promise((resolve) => {
		const onData = (chunk: Buffer): void => {
			size += chunk.length;
			if (size > maxBodyBytes) {
				response.off("data", onData);
				resolve(null);
			} else chunks.push(chunk);
		};
		response.on("data", onData);
		response.once("end", () => resolve(Buffer.concat(chunks)));
		response.once("close", () => resolve(null));
	});
};

const readBack = async (
	page: Page,
	origin: string,
	spec: Readback,
): Promise<ServiceEvent> => {
	const url = new URL(spec.path, origin);
	// Use a numeric destination even for a caller-provided localhost URL.
	const cookies = await page.context().cookies(url.href);
	const headers = new Headers({ Host: url.host, "Cache-Control": "no-cache" });
	if (cookies.length)
		headers.set(
			"Cookie",
			cookies.map(({ name, value }) => `${name}=${value}`).join("; "),
		);
	if (url.hostname === "localhost") url.hostname = "127.0.0.1";
	const response = await fetch(url, {
		method: "GET",
		headers,
		redirect: "error",
		signal: AbortSignal.timeout(4_000),
	});
	const reader = response.body?.getReader();
	const chunks: Buffer[] = [];
	let bytes = 0;
	try {
		while (reader && Object.keys(spec.fields).length) {
			const chunk = await reader.read();
			if (chunk.done) break;
			bytes += chunk.value.length;
			if (bytes > maxBodyBytes)
				throw new CaptureError(
					"A service observation exceeds the body size limit.",
				);
			chunks.push(Buffer.from(chunk.value));
		}
	} finally {
		await reader?.cancel();
	}
	return {
		type: "readback",
		id: spec.id,
		status: response.status,
		values: selectFields(Buffer.concat(chunks), spec.fields),
	};
};

/** Tap authorized service responses ahead of the browser and read back durable state after actions. */
export const watchService = (
	page: Page,
	gateway: Gateway,
	observation: NonNullable<ProductCase["observe"]>,
) => {
	const observed: ObservedResponse[] = [];
	let overflow = false;
	gateway.observeUpstream((method, path, response) => {
		for (const spec of observation.responses ?? []) {
			if (spec.path !== path || spec.method !== method) continue;
			if (observed.length < maxResponses) {
				observed.push({
					status: response.statusCode ?? 502,
					spec,
					body: readResponse(response, spec),
				});
			} else overflow = true;
		}
	});
	return async (): Promise<ServiceEvent[]> => {
		gateway.observeUpstream();
		if (overflow)
			throw new CaptureError(
				"Too many responses matched the service observation rules.",
			);
		const events = await Promise.all(
			observed.map(async ({ status, spec, body }): Promise<ServiceEvent> => {
				const bytes = await body;
				if (!bytes)
					throw new CaptureError(
						"A service response was interrupted or exceeded the body size limit.",
					);
				return {
					type: "response",
					id: spec.id,
					status,
					values: selectFields(bytes, spec.fields),
				};
			}),
		);
		for (const spec of observation.readbacks ?? [])
			events.push(await readBack(page, gateway.origin, spec));
		return events;
	};
};

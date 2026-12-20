import { z } from "zod";

/** A bounded number of cases keeps the capture and artifact sizes finite. */
const maxCases = 64;
const label = z
	.string()
	.min(1)
	.max(200)
	.refine((value) => value.trim() === value);
const digest = z.string().regex(/^[a-f0-9]{64}$/);
const schemaVersion = z.literal(1);
const viewport = z.strictObject({
	width: z.int().positive().max(8192),
	height: z.int().positive().max(8192),
});
const hasControl = (value: string, includingSpace = false): boolean =>
	Array.from(value).some(
		(char) => char.charCodeAt(0) < (includingSpace ? 33 : 32),
	);
const settings = {
	viewport,
	dpr: z.number().positive().max(4),
	locale: label.refine((value) => {
		try {
			return Intl.getCanonicalLocales(value).length === 1;
		} catch {
			return false;
		}
	}),
	color_scheme: z.enum(["light", "dark"]),
	fonts: z.array(label).max(40),
	dataset: label,
};

/** Check the requested viewport before Chromium or the PNG decoder allocates pixels. */
export const pixelBudget = ({
	viewport,
	dpr,
}: Pick<Environment, "viewport" | "dpr">): boolean =>
	Math.ceil(viewport.width * dpr) * Math.ceil(viewport.height * dpr) <=
	32_000_000;

const environmentSchema = z.strictObject({
	browser_version: label,
	...settings,
});

/** Versioned capture profile shared by the independent runs. */
export const profileSchema = z.strictObject({
	schema_version: schemaVersion,
	id: label,
	...settings,
});
/** Validated profile input. */
export type Profile = z.infer<typeof profileSchema>;
/** Measurement environment and raster metadata. */
export type Environment = z.infer<typeof environmentSchema>;

/** Asset path format used by the importer and emitted evidence manifests. */
export const relativeAsset = z
	.string()
	.min(1)
	.max(1024)
	.refine(
		(value) =>
			!/[\\:]/u.test(value) &&
			!hasControl(value) &&
			value
				.split("/")
				.every((part) => part !== "" && part !== "." && part !== ".."),
	);

const captureScope = {
	full_page: z.boolean().optional(),
	capture_selector: z.string().min(1).max(1024).optional(),
};
const hasOneScope = (item: {
	full_page?: boolean;
	capture_selector?: string;
}): boolean => !(item.full_page && item.capture_selector);
const identity = { id: label, screen: label, state: label, variant: label };
const selector = z.string().min(1).max(1024);
const selectors = z
	.record(label, selector)
	.refine((map) => Object.keys(map).length <= 128);
const referenceCase = z
	.strictObject({
		...identity,
		...captureScope,
		profile: label,
		entry: relativeAsset,
		selectors,
		profile_sha256: digest.optional(),
		environment: environmentSchema.optional(),
	})
	.refine(hasOneScope, { path: ["capture_selector"] });

const offlineResource = z.strictObject({
	url: z
		.string()
		.max(4096)
		.refine((value) => {
			try {
				const url = new URL(value);
				return (
					url.protocol === "https:" &&
					!url.username &&
					!url.password &&
					!value.includes("#") &&
					url.href === value
				);
			} catch {
				return false;
			}
		}),
	path: relativeAsset.refine((value) => value.startsWith("files/")),
});

/** A static HTTPS resource URL associated with one inventoried local file. */
export type OfflineResource = z.infer<typeof offlineResource>;

/** Importer manifest read from an existing reference directory. */
export const referenceSchema = z.strictObject({
	schema_version: schemaVersion,
	reference_revision: label,
	approval: label,
	offline_resources: z.array(offlineResource).max(2000).optional(),
	cases: z.array(referenceCase).min(1).max(maxCases),
	files: z
		.array(z.strictObject({ path: relativeAsset, sha256: digest }))
		.min(1)
		.max(2000),
});
/** An imported raster or HTML case. */
export type ReferenceCase = z.infer<typeof referenceCase>;

const urlPath = z
	.string()
	.max(1024)
	.refine(
		(value) =>
			value.startsWith("/") &&
			!value.startsWith("//") &&
			!value.includes("\\") &&
			!hasControl(value, true),
	);
const evidencePath = urlPath.refine((value) => !/[?#]/u.test(value));
const pointer = z
	.string()
	.max(512)
	.regex(/^(?:\/(?:[^~]|~[01])*)?$/u);
const fields = z
	.record(label, pointer)
	.refine((map) => Object.keys(map).length <= 20);
const readback = z.strictObject({ id: label, path: evidencePath, fields });
const response = readback.extend({
	method: z.enum(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]),
});
const action = z.discriminatedUnion("type", [
	z.strictObject({
		type: z.literal("fill"),
		selector,
		value: z.string().max(10_000),
	}),
	z.strictObject({ type: z.literal("click"), selector }),
	z.strictObject({ type: z.literal("double_click"), selector }),
	z.strictObject({ type: z.literal("press"), selector, key: label }),
	z.strictObject({
		type: z.literal("wait_for"),
		selector,
		state: z.enum(["visible", "hidden", "attached", "detached"]),
	}),
]);
const productCase = z
	.strictObject({
		...identity,
		...captureScope,
		url: urlPath,
		ready: selector.optional(),
		settled: selector.optional(),
		selectors,
		actions: z.array(action).max(32),
		observe: z
			.strictObject({
				responses: z.array(response).max(16).optional(),
				readbacks: z.array(readback).max(16).optional(),
			})
			.optional(),
	})
	.refine(hasOneScope, { path: ["capture_selector"] });

/** Validated collection of browser actions and service observation instructions. */
export const scenarioSchema = z.strictObject({
	schema_version: schemaVersion,
	cases: z.array(productCase).min(1).max(maxCases),
});
/** One isolated browser case and its observation points. */
export type ProductCase = z.infer<typeof productCase>;
/** A configured projection of a service response at an endpoint. */
export type Readback = z.infer<typeof readback>;
/** One browser action, with no executable code accepted in the input. */
export type Action = z.infer<typeof action>;

/** Determine which fields uniquely identify a case in an observation. */
export const caseIdentity = ({
	id,
	screen,
	state,
	variant,
}: z.infer<typeof productCase> | ReferenceCase) => ({
	id,
	screen,
	state,
	variant,
});

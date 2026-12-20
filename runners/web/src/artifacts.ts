import { createHash } from "node:crypto";
import { constants } from "node:fs";
import {
	lstat,
	mkdir,
	mkdtemp,
	open,
	realpath,
	rename,
	rm,
	writeFile,
} from "node:fs/promises";
import { basename, dirname, join, relative, resolve, sep } from "node:path";
import type { z } from "zod";
import { relativeAsset } from "./contracts.js";
import { CaptureError } from "./errors.js";

const maxJsonBytes = 2 * 1024 * 1024;

/** Bind a manifest or evidence item to the exact bytes that were read or written. */
export const sha256 = (bytes: Buffer): string =>
	createHash("sha256").update(bytes).digest("hex");

/** Read only a regular non-symlink file under the cycle's byte budget. @throws CaptureError */
export const readBounded = async (
	path: string,
	maximum: number,
): Promise<Buffer> => {
	try {
		const file = await open(
			path,
			constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK,
		);
		try {
			const stat = await file.stat();
			if (!stat.isFile() || stat.size > maximum) {
				throw new CaptureError(
					"A source file is not regular or exceeds its size limit.",
				);
			}
			const buffer = Buffer.alloc(stat.size);
			const { bytesRead } = await file.read({ buffer });
			if (bytesRead !== stat.size || (await file.stat()).size !== stat.size) {
				throw new CaptureError("A source file changed while being read.");
			}
			return buffer;
		} finally {
			await file.close();
		}
	} catch (error) {
		if (error instanceof CaptureError) throw error;
		throw new CaptureError("A source file could not be opened safely.");
	}
};

/** Validate UTF-8 JSON, returning its exact source digest and safe field diagnostics. @throws CaptureError */
export const readJson = async <T>(
	path: string,
	schema: z.ZodType<T>,
	label: string,
) => {
	const bytes = await readBounded(path, maxJsonBytes);
	let data: unknown;
	try {
		data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
	} catch {
		throw new CaptureError(`${label} must contain UTF-8 JSON.`);
	}
	const result = schema.safeParse(data);
	if (!result.success) {
		const issue = result.error.issues[0];
		const fields = issue?.path.filter(
			(part) => typeof part === "number" || /^[a-z_]+$/u.test(String(part)),
		);
		throw new CaptureError(
			`${label} has an invalid value at ${fields?.join(".") || "the document root"}.`,
		);
	}
	return { value: result.data, digest: sha256(bytes) };
};

/** Resolve and inspect every component of a manifest path before opening it. @throws CaptureError */
export const evidencePath = async (
	root: string,
	name: string,
): Promise<string> => {
	if (!relativeAsset.safeParse(name).success)
		throw new CaptureError("Invalid asset path in the source inventory.");
	let path = root;
	try {
		for (const part of name.split("/")) {
			path = join(path, part);
			if ((await lstat(path)).isSymbolicLink())
				throw new CaptureError("Asset paths cannot include symlinks.");
		}
		if ((await realpath(path)) === path) return path;
	} catch (error) {
		if (error instanceof CaptureError) throw error;
	}
	throw new CaptureError("An asset in the source inventory is inaccessible.");
};

const requireAbsent = async (path: string): Promise<void> => {
	try {
		await lstat(path);
	} catch (error) {
		if (error instanceof Error && "code" in error && error.code === "ENOENT")
			return;
		throw error;
	}
	throw new CaptureError(
		"The output directory already exists. Choose a new destination.",
	);
};

/** Run against a staging directory and publish once no output artifact is in progress. @throws CaptureError */
export const atomicCapture = async <T>(
	output: string,
	source: string | null,
	operation: (staging: string) => Promise<T>,
): Promise<T> => {
	const requested = resolve(output);
	const parent = await realpath(dirname(requested)).catch(() => {
		throw new CaptureError(
			"The parent of the output directory must already exist.",
		);
	});
	const destination = join(parent, basename(requested));
	if (source) {
		const link = relative(source, destination);
		if (link === "" || (link !== ".." && !link.startsWith(`..${sep}`))) {
			throw new CaptureError(
				"Choose an output directory outside the source directory.",
			);
		}
	}
	await requireAbsent(destination);
	const lock = join(parent, `.${basename(destination)}.viewtrace-lock`);
	try {
		await mkdir(lock, { mode: 0o700 });
	} catch {
		throw new CaptureError(
			"The output lock is unavailable. Choose a new destination.",
		);
	}
	let staging: string | undefined;
	try {
		await requireAbsent(destination);
		staging = await mkdtemp(join(parent, ".viewtrace-staging-"));
		const result = await operation(staging);
		await requireAbsent(destination);
		await rename(staging, destination);
		staging = undefined;
		return result;
	} finally {
		try {
			if (staging) await rm(staging, { recursive: true, force: true });
		} finally {
			await rm(lock, { recursive: true, force: true });
		}
	}
};

/** Store capture bytes under deterministic case-indexed names in the current staging directory. */
export const writeImage = async (
	directory: string,
	index: number,
	bytes: Buffer,
) => {
	const path = `case-${index + 1}.png`;
	await writeFile(join(directory, path), bytes, { flag: "wx", mode: 0o600 });
	return { path, sha256: sha256(bytes) };
};

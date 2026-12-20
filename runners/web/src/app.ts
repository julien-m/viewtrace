import { Command, CommanderError } from "commander";
import type { ProductOptions, ReferenceOptions } from "./capture.js";
import { CaptureError } from "./errors.js";

/** The version of the installable standalone runner. */
export const version = "0.1.0";

const emit = (
	manifest: { cases: unknown[] },
	json: boolean | undefined,
	filename: string,
): void => {
	if (json) process.stdout.write(`${JSON.stringify(manifest)}\n`);
	else
		process.stdout.write(
			`Wrote ${filename} with ${manifest.cases.length} captured case(s).\n`,
		);
};

/** Parse CLI options, carry out the selected capture, and return a process status. */
export const run = async (argv: string[]): Promise<number> => {
	const program = new Command()
		.name("viewtrace-web")
		.description("Capture local browser reference and product evidence.")
		.version(version)
		.exitOverride()
		.showHelpAfterError("Run with --help for usage.");
	const reference = program
		.command("capture-reference")
		.description("Render a verified imported HTML or raster reference.")
		.exitOverride()
		.requiredOption("--input <path>", "Imported directory or reference.json")
		.requiredOption("--profile <path>", "Capture profile JSON")
		.requiredOption("--out <path>", "New output directory")
		.option("--json", "Write the manifest to stdout")
		.action(async (options: ReferenceOptions) => {
			// Load capture and browser code only after command-line help and validation.
			const { captureReference } = await import("./capture.js");
			emit(await captureReference(options), options.json, "rendered.json");
		});
	const product = program
		.command("capture-product")
		.description("Replay a scenario and observe a local product build.")
		.exitOverride()
		.requiredOption("--url <url>", "Local application HTTP origin")
		.requiredOption("--build <identity>", "Identity of the running build")
		.requiredOption("--scenario <path>", "Product scenario JSON")
		.requiredOption("--profile <path>", "Capture profile JSON")
		.requiredOption("--out <path>", "New output directory")
		.option("--json", "Write the manifest to stdout")
		.action(async (options: ProductOptions) => {
			// Load capture and browser code only after command-line help and validation.
			const { captureProduct } = await import("./capture.js");
			emit(await captureProduct(options), options.json, "actual.json");
		});
	// Commander checks unknown flags and positional values at the command boundary.
	reference.allowExcessArguments(false);
	product.allowExcessArguments(false);
	try {
		await program.parseAsync(argv);
		return 0;
	} catch (error) {
		if (error instanceof CommanderError) return error.exitCode === 0 ? 0 : 2;
		if (error instanceof CaptureError) {
			process.stderr.write(`Capture unavailable. ${error.message}\n`);
			return 2;
		}
		process.stderr.write(
			"Internal capture error. Verify that Chromium is installed and the destination is writable.\n",
		);
		return 3;
	}
};

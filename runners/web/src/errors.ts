/** Safe diagnostic for invalid input or incomplete capture. */
export class CaptureError extends Error {
	constructor(message: string) {
		super(message);
		this.name = "CaptureError";
	}
}

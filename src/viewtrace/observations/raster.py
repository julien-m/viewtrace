"""Compare digest-bound PNGs and create portable raster proof artifacts."""

import io
import warnings
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageChops
from pydantic import JsonValue

from .axes import unobserved
from .inputs import MAX_IMAGE_BYTES, ObservationInputError, read_link, sha256
from .models import Artifact, AxisResult, Finding, ImageReference

# Cap decoded work at a size that accommodates desktop screenshots at high DPR.
MAX_RASTER_PIXELS = 40_000_000
ArtifactSink = Callable[[Artifact, bytes], None]


def _read_image(root: Path, image: ImageReference) -> tuple[bytes, Image.Image]:
    raw = read_link(root, image.path, MAX_IMAGE_BYTES)
    if sha256(raw) != image.sha256:
        raise ObservationInputError("PNG digest does not match the capture")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:
                if image.width is not None and source.size != (image.width, image.height):
                    raise ObservationInputError("PNG dimensions do not match the capture")
                if source.width * source.height > MAX_RASTER_PIXELS:
                    raise ObservationInputError("PNG exceeds the decoded pixel limit")
                if getattr(source, "n_frames", 1) != 1:
                    raise ObservationInputError("PNG must contain exactly one frame")
                source.verify()
            with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:
                return raw, source.convert("RGBA")
    except (
        OSError,
        SyntaxError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ) as error:
        raise ObservationInputError("Unreadable or invalid PNG") from error


def _difference_mask(reference: Image.Image, product: Image.Image) -> Image.Image:
    # Take the union of pixels that changed in any RGBA channel, including areas with no pair.
    overlap = (0, 0, min(reference.width, product.width), min(reference.height, product.height))
    channels = ImageChops.difference(reference.crop(overlap), product.crop(overlap)).split()
    mask = channels[0]
    for channel in channels[1:]:
        mask = ImageChops.lighter(mask, channel)
    mask = mask.point([0, *([255] * 255)])
    if reference.size == product.size:
        return mask
    width = max(reference.width, product.width)
    height = max(reference.height, product.height)
    if width * height > MAX_RASTER_PIXELS:
        raise ObservationInputError("Image difference exceeds the decoded pixel limit")
    union = Image.new("L", (width, height))
    union.paste(255, (0, 0, reference.width, reference.height))
    union.paste(255, (0, 0, product.width, product.height))
    union.paste(mask, (0, 0))
    return union


def _write(sink: ArtifactSink, path: str, raw: bytes) -> Artifact:
    artifact = Artifact(path, sha256(raw))
    sink(artifact, raw)
    return artifact


def _encode_png(image: Image.Image) -> bytes:
    encoded = io.BytesIO()
    image.save(encoded, format="PNG")
    return encoded.getvalue()


def _side_by_side(reference: Image.Image, product: Image.Image) -> Image.Image:
    # Keep both captures at native resolution. Leave any unoccupied area transparent.
    width = reference.width + product.width
    height = max(reference.height, product.height)
    if width * height > MAX_RASTER_PIXELS:
        raise ObservationInputError("Side-by-side image exceeds the decoded pixel limit")
    canvas = Image.new("RGBA", (width, height))
    canvas.paste(reference, (0, 0))
    canvas.paste(product, (reference.width, 0))
    return canvas


def raster(
    reference: tuple[Path, ImageReference | None],
    product: tuple[Path, ImageReference | None],
    tolerance: float,
    required: bool,
    prefix: str,
    sink: ArtifactSink,
    *,
    include_side_by_side: bool,
) -> AxisResult:
    """Compare raster observations and emit original, delta and optional side-by-side PNGs."""
    captures: dict[str, Image.Image] = {}
    artifacts: dict[str, Artifact] = {}
    missing: list[Finding] = []
    invalid: list[Finding] = []
    for side, (root, link) in (("reference", reference), ("product", product)):
        if link is None:
            missing.append(Finding("image_unobserved", field=side))
            continue
        try:
            raw, captures[side] = _read_image(root, link)
        except ObservationInputError as error:
            invalid.append(Finding("image_invalid", field=side, details={"reason": str(error)}))
            continue
        artifacts[side] = _write(sink, f"{prefix}/{side}.png", raw)
    if invalid or missing:
        status = unobserved(required or bool(invalid), invalid + missing).status
        return AxisResult(status, invalid + missing, artifacts)

    left, right = captures["reference"], captures["product"]
    try:
        mask = _difference_mask(left, right)
    except ObservationInputError as error:
        return AxisResult(
            "incomplete",
            [Finding("image_delta_unavailable", details={"reason": str(error)})],
            artifacts,
        )
    changed = mask.histogram()[255]
    # Only pixels occupied by either capture participate in the changed percentage.
    union_size = (
        left.width * left.height
        + right.width * right.height
        - min(left.width, right.width) * min(left.height, right.height)
    )
    percent = 100 * changed / union_size
    artifacts["delta"] = _write(sink, f"{prefix}/delta.png", _encode_png(mask))
    bounds = mask.getbbox()
    metrics: dict[str, JsonValue] = {
        "reference_size_px": [left.width, left.height],
        "product_size_px": [right.width, right.height],
        "changed_pixels": changed,
        "compared_pixels": union_size,
        "changed_percent": percent,
        "tolerance_percent": tolerance,
        "changed_bounds_px": list(bounds) if bounds is not None else None,
    }
    findings: list[Finding] = []
    if left.size != right.size:
        findings.append(Finding("image_dimensions_mismatch"))
    if percent > tolerance:
        findings.append(Finding("image_outside_tolerance"))
    status = "divergent" if findings else "pass"
    if include_side_by_side:
        try:
            pair = _side_by_side(left, right)
            raw = _encode_png(pair)
            if len(raw) > MAX_IMAGE_BYTES:
                raise ObservationInputError("Side-by-side PNG exceeds the encoded byte limit")
        except ObservationInputError as error:
            # The derivative is for review. Original evidence and the measured verdict still stand.
            findings.append(Finding("side_by_side_unavailable", details={"reason": str(error)}))
        else:
            artifacts["side_by_side"] = _write(sink, f"{prefix}/side-by-side.png", raw)
            metrics["side_by_side_size_px"] = [pair.width, pair.height]
    return AxisResult(status, findings, artifacts, metrics)

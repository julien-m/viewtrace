"""Versioned capture inputs and computed report records."""

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, model_validator

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, Field(pattern=r"\S", max_length=200)]
Status = Literal["pass", "divergent", "incomplete", "not_observed"]
Event = dict[str, JsonValue]


class ObservationModel(BaseModel):
    """Reject undeclared properties and type coercion in capture files."""

    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class ImageReference(ObservationModel):
    """A relative PNG path, digest, and optional observed physical dimensions."""

    path: Annotated[str, Field(min_length=1, max_length=1024)]
    sha256: Digest
    width: Annotated[int, Field(gt=0)] | None = None
    height: Annotated[int, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def check_size_pair(self) -> Self:
        """Require dimensions together or omit them for older captures."""
        if self.model_fields_set & {"width", "height"} and (
            self.width is None or self.height is None
        ):
            raise ValueError("Provide both image dimensions or omit both")
        return self


class Viewport(ObservationModel):
    """CSS-pixel dimensions capped at the browser runner's viewport limit."""

    width: Annotated[int, Field(gt=0, le=8192)]
    height: Annotated[int, Field(gt=0, le=8192)]


class Environment(ObservationModel):
    """Recorded conditions under which a capture was collected."""

    browser_version: Label
    viewport: Viewport
    dpr: Annotated[float, Field(gt=0, le=4)]
    locale: Label
    color_scheme: Literal["dark", "light"]
    fonts: Annotated[list[Label], Field(max_length=40)]
    dataset: Label


class Bounds(ObservationModel):
    """Viewport-relative geometry in CSS pixels."""

    x: float
    y: float
    width: Annotated[float, Field(ge=0)]
    height: Annotated[float, Field(ge=0)]


class Node(ObservationModel):
    """Independently observed semantics, bounds and computed CSS."""

    role: str
    text: str
    bounds: Bounds
    styles: dict[Label, str]


class Observation(ObservationModel):
    """A captured case identity with independently optional capabilities."""

    id: Label
    screen: Label
    state: Label
    variant: Label
    image: ImageReference | None = None
    nodes: dict[Label, Node] | None = None

    @model_validator(mode="after")
    def reject_null_capabilities(self) -> Self:
        """Require producers to omit missing capabilities."""
        for field_name in ("image", "nodes", "events"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Omit unavailable {field_name} instead of supplying null")
        return self


class ProductObservation(Observation):
    """A product capture which can carry ordered service observations."""

    events: list[Event] | None = None


class Capture(ObservationModel):
    """Capture identity shared by both producers."""

    schema_version: Literal[1]
    profile: Label
    profile_sha256: Digest
    environment: Environment
    captured_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_version(self) -> Self:
        """Require integer schema versions, including when a boolean compares equal."""
        if type(self.schema_version) is not int:
            raise ValueError("schema_version must be an integer")
        return self

    @staticmethod
    def ensure_unique_cases(cases: list[Observation] | list[ProductObservation]) -> None:
        """Reject ambiguous case IDs within a capture."""
        if len({case.id for case in cases}) != len(cases):
            raise ValueError("Duplicate observation case ID")


class ReferenceCapture(Capture):
    """Independent reference evidence linked to an imported source."""

    kind: Literal["reference"]
    reference_revision: Label
    source_sha256: Digest
    cases: list[Observation]

    @model_validator(mode="after")
    def check_cases(self) -> Self:
        """Disallow duplicate evidence for a reference case."""
        self.ensure_unique_cases(self.cases)
        return self


class ProductCapture(Capture):
    """Product evidence linked to a build and scenario."""

    kind: Literal["product"]
    build: Label
    scenario_sha256: Digest
    origin: Label | None = None
    cases: list[ProductObservation]

    @model_validator(mode="after")
    def check_cases(self) -> Self:
        """Disallow duplicate evidence for a product case."""
        self.ensure_unique_cases(self.cases)
        if not self.build.strip():
            raise ValueError("Build identity must contain a non-whitespace character")
        return self


@dataclass(frozen=True)
class Finding:
    """Machine-readable diagnostic with optional local measurement context."""

    code: str
    node: str | None = None
    field: str | None = None
    details: dict[str, JsonValue] = dataclass_field(default_factory=dict)


@dataclass(frozen=True)
class Artifact:
    """A relative file emitted with the report and bound to its digest."""

    path: str
    sha256: str


@dataclass(frozen=True)
class AxisResult:
    """Result, findings and proof links for one independent comparison axis."""

    status: Status
    findings: list[Finding] = dataclass_field(default_factory=list)
    evidence: dict[str, Artifact] = dataclass_field(default_factory=dict)
    metrics: dict[str, JsonValue] = dataclass_field(default_factory=dict)

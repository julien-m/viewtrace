"""Validate requested scenario cases before any observations are available."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

NonBlank = Annotated[str, Field(pattern=r"\S")]
Sha256 = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
Capability = Literal["behavior", "structure", "geometry", "image"]


class CaseModel(BaseModel):
    """Closed case records accept native JSON types with no coercion of strings."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Tolerances(CaseModel):
    geometry_px: Annotated[float, Field(ge=0)]
    image_percent: Annotated[float, Field(ge=0, le=100)]


class Case(CaseModel):
    id: NonBlank
    journey: NonBlank
    step: NonBlank
    screen: NonBlank
    state: NonBlank
    variant: NonBlank
    profile: NonBlank
    profile_sha256: Sha256
    requirements: list[NonBlank]
    required: list[Capability]
    nodes: list[NonBlank]
    expected_events: list[dict[str, JsonValue]]
    tolerances: Tolerances

    @model_validator(mode="after")
    def validate_unique_lists(self) -> "Case":
        """Preserve event repetition and reject duplicated selection identifiers."""
        for field in ("requirements", "required", "nodes"):
            entries = getattr(self, field)
            if len(set(entries)) != len(entries):
                raise ValueError(f"{field} must contain unique entries")
        return self


class Cases(CaseModel):
    schema_version: Literal[1]
    project: NonBlank
    scope: NonBlank
    reference_revision: NonBlank
    cases: Annotated[list[Case], Field(min_length=1)]

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_version(cls, version: object) -> object:
        if type(version) is not int:
            raise ValueError("schema_version must be an integer")
        return version

    @model_validator(mode="after")
    def validate_unique_cases(self) -> "Cases":
        """Ensure case IDs and project-scoped scenario coordinates are unambiguous."""
        ids: set[str] = set()
        keys: set[tuple[str, ...]] = set()
        for index, case in enumerate(self.cases):
            if case.id in ids:
                raise ValueError(f"cases[{index}].id duplicates an existing case")
            ids.add(case.id)
            key = (case.journey, case.step, case.screen, case.state, case.variant, case.profile)
            if key in keys:
                raise ValueError(f"cases[{index}] duplicates existing scenario coordinates")
            keys.add(key)
        return self


class PreparedCases(Cases):
    """The validated case selection bound to the exact contract revision read."""

    contract_sha256: Sha256

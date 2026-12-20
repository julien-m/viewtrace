"""Validate, import and prepare usage contracts for offline review."""

from hashlib import sha256
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from viewtrace.storage import atomic_output

from .cases import Cases
from .documents import ContractError, case_error, document_bytes, read_document
from .graph import graph_issues
from .legacy.flow_contract import validate_flow_contract_v2
from .semantics import semantic_tree

NATIVE_KIND = "viewtrace-ui-contract"
LEGACY_KIND = "penflow-flow-contract"
CONTRACT_VERSION = 2
PENFLOW_ORIGIN = "https://github.com/julien-m/penflow"
PENFLOW_REVISION = "d1cca5b9f4040c06a96df398c9a9fb35d564e48f"


def _check_contract(contract: dict[str, Any], kind: str) -> None:
    if type(contract.get("version")) is not int or contract["version"] != CONTRACT_VERSION:
        raise ContractError(f"$.version: supported contract version is {CONTRACT_VERSION}")
    if contract.get("kind") != kind:
        raise ContractError(f"$.kind: expected {kind}")
    structural_issues = [
        (issue["path"], issue["code"])
        for issue in validate_flow_contract_v2(contract, kind)
        if issue["severity"] == "error" and issue["code"] != "contract.clarification.unresolved"
    ]
    if structural_issues:
        # Emit paths and validation codes only. The historical messages can include record data.
        raise ContractError("; ".join(f"{path}: {code}" for path, code in structural_issues))
    if supplemental_issues := list(graph_issues(contract)):
        raise ContractError(
            "; ".join(f"{path}: {message}" for path, message in supplemental_issues)
        )


def validate_contract(path: Path) -> dict[str, Any]:
    """Return the validated native contract without changing the source file."""
    data, _ = read_document(path)
    _check_contract(data, NATIVE_KIND)
    return data


def import_penflow_v2(source: Path, out: Path) -> dict[str, Any]:
    """Write a lossless usage contract, semantic graph and versioned import receipt."""
    original, raw = read_document(source)
    _check_contract(original, LEGACY_KIND)
    native = {**original, "kind": NATIVE_KIND}
    _check_contract(native, NATIVE_KIND)
    native_bytes = document_bytes(native)
    contract_sha256 = sha256(native_bytes).hexdigest()
    projected_bytes = document_bytes(semantic_tree(native, contract_sha256))
    receipt = {
        "schema_version": 1,
        "source": {
            "name": source.name,
            "sha256": sha256(raw).hexdigest(),
            "kind": LEGACY_KIND,
            "version": CONTRACT_VERSION,
        },
        "upstream": {"repository": PENFLOW_ORIGIN, "revision": PENFLOW_REVISION, "license": "MIT"},
        "contract": {
            "path": "usage-contract.json",
            "sha256": contract_sha256,
            "kind": NATIVE_KIND,
            "version": CONTRACT_VERSION,
        },
        "semantic_tree": {
            "path": "semantic-tree.json",
            "sha256": sha256(projected_bytes).hexdigest(),
        },
        "mapping": [
            {
                "source": f"$.{key}",
                "target": f"$.{key}",
                "transformation": "format identifier" if key == "kind" else "preserve value",
                "ambiguity": None,
            }
            for key in sorted(original)
        ],
        "notes": [
            "Historical contracts have no explicit node content_kind; it remains unspecified."
        ],
    }
    with atomic_output(out) as staging:
        (staging / "usage-contract.json").write_bytes(native_bytes)
        (staging / "semantic-tree.json").write_bytes(projected_bytes)
        (staging / "import.json").write_bytes(document_bytes(receipt))
    return receipt


def _case_references(contract: dict[str, Any], selection: Cases) -> None:
    screens = {
        screen["id"]: {state["id"] for state in screen["states"]} for screen in contract["screens"]
    }
    nodes = {node["semantic_id"]: node for node in contract["nodes"]}
    requirements = contract.get("requirements")
    requirement_ids = (
        {binding["requirement_id"] for binding in requirements["bindings"]}
        if requirements is not None
        else set()
    )
    for index, case in enumerate(selection.cases):
        path = f"$.cases[{index}]"
        if case.screen not in screens:
            raise ContractError(f"{path}.screen: screen does not exist in the contract")
        if case.state not in screens[case.screen]:
            raise ContractError(f"{path}.state: state does not belong to the case's screen")
        if requirements is not None and set(case.requirements) - requirement_ids:
            raise ContractError(
                f"{path}.requirements: requirement is missing from contract bindings"
            )
        for node_index, identifier in enumerate(case.nodes):
            node = nodes.get(identifier)
            if node is None or node["screen_id"] != case.screen:
                raise ContractError(
                    f"{path}.nodes[{node_index}]: node does not belong to the case's screen"
                )
            if "states" in node and case.state not in node["states"]:
                raise ContractError(
                    f"{path}.nodes[{node_index}]: node is unavailable in the case's state"
                )


def prepare(contract: Path, cases: Path, out: Path) -> dict[str, Any]:
    """Bind every selected case to the exact native contract bytes and publish once."""
    data, raw = read_document(contract)
    _check_contract(data, NATIVE_KIND)
    if data["needs_clarification"]:
        raise ContractError("$.needs_clarification: resolve open questions before preparing cases")
    case_document, _ = read_document(cases)
    try:
        selection = Cases.model_validate(case_document)
    except ValidationError as error:
        raise case_error(error) from error
    _case_references(data, selection)
    prepared = {**case_document, "contract_sha256": sha256(raw).hexdigest()}
    with atomic_output(out) as staging:
        (staging / "prepared.json").write_bytes(document_bytes(prepared))
    return prepared

"""Exercise offline contract import, graph closure and case preparation."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from viewtrace.contracts import import_penflow_v2, prepare, validate_contract
from viewtrace.contracts.cases import PreparedCases
from viewtrace.contracts.documents import ContractError

FIXTURE = Path(__file__).parent / "fixtures" / "legacy" / "checkout-contract.json"


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def historical() -> dict[str, Any]:
    value = json.loads(FIXTURE.read_bytes())
    assert isinstance(value, dict)
    return value


def test_published_contract_import_is_lossless_and_repeatable(
    tmp_path: Path, historical: dict[str, Any]
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    receipt = import_penflow_v2(FIXTURE, first)
    import_penflow_v2(FIXTURE, second)
    native = validate_contract(first / "usage-contract.json")
    assert native["kind"] == "viewtrace-ui-contract"
    assert {**native, "kind": historical["kind"]} == historical
    assert receipt["source"]["sha256"] == sha256(FIXTURE.read_bytes()).hexdigest()
    assert (
        receipt["contract"]["sha256"]
        == sha256((first / "usage-contract.json").read_bytes()).hexdigest()
    )
    assert {item["source"] for item in receipt["mapping"]} == {f"$.{key}" for key in historical}
    for artifact in ("usage-contract.json", "semantic-tree.json", "import.json"):
        assert (first / artifact).read_bytes() == (second / artifact).read_bytes()
    tree = json.loads((first / "semantic-tree.json").read_bytes())
    assert tree["source"]["sha256"] == receipt["contract"]["sha256"]
    assert set(tree["nodes"]) == {node["semantic_id"] for node in historical["nodes"]}
    assert tree["actions"] == historical["actions"]
    assert tree["guards"] == historical["guards"]
    assert tree["permissions"] == historical["permissions"]
    assert tree["transitions"] == historical["transitions"]
    with pytest.raises(FileExistsError):
        import_penflow_v2(FIXTURE, first)
    assert (first / "usage-contract.json").read_bytes() == (
        second / "usage-contract.json"
    ).read_bytes()


@pytest.mark.parametrize(
    ("collection", "index", "field", "replacement", "diagnostic"),
    [
        ("flows", 0, "entry_screen", "missing-screen", "entry_screen"),
        ("nodes", 0, "children", ["missing-node"], "missing_node"),
        ("nodes", 0, "children", ["checkout.root"], "contract.graph.cycle"),
        ("nodes", 1, "parent", "checkout.pay_now", "parent must agree"),
        ("nodes", 1, "states", ["unknown"], "states must exist"),
        ("actions", 0, "guard", "no-such-guard", "missing_guard"),
        ("actions", 0, "source_node", "missing-node", "source node must exist"),
        ("guards", 0, "operator", "equals", "contract.guard.incomplete"),
        ("transitions", 0, "guard", "no-such-guard", "guard must exist"),
        ("transitions", 0, "trigger", "checkout.pay_now", None),
        ("transitions", 0, "to_state", "invalid", "missing_state"),
        ("transitions", 1, "to_state", "default", "mutation error state"),
    ],
)
def test_import_checks_graph_guards_and_actions(
    tmp_path: Path,
    historical: dict[str, Any],
    collection: str,
    index: int,
    field: str,
    replacement: object,
    diagnostic: str | None,
) -> None:
    historical[collection][index][field] = replacement
    path = _write(tmp_path / "edited.json", historical)
    out = tmp_path / "imported"
    if diagnostic is None:
        import_penflow_v2(path, out)
    else:
        with pytest.raises(ContractError, match=diagnostic.replace(".", r"\.")):
            import_penflow_v2(path, out)
        assert not out.exists()
    assert json.loads(path.read_bytes()) == historical


@pytest.mark.parametrize("field", ["id", "semantic_id", "test_id"])
def test_duplicate_node_id_in_any_registry_is_rejected(
    tmp_path: Path, historical: dict[str, Any], field: str
) -> None:
    historical["nodes"][1][field] = historical["nodes"][0][field]
    path = _write(tmp_path / "edited.json", historical)
    with pytest.raises(ContractError, match=rf"\$\.nodes\[1\]\.{field}.*duplicate"):
        import_penflow_v2(path, tmp_path / "imported")


def test_no_repair_for_missing_action_guard(tmp_path: Path, historical: dict[str, Any]) -> None:
    del historical["actions"][0]["guard"]
    with pytest.raises(ContractError, match=r"\$\.actions\[0\]\.guard"):
        import_penflow_v2(_write(tmp_path / "partial.json", historical), tmp_path / "imported")


def _expanded_contract(historical: dict[str, Any]) -> dict[str, Any]:
    screen = historical["screens"][0]
    root, row, *_ = historical["nodes"]
    root.update(owner={"scope": "screen", "screen": screen["id"]})
    row.update(parent=root["id"], states=[screen["states"][0]["id"]])
    row["repeat_model"] = {
        "collection": "checkout.order_summary",
        "item_model": "checkout",
        "item_key": "selected_payment_method",
        "instance_id_template": "row-{checkout.selected_payment_method}",
    }
    row["visible_when"] = {"fact": "checkout.available", "in": [True]}
    historical["guards"][0].update(
        variable="payment.ready",
        operator="equals",
        value="true",
        source="runtime_result",
        enforcement="refusal",
    )
    confirmation = {
        "id": "confirmation",
        "root_node": "confirmation.root",
        "states": [{"id": "received"}],
        "flow_id": screen["flow_id"],
        "static": True,
        "static_reason": "Read-only result",
    }
    historical["screens"].append(confirmation)
    historical["nodes"].append(
        {
            "id": confirmation["root_node"],
            "screen_id": confirmation["id"],
            "semantic_id": "confirmation",
            "role": "screen",
        }
    )
    historical["transitions"][0].update(
        to_screen=confirmation["id"], to_state=confirmation["states"][0]["id"]
    )
    historical["requirements"] = {
        "source_kind": "livespec-fr-ac-v1",
        "source_refs": [{"path": "spec.md", "sha256": "0" * 64}],
        "bindings": [{"requirement_id": "AC-001", "obligation_id": f"node:{root['semantic_id']}"}],
    }
    historical["outcome_expectations"] = [
        {
            "obligation_id": f"node:{root['semantic_id']}",
            "source_pointer": "/nodes/0",
            "category": "structure",
            "assertions": [
                {
                    "operator": "equals",
                    "pointer": "/after/role",
                    "expected": root["role"],
                    "capability": "ui",
                }
            ],
        }
    ]
    historical["system_returns"] = [
        {
            "id": "back",
            "screen_id": confirmation["id"],
            "event": "back",
            "source": {
                "requirement_id": "AC-001",
                "source_pointer": "spec.md#/return",
                "text_sha256": "1" * 64,
            },
            "destination": {
                "kind": "screen",
                "screen_id": screen["id"],
                "state": screen["states"][0]["id"],
            },
        }
    ]
    historical["verification_policy"] = {
        "version": 1,
        "generated_docs": "required",
        "native_geometry": "not_applicable",
        "homologous_references": "not_applicable",
        "native_export": "not_applicable",
    }
    historical["needs_review"] = True
    return historical


def _selection(contract: dict[str, Any]) -> dict[str, Any]:
    screen = contract["screens"][0]
    return {
        "schema_version": 1,
        "project": "checkout-demo",
        "scope": "web",
        "reference_revision": "reviewed-1",
        "cases": [
            {
                "id": "refused-payment",
                "journey": "purchase",
                "step": "submit checkout",
                "screen": screen["id"],
                "state": screen["states"][0]["id"],
                "variant": "guard-not-satisfied",
                "profile": "test-browser",
                "profile_sha256": "2" * 64,
                "requirements": ["AC-001"],
                "required": ["behavior", "structure"],
                "nodes": [contract["nodes"][1]["semantic_id"]],
                "expected_events": [
                    {"kind": "submit_refused", "reason": "guard_unsatisfied"},
                    {"kind": "effect_count", "count": 0},
                ],
                "tolerances": {"geometry_px": 0, "image_percent": 0},
            },
        ],
    }


def test_multiscreen_repeating_node_and_refused_behavior_are_preserved(
    tmp_path: Path, historical: dict[str, Any]
) -> None:
    expanded = _expanded_contract(historical)
    out = tmp_path / "imported"
    import_penflow_v2(_write(tmp_path / "multi.json", expanded), out)
    contract_path = out / "usage-contract.json"
    native = validate_contract(contract_path)
    assert {**native, "kind": historical["kind"]} == expanded
    projection = json.loads((out / "semantic-tree.json").read_bytes())
    row = projection["nodes"][expanded["nodes"][1]["semantic_id"]]
    assert row["repeat_model"] == expanded["nodes"][1]["repeat_model"]
    assert row["parent_semantic_id"] == expanded["nodes"][0]["semantic_id"]
    assert row["visible_when"] == expanded["nodes"][1]["visible_when"]
    for field in (
        "requirements",
        "outcome_expectations",
        "system_returns",
        "verification_policy",
        "needs_review",
    ):
        assert projection[field] == expanded[field]
    selection = _selection(native)
    confirmation = expanded["screens"][1]
    selection["cases"].append(
        {
            **selection["cases"][0],
            "id": "confirmation",
            "step": "review confirmation",
            "screen": confirmation["id"],
            "state": confirmation["states"][0]["id"],
            "nodes": [projection["screens"][1]["root_semantic_id"]],
            "required": ["image"],
            "expected_events": [],
        }
    )
    cases = _write(tmp_path / "cases.json", selection)
    prepared = prepare(contract_path, cases, tmp_path / "prepared")
    assert prepared == {
        **selection,
        "contract_sha256": sha256(contract_path.read_bytes()).hexdigest(),
    }
    assert (
        PreparedCases.model_validate(prepared).cases[0].expected_events
        == selection["cases"][0]["expected_events"]
    )


@pytest.mark.parametrize(
    ("field", "replacement", "diagnostic"),
    [
        ("screen", "unknown-screen", "screen does not exist"),
        ("state", "unknown-state", "state does not belong"),
        ("nodes", ["confirmation"], "node does not belong"),
        ("requirements", ["AC-999"], "requirement is missing"),
        ("profile_sha256", "wrong-digest", "profile_sha256"),
        ("required", ["image", "image"], "unique entries"),
        ("tolerances", {"geometry_px": "2", "image_percent": 0}, "geometry_px"),
    ],
)
def test_prepare_rejects_bad_case_without_writing_output(
    tmp_path: Path,
    historical: dict[str, Any],
    field: str,
    replacement: object,
    diagnostic: str,
) -> None:
    contract = {**_expanded_contract(historical), "kind": "viewtrace-ui-contract"}
    selection = _selection(contract)
    selection["cases"][0][field] = replacement
    contract_path = _write(tmp_path / "native.json", contract)
    cases = _write(tmp_path / "cases.json", selection)
    out = tmp_path / "prepared"
    with pytest.raises(ContractError, match=diagnostic):
        prepare(contract_path, cases, out)
    assert not out.exists()


def test_import_preserves_questions_and_native_preparation_governs_them(
    tmp_path: Path, historical: dict[str, Any]
) -> None:
    historical["needs_clarification"] = ["Do buyer permissions apply to delegated payments?"]
    out = tmp_path / "imported"
    import_penflow_v2(_write(tmp_path / "draft.json", historical), out)
    contract_path = out / "usage-contract.json"
    native = validate_contract(contract_path)
    assert native["needs_clarification"] == historical["needs_clarification"]
    with pytest.raises(ContractError, match=r"\$\.needs_clarification"):
        prepare(
            contract_path,
            _write(tmp_path / "cases.json", _selection(native)),
            tmp_path / "prepared",
        )


def test_validation_rejects_wrong_format_and_duplicate_json_keys(
    tmp_path: Path, historical: dict[str, Any]
) -> None:
    with pytest.raises(ContractError, match=r"\$\.kind"):
        validate_contract(FIXTURE)
    path = _write(
        tmp_path / "unsupported.json",
        {**historical, "kind": "viewtrace-ui-contract", "version": 2.0},
    )
    with pytest.raises(ContractError, match=r"\$\.version"):
        validate_contract(path)
    path.write_text('{"version":2,"version":2}', encoding="utf-8")
    with pytest.raises(ContractError, match="duplicate properties"):
        validate_contract(path)


def test_repeat_template_must_use_declared_item_key(
    tmp_path: Path, historical: dict[str, Any]
) -> None:
    contract = _expanded_contract(historical)
    contract["nodes"][1]["repeat_model"]["instance_id_template"] = "row-{index}"
    with pytest.raises(ContractError, match="stable item key"):
        import_penflow_v2(_write(tmp_path / "repeat.json", contract), tmp_path / "imported")


@pytest.mark.parametrize(
    ("duplicate_id", "diagnostic"),
    [(True, "duplicates an existing case"), (False, "duplicates existing scenario coordinates")],
)
def test_prepare_rejects_case_aliases(
    tmp_path: Path, historical: dict[str, Any], duplicate_id: bool, diagnostic: str
) -> None:
    contract = {**_expanded_contract(historical), "kind": "viewtrace-ui-contract"}
    selection = _selection(contract)
    repeated = dict(selection["cases"][0])
    if not duplicate_id:
        repeated["id"] = "alias-of-original"
    selection["cases"].append(repeated)
    with pytest.raises(ContractError, match=diagnostic):
        prepare(
            _write(tmp_path / "native.json", contract),
            _write(tmp_path / "cases.json", selection),
            tmp_path / "prepared",
        )


def test_native_contract_accepts_an_explicit_content_classification(
    tmp_path: Path, historical: dict[str, Any]
) -> None:
    contract = {**historical, "kind": "viewtrace-ui-contract"}
    contract["nodes"][1]["content_kind"] = "decorative"
    native = _write(tmp_path / "native.json", contract)
    assert validate_contract(native)["nodes"][1]["content_kind"] == "decorative"
    contract["nodes"][1]["content_kind"] = "unknown"
    with pytest.raises(ContractError, match=r"\$\.nodes\[1\]\.content_kind"):
        validate_contract(_write(native, contract))

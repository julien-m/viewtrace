"""Validate cross-record links that need stronger closure than the historical schema."""

import re
from collections.abc import Iterator
from typing import Any

Contract = dict[str, Any]  # The JSON Schema supplies structural types before graph validation.
ReferenceIssue = tuple[str, str]


def graph_issues(contract: Contract) -> Iterator[ReferenceIssue]:
    """Report incompatible local links without modifying historical data."""
    screens = {screen["id"]: screen for screen in contract["screens"]}
    nodes = {node["id"]: node for node in contract["nodes"]}
    semantic_nodes = {node["semantic_id"]: node for node in nodes.values()}
    transitions = {transition["id"]: transition for transition in contract["transitions"]}
    permissions = {permission["id"]: permission for permission in contract["permissions"]}
    parents = {child: node["id"] for node in nodes.values() for child in node.get("children", [])}
    for index, flow in enumerate(contract["flows"]):
        if screens.get(flow["entry_screen"], {}).get("flow_id") != flow["id"]:
            yield f"$.flows[{index}].entry_screen", "entry screen must belong to its flow"
    for index, node in enumerate(contract["nodes"]):
        yield from _node_issues(
            node, screens[node["screen_id"]], parents, nodes, semantic_nodes, index
        )
    for index, action in enumerate(contract["actions"]):
        yield from _action_issues(action, nodes, semantic_nodes, transitions, permissions, index)
    yield from _transition_owner_issues(contract, nodes)
    yield from _registry_issues(contract)
    yield from _outcome_issues(contract)


def _node_issues(
    node: Contract,
    screen: Contract,
    parents: dict[str, str],
    nodes: dict[str, Contract],
    semantic_nodes: dict[str, Contract],
    index: int,
) -> Iterator[ReferenceIssue]:
    path = f"$.nodes[{index}]"
    for field in ("semantic_id", "test_id", "role"):
        if field in node and not node[field].strip():
            yield f"{path}.{field}", "value must be non-blank"
    if "parent" in node and node["parent"] != parents.get(node["id"]):
        yield f"{path}.parent", "parent must agree with the containment graph"
    states = node.get("states", [])
    if len(set(states)) != len(states):
        yield f"{path}.states", "states must be unique"
    if set(states) - {state["id"] for state in screen["states"]}:
        yield f"{path}.states", "states must exist on the node's screen"
    owner = node.get("owner", {})
    if owner.get("scope") == "screen" and owner["screen"] != screen["id"]:
        yield f"{path}.owner.screen", "owner must be the node's screen"
    section_id = owner.get("section")
    if isinstance(section_id, str):
        section = nodes.get(section_id) or semantic_nodes.get(section_id)
        if not section or section.get("kind") != "section" or section["screen_id"] != screen["id"]:
            yield f"{path}.owner.section", "section must exist on the node's screen"
    if (repeat := node.get("repeat_model")) and not _has_stable_key(repeat):
        yield (
            f"{path}.repeat_model.instance_id_template",
            "template must include the stable item key",
        )


def _has_stable_key(repeat: Contract) -> bool:
    key = repeat["item_key"]
    template = repeat["instance_id_template"]
    tokens = re.findall(r"\{([^{}]+)\}", template)
    # Published contracts use either a field alone or an item expression such as task.id.
    return any(token.rsplit(".", 1)[-1] == key for token in tokens) and not re.search(
        r"[{}]", re.sub(r"\{[^{}]+\}", "", template)
    )


def _action_issues(
    action: Contract,
    nodes: dict[str, Contract],
    semantic_nodes: dict[str, Contract],
    transitions: dict[str, Contract],
    permissions: dict[str, Contract],
    index: int,
) -> Iterator[ReferenceIssue]:
    path = f"$.actions[{index}]"
    node = nodes[action["node"]]
    if "source_node" in action:
        reference = action["source_node"]
        source = nodes.get(reference) or semantic_nodes.get(reference)
        if not source or source["screen_id"] != node["screen_id"]:
            yield f"{path}.source_node", "source node must exist on the action's screen"
    if "permission" in action and permissions[action["permission"]]["action"] != action["id"]:
        yield f"{path}.permission", "permission must authorize this action"
    for field in ("success_transition", "error_transition"):
        if field in action and transitions[action[field]]["action"] != action["id"]:
            yield f"{path}.{field}", "transition must belong to this action"
    if action.get("success_transition") and action["success_transition"] == action.get(
        "error_transition"
    ):
        yield f"{path}.error_transition", "success and error transitions must be distinct"
    if (destination := action.get("destination")) and "transition" in destination:
        transition = transitions.get(destination["transition"])
        if not transition or (
            transition["action"],
            transition["to_screen"],
            transition["to_state"],
        ) != (action["id"], destination["screen"], destination["state"]):
            yield (
                f"{path}.destination.transition",
                "transition must reach this action's destination",
            )


def _transition_owner_issues(
    contract: Contract, nodes: dict[str, Contract]
) -> Iterator[ReferenceIssue]:
    actions = {action["id"]: action for action in contract["actions"]}
    guards = {guard["id"] for guard in contract["guards"]}
    mutations = {mutation["id"]: mutation for mutation in contract["mutations"]}
    for index, node in enumerate(contract["nodes"]):
        if "action" in node and actions.get(node["action"], {}).get("node") != node["id"]:
            yield f"$.nodes[{index}].action", "action must belong to this node"
    for index, transition in enumerate(contract["transitions"]):
        action = actions.get(transition["action"])
        if not action:
            yield f"$.transitions[{index}].action", "action must exist in the contract"
            continue
        node = nodes[action["node"]]
        if transition["from_screen"] != node["screen_id"]:
            yield (
                f"$.transitions[{index}].from_screen",
                "transition must start on its action's screen",
            )
        if transition["trigger"] not in {action["id"], node["id"]}:
            yield (
                f"$.transitions[{index}].trigger",
                "trigger must be the declared action or its node",
            )
        mutation = mutations.get(action.get("mutation"))
        if (
            mutation
            and transition["id"] == action.get("error_transition")
            and (transition["to_screen"], transition["to_state"])
            != (node["screen_id"], mutation["error_state"])
        ):
            yield (
                f"$.transitions[{index}].to_state",
                "error transition must reach the mutation error state on its action's screen",
            )
        if "guard" in transition and transition["guard"] not in guards:
            yield f"$.transitions[{index}].guard", "guard must exist in the contract"


def _registry_issues(contract: Contract) -> Iterator[ReferenceIssue]:
    for collection, items in (
        ("$.relations", contract.get("relations", [])),
        ("$.outcome_expectations", contract.get("outcome_expectations", [])),
        *(
            (f"$.screens[{index}].states", screen["states"])
            for index, screen in enumerate(contract["screens"])
        ),
        *(
            (f"$.entities[{index}].fields", entity["fields"])
            for index, entity in enumerate(contract["entities"])
        ),
    ):
        field = "obligation_id" if collection == "$.outcome_expectations" else "id"
        seen: set[str] = set()
        for index, item in enumerate(items):
            if item[field] in seen:
                yield f"{collection}[{index}].{field}", "duplicate id in collection"
            seen.add(item[field])


def _outcome_issues(contract: Contract) -> Iterator[ReferenceIssue]:
    for index, outcome in enumerate(contract.get("outcome_expectations", [])):
        if not _resolves_pointer(contract, outcome["source_pointer"]):
            yield (
                f"$.outcome_expectations[{index}].source_pointer",
                "pointer must resolve inside the contract",
            )


def _resolves_pointer(contract: Contract, pointer: str) -> bool:
    if not pointer.startswith("/") or re.search(r"~(?:[^01]|$)", pointer):
        return False
    current: Any = contract  # JSON Pointer traverses values whose types vary with the pointer.
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif (
            isinstance(current, list)
            and re.fullmatch(r"(?:0|[1-9][0-9]*)", key)
            and len(key) <= len(str(len(current)))
            and int(key) < len(current)
        ):
            current = current[int(key)]
        else:
            return False
    return True

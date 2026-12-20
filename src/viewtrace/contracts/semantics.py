"""Build the portable semantic tree from a validated usage contract."""

from typing import Any


def semantic_tree(contract: dict[str, Any], contract_sha256: str) -> dict[str, Any]:
    """Project stable parent and child edges while retaining original contract metadata."""
    by_id = {node["id"]: node["semantic_id"] for node in contract["nodes"]}
    parents = {
        child_id: node["semantic_id"]
        for node in contract["nodes"]
        for child_id in node.get("children", [])
    }
    nodes = {}
    for node in contract["nodes"]:
        projected = {
            **node,
            "child_semantic_ids": [by_id[child] for child in node.get("children", [])],
        }
        if node["id"] in parents:
            projected["parent_semantic_id"] = parents[node["id"]]
        nodes[node["semantic_id"]] = projected
    return {
        **{
            key: value
            for key, value in contract.items()
            if key not in {"kind", "version", "nodes", "screens"}
        },
        "kind": "viewtrace-semantic-tree",
        "version": 1,
        "contract_version": contract["version"],
        # Source pointers in metadata refer to the unprojected contract records.
        "source": {"path": "usage-contract.json", "sha256": contract_sha256},
        "nodes": nodes,
        "screens": [
            {**screen, "root_semantic_id": by_id[screen["root_node"]]}
            for screen in contract["screens"]
        ],
    }

# Provenance and notices

ViewTrace code and its folder submission fixture were created for this repository. The folder fixture uses synthetic data. Keep product exports, actual user data, and locally collected evidence out of version control.

The historical reader uses the published Penflow tree at [d1cca5b](https://github.com/julien-m/penflow/tree/d1cca5b9f4040c06a96df398c9a9fb35d564e48f). Read [the upstream MIT notice](src/viewtrace/contracts/legacy/LICENSE) for reused schemas and the historical contract fixture. Penflow's source provenance and third-party notice identify the bundled Inter fonts as separate assets. ViewTrace's example uses the browser profile's system fonts. Python and browser tools are resolved by the package locks with their upstream notices.

| Upstream files | ViewTrace paths | Adaptation and verification |
|---|---|---|
| `penflow/schemas/{flow-contract-v2,c51-contracts}.schema.json` | `src/viewtrace/contracts/legacy/schemas/` | Original bytes. The local loader accepts the native format identifier and keeps the original schema for legacy validation. |
| `penflow/{flow_contract,flow_contract_context,contract_actions,contract_causality,contract_graph,contract_records,contract_references,contract_system_returns,schema_cache}.py` | `src/viewtrace/contracts/legacy/` | Local package references and schema registration. The legacy and native validation paths were compared against the exact upstream checkout. |
| `examples/full/flow-ui-contract/contract.json` | [Historical checkout test contract](tests/fixtures/legacy/checkout-contract.json) | Original bytes. All historical fields survive the import except for the format identifier. The tests exercise broken references and ambiguity separately. |

The upstream full and demo checkout contracts each yielded one screen, four nodes, one action, and two transitions during the isolated parity check. ViewTrace measures the product's browser and service evidence with its own runner. Existing historical certification records remain part of the migration reference.

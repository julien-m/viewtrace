# Submit a folder

The scenario starts with an empty form. A submitter enters a folder name and submits it once. Confirmation includes a service readback of the newly created record. The example also exercises a local details panel, incomplete input, the loading state, a service failure, and a double click. The test service stores synthetic data in memory and resets each case.

Read [the usage contract](usage-contract.json) for the action graph. Read [the input generator](write_inputs.py) for the independent static prototype and the cases chosen before capture. The actual application runs with [its own code and service](product/server.py) on a loopback port. Its service readback verifies storage independently of the visible success message.

The product server computes its build identity from the served assets and fixture implementation at startup and returns it in `X-ViewTrace-Build` on the case document. Read [the browser runner's product scenario contract](../../runners/web/README.md#product-scenario) for the required header.

With both installed executables on `PATH`, run each scenario from this repository in a fresh directory.

```bash
work=$(mktemp -d)
python3 examples/folder/run.py --out "$work/baseline"
python3 examples/folder/run.py --defect effect --out "$work/missing-effect"
python3 examples/folder/run.py --defect spacing --out "$work/spacing"
```

Open each generated `report/report.md` together with its observations. The first run should pass. The second keeps the confirmation screen visually identical while the stored folder is missing. The third preserves the stored folder and changes layout spacing. The demo asserts the corresponding status per check and recomputes the report using the original inputs.

Pass `--cli /path/to/viewtrace --browser /path/to/viewtrace-web` if you installed the executables in separate environments.

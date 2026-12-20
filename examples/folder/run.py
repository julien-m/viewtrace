"""Run one folder workflow with separately installed ViewTrace and browser executables."""

import argparse
import json
import selectors
import subprocess
import sys
from pathlib import Path
from typing import Final

EXAMPLE: Final = Path(__file__).parent.resolve()
EXPECTED_EXIT: Final = {"none": 0, "effect": 1, "spacing": 1}


def run(argv: list[str], expected: int = 0) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=70, check=False)
    if result.returncode != expected:
        msg = f"{argv[0]} {argv[1]} exited {result.returncode} (expected {expected})"
        raise RuntimeError(f"{msg}\n{result.stderr}\n{result.stdout}")
    return result.stdout


def exercise(cli: str, browser: str, out: Path, defect: str) -> None:
    out.mkdir()
    inputs = out / "inputs"
    run([sys.executable, str(EXAMPLE / "write_inputs.py"), "--out", str(inputs)])
    prepared = out / "prepared"
    reference = out / "reference"
    rendered = out / "rendered"
    actual = out / "actual"
    report = out / "report"
    contract = EXAMPLE / "usage-contract.json"
    run([cli, "validate", "--contract", str(contract), "--json"])
    run(
        [
            cli,
            "prepare",
            "--contract",
            str(contract),
            "--cases",
            str(inputs / "cases.json"),
            "--out",
            str(prepared),
        ]
    )
    run(
        [
            cli,
            "import",
            "files",
            "--source",
            str(inputs / "reference"),
            "--map",
            str(inputs / "reference-map.json"),
            "--out",
            str(reference),
        ]
    )
    profile = ["--profile", str(inputs / "profile.json")]
    run([browser, "capture-reference", "--input", str(reference), *profile, "--out", str(rendered)])

    server = subprocess.Popen(
        [sys.executable, str(EXAMPLE / "product/server.py"), "--defect", defect],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(server.stdout, selectors.EVENT_READ)
            if not selector.select(timeout=10):
                raise TimeoutError("Local fixture server did not start")
        identity = json.loads(server.stdout.readline())
        run(
            [
                browser,
                "capture-product",
                "--url",
                identity["url"],
                "--build",
                identity["build"],
                "--scenario",
                str(inputs / "scenario.json"),
                *profile,
                "--out",
                str(actual),
            ]
        )
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        if server.stdout is not None:
            server.stdout.close()

    comparison = [
        "--prepared",
        str(prepared),
        "--reference",
        str(rendered),
        "--actual",
        str(actual),
    ]
    result = run(
        [cli, "compare", *comparison, "--out", str(report), "--json"], EXPECTED_EXIT[defect]
    )
    parsed = json.loads(result)
    confirmation = next(item for item in parsed["cases"] if item["id"] == "confirmation")
    axes = confirmation["axes"]
    axis_results = {name: value["status"] for name, value in axes.items()}
    if defect == "none":
        assert set(axis_results.values()) == {"pass"}, axis_results
    if defect == "effect":
        assert axis_results["behavior"] == "divergent" and axis_results["image"] == "pass", axes
    if defect == "spacing":
        assert axis_results["behavior"] == "pass" and axis_results["geometry"] == "divergent", axes

    verified = [cli, "verify", "--report", str(report / "report.json"), *comparison, "--json"]
    verification = subprocess.run(verified, capture_output=True, text=True, timeout=35, check=False)
    if verification.returncode not in {0, EXPECTED_EXIT[defect]} or not json.loads(
        verification.stdout or "{}"
    ).get("verified"):
        raise RuntimeError(f"Report replay failed\n{verification.stderr}\n{verification.stdout}")
    print(
        json.dumps(
            {
                "defect": defect,
                "report": str(report),
                "confirmation": axis_results,
                "verify": verification.returncode,
            }
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="viewtrace")
    parser.add_argument("--browser", default="viewtrace-web")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--defect", choices=EXPECTED_EXIT, default="none")
    args = parser.parse_args()
    exercise(args.cli, args.browser, args.out.resolve(), args.defect)


if __name__ == "__main__":
    main()

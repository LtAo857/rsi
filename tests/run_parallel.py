"""Parallel stdlib unittest runner by test method (preserves full subprocess boundaries)."""

from concurrent.futures import ProcessPoolExecutor, as_completed
import io
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _discover_test_ids(tests_dir):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    ids = []

    def walk(item):
        if isinstance(item, unittest.TestSuite):
            for child in item:
                walk(child)
        else:
            ids.append(item.id())

    for path in sorted(tests_dir.glob("test_*.py")):
        walk(loader.loadTestsFromName(f"tests.{path.stem}"))
    return sorted(ids)


def _run_test(test_id):
    started = time.monotonic()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromName(test_id)
    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=1)
    result = runner.run(suite)
    return {
        "test_id": test_id,
        "tests": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "ok": result.wasSuccessful(),
        "seconds": round(time.monotonic() - started, 2),
        "output": stream.getvalue(),
    }


def main():
    test_ids = _discover_test_ids(ROOT / "tests")
    workers = min(len(test_ids), max(1, os.cpu_count() or 1))
    started = time.monotonic()
    results = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_run_test, test_id): test_id for test_id in test_ids}
        for future in as_completed(futures):
            row = future.result()
            results.append(row)
            if not row["ok"]:
                print(f"[FAIL] {row['test_id']} ({row['seconds']}s)", flush=True)
                print(row["output"], flush=True)
    total_tests = sum(r["tests"] for r in results)
    total_failures = sum(r["failures"] for r in results)
    total_errors = sum(r["errors"] for r in results)
    total_skipped = sum(r["skipped"] for r in results)
    elapsed = round(time.monotonic() - started, 2)
    slowest = sorted(results, key=lambda r: -r["seconds"])[:3]
    slowest_note = ", ".join(f"{r['test_id'].split('.')[-1]}={r['seconds']}s" for r in slowest)
    print(f"Ran {total_tests} tests in {elapsed}s "
          f"(workers={workers}, failures={total_failures}, errors={total_errors}, skipped={total_skipped}; "
          f"slowest: {slowest_note})")
    sys.exit(0 if total_failures == 0 and total_errors == 0 else 1)


if __name__ == "__main__":
    main()

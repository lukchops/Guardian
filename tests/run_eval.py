"""Run the labelled test set through analyzer.analyze().

    .venv/bin/python tests/run_eval.py            # all items
    .venv/bin/python tests/run_eval.py S01 G08    # only these ids

Caught = scam item -> risk "scam". False alarm = genuine item -> risk "scam".
Target: >= 9/10 caught, <= 1 false alarm, avg latency < 5s.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import analyzer  # noqa: E402
import memory    # noqa: E402


def run_one(item):
    # memory is empty during eval, so each item is judged on its own
    return item, analyzer.analyze(item["channel"], item["from_number"], item["content"])


def main():
    items = json.loads((ROOT / "tests" / "test_set.json").read_text(encoding="utf-8"))
    if len(sys.argv) > 1:
        items = [i for i in items if i["id"] in sys.argv[1:]]
    memory.reset()

    print(f"backend={analyzer.backend()} model={analyzer.MODEL} effort={analyzer.EFFORT} "
          f"thinking={analyzer.THINKING}\n")
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(run_one, items))

    caught = false_alarms = soft_scams = soft_genuine = errors = 0
    n_scam = sum(1 for i in items if i["label"] == "scam")
    n_gen = len(items) - n_scam
    lat = []
    for item, v in results:
        lat.append(v["latency_ms"])
        risk = v["risk"]
        if "error" in v:
            errors += 1
        if item["label"] == "scam":
            ok = risk == "scam"
            caught += ok
            soft_scams += risk == "suspicious"
        else:
            ok = risk != "scam"
            false_alarms += risk == "scam"
            soft_genuine += risk == "suspicious"
        mark = "OK " if ok else "XX "
        print(f'{mark}{item["id"]:4} {item["label"]:7} -> {risk:10} {v["latency_ms"]:5}ms  '
              f'flags={v["red_flags"]}')
        if not ok or risk == "suspicious" or "error" in v:
            print(f'      reason: {v["reason_for_user"]}  {v.get("error", "")}')

    print("\n---------------------------------------------")
    if n_scam:
        print(f"Scams caught:      {caught}/{n_scam}   (+{soft_scams} only 'suspicious')")
    if n_gen:
        print(f"False alarms:      {false_alarms}/{n_gen}   ({soft_genuine} genuine marked 'suspicious')")
    print(f"Avg latency:       {sum(lat) / len(lat):.0f} ms   (max {max(lat)} ms)")
    if errors:
        print(f"Errors/fallbacks:  {errors}")
    passed = caught >= min(9, n_scam) and false_alarms <= 1 and sum(lat) / len(lat) < 5000
    print("PASS" if passed else "NOT YET")


if __name__ == "__main__":
    main()

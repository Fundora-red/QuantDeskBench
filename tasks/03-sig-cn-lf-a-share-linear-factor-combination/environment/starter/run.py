"""Valid all-factor equal-weight baseline."""

import argparse
import json
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", required=True)
    parser.parse_args()
    directive = json.dumps({
        "weights": {f"factor{i}": 1.0 for i in range(1, 101)},
        "neutralize": "none",
        "standardize": True,
    })
    for _ in sys.stdin:
        print(directive, flush=True)


if __name__ == "__main__":
    main()

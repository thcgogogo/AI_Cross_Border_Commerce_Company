"""Run a bounded batch of explicitly submitted, private experience corrections."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent_team import config, db, experience


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company-id", type=int, required=True)
    parser.add_argument("--limit", type=int, choices=range(1, 6), default=1)
    args = parser.parse_args()
    config.load_env()
    if not experience.operator_enabled():
        parser.exit(message="EVOLVER_ENABLED is off; no distillation performed.\n")
    db.init_db()
    for _ in range(args.limit):
        state = experience.distill_one(args.company_id)
        if state is None:
            break
        print(state)


if __name__ == "__main__":
    main()

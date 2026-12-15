import argparse
import json

from orders.stats import revenue_by_category


def main():
    parser = argparse.ArgumentParser(description="Orders tools")
    sub = parser.add_subparsers(dest="cmd")
    s = sub.add_parser("stats", help="revenue by category")
    s.add_argument("path")
    s.add_argument("--top", type=int, default=5)
    args = parser.parse_args()
    if args.cmd == "stats":
        print(json.dumps(revenue_by_category(args.path)[: args.top], indent=2))
    else:
        parser.print_help()

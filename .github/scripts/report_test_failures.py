"""Surface pytest failures as GitHub annotations for release verification."""

import sys
from pathlib import Path
from xml.etree import ElementTree


def main() -> None:
    report = Path(sys.argv[1])
    if not report.is_file():
        return
    reported = 0
    for case in ElementTree.parse(report).iter("testcase"):
        problem = case.find("error")
        if problem is None:
            problem = case.find("failure")
        if problem is None:
            continue
        name = f"{case.get('classname', '')}.{case.get('name', '')}"
        detail = " ".join(problem.get("message", "").split())[:650]
        message = f"{name}: {detail}".replace("%", "%25")
        print(f"::error title=Octop regression::{message}")
        reported += 1
        if reported >= 15:
            return


if __name__ == "__main__":
    main()

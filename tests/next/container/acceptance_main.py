"""显式启动独立候选的实机验收。"""

import sys

from acceptance_browser import browser, interaction
from acceptance_resources import snapshot
from acceptance_state import boundaries, fresh, private_checks, reconnect
from docker_harness import Candidate, write
from sandbox_acceptance import RULES, audit


def run(label, mode):
    c = Candidate(label, mode, RULES)
    try:
        c.start()
        if mode == "synthetic":
            base = snapshot(c, "baseline")
            with browser(c) as p:
                interaction(c, p)
                snapshot(c, "after-save", base)
                reconnect(c)
                p.reload(wait_until="networkidle")
                boundaries(c, p)
        else:
            fresh(c, mode == "degraded")
            if mode in ("named", "default"):
                private_checks(c)
            if mode == "default":
                audit(c, True)
        write(c.folder, "checks.json", dict(mode=mode, passed=True))
    finally:
        c.stop()


if __name__ == "__main__":
    for mode in sys.argv[2:] or ("default", "named", "degraded", "synthetic"):
        run(sys.argv[1], mode)

"""The projection from several threads at once, as the agents plan when a line starts (each on a thread of its own)."""
import subprocess
import sys

# In a process of its own: rdflib's parser fails only while it is new.
SCRIPT = """
import sys, threading
from rdflib import Graph
from modreg.projection import RULES, apply
sys.setswitchinterval(1e-6)
failed, start = [], threading.Barrier(8)
def plan():
    start.wait()
    try:
        apply(Graph(), RULES)
    except Exception as error:
        failed.append(repr(error))
threads = [threading.Thread(target=plan) for _ in range(8)]
[t.start() for t in threads], [t.join() for t in threads]
print(len(list(RULES.glob("*.rq"))), "rules")
sys.exit("; ".join(failed) or 0)
"""


def test_threads_that_project_at_once_do_not_break_the_rules_parser():
    done = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-600:]
    assert not done.stdout.startswith("0 ")

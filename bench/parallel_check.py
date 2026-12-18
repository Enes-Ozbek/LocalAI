"""Which is faster on this GPU: the MTP speed-up one part at a time, or parts at once without it, and does asking
llama-server's /slots every second (the progress bar) slow the model down? Then one real big-folder request with
parts at once, compared file by file with one part at a time. Nothing on disk changes.

    python make_sandbox.py
    python bench/parallel_check.py              # about 10 minutes; close Folder Assistant first
"""

import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from assistant import agent, gpu, llm, parallel  # noqa: E402


def restart(mtp: bool):
    if llm._server is not None:
        llm.stop()
        llm._server.wait(60)
        time.sleep(3)
    llm.SPEC = "mtp" if mtp else "off"
    llm._spec.update(on=None, why="")
    llm._server = None
    llm.start()
    print(f"\nllama-server {'with' if mtp else 'without'} MTP: {llm.status()}")


def polled(seconds_between: float):
    """Asks /slots every so often, like the progress bar, until the returned event is set."""
    stop = threading.Event()

    def run():
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while not stop.is_set():
            try:
                opener.open(f"{llm.SERVER}/slots", timeout=1).read()
            except OSError:
                pass
            stop.wait(seconds_between)
    threading.Thread(target=run, daemon=True).start()
    return stop


def plan(parts_at_once: str) -> dict:
    os.environ["PARALLEL_PARTS"] = parts_at_once
    t = time.time()
    r = agent.run("organize the archive folder", (ROOT / "sandbox").resolve())
    print(f"   {parts_at_once} at once: {time.time() - t:.1f} s, {len(r.steps)} changes, {len(r.blocked)} blocked")
    return {Path(s["src"]).name: f"{s['op']} {Path(s.get('dst') or '').parent.name}" for s in r.steps}


def main():
    if llm._server_ready():
        sys.exit("Close Folder Assistant first: the GPU can't hold two copies of the model.")
    os.environ["PARALLEL_PARTS"] = "auto"  # so llama-server gets context for parts at once
    gpu.setup(llm.LLAMA_SERVER)
    print("setup:", gpu.describe())
    most = max(2, gpu.active["setup"].max_parallel)
    for mtp in (True, False):
        restart(mtp)
        for n in range(1, most + 1):
            print(f"   {n} at once: {parallel._timed(n):.1f} s")
        stop = polled(1.0)
        print(f"   1 at once, /slots asked every second: {parallel._timed(1):.1f} s")
        stop.set()
    print("\nReal request, sandbox Archive (4 parts):")
    restart(True)
    one = plan("1")
    restart(False)
    both = plan("2")
    diff = sorted(f for f in set(one) | set(both) if one.get(f) != both.get(f))
    print(f"   files planned differently: {len(diff)} of {len(set(one) | set(both))}")
    for f in diff[:40]:
        print(f"     {f}: one at a time '{one.get(f)}', at once '{both.get(f)}'")
    print("   folders one at a time:", sorted(set(one.values())))
    print("   folders at once:      ", sorted(set(both.values())))
    llm.stop()
    llm._server.wait(60)


if __name__ == "__main__":
    main()

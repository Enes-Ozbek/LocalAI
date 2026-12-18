"""Parts of a big folder at once: off unless PARALLEL_PARTS turns it on.

llama-server can run several requests at the same time on every GPU (one "slot" each). Whether that is faster
depends on the card. On the RX 5600 XT (December 2026, bench/parallel_check.py) it wasn't: 2 made-up parts took
twice as long as 1 with or without the MTP speed-up, a real 4-part request took 247 s with 2 at once against 212 s
with MTP one at a time, and 24 of 87 files went to other folders, because parts that run side by side can't reuse
each other's new folder names (Legal next to Contracts, Media next to Audio). So the app goes one part at a time
unless asked:

    PARALLEL_PARTS=2 (3, 4)   that many at once, up to what the GPU's memory has room for (gpu.py: 2 on 6 GB,
                              3 on 8 GB, 4 on 12 GB or more; each part needs its own context)
    PARALLEL_PARTS=auto       measured once: 1, 2, 3 ... requests at once, each like a small part (reading ~900
                              tokens, writing 250), one to two minutes. It stops at the first number that isn't
                              at least GAIN faster per part than the one before, and keeps the one before. Saved in
                              ~/.local-assistant/parallel.json for this GPU, setup, model and llama-server.

With Ollama it is always 1. Try it on another card with `python bench/parallel_check.py`.
"""

import json
import os
import random
import string
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import gpu, llm

FILE = Path.home() / ".local-assistant" / "parallel.json"
GAIN = 1.15          # one more part at once must get through at least 15% more parts per second
PROMPT_LINES = 60    # ~900 tokens of made-up file facts per test request
ANSWER_TOKENS = 250  # tokens each test request writes (parts read ~2.5x what they write)


def _setting() -> str:
    return os.environ.get("PARALLEL_PARTS", "").strip().lower()


def wanted() -> bool:
    """Whether parts at once are turned on (then gpu.py gives llama-server room for them)."""
    v = _setting()
    return v == "auto" or (v.isdigit() and int(v) > 1)


def parts(progress=None) -> int:
    """Parts at once for the setup in use: 1 unless PARALLEL_PARTS says otherwise (a number, or auto: the saved
    measurement, or a new one)."""
    most = gpu.active["setup"].max_parallel
    v = _setting()
    if v.isdigit() and int(v) > 0:
        return min(int(v), max(most, 1))
    if v != "auto" or most <= 1 or llm.BACKEND != "llama-server":
        return 1
    key = _key()
    saved = _load()
    if saved.get("key") == key and isinstance(saved.get("parts"), int):
        return max(1, min(saved["parts"], most))
    if progress:
        progress("Checking how many parts your GPU can work on at once. This happens once and takes a minute or two.")
    try:
        llm._ensure_server()
        best, seconds = measure(most)
    except (OSError, RuntimeError, ValueError, KeyError) as e:  # a timing that fails: one at a time, ask next time
        print(f"Couldn't time parts at once ({type(e).__name__}: {e}); going one part at a time.")
        return 1
    _save({"key": key, "parts": best, "seconds": seconds, "max": most,
           "measured": time.strftime("%Y-%m-%d %H:%M")})
    return best


def measure(most: int, timed=None) -> tuple:
    """(best number of parts at once, {n: seconds for n requests at once}). timed(n) runs n at once and returns
    the seconds (tests pass their own)."""
    timed = timed or _timed
    seconds, best = {}, 1
    for n in range(1, most + 1):
        seconds[n] = round(timed(n), 2)
        if n > 1 and n / seconds[n] < GAIN * best / seconds[best]:
            break
        best = n
    return best, seconds


def _timed(n: int) -> float:
    """Seconds for n made-up parts sent at the same time."""
    bodies = [_request() for _ in range(n)]
    started = time.perf_counter()
    with ThreadPoolExecutor(n) as pool:
        list(pool.map(lambda b: llm._post(f"{llm.SERVER}/v1/chat/completions", b, timeout=300), bodies))
    return time.perf_counter() - started


def _request() -> dict:
    """A request that reads like a part (file facts) and writes ANSWER_TOKENS. A random start on each one keeps
    llama-server from reusing an earlier prompt, which would make the reading look faster than it is."""
    r = random.Random()
    tag = "".join(r.choices(string.ascii_lowercase, k=12))
    kinds = ["pdf", "docx", "jpg", "png", "zip", "exe", "mp4", "txt"]
    lines = [f'{{"file": "{tag}_{i}_{r.randint(1000, 99999)}.{r.choice(kinds)}", "size_kb": {r.randint(1, 90000)}, '
             f'"modified": "2025-{r.randint(1, 12):02}-{r.randint(1, 28):02}"}}' for i in range(PROMPT_LINES)]
    text = f"Run {tag}. Describe these files one by one:\n" + "\n".join(lines)
    return {"model": llm.GGUF.stem, "messages": [{"role": "user", "content": text}], "temperature": 0,
            "max_tokens": ANSWER_TOKENS, "ignore_eos": True, "cache_prompt": False,
            "chat_template_kwargs": {"enable_thinking": False}}


def _key() -> str:
    """What the measurement depends on: the GPU, the setup (its context), the model file, llama-server and the
    MTP speed-up."""
    card = gpu.active["gpu"]
    try:
        st = llm.LLAMA_SERVER.stat()
        server = f"{st.st_size}-{int(st.st_mtime)}"
    except OSError:
        server = "?"
    return "|".join([card.name if card else "unknown GPU", gpu.active["setup"].name, str(llm.OPTIONS["num_ctx"]),
                     llm.GGUF.name, server, "mtp" if llm.status().get("speedup") else "no-mtp"])


def _load() -> dict:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict):
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except OSError:
        pass  # measured again next time

"""How many parts of a big folder the model should work on at once, on this PC.

llama-server can run several requests at the same time on every GPU (one "slot" each). Whether that is faster
depends on the card: on the RX 5600 XT two at once read twice as fast and wrote 1.65x as much, and a third added
nothing; a big NVIDIA card keeps gaining for longer, and a laptop's built-in graphics may not gain at all. A card's
name or memory can't tell, so the app measures it once:

    memory sets the most (gpu.py: up to 6 GB 2, 8 GB 3, 12 GB 4: each part needs its own context)
    a short timing picks the number: 1, 2, 3 ... requests at once, each like a small part (reading ~900 tokens,
    writing 250), about 30 seconds in all. It stops at the first number that isn't at least GAIN faster per part
    than the one before, and keeps the one before.

The result is saved in ~/.local-assistant/parallel.json for this GPU, setup, model and llama-server, so it runs once
per PC, at the first big folder, and again only when one of those changes. PARALLEL_PARTS=1 (or 2, 3, 4) sets it by
hand, up to the setup's most; with Ollama it is always 1.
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


def parts(progress=None) -> int:
    """Parts at once for the setup in use: PARALLEL_PARTS, the saved measurement, or a new one."""
    most = gpu.active["setup"].max_parallel
    wanted = os.environ.get("PARALLEL_PARTS", "").strip()
    if wanted.isdigit() and int(wanted) > 0:
        return min(int(wanted), max(most, 1))
    if most <= 1 or llm.BACKEND != "llama-server":
        return 1
    key = _key()
    saved = _load()
    if saved.get("key") == key and isinstance(saved.get("parts"), int):
        return max(1, min(saved["parts"], most))
    if progress:
        progress("Checking how many parts your GPU can work on at once. This happens once, about 30 seconds.")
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

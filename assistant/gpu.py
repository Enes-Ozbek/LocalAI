"""Settings that fit the GPU: how many files the model sees at once and how long its context is.

The app looks up the graphics card's own memory when it opens and picks one of two setups:

    up to 6 GB, or not found   40 files per part, 16,384 tokens of context
    8 GB or more               80 files per part (half as many parts), 32,768 tokens

Parts at once (parallel.py, off unless PARALLEL_PARTS is set) multiply the context: up to 2 parts on 6 GB, 3 on
8 GB, 4 on 12 GB or more. The model is the same 4B in all. Its weights take about 3 GB. Qwen3.5 keeps a context cache only for its 8
attention layers (the other 24 keep a fixed-size state), so context is cheap: about 32 KB a token, 0.5 GB for
16,384. 40 files are about 4,500 tokens of facts and up to 3,500 of answer, which 8,192 could not always hold
(the RX 5600 XT cut 2 of 10 parts off in December 2026), and a retry repeats the plan once more.

Where the number comes from, first found wins:
    GPU_MEMORY_GB   set it yourself (for example GPU_MEMORY_GB=8, or 6 to keep the small setup on a big card)
    Windows         the driver's entry for each graphics card (HardwareInformation.qwMemorySize), any make:
                    AMD, NVIDIA or Intel. It is the card's own memory, so a laptop's built-in graphics, which
                    borrows the PC's memory, counts as small.
    llama.cpp       `llama-server --list-devices`, the cards llama.cpp itself can use (also outside Windows)
Nothing found: the small setup, which works on every card the app ran on so far.

If llama-server can't start with a setup's context (not enough free memory), llm.py starts it again one setup
lower (HUGE -> LARGE -> SMALL -> SAFE, 8,192 tokens), and a server that was already running with a shorter
context makes the parts small again too.
"""

import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

GPU_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"  # display adapters
OLD_FIELD_LIMIT = 4 * 1024 ** 3 - 16 * 1024 ** 2  # MemorySize is 32 bits: a bigger card shows about 4,095 MB
DEVICE_LINE = re.compile(r"^\s*([\w.-]+):\s*(.+?)\s*\((\d+)\s*MiB,\s*\d+\s*MiB free\)", re.M)


@dataclass(frozen=True)
class Setup:
    name: str        # what the page shows: "6 GB"
    min_gb: float    # the least GPU memory it is picked for
    files: int       # files per model request (scanner.MAX_FILES); bigger folders go in parts of this many
    context: int     # llama-server -c for one part at a time, in tokens
    folders: int     # app folders per model request in a leftover cleanup (leftovers.PART)
    max_parallel: int = 1  # most parts at once when PARALLEL_PARTS turns that on (parallel.py)


# Parts at once are off unless PARALLEL_PARTS is set (parallel.py): on the RX 5600 XT they were slower and split
# folder names. When on, the context is room for max_parallel parts: context * max_parallel (total()).
SAFE = Setup("low memory", 0, 40, 8192, 25)  # only when the others don't start: what the app used until 2026-12
SMALL = Setup("6 GB", 0, 40, 16384, 25, max_parallel=2)
LARGE = Setup("8 GB+", 7.5, 80, 32768, 50, max_parallel=3)  # 7.5: an "8 GB" card can report a little less than 8 GiB
HUGE = Setup("12 GB+", 11.5, 80, 32768, 50, max_parallel=4)
SETUPS = (SMALL, LARGE, HUGE)  # picked by memory; SAFE only when a bigger context doesn't start
LADDER = (HUGE, LARGE, SMALL, SAFE)  # tried in this order, from the picked one down, when llama-server won't start


def total(s: Setup) -> int:
    """llama-server's context for this setup: one part's, or room for max_parallel when parts at once are on."""
    from . import parallel
    return s.context * (s.max_parallel if parallel.wanted() else 1)


@dataclass(frozen=True)
class Gpu:
    name: str
    memory_gb: float
    source: str      # "GPU_MEMORY_GB", "Windows" or "llama.cpp"


active = {"setup": SMALL, "gpu": None, "reason": "not looked up yet"}


def choose(memory_gb) -> Setup:
    """The biggest setup this much GPU memory is enough for; the small one when it isn't known."""
    if not memory_gb:
        return SMALL
    return max((s for s in SETUPS if memory_gb >= s.min_gb), key=lambda s: s.min_gb)


def detect(llama_server: Path = None):
    """The graphics card with the most memory of its own, or None. Fast on Windows (registry only); otherwise
    llama-server is asked, which takes a second or two."""
    wanted = os.environ.get("GPU_MEMORY_GB", "").strip()
    if wanted:
        try:
            return Gpu("set by GPU_MEMORY_GB", float(wanted.replace(",", ".")), "GPU_MEMORY_GB")
        except ValueError:
            pass  # not a number: look it up as usual
    found = _biggest(windows_adapters(), "Windows")
    if found is None and llama_server is not None:
        found = _biggest(llama_devices(llama_server), "llama.cpp")
    return found


def setup(llama_server: Path = None) -> Setup:
    """Looks up the GPU and uses the setup that fits it. Called once when the app opens."""
    try:
        gpu = detect(llama_server)
    except Exception as e:  # never keep the app from opening: the small setup works everywhere
        gpu, why = None, f"couldn't look it up ({type(e).__name__})"
    else:
        why = "" if gpu else "no graphics card with memory of its own was found"
    return use(choose(gpu.memory_gb if gpu else None), gpu, why)


def use(s: Setup, gpu=None, reason: str = "") -> Setup:
    """Puts a setup in place: the parts the agent and the leftover cleanup make, and the context llama-server
    gets the next time it starts."""
    from . import leftovers, llm, scanner  # here, not at the top: llm imports this module
    scanner.MAX_FILES = s.files
    leftovers.PART = s.folders
    llm.OPTIONS["num_ctx"] = total(s)
    active.update(setup=s, gpu=gpu if gpu is not None else active["gpu"], reason=reason)
    return s


def lower(s: Setup):
    """The next setup down with less context than s, or None: HUGE -> LARGE -> SMALL -> SAFE."""
    below = LADDER[LADDER.index(s) + 1:] if s in LADDER else ()
    return next((x for x in below if total(x) < total(s)), None)


def fit(context: int):
    """llama-server runs with this much context (it was already running, or had to start with less): files
    per part go down to the biggest setup that fits in it."""
    s = active["setup"]
    if context and context < total(s):
        fits = [x for x in LADDER if total(x) <= context]
        use(fits[0] if fits else SAFE, reason=f"the model runs with {context:,} tokens of context")


def info() -> dict:
    """For the page: which card, how much memory, and what that means."""
    s, gpu = active["setup"], active["gpu"]
    return {"gpu": gpu.name if gpu else None, "memory_gb": round(gpu.memory_gb, 1) if gpu else None,
            "source": gpu.source if gpu else None, "setup": s.name, "files_per_part": s.files,
            "max_parallel": s.max_parallel, "context": total(s), "reason": active["reason"], "setups": [asdict(x) for x in SETUPS]}


def describe() -> str:
    """'AMD Radeon RX 5600 XT, 6 GB: 40 files per part' (', up to 2 at once' when parts at once are on)"""
    d = info()
    card = f"{d['gpu']}, {d['memory_gb']:g} GB" if d["gpu"] else "GPU not found"
    why = f" ({d['reason']})" if d["reason"] and d["gpu"] else ""
    from . import parallel
    both = f", up to {d['max_parallel']} at once" if d["max_parallel"] > 1 and parallel.wanted() else ""
    return f"{card}: {d['files_per_part']} files per part{both}{why}"


def _biggest(found: list, source: str):
    found = [(name, gb) for name, gb in found if gb > 0]
    if not found:
        return None
    name, gb = max(found, key=lambda x: x[1])
    return Gpu(name, gb, source)


def windows_adapters() -> list:
    """[(name, GB of its own memory)] for each graphics card Windows has a driver for. qwMemorySize is the full
    size; the older MemorySize can't count past 4 GB, so it is used only when the other is missing."""
    if os.name != "nt":
        return []
    import winreg
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, GPU_CLASS)
    except OSError:
        return []
    with root:
        for i in range(64):
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            if not sub.isdigit():  # "Properties" and similar: not an adapter
                continue
            try:
                with winreg.OpenKey(root, sub) as key:
                    values = {}
                    for name in ("DriverDesc", "HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                        try:
                            values[name] = winreg.QueryValueEx(key, name)[0]
                        except OSError:
                            pass
            except OSError:
                continue
            size = _number(values.get("HardwareInformation.qwMemorySize"))
            if not size:
                size = _number(values.get("HardwareInformation.MemorySize"))
                if size >= OLD_FIELD_LIMIT:  # really 4 GB or more: can't tell how much, so ask llama.cpp
                    size = 0
            if size:
                out.append((str(values.get("DriverDesc") or f"graphics card {sub}"), size / 1024 ** 3))
    return out


def _number(value) -> int:
    """A registry size: a number, or bytes in little-endian order (some drivers write it that way)."""
    if isinstance(value, int):
        return value
    if isinstance(value, (bytes, bytearray)) and value:
        return int.from_bytes(bytes(value[:8]), "little")
    return 0


def llama_devices(llama_server: Path) -> list:
    """[(name, GB)] from `llama-server --list-devices`, as llama.cpp sees the cards (Vulkan or CUDA)."""
    if not llama_server or not Path(llama_server).exists():
        return []
    try:
        out = subprocess.run([str(llama_server), "--list-devices"], capture_output=True, text=True, timeout=30,
                             encoding="utf-8", errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_devices((out.stdout or "") + "\n" + (out.stderr or ""))


def parse_devices(text: str) -> list:
    """'  Vulkan0: AMD Radeon RX 5600 XT (6128 MiB, 5917 MiB free)' -> [('AMD Radeon RX 5600 XT', 5.98)]"""
    return [(m.group(2), int(m.group(3)) / 1024) for m in DEVICE_LINE.finditer(text)]

"""The settings follow the graphics card: 40 files per part and 8,192 tokens of context up to 6 GB (or when the
card isn't found), 80 files and 16,384 tokens from 8 GB."""

import json

import pytest

from assistant import agent, gpu, leftovers, llm, scanner
from conftest import reply

# what `llama-server --list-devices` printed on an RX 5600 XT (6 GB), and what a CUDA build prints
RX_5600_XT = "Available devices:\n  Vulkan0: AMD Radeon RX 5600 XT (6128 MiB, 5334 MiB free)\n"
TWO_CARDS = ("Available devices:\n  CUDA0: NVIDIA GeForce RTX 3060 (12287 MiB, 11200 MiB free)\n"
             "  Vulkan1: Intel(R) UHD Graphics 770 (8017 MiB, 8017 MiB free)\n")


@pytest.fixture
def card(monkeypatch):
    """card(windows=[(name, GB)], llama=[(name, GB)]): what Windows and llama.cpp report on the test machine."""
    monkeypatch.delenv("GPU_MEMORY_GB", raising=False)

    def set_cards(windows=(), llama=()):
        monkeypatch.setattr(gpu, "windows_adapters", lambda: list(windows))
        monkeypatch.setattr(gpu, "llama_devices", lambda path: list(llama))
    set_cards()
    return set_cards


@pytest.mark.parametrize("memory, setup", [(None, gpu.SMALL), (0, gpu.SMALL), (2, gpu.SMALL), (4, gpu.SMALL),
                                           (5.98, gpu.SMALL), (7.98, gpu.LARGE), (8, gpu.LARGE),
                                           (11, gpu.LARGE), (12, gpu.HUGE), (24, gpu.HUGE)])
def test_the_setup_follows_the_memory(memory, setup):
    assert gpu.choose(memory) == setup


def test_llama_cpp_device_lists_are_read():
    assert gpu.parse_devices(RX_5600_XT) == [("AMD Radeon RX 5600 XT", 6128 / 1024)]
    assert [n for n, _ in gpu.parse_devices(TWO_CARDS)] == ["NVIDIA GeForce RTX 3060", "Intel(R) UHD Graphics 770"]
    assert gpu.parse_devices("error: unknown argument: --list-devices") == []


def test_registry_sizes_are_read_as_numbers_or_bytes():
    assert gpu._number(6425673728) == 6425673728  # the RX 5600 XT's qwMemorySize
    assert gpu._number((8 * 1024 ** 3).to_bytes(8, "little")) == 8 * 1024 ** 3
    assert gpu._number(None) == 0 and gpu._number(b"") == 0


def test_a_6_gb_card_keeps_todays_settings(card):
    card(windows=[("AMD Radeon RX 5600 XT", 6425673728 / 1024 ** 3), ("Microsoft Remote Display Adapter", 0)])
    assert gpu.setup() == gpu.SMALL
    assert scanner.MAX_FILES == 40 and leftovers.PART == 25 and llm.OPTIONS["num_ctx"] == 16384
    assert gpu.describe() == "AMD Radeon RX 5600 XT, 6 GB: 40 files per part"


def test_a_bigger_card_gets_bigger_parts_and_more_context(card):
    card(windows=[("Intel(R) UHD Graphics 770", 0.125), ("NVIDIA GeForce RTX 4060", 8)])
    assert gpu.setup() == gpu.LARGE
    assert scanner.MAX_FILES == 80 and leftovers.PART == 50 and llm.OPTIONS["num_ctx"] == 32768
    d = gpu.info()
    assert d["gpu"] == "NVIDIA GeForce RTX 4060" and d["memory_gb"] == 8 and d["source"] == "Windows"
    assert d["setup"] == "8 GB+" and d["files_per_part"] == 80 and d["max_parallel"] == 3


def test_llama_cpp_is_asked_when_windows_says_nothing(card):
    card(llama=gpu.parse_devices(TWO_CARDS))
    assert gpu.setup("llama-server.exe") in (gpu.LARGE, gpu.HUGE) and gpu.info()["source"] == "llama.cpp"
    assert gpu.setup(None) == gpu.SMALL  # no llama-server to ask


def test_no_card_found_falls_back_to_the_small_setup(card, monkeypatch):
    assert gpu.setup("llama-server.exe") == gpu.SMALL and gpu.info()["gpu"] is None
    assert gpu.describe().startswith("GPU not found: 40 files per part")

    def broken():
        raise PermissionError("registry")
    monkeypatch.setattr(gpu, "windows_adapters", broken)
    assert gpu.setup() == gpu.SMALL and "couldn't look it up" in gpu.info()["reason"]  # the app still opens


def test_gpu_memory_gb_overrides_what_was_found(card, monkeypatch):
    card(windows=[("AMD Radeon RX 5600 XT", 6)])
    monkeypatch.setenv("GPU_MEMORY_GB", "8")
    assert gpu.setup() == gpu.LARGE and gpu.info()["source"] == "GPU_MEMORY_GB"
    monkeypatch.setenv("GPU_MEMORY_GB", "6")  # the small setup on a big card
    card(windows=[("NVIDIA GeForce RTX 4090", 24)])
    assert gpu.setup() == gpu.SMALL
    monkeypatch.setenv("GPU_MEMORY_GB", "lots")  # not a number: ignored
    assert gpu.setup() == gpu.HUGE


def test_a_bigger_card_sends_a_big_folder_in_fewer_parts(base, model):
    gpu.use(gpu.LARGE)
    files = [p.name for p in scanner.files_in(base / "Archive")]
    parts = [files[i:i + 80] for i in range(0, len(files), 80)]
    assert len(parts) < len(files) / 40
    sent = model(reply("inspect_folder", folder="Archive"),
                 *[reply("propose_changes", changes=[{"file": p[0], "action": "move", "to_folder": "Sorted",
                                                      "reason": "x"}]) for p in parts])
    r = agent.run("organize archive", base=base)
    assert r.kind == "proposal" and len(sent) == 1 + len(parts)
    assert [[s["file"] for s in json.loads(call[-1]["content"])["files"]] for call in sent[1:]] == parts
    assert f"in {len(parts)} parts of up to 80 files" in r.text


def test_parts_at_once_get_room_in_the_context(monkeypatch):
    monkeypatch.setenv("PARALLEL_PARTS", "auto")
    gpu.use(gpu.SMALL)
    assert llm.OPTIONS["num_ctx"] == 2 * 16384 and gpu.describe().endswith("40 files per part, up to 2 at once")
    gpu.use(gpu.HUGE)
    assert llm.OPTIONS["num_ctx"] == 4 * 32768
    assert gpu.lower(gpu.SMALL) == gpu.SAFE and gpu.lower(gpu.HUGE) == gpu.LARGE

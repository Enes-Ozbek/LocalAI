"""How fast the model writes a plan for one part of a big folder, with and without llama.cpp's speed-ups, and
whether the speed-ups change the plan. Nothing on disk is changed.

    python make_sandbox.py
    python bench/speed.py                          # sandbox/Archive, 40 of its 160 files, all setups below
    python bench/speed.py --folder C:/Users/me/Downloads --request "organize my downloads"
    python bench/speed.py --setups base,mtp3       # only some setups

Close Folder Assistant first: this starts its own llama-server (port 8090) for each setup, one at a time, and the
GPU can't hold two copies of the model.

Every setup gets the same request as the app sends for one part of a big folder (system prompt, the request, the
model's inspect_folder call and the folder's facts), at temperature 0. With speculative decoding the full model
checks every guessed token, so the plan should come out the same; the report shows any file whose change differs.
Writes results/speed_<date>.md and .json.
"""

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from assistant import llm, scanner  # noqa: E402
from assistant.schema import SYSTEM_PROMPT, TOOLS, tool_result  # noqa: E402

PORT = 8090
SETUPS = {  # name: extra llama-server arguments
    "base": [],
    "mtp2": ["--spec-type", "draft-mtp", "--spec-draft-n-max", "2"],
    "mtp3": ["--spec-type", "draft-mtp", "--spec-draft-n-max", "3"],
    "mtp4": ["--spec-type", "draft-mtp", "--spec-draft-n-max", "4"],
}


def part_messages(folder: Path, display: str, request: str, files: int) -> tuple:
    """The messages the app sends for one part: files spread over the whole folder, so a part holds a mix."""
    paths = scanner.files_in(folder)
    step = max(1, len(paths) // files)
    chosen = paths[::step][:files]
    facts = scanner.scan(folder, display, files=chosen, duplicate_of=scanner.find_duplicates(paths),
                         subfolders=scanner.subfolders_of(folder))
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": request},
                {"role": "assistant", "content": "",
                 "tool_calls": [{"function": {"name": "inspect_folder", "arguments": {"folder": display}}}]},
                {"role": "tool", "tool_name": "inspect_folder", "content": tool_result(facts)}]
    return messages, [p.name for p in chosen]


def get(url: str, timeout: float = 2):
    with llm._opener().open(url, timeout=timeout) as resp:
        return json.loads(resp.read() or b"{}")


def start(extra: list, context: int, log: Path):
    cmd = [str(llm.LLAMA_SERVER), "-m", str(llm.GGUF), "--jinja", "-ngl", "99", "-c", str(context),
           "--port", str(PORT)] + extra
    out = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    t = time.perf_counter()
    while time.perf_counter() - t < 240:
        if proc.poll() is not None:
            raise RuntimeError(f"llama-server stopped (exit code {proc.returncode}), see {log}")
        try:
            get(f"http://127.0.0.1:{PORT}/health")
            return proc, round(time.perf_counter() - t, 1)
        except OSError:
            time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(f"llama-server wasn't ready after 240 s, see {log}")


def ask(messages: list) -> tuple:
    body = {"model": llm.GGUF.stem, "messages": [llm._to_openai(m) for m in messages], "tools": TOOLS,
            "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",
                                 data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    t = time.perf_counter()
    with llm._opener().open(req, timeout=1200) as resp:
        out = json.loads(resp.read())
    seconds = time.perf_counter() - t
    choice = out["choices"][0]
    changes = None
    for c in choice["message"].get("tool_calls") or []:
        if c["function"]["name"] == "propose_changes":
            changes = llm._arguments(c["function"].get("arguments")).get("changes")
            if isinstance(changes, str):
                try:
                    changes = json.loads(changes)
                except json.JSONDecodeError:
                    changes = None
    return seconds, out.get("timings") or {}, choice.get("finish_reason"), choice["message"].get("content") or "", changes


def plan_of(changes) -> dict:
    """file -> 'move Bills', 'delete', 'rename x.pdf' (what the preview would show, reasons aside)."""
    out = {}
    for c in changes or []:
        if isinstance(c, dict) and c.get("file"):
            what = c.get("action", "?")
            target = c.get("to_folder") or c.get("new_name") or ""
            out[str(c["file"])] = f"{what} {target}".strip()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default=str(ROOT / "sandbox" / "Archive"))
    ap.add_argument("--request", default="organize the archive folder")
    ap.add_argument("--files", type=int, default=40)
    ap.add_argument("--context", type=int, default=16384)
    ap.add_argument("--setups", default=",".join(SETUPS))
    args = ap.parse_args()
    folder = Path(args.folder)
    if not folder.is_dir():
        sys.exit(f"{folder} not found (run python make_sandbox.py first)")
    if llm._server_ready("http://127.0.0.1:8080"):
        sys.exit("A llama-server is running on port 8080 (Folder Assistant?). Close it first: the GPU can't hold two.")
    messages, names = part_messages(folder, folder.name, args.request, args.files)
    print(f"{len(names)} files from {folder}, request '{args.request}', context {args.context}")
    rows, base_plan = [], None
    for name in args.setups.split(","):
        log = ROOT / f"llama-server-speed-{name}.log"
        print(f"\n== {name}: {' '.join(SETUPS[name]) or '(no speed-up)'}")
        try:
            proc, load = start(SETUPS[name], args.context, log)
        except RuntimeError as e:
            print(f"   didn't start: {e}")
            rows.append({"setup": name, "error": str(e)})
            continue
        try:
            seconds, tm, finish, text, changes = ask(messages)
        except Exception as e:  # noqa: BLE001 - report and go on with the next setup
            print(f"   request failed: {type(e).__name__}: {e}")
            rows.append({"setup": name, "error": f"{type(e).__name__}: {e}"})
            continue
        finally:
            proc.terminate()
            proc.wait(30)
            time.sleep(2)  # let the GPU memory go
        plan = plan_of(changes)
        if base_plan is None and name == "base":
            base_plan = plan
        differs = sorted(f for f in set(plan) | set(base_plan or {}) if base_plan is not None
                         and plan.get(f) != base_plan.get(f))
        drafted, accepted = tm.get("draft_n") or 0, tm.get("draft_n_accepted") or 0
        row = {"setup": name, "load_s": load, "seconds": round(seconds, 1),
               "prompt_tokens": tm.get("prompt_n"), "prompt_tps": round(tm.get("prompt_per_second") or 0, 1),
               "answer_tokens": tm.get("predicted_n"), "answer_tps": round(tm.get("predicted_per_second") or 0, 1),
               "drafted": drafted, "accepted": accepted,
               "acceptance": round(accepted / drafted, 2) if drafted else None, "finish": finish,
               "changes": len(plan), "readable": changes is not None,
               "differs_from_base": differs if base_plan is not None else None,
               "plan": plan, "text": text}
        rows.append(row)
        print(f"   {row['seconds']} s: prompt {row['prompt_tokens']} tok at {row['prompt_tps']}/s, "
              f"answer {row['answer_tokens']} tok at {row['answer_tps']}/s, accepted {accepted}/{drafted}, "
              f"{len(plan)} changes, finish={finish}, differs from base: "
              f"{'n/a' if base_plan is None else len(differs)}")
    write(rows, folder, args, len(names))


def write(rows: list, folder: Path, args, n: int):
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    (out / f"speed_{stamp}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    base = next((r for r in rows if r["setup"] == "base" and "seconds" in r), None)
    lines = [f"# Speed test {stamp}", "",
             f"{n} files from `{folder}`, request \"{args.request}\", context {args.context}, temperature 0, "
             f"model {llm.GGUF.name}.", "",
             "| setup | seconds | vs base | answer tokens | tokens/s | guesses accepted | changes | differs from base |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        if "error" in r:
            lines.append(f"| {r['setup']} | error: {r['error']} | | | | | | |")
            continue
        vs = f"{base['seconds'] / r['seconds']:.2f}x" if base else ""
        acc = f"{r['accepted']}/{r['drafted']} ({r['acceptance']:.0%})" if r["drafted"] else ""
        diff = "" if r["differs_from_base"] is None else str(len(r["differs_from_base"]))
        lines.append(f"| {r['setup']} | {r['seconds']} | {vs} | {r['answer_tokens']} | {r['answer_tps']} | {acc} | "
                     f"{r['changes']} | {diff} |")
    for r in rows:
        if r.get("differs_from_base"):
            lines += ["", f"## {r['setup']}: files planned differently from base", ""]
            lines += [f"- {f}: base '{base['plan'].get(f, '-')}', {r['setup']} '{r['plan'].get(f, '-')}'"
                      for f in r["differs_from_base"]]
    path = out / f"speed_{stamp}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {path}")


if __name__ == "__main__":
    main()

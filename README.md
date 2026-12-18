# Local AI Assistant for Windows: folder organizer

Type a request like *"check files in my downloads/new folder1 and tell me what those are then organise them"*.
The assistant looks at the folder, explains what the files are, and proposes moves, renames and deletes,
with a reason for each one. Nothing changes until you confirm, deletes go to the Recycle Bin, and
`undo` reverses the last run, and takes deleted files back out of the Recycle Bin. Folders of any size work (big ones go to the model 40 files at a time, 80 on a card with 8 GB or more).
Questions like *"how many files are there?"*, *"what's the biggest file in archive?"* or *"find my CV"* are
answered by the model with read-only tools: it decides what to look at, code counts, sorts and searches exactly.
It remembers the conversation, so *"and desktop?"* or *"organize it"* work as follow-ups. Everything runs on
your PC's GPU: our fine-tuned Qwen3.5-4B through llama.cpp,
or the stock Qwen3.5-4B through Ollama when the fine-tuned file isn't there.

## Setup (Windows)

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

The model: put the fine-tuned `assistant-r8.Q4_K_M.gguf` in `models\` and llama.cpp's Windows Vulkan build in
`..\tools\llama.cpp\bin` (next to this folder). The app starts llama.cpp by itself when it opens (the window shows
"loading" and then "ready") and stops it when you quit, so nothing has to run before the app, and Ollama isn't needed.
Without those files it uses Ollama instead: `ollama pull qwen3.5:4b-q4_K_M` (or `set LLM_BACKEND=ollama` to choose
it). If Ollama isn't running, the app starts `ollama serve` itself and stops it when you quit. Ollama's installer
also starts Ollama with Windows; to stop that, open Task Manager > Startup apps, right-click Ollama, Disable.

Search by meaning (optional): put `nomic-embed-text-v1.5.Q8_0.gguf` (about 140 MB, from
huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF) in `models\` too; the app starts it on port 8081 when you search.
Or `ollama pull nomic-embed-text` if you use Ollama. Without it, search works by name, folder and text.

## Try it on fake files first

```
python make_sandbox.py              # creates sandbox\Downloads, sandbox\Downloads\New folder1, sandbox\Desktop, sandbox\Archive (160 files), empty sandbox\Documents and sandbox\Pictures
python cli.py --base sandbox        # 'Downloads' now means sandbox\Downloads
```

Then type, for example:
- `check files in my downloads/new folder1 and tell me what those are then organise them`
- `organize downloads but don't delete anything`
- `what's on my desktop? don't change anything`
- `delete all the .tmp files in archive` (a big folder: only those files go to the model)
- `organize archive` (160 files: 4 parts, about a minute each)
- `how many files are there?`, then `how many are in downloads?`, then `and desktop?`
- `what's the biggest file in archive?`, `how many pdfs are in archive?`, `how big is my desktop?`
- `find my cv`, `where are the pdfs from last month`, `find duplicates in archive`
- `undo`

Without `--base`, folder names mean your real folders (C:\Users\you\Downloads and so on).

## The app window

```
python app.py --base sandbox        # opens the app in a window of its own
```

It opens in its own window, like an installed app (Edge WebView2, which comes with Windows 10 and 11, through
`pywebview`). **Closing the window quits the app and stops the model**, so nothing keeps running or holds the
graphics card. Opening it a second time brings the open window to the front. Without pywebview, or with
`--browser`, the page opens in your browser on http://127.0.0.1:8765 instead; then closing the page's last tab quits
the app about 15 seconds later (a reload doesn't: the page checks in again at once).

The same assistant with a window, laid out like Windows 11 Settings: a pane on the left (the model and graphics
card, a Find a file box, Assistant, Find files, History, Clean up apps, About) and the conversation on the right, with the
request box along the bottom. Pick an example or type a request; Up and Down in the box bring back earlier ones.
History lists every request by day: when it ran, how long it took and what it changed (files moved, renamed and
sent to the Recycle Bin with their size, app folders cleaned up), with totals at the top. Plans you didn't apply show
under Everything; Undo marks a run undone and it stops counting. It is kept in `~\.local-assistant\history.json`
(the newest 1,000 requests) and Clear history empties it.
A plan comes back as an answer built from its steps, not as text: one line on what it does ("I'd sort 55 files into 8
new folders and send 15 to the Recycle Bin"), bars for what moves, what goes and what stays, the folder after the
plan with one tile per folder (Now shows the file list instead), the deletes in groups (exact copies, downloads that
never finished, installers, the rest) and the model's own notes per part folded away under "What I noticed".
Untick a folder, a group or a file and everything above it changes at once: the folder after the plan is worked out
from your ticks, never asked of the model. Nothing is written until you press Apply; then the answer shows the folder
as it is now, with Undo. "Undo last run" (top right) reverses the last applied changes, deleted files included (they
come back out of the Recycle Bin, as long as it hasn't been emptied).
A request runs in the app, not in the page: the page shows a progress bar and the time, and if you reload it or
open a second window, it shows the request that is still running instead of starting another. Questions, search
results and leftover cleanups get answers of their own in the same conversation. The page is served on this PC only,
only the page the app opened can use it, and nothing is loaded from the internet (it uses Windows' own Segoe UI
font). Light and dark follow Windows until you press the sun or moon button at the top right, which is remembered.
Ctrl+C in the terminal also quits. An Apply or Undo that is still moving files finishes first.
Options as for `cli.py` (`--base`, `--model`), plus `--port`, `--browser` and `--no-browser` (no window at all,
runs until Ctrl+C).

To open it like any other app, make Start menu and desktop icons once:

```
.venv\Scripts\python.exe make_shortcut.py      # --no-desktop for the Start menu only
```

"Folder Assistant" works on your real folders and "Folder Assistant (test sandbox)" on the sandbox. They start the
app with `pythonw.exe`, so no black console window opens; errors go to `~\.local-assistant\app.log` and a message
box. Right-click one in the Start menu to pin it to Start or the taskbar. Run the script again if you move the
project folder.

Or double-click `Folder Assistant.bat`: it asks whether to use the test sandbox (Enter) or your real folders
(n), then opens the window and closes its own black window.

## Leftovers of uninstalled apps

"Find leftovers of apps I uninstalled" or "clean up after Ollama" looks at whole app folders, not files: the
subfolders of `AppData\Local`, `Roaming` and `LocalLow`, the apps in `AppData\Local\Programs`, `.cache` and
`.config`, and dot-folders in your home folder (a home folder with 764,000 files has only a few hundred of these).
Windows' own folders (Microsoft, Packages, Temp and the like), Claude's and this app's are never looked at.

1. Code reads what is installed (the registry's uninstall list, Program Files, `AppData\Local\Programs`, Start Menu
   shortcuts, Store apps) and what is running, then writes one fact sheet per app folder: size, files, days since
   anything changed, kinds of files (program, cache/logs, saves, documents, photos, settings), the 3 biggest
   subfolders, the installed programs whose names come closest, and whether a running program uses it.
2. The model gets the sheets 25 at a time (`schema.LEFTOVER_PROMPT`, tool `propose_cleanup`) and names each
   folder that is a **leftover** (its app is gone), a **cache** of an installed app, or one to **ask** about
   (saves, documents, projects, or unsure). Folders it leaves out are kept.
3. Hard rules (`leftovers.check`): never Windows' or this app's folders or one a running program uses; a leftover
   changed in the last 14 days is held back unless you named its app; a "cache" with no cache files is held back;
   a leftover an installed program's name matches closely, a folder with your own files (saves, documents, photos,
   a git project) or one that may hold sign-in keys (`.aws`, `.docker`...) is shown unticked.
4. The page lists the folders by kind with size, last change and the model's reason. Ticked folders are moved to
   `~\.local-assistant\quarantine` (a cache is emptied, its folder stays), not to the Recycle Bin: the move is
   instant even for 20 GB, Undo always works, and the Recycle Bin can delete very big folders for good without
   asking. A folder a program still has open is skipped and named. The quarantine is emptied 7 days later, when
   the app starts, or when you press Empty now.

Fake leftovers are in the sandbox (`make_sandbox.APPS`, with `sandbox\installed.json` as the fake PC's installed
programs). `python bench/leftovers.py` scores the model on them; `python bench/leftovers.py --real` runs on your own
AppData without moving anything and writes a CSV for you to check by hand.

## How it works

```
your request -> model calls inspect_folder -> code scans the folder (facts per file)
             -> model explains + calls propose_changes -> safety rules -> preview -> you confirm -> run + undo log
a question   -> model calls list_files / folder_summary / search_files (up to 4 times) -> code counts, sorts, searches
             -> model answers from the results -> files shown -> tick some -> delete or move them -> preview -> you confirm
```

**Questions.** "How many", "how big", "the biggest/newest/oldest", "find", "where is", "is there", "do I have"
and "list" go to the model with a second prompt and three read-only tools (`schema.READ_TOOLS`, run by `answers.run_tool`) instead of the
organizing prompt it was trained on: `list_files` (filter by kind, extension, name, age, size; sort by size, date
or name; count; limit), `folder_summary` (kinds, sizes, subfolders; without a folder, each main folder) and
`search_files`. The model never counts itself. If it answers without looking, or doesn't finish in 4 tool calls,
code answers instead (`answers.answer`, `search.find`). `QUESTION_MODE=code` skips the model for questions.
Requests that change files still go the trained way.

**Follow-ups.** `agent.Session` keeps the conversation: an answer to "Which folder do you mean?" finishes the
request that asked it ("organize my files" -> "downloads"), "and desktop?" repeats the last question for another
folder, "organize it" / "delete the tmp files there" mean the folder talked about last, and with a question the
model sees the last 3 requests and answers.

**Big folders.** The model sees at most 40 files per request (more makes the prompt too long for a 4B model). A
bigger folder goes in parts of 40, each looking to the model like a normal request; the folders earlier parts
create are listed as subfolders in the later parts, so they reuse the same names. All the changes then go through
the safety rules together. When the request names files, only those (and their copies) go; when it names a kind
of file ("all .tmp files", "the photos", "pdfs older than a year", "screenshots from 2024", "videos bigger than
1 GB", "files with IMG in the name"), only the files of that kind go (`filters.py`), so bulk jobs stay quick.
At most 10 parts (400 files) per request.

**Settings for your graphics card** (`gpu.py`). When the app opens it looks up how much memory the graphics card has
(Windows' driver entry, which works for AMD, NVIDIA and Intel; otherwise `llama-server --list-devices`) and shows
it on the home screen. Up to 6 GB, or when no card is found: parts of 40 files, up to 2 parts at once, 24,576
tokens of context. 8 GB or more: parts of 80 files (50 app folders in a leftover cleanup), so a big folder needs
half as many model calls, up to 3 at once and 73,728 tokens; 12 GB or more up to 4 at once. The model is the same
4B; Qwen3.5 keeps a context cache for only 8 of its layers, so 16,384 tokens cost about 0.5 GB. If llama-server
can't start with that context, the app starts it again one step lower (down to one part at a time with 8,192
tokens); a llama-server you started yourself with less context keeps the parts small too.
`set GPU_MEMORY_GB=8` (or `6`) picks the settings by hand.

**Speed-up** (`llm.py`). Most of a big folder's time is the model writing its plan (on an RX 5600 XT about 20
tokens a second, 40 to 85 tokens a file). Qwen3.5 files carry a multi-token prediction (MTP) head that guesses the
next tokens; llama-server runs with `--spec-type draft-mtp`, so the full model checks several guessed tokens in one
step. At temperature 0 the plan is the same, only sooner. `set LLM_SPEC=off` turns it off; a llama-server that
can't start with it starts without it. Each part's answer is also capped at 1,000 + 150 tokens a file, so a model
that keeps repeating itself stops early. `python bench/speed.py` times one part with and without the speed-up and
lists any file planned differently.

**Parts at once** (`parallel.py`). llama.cpp can work on several requests at once on any GPU; whether that is
faster depends on the card (on an RX 5600 XT two at once read twice as fast and wrote 1.65x as much, a third added
nothing). So at the first big folder on a PC, the app times 1, 2, ... requests at once (about 30 seconds, up to the
most its memory allows) and keeps the most that is still at least 15% faster than one fewer. The result is saved in
`~\.local-assistant\parallel.json` and timed again only for another GPU, model or llama.cpp. Part 1 always goes
alone, so the folders it creates are listed for every later part; after that parts go in rounds, each seeing the
folders of the rounds before. Folder names from one round that differ only in case, spaces or a plural s are made
one ("invoice" joins "Invoices"). `set PARALLEL_PARTS=1` goes one part at a time.

| File | What it does |
| --- | --- |
| `assistant/schema.py` | System prompt and the 4 tools the model sees (shared with the training data) |
| `assistant/scanner.py` | Facts per file: type, size, dates, exact duplicates, first text of PDF/Word/text files, photo date |
| `assistant/safety.py` | Hard rules: protected folders, only folders the user named, no deleting files changed in the last 14 days unless you named them or asked to delete that kind ("delete all .tmp files"), respects "don't delete", no paths outside the folder unless the request names that folder (see agent.py), never deletes every copy of a file, no deleting a file called a "duplicate" when the scan found no copy, or called "temporary" or "broken" when it is a normal file, refuses system folders even when named without C:\. A request that names files, or picks one by position ("delete the last file" = the newest, also oldest, biggest, smallest), changes only those files |
| `assistant/agent.py` | The two-step conversation with the model. If the model only asks "shall I organize them?", it is told once to go ahead (the preview is the real confirmation). If it plans before reading the folder, or changes another file than the one you named, it is told once to fix that. "Move CV.docx from downloads to documents" goes to your Documents folder (not a new Downloads\Documents) when the request names it, it already exists and the request isn't about organizing the whole folder; the preview then shows the full path |
| `assistant/filters.py` | Reads which files a request is about: kinds, extensions, names, dates, sizes. Folder names ("move the pdfs to documents") are not kinds of file |
| `assistant/answers.py` | The read-only tools for questions (list, summary, search) and the code answers used when the model doesn't look |
| `assistant/search.py` | Search without the chat model: your user folders (wherever Windows keeps them, also in OneDrive) and their subfolders, or the folder the request names ("in downloads"). Scores the name, the folders and the first text of documents; with an embedding model also the meaning ("resume" finds a CV). Document text and meanings are kept in `~\.local-assistant\search.sqlite` |
| `assistant/executor.py` | Preview, run (Recycle Bin for deletes), undo log in `~\.local-assistant\undo`; undo moves files back and restores deleted ones from the Recycle Bin (it reads the bin's `$I` entries; on Linux the trash's `.trashinfo` files). App folders of a leftover cleanup go to `~\.local-assistant\quarantine` instead |
| `assistant/history.py` | The History page's record: each request with when, how long and what it planned; Apply adds what really changed, Undo marks it undone. `~\.local-assistant\history.json` |
| `assistant/leftovers.py` | Leftovers of uninstalled apps: installed programs, one fact sheet per app folder, the model in parts of 25, the hard rules |
| `cli.py` | Terminal chat |
| `app.py`, `assistant/app.html`, `Folder Assistant.bat`, `make_shortcut.py` | The app window: a page on 127.0.0.1 for the same request, in a window of its own (or the browser), a conversation with plans you can tick, apply and undo; closing it quits the app and the model. The .bat opens it with a double-click, make_shortcut.py adds Start menu and desktop icons (`assistant/icon.ico`) |
| `make_sandbox.py` | Fake messy folders for testing |

## Building the training data

1. `python dataset/seed_examples.py`: 7 hand-written example conversations (copy their style).
2. `python dataset/make_scenarios.py --scenarios 300 --requests 4`: 1,200 tasks (fake folders + requests, including
   requests about one named file and moves to another folder). More folders keep the first ones the same.
3. `python dataset/draft_answers.py --teacher <bigger model>`: a bigger model drafts each answer. Run it
   where a big GPU is available (for example Ollama on Kaggle; `--shard 0/2` and `--shard 1/2` split the work over
   two GPUs). A change that breaks a rule is dropped; the draft is rejected when nothing is left or its text talks
   about the dropped file.
4. `python dataset/review.py`: you accept, edit or reject every draft. Only accepted ones are used.
5. `python dataset/make_questions.py`: 2 question conversations per folder (600 for 300 folders): "how many files
   are there?", "the biggest file in archive", "find my cv", follow-ups like "and desktop?". The model calls the
   read-only tools and answers from what they return; the tool results come from the same code the app uses, so
   no teacher model is needed and every number is right.
6. `python dataset/make_leftovers.py`: 300 made-up PCs for the leftover cleanup (about 4,300 folder decisions; `--pcs
   500` for about 7,000). Each has real-world apps, some installed and some not, and the folders they keep in
   AppData; the facts come from the app's own code and the right answer follows from them, so no teacher model is
   needed.
7. `python dataset/split.py`: train / val / test, split by folder (or made-up PC) so the test ones are new to the model.
8. `python dataset/stats.py`: conversations, training examples, file decisions and folder decisions per split.

Where the data comes from, its licences and the ethics check: [docs/data-card.md](docs/data-card.md).

`python dataset/validate.py <file>` checks any data file against the same safety rules the app uses.
It is stricter in one way: a training answer may delete only exact duplicates, installers, temporary or
broken downloads and empty files, unless the user named the file. The first fine-tuned model copied the teacher's
deletes of old document versions and photos, so changes like that are dropped.

## Tests

```
pip install pytest
python -m pytest
```

91 tests of the safety rules, the request flow (with scripted model answers), big folders in parts, request
filters, search, questions and follow-ups, the leftover cleanup (rules, quarantine, Undo, Empty now), Apply + Undo
on a sandbox, and the data pipeline. No model or GPU is needed. The test folders go in `.pytest_tmp` in the project, because Windows keeps temporary folders in AppData, which the safety rules protect. GitHub runs them on Windows and Linux on every push
(`.github/workflows/tests.yml`).

## Measuring

```
python bench/evaluate.py dataset/seed_examples.jsonl      # quick check
python bench/evaluate.py dataset/test.jsonl               # the real numbers for the report
python bench/evaluate.py dataset/test.jsonl --model qwen3.5:9b
```

Reports routing accuracy, per-file agreement with the correct answer, grouping agreement (Adjusted Rand
Index), rule violations and response time, and saves a CSV per record.

```
python make_sandbox.py
python bench/questions.py                                 # 17 questions about the sandbox, with follow-ups
```

Checks each answer against exact counts and says how many the model answered itself (with its tools) and how many
needed the code backup, with the tool calls and times, in `results\questions_<model>.csv`.

```
python bench/leftovers.py                                 # the sandbox's 20 app folders, each with a known answer
python bench/leftovers.py --real                          # your own AppData: nothing is moved, a CSV to check
```

Leftovers found, wrong removals (an installed app's folder or your own files that would go if you pressed Clean up
without looking; should be 0) and right answers overall, in `results\leftovers_<model>.csv`.

## Fine-tuning (Google Colab, free T4 GPU)

Open `colab/finetune_colab.ipynb` in Colab (File > Upload notebook), choose a T4 GPU and run the cells in order.
It asks you to upload this zip. Every 150 drafted answers it downloads `local-assistant-progress.zip`;
after a disconnect, upload that one instead and it continues.
Already ran Part A once? The Shortcut cell takes the answers from that run's progress zip, A4 checks them
again with today's rules, and only Part B has to run.
Colab's free GPU used up? `colab/finetune_kaggle.ipynb` does the same on Kaggle (about 30 free GPU hours a week,
choose GPU T4 x2 and turn Internet on). The code is inside that notebook, so you only add your progress zip as
Input; the download links appear under B7. After changing any code, run `python colab/embed_code.py` to put the
new code into it.
- Part A (about 4 to 5 hours on Kaggle's two GPUs): a bigger Qwen (the teacher) drafts answers for 1,200 fake folder
  requests; changes that break a safety rule are dropped. A4 counts the data and gives you `training-data.zip`:
  keep it for the report. For better data, review the drafts on your PC with `python dataset/review.py`.
- Part B (about 2 hours): trains a LoRA adapter on the 4B (16-bit as Unsloth advises for Qwen3.5 on GPUs with
  20 GB or more; 4-bit on the free T4, which has too little memory for 16-bit) and downloads a `q4_k_m` GGUF file
  in 300 MB parts; join them with `python train/join_parts.py models`. Without data it runs a 5-step test on the
  seed examples.
  `train/sft_data.py` cuts every record into the two places the app asks the model and trains only the model's turn.
- Run the GGUF on your PC: `python cli.py` or `python bench/evaluate.py dataset/test.jsonl` start llama.cpp with
  `models\assistant-r8.Q4_K_M.gguf` (`set LLM_GGUF=<file>` for another one). `set LLM_BACKEND=ollama` compares
  with the stock model.
- Results so far (`results\v3_retrain_comparison.md` on Enes's PC): the retrained model (r8) proposed 1 delete of
  a non-duplicate document across all tests, against 9 for the first fine-tune (r7) and 6 for the original 4B.

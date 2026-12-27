# doctrans

**English** | [中文](README.zh-CN.md)

**Turn a whole foreign-language book into a Chinese book you can read cover to cover, on your own computer.**

PDF, EPUB or Word in; a re-typeset Chinese PDF out, with a Chinese table of contents, bookmarks and the original figures, plus a bilingual edition and clean Markdown.

![Source and output side by side](docs/images/compare.png)

<sub>Sample: KiCad's *Getting Started in KiCad* (GPL v3+ / CC-BY 3.0+), translated by a local model, not edited by hand. **[Download the full sample output](https://github.com/foodsaid/doctrans/releases/tag/samples)**: Chinese PDF, bilingual PDF, Chinese EPUB.</sub>

- **Your files stay with you**: parsing and typesetting run on your machine, translation uses a model on the same machine or your LAN. Public addresses are refused by default.
- **Built for long books**: names, terms and menu labels are consistent across the book and editable. Interrupted runs resume without redoing finished paragraphs.
- **Tells you where to look**: a structure check before translation and a QA report after it, listing text that looks untranslated and layout problems. Accuracy still needs spot checks.

The output language is Simplified Chinese only, and it is a command-line tool. German and English sources are tested most. The detailed manual is in Chinese.

## Quick start

1. **Install** (no admin rights needed; it asks before installing uv or Pango and before any large download):

   Windows, in PowerShell:

   ```powershell
   irm https://github.com/foodsaid/doctrans/releases/latest/download/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File install.ps1
   ```

   macOS (install [Homebrew](https://brew.sh) first), Linux, WSL2 (install [uv](https://docs.astral.sh/uv/getting-started/installation/) first):

   ```bash
   curl -fsSLO https://github.com/foodsaid/doctrans/releases/latest/download/install.sh && sh install.sh
   ```

   The script installs the release wheel (checked against `SHA256SUMS`, dependencies installed with `--require-hashes`) and the verified MinerU version, then runs `dt setup`.
2. **Get a model**: install [Ollama](https://ollama.com) and pull a model that suits your GPU (see [Choosing a model](#choosing-a-model)), for example `ollama pull qwen4`. Put its name in `doctrans.toml` once; every book uses it.
3. **Translate**: put the file into `~/doctrans-data/inbox/` and run

   ```bash
   dt trial "Some Book.pdf"   # about 20 pages from chapter 1, in a few minutes
   dt "Some Book.pdf"         # happy with it? translate the whole book
   ```

   For the whole book it writes the config and glossary, then runs in the background. The result is in `~/doctrans-data/work/Some Book/zh.pdf`.

`dt setup` can be run any time. It creates the workspace and `doctrans.toml`, locks MinerU to local mode with telemetry off, checks fonts and the model server, and prints the exact command for anything still missing.

## What you get

One folder per document:

| File | Content |
|---|---|
| `zh.pdf` | Chinese edition: original page size (Word: the document's page size; EPUB: 6×9 in by default; configurable), generated table of contents with page numbers, three-level bookmarks, the original figures |
| `bi.pdf` | Bilingual edition, paragraph by paragraph (source in grey above, Chinese below) |
| `zh.epub` | Only for EPUB input: a Chinese EPUB, one file per chapter, with a table of contents and the original cover, for phones and e-readers |
| `zh.md` | The translation as clean Markdown, ready for a knowledge base |
| `qa/report.md` | Quality report: leftover markup in the PDF, paragraphs that look untranslated, glossary and name deviations, page and bookmark counts, sample page screenshots |
| `qa/accuracy.md` | Accuracy check: paragraphs whose numbers, units, negations or sentences do not match the source; optional model review and automatic re-translation |
| `qa/preflight.md` | Structure check run before any model call: unrecognised captions, missing headings, headers cutting paragraphs, prose taken for code, leftover page furniture |

Names of people and places are translated once per book and kept consistent (`names.csv`, editable). In English books, recurring technical terms are fixed up front too (`keyterms.csv`). A glossary can be generated from the book's own index. If one term still ends up with several renderings, `doctrans terms` unifies them without retranslating.

## Platforms

| Platform | Status | Notes |
|---|---|---|
| Windows (native) | Verified end to end (installer; PDF, EPUB, Word) | MinerU parses on the GPU through DirectML. Recommended for scanned books and books heavy in formulas or tables: a 70-page scanned manual parsed in about 14 minutes instead of more than 80 on the CPU |
| Linux, WSL2 | Used daily | Under WSL2, MinerU parses on the CPU (no Vulkan/WebGPU driver for NVIDIA cards). Fine for e-books with a text layer. Ollama under WSL2 uses CUDA normally |
| macOS (Apple Silicon) | Test suite passes in CI; full runs on a real Mac; fresh install verified on a clean CI runner | Run `brew install pango` if the installer has not done it. Intel Macs skip WMF/EMF images in Word files |

**Container mode (optional, WSL2 / Linux)**: doctrans + MinerU and Ollama run on a Docker network with no egress, so document text can reach Ollama and nothing else. See section 3.6 of the [manual](docs/manual.md).

## Choosing a model

Speed depends mostly on whether the model fits entirely in VRAM. When it does not, Ollama runs part of it on the CPU and the GPU waits.

Measured on an RTX 4080 (16 GB) with an English novel of about 120,000 words (EPUB, 2424 paragraphs):

| Model | In VRAM | Generation | Whole book | Translation |
|---|---|---|---|---|
| 12B (`gemma4:12b`) | all (10.6 GB) | ~120 tokens/s | 37 min | Fastest, but many names left in English and more broken replies |
| 35B-A3B MoE (`qwen4`) | about a third | ~30–50 tokens/s | 69 min ¹ | Most natural; names translated |
| 27B (`qwen3.8:27b`) | 13.3 of 17.6 GB | ~15 tokens/s | about 3–3.5 h | Steady; fits 24 GB cards |

A technical book on the same card (641 pages, EPUB, 4800 paragraphs to translate): `qwen4` took about 61 minutes with no failures, generating about 55–78 tokens/s with Ollama's MTP speculative decoding on.

8 GB cards: `qwen3.5:9b` (9B, Q4, 5.9 GB of VRAM) fits entirely. On a 48-page manual (EPUB, 327 paragraphs) it took 3 minutes against 5.5 for `qwen4`, with close quality: correct terms, slightly worse punctuation. These speeds were measured on the 16 GB card; a real 8 GB card is slower.

¹ doctrans constrains every reply with a JSON Schema (`response_format`, [#35](https://github.com/foodsaid/doctrans/issues/35)); this model needs it.

In short: the default is `qwen4`, which suits 16 GB cards; use a 9B-class model on 8 GB, or a 12B model if speed matters most. 27B-class dense models suit 24 GB and up. Section 3.3 of the manual has the details.

**Set it once for every book** in `~/doctrans-data/doctrans.toml` (created by `dt setup`, which lists the models your server already has):

```toml
[llm]
url = "http://localhost:11434/v1/chat/completions"
model = "qwen4"
```

A book's own config can still override any of these fields. Precedence: environment variables (`DOCTRANS_LLM_URL`, `DOCTRANS_MINERU_BIN`) > the book's config > `doctrans.toml` > built-in defaults. `doctrans.toml` accepts only machine settings (`[llm]`, `[render]` fonts, `[mineru] bin`, `[qa]`) and stops with an error on anything else, so a typo never silently does nothing. Thinking mode is switched off by doctrans.

## Usage

```bash
dt trial "Some Book.pdf"                # try it first: about 20 pages from chapter 1, in a few minutes
dt "Some Book (2020, Publisher).pdf"   # one book: finds it in inbox/ (part of the name is enough), runs in the background
dt "Another Book.epub"                 # EPUBs work the same way (translated whole, headings kept as in the book)
dt "Manual.docx"                       # so do Word files (headings from the Word heading styles)
dt inbox                               # every book in inbox/ that is not finished yet, in order
dt status                              # progress, and the state of each book in inbox/
dt stop                                # stop; translated paragraphs are cached, run the same command again to resume
dt render ~/doctrans-data/configs/"Some Book.toml"   # re-typeset only, after editing zh.md or styles (no model calls)
dt purge "Some Book.pdf"               # after delivery, delete intermediate copies (--all: whole book, --mineru: MinerU's copies)
dt setup                               # check and configure this machine
```

`dt` is short for `doctrans`. The workspace defaults to `~/doctrans-data` (`DOCTRANS_HOME` changes it):

```
~/doctrans-data/
  doctrans.toml   machine settings: model name, model server address
  inbox/          source PDFs, EPUBs and Word files (.docx)
  configs/        one .toml per document (written automatically, editable)
  glossary/       glossary CSVs (glossary/common/ applies to every book)
  work/           outputs and caches
```

Step by step, for finer control:

```bash
cd ~/doctrans-data
doctrans inspect inbox/*.pdf                # 1. inspect, write a draft configs/<name>.toml (existing configs are not overwritten)
doctrans glossary configs/xxx.toml 1035-1052 -o glossary/xxx/index.csv   # 2. optional: glossary from the index pages
doctrans run configs/xxx.toml               # 3. try one chapter first (set pages), then the whole book
doctrans run configs/*.toml                 # 4. batch: documents are queued, one failure does not stop the rest
```

Config fields: [`examples/example.toml`](examples/example.toml). Glossary format: [`examples/glossary_example.csv`](examples/glossary_example.csv) (columns `source,target,tgt_lng`, UTF-8 with BOM).

## Model server on another machine

The model does not have to run where doctrans runs. A common setup is to parse and typeset on a laptop and send translation requests to a GPU machine on the same network. Change one line in `doctrans.toml`:

```toml
[llm]
url = "http://192.168.x.x:11434/v1/chat/completions"   # replace with that machine's LAN address
```

doctrans only sends document text to loopback or private addresses (`192.168.x.x`, `10.x.x.x`, `172.16–31.x.x`, Tailscale's `100.64–127.x.x`, IPv6 `fd..`). A public address is refused unless you set `allow_remote = true` under `[llm]`. Parsing always runs locally.

The Ollama API has no authentication: anyone who can reach it can use the GPU and pull or delete models. In order of preference:

1. **SSH tunnel** (recommended, Ollama settings unchanged): keep Ollama listening on localhost only, run `ssh -N -L 11434:localhost:11434 user@gpu-box` on the doctrans machine, and keep `http://localhost:11434/...` as the address.
2. **Tailscale / WireGuard**: let Ollama listen only on the tailnet address (`OLLAMA_HOST=100.x.y.z`) and use that address.
3. **Plain LAN**: `OLLAMA_HOST=0.0.0.0`, with a firewall rule that allows port 11434 **only from the doctrans machine's IP**. Document text travels unencrypted, so only point this at a machine you control.

Do not expose Ollama to the internet through cloudflared or similar tunnels. If the endpoint needs an API key (for example an authenticating reverse proxy), set `api_key_env = "DOCTRANS_API_KEY"` under `[llm]` and put the key in that environment variable; it never goes into configs, logs or caches.

## How it differs from in-place PDF translators

Tools such as BabelDOC / PDFMathTranslate keep the original page layout and replace text in place. doctrans rebuilds the document instead:

- **A book you can read from start to finish**: reflowed text, a real table of contents, bookmarks, a bilingual edition.
- **Markdown as a first-class output** for search and knowledge bases.
- **Glossary from the book's own index** and one consistent rendering per name, enforced in every paragraph.
- **A structure check before translation and a QA report after every run**: a run stops before hours of model time when the layout was not understood, and the report tells you where to look instead of proofreading 1000 pages.
- **Privacy as a hard constraint**, enforced by tests: parsing refuses to run unless MinerU is in local mode with telemetry off, and only one module may open a network connection (to the model server you configure).

Use it only for documents you have the right to process: your own material, vendor documentation, books you bought.

## Your data never enters the repository

The repository holds code only. Sources, configs, glossaries, caches and outputs live in the separate workspace above. A whitelist `.gitignore`, a pre-commit hook that rejects documents, images, caches and large files, and an optional local denylist of sensitive strings keep it that way; CI repeats the check on every push.

## Documents it has been run on

| Kind | Language | Pages | Heading detection |
|---|---|---|---|
| Technical book with numbered sections | German | ~1000 | section numbers |
| Technical book with unnumbered sections and many code listings | English | ~350 | PDF bookmarks |
| Publicly available vendor administration guide | English | ~280 | single root bookmark, chapters titled by bare numbers |
| Open-source software manual as PDF, EPUB and Word | English | ~50 | bookmarks / the book's own headings |
| Scanned technical manual, two columns, many formulas and tables | English | 70 | OCR; display formulas as images |
| English novel | English | 120,000 words (EPUB) | the book's own headings |

No document or translation is included in this repository. To reproduce a run, use documentation a vendor publishes openly: [`examples/public-admin-guide.toml`](examples/public-admin-guide.toml) contains a download address and a ready-to-use config.

## Known limitations

- Output language is Simplified Chinese only.
- Text inside screenshots stays untranslated; page numbers do not match the original.
- PDF heading levels come from section numbers (`3.1`, `3.1.1`), PDF bookmarks, a printed table of contents, or, when a PDF has none of these, font sizes (up to three levels; check the generated table of contents). Scanned PDFs without any of these only get numbered headings. EPUBs and Word documents keep their own heading levels.
- Code blocks are kept verbatim; tables split across pages become two tables.
- Scanned PDFs go through OCR; quality depends on the scan, so spot-check. Display formulas in PDFs are images cropped from the original page; inline formulas are typeset as text with sub- and superscripts.
- Input: PDF, EPUB and Word (.docx); convert legacy .doc files first. Output is PDF and Markdown, plus a Chinese EPUB for EPUB input; Word output is not available.

## Install from a checkout (development)

Linux / WSL2 / macOS:

```bash
git clone <this repo> && cd doctrans
git config core.hooksPath .githooks
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt && uv pip install --python .venv/bin/python --no-deps -e .
uv tool install --python 3.12 --editable .    # puts dt and doctrans on PATH
uv tool install --python 3.12 mineru==4.5.6   # the verified MinerU version, see docs/dependencies.md
dt setup
```

## Documentation (Chinese)

- [Operations manual](docs/manual.md): install, daily use, troubleshooting, upgrades, offline migration.
- [Dependencies and upgrade procedures](docs/dependencies.md), [Security policy](SECURITY.md).
- [Contributing](CONTRIBUTING.md): three non-negotiable rules, and which parts of the code are open for direct changes.
- [Changelog](CHANGELOG.md) and the [release process](docs/releasing.md).
- [Roadmap](docs/roadmap.md).

## License

AGPL-3.0, because PyMuPDF and MinerU are AGPL. Using the tool on your own machine without distributing it puts no obligations on you.

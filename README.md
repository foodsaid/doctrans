# doctrans

**English** | [中文](README.zh-CN.md)

Translate long PDFs, EPUBs and Word documents (books, manuals) into Chinese and re-typeset them as a readable book. Parsing and layout run locally; translation is sent to the configured model endpoint. By default, only loopback and private-network endpoints are allowed; public endpoints require explicitly setting `allow_remote = true`. Requests bypass system proxies.

> Status: alpha. The target language is currently fixed to Simplified Chinese; source documents in German and English have been tested. Most of the documentation is in Chinese for now.

## What you get

One folder per document:

| File | Content |
|---|---|
| `zh.pdf` | Chinese edition: original page size (Word: the document's page size; EPUB: 6×9 in by default; configurable), generated table of contents with page numbers, three-level bookmarks, the original figures |
| `bi.pdf` | Bilingual edition, paragraph by paragraph (source in grey above, Chinese below) |
| `zh.epub` | Only for EPUB input: a Chinese EPUB, one file per chapter, with a table of contents and the original cover, for phones and e-readers |
| `zh.md` | The translation as clean Markdown, ready for a knowledge base |
| `qa/report.md` | Quality report: leftover markup in the PDF, paragraphs that look untranslated, glossary deviations, page and bookmark counts, sample page screenshots |
| `qa/preflight.md` | Structure check run before any model call: unrecognised captions, missing headings, headers cutting paragraphs, prose taken for code, leftover page furniture |

## How it differs from in-place PDF translators

Tools such as BabelDOC / PDFMathTranslate keep the original page layout and replace text in place. doctrans takes the other route: it rebuilds the document.

- **A book you can read from start to finish**: reflowed text, a real table of contents, bookmarks, a bilingual edition.
- **Markdown as a first-class output** for search and knowledge bases.
- **Glossary from the book's own index**: index entries are extracted and translated once, then enforced in every paragraph.
- **A structure check before translation and a QA report after every run**: a run stops before hours of model time when the book's layout was not understood, and the report tells you where to look instead of proofreading 1000 pages.
- **Privacy as a hard constraint**, enforced by tests: parsing refuses to run unless MinerU is in local mode with telemetry off, and only one module in the code base is allowed to open a network connection (to the model endpoint you configure).

Use it only for documents you have the right to process: your own material, vendor documentation, books you bought.

## Your data never enters the repository

The repository holds code only. Sources, configs, glossaries, caches and outputs live in a **separate data workspace**:

```
~/doctrans-data/
  inbox/      source PDFs, EPUBs and Word files (.docx)
  configs/    one .toml per document (drafted by `doctrans inspect`)
  glossary/   glossary CSVs
  work/       outputs and caches
```

Three guards keep it that way: a whitelist `.gitignore`, a pre-commit hook that rejects documents, images, caches and large files, and an optional local denylist of sensitive strings. CI repeats the check on every push.

## Install

**One-step installer**: `sh scripts/install.sh` on macOS / Linux / WSL2, or `powershell -ExecutionPolicy Bypass -File scripts\install.ps1` on native Windows. It does three things:

- Installs the release wheel. The wheel and `requirements.txt` are checked against the release's `SHA256SUMS`, and dependencies are installed with `--require-hashes`.
- Installs the verified MinerU version and Pango, and asks before downloading anything large (Pango, the MinerU models).
- Finishes with `dt setup`, which configures the machine locally and offline: it creates the workspace and a machine-wide `doctrans.toml` (model name, model server address), locks MinerU to local mode, turns telemetry off, and lists any steps still missing.

From a checkout (Linux / WSL2 / macOS):

```bash
git clone <this repo> && cd doctrans
git config core.hooksPath .githooks
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt && uv pip install --python .venv/bin/python --no-deps -e .
uv tool install --python 3.12 --editable .    # puts dt and doctrans on PATH
```

- **MinerU 4.x** as a standalone tool: install the currently verified version with `uv tool install --python 3.12 mineru==4.4.4` (see [the dependency guide](docs/dependencies.md)), then lock it to local mode:
  `mineru config set parse_server.local.mode managed`, `mineru telemetry disable`, `mineru-kit models download --tier standard`.
- **Model server**: Ollama on Windows, macOS or Linux. Speed depends mostly on whether the model fits entirely in VRAM. A 27B model at Q4 (about 17.7 GB) does not fit a 16 GB card: part of it runs on the CPU at about 15 tokens/s. On a 16 GB card, a 12B model or a mixture-of-experts model with about 3B active parameters (35B-A3B) is several times faster. See section 3.3 of the [manual](docs/manual.md) for measurements. Thinking mode is switched off by doctrans.
- **Fonts**: Microsoft YaHei on WSL/Windows, PingFang or Noto Sans CJK on macOS/Linux, or set font files in the config.
- macOS: `brew install pango` first (needed by WeasyPrint).
- Platform status: Linux and WSL2 are used daily. On macOS and native Windows the test suite passes in CI; end-to-end runs on real machines are being verified. On Windows, WSL2 is the recommended setup.

Check the environment: `doctrans doctor configs/xxx.toml`

**Container mode (optional, WSL2 / Linux)**: doctrans + MinerU and Ollama run on a Docker network with no egress, so document text can reach Ollama and nothing else. The bundled Ollama image is pinned to `0.40.21` and reuses the host's existing model files. See section 3.6 of the [manual](docs/manual.md) (Chinese) for setup and operations.

### Model server on another machine

The translation model does not have to run where doctrans runs. A common setup is to parse and typeset on a laptop or mini PC and send translation requests to a GPU machine on the same network. One line in `doctrans.toml` at the root of the workspace (`~/doctrans-data/doctrans.toml`), which every book uses unless its own config says otherwise:

```toml
[llm]
url = "http://192.168.x.x:11434/v1/chat/completions"   # replace with that machine's LAN address
```

If the model endpoint requires an API key (for example an authenticating reverse proxy in front of Ollama), set `api_key_env = "DOCTRANS_API_KEY"` under `[llm]` and put the key in that environment variable. The key is read only from the environment and sent as `Authorization: Bearer`; it never goes into configs, logs or caches.

doctrans only sends document text to loopback or private addresses (`192.168.x.x`, `10.x.x.x`, `172.16–31.x.x`, Tailscale's `100.64–127.x.x`, IPv6 `fd..`), and it ignores system proxies (`HTTP_PROXY` etc.). A public address is refused; if you really mean to use a public service, set `allow_remote = true` under `[llm]`. Parsing (MinerU) always runs locally on the machine running doctrans.

The Ollama API has no authentication: anyone who can reach it can use the GPU and pull or delete models. In order of preference:

1. **SSH tunnel** (recommended, Ollama settings unchanged): keep Ollama on the GPU machine listening on localhost only, run `ssh -N -L 11434:localhost:11434 user@gpu-box` on the doctrans machine, and keep `http://localhost:11434/...` in the config. Encrypted and authenticated.
2. **Tailscale / WireGuard**: let Ollama listen only on the tailnet address (`OLLAMA_HOST=100.x.y.z`) and use that address in the config.
3. **Plain LAN**: `OLLAMA_HOST=0.0.0.0`, with a firewall rule that allows port 11434 **only from the doctrans machine's IP**, not from the whole network. Document text travels unencrypted, so only point this at a machine you control.

Do not expose Ollama to the internet through cloudflared or similar tunnels.

## Usage

Put PDFs, EPUBs or Word files (.docx) into the workspace's `inbox/`, then from any directory:

```bash
dt "Some Book (2020, Publisher).pdf"   # one book: finds it in inbox/, writes the config and glossary, runs in the background
dt "Another Book.epub"                 # EPUBs work the same way (translated whole, headings kept as in the book)
dt "Manual.docx"                       # so do Word files (headings from the Word heading styles)
dt inbox                               # every book in inbox/ that is not finished yet, in order
dt status                              # progress, and the state of each book in inbox/
dt stop                                # stop; translated paragraphs are cached, run the same command again to resume
dt purge "Title.pdf"                   # after delivery, delete intermediate copies (--all: whole book, --mineru: MinerU's copies)
```

`dt` is short for `doctrans`. Output goes to `work/<original file name>/zh.pdf`. The workspace defaults to `~/doctrans-data` (`DOCTRANS_HOME` changes it).

Step by step, for finer control:

```bash
cd ~/doctrans-data
doctrans inspect inbox/*.pdf                # 1. inspect, write a draft configs/<name>.toml
#    review the suggested page range: numbered bookmarks such as "1: Introduction" are recognized;
#    confirm all body pages are included (recognized original TOC and index are skipped)
#    existing configs are not overwritten
doctrans glossary configs/xxx.toml 1035-1052 -o glossary/xxx/index.csv   # 2. optional: glossary from the index pages
doctrans run configs/xxx.toml               # 3. try one chapter first, then the whole book
doctrans run configs/*.toml                 # 4. batch: documents are queued, one failure does not stop the rest
doctrans render configs/xxx.toml            # re-typeset only after style changes (1-3 minutes, no model calls)
```

Long runs in the background: `setsid nohup doctrans run configs/*.toml > batch.log 2>&1 &`. If a run is interrupted, start the same command again: parse results, images and every translated paragraph are cached.

Config fields: [`examples/example.toml`](examples/example.toml). Glossary format: [`examples/glossary_example.csv`](examples/glossary_example.csv) (columns `source,target,tgt_lng`, UTF-8 with BOM).

## Documents it has been run on

| Kind | Language | Pages | Heading detection |
|---|---|---|---|
| Technical book with numbered sections | German | ~1000 | section numbers |
| Technical book with unnumbered sections and many code listings | English | ~350 | PDF bookmarks |
| Publicly available vendor administration guide | English | ~280 | single root bookmark, chapters titled by bare numbers |

No document or translation is included in this repository. To reproduce a run yourself, use documentation a vendor publishes openly, for example the SAP Business One administrator's guide on the SAP Help Portal: [`examples/public-admin-guide.toml`](examples/public-admin-guide.toml) contains the download address and a ready-to-use config.

## Speed

A book of about 1000 pages on an RTX 4080 (16 GB) with a 27B model (partly on the CPU, see above): parsing about 30 minutes, translation about 6 hours, typesetting about 1.5 minutes.

Translation time for an English novel of about 120,000 words (EPUB, 2424 paragraphs, 283 batches), model server on an RTX 4080 (16 GB):

| Model | In VRAM | Generation | Translation |
|---|---|---|---|
| 12B (`gemma4:12b`) | all (10.6 GB) | ~120 tokens/s | 37 min |
| 35B-A3B MoE (`qwen4`) | about a third | ~30–50 tokens/s | 69 min ¹ |
| 27B (`qwen3.8:27b`) | 13.3 of 17.6 GB | ~15 tokens/s | about 3–3.5 h (extrapolated from 21 batches) |

¹ doctrans constrains each reply with a JSON Schema (`response_format`, [#35](https://github.com/foodsaid/doctrans/issues/35)). Without that constraint, this model breaks the JSON on dialogue and most batches fail. Servers that reject `response_format` get plain requests. Quality and reliability notes are in section 3.3 of the manual.

## Known limitations

- Output language is Simplified Chinese only.
- Text inside screenshots stays untranslated; page numbers do not match the original.
- PDF heading levels come from section numbers (`3.1`, `3.1.1`), PDF bookmarks, or a printed table of contents. In a PDF with none of these, only numbered headings are recognized. EPUBs and Word documents keep their own heading levels.
- Code blocks are kept verbatim; tables split across pages become two tables.
- Scanned PDFs go through OCR. This has been checked on one public scanned report, but quality depends on the scan, so spot-check the output. Display formulas in PDFs are shown as images cropped from the original page (not translated or re-typeset); inline formulas are typeset as text with sub- and superscripts. Two-column layouts are untested.
- PDF, EPUB and Word (.docx) input. EPUB and Word documents are translated whole, keep their own heading levels and are typeset as a PDF (see sections 4.1 and 4.2 of the [manual](docs/manual.md), Chinese); EPUB input also gets a Chinese EPUB. Word output is not available. Convert legacy .doc files to .docx first.

## Documentation (Chinese)

- [Operations manual](docs/manual.md): install, daily use, troubleshooting, upgrades, offline migration.
- [Dependencies and upgrade procedures](docs/dependencies.md), [Security policy](SECURITY.md).
- [Contributing](CONTRIBUTING.md): three non-negotiable rules, and which parts of the code are open for direct changes.
- [Changelog](CHANGELOG.md) (in Chinese: what changed, what was added, dependency and security changes in each version) and the [release process](docs/releasing.md).
- [Roadmap](docs/roadmap.md).

## License

AGPL-3.0, because PyMuPDF and MinerU are AGPL. Using the tool on your own machine without distributing it puts no obligations on you.

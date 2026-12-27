# doctrans 操作手册

本手册可离线阅读，覆盖安装、日常操作、排查、升级、迁移。

**下文的命令按 Linux / WSL2 终端写**（MinerU 和 doctrans 装在 Linux 一侧）。Windows 上先打开 WSL 终端。想让 MinerU 解析用上 NVIDIA 显卡，改在 Windows 本机部署，见 3.7。

**手册里的路径是示例，要换成你机器上的实际路径。** 先设两个变量，后面的命令都用它们：

```bash
export MINERU_BIN=~/.local/bin              # MinerU 可执行文件所在目录（uv tool 安装的默认位置）
```

```bash
export DOCTRANS=~/doctrans                  # doctrans 仓库目录
```

不知道 MinerU 装在哪：看任意一份文档配置里 `[mineru] bin = "..."` 那一行，或运行 `doctrans doctor configs/某文档.toml`，第一行括号里就是。变量只在当前终端有效，新开终端要重新设。

## 1. 这套流程做什么

把外文 PDF（书、手册）翻译成中文，并按原书版式重新排版。分三步，全部在本机完成：

| 步骤 | 工具 | 做什么 | 运行位置 |
|---|---|---|---|
| 解析 | MinerU（本地模式） | PDF → Markdown + 图片 | 本机，模型在 `~/.mineru/models` |
| 翻译 | Ollama + 本地大模型 | 逐段翻译，带术语表 | 本机，`localhost:11434` |
| 排版 | WeasyPrint | Markdown → PDF | 本机 |

**文档内容不出本机。** 只有三件事需要联网：第一次安装软件、下载模型、以后升级。装好之后拔掉网线也能完整跑。

### MinerU 用的是本地的吗

是。MinerU 有两种解析方式：本地（`managed`）和远程（官方云服务 mineru.net）。本流程只用本地：

- 配置锁定为 `parse_server.local.mode = managed`，遥测关闭。
- 每次解析前 doctrans 都会检查这两项，任何一项不对就拒绝运行。
- 代码里从不传 `--remote` 参数。

自己核对：

```bash
$MINERU_BIN/mineru config get parse_server.local.mode
```

```bash
$MINERU_BIN/mineru telemetry status
```

第一条应显示 `managed`，第二条应显示 `state: disabled`、`last_flush_at: never`。

离线实测方法（可选，证明解析不联网）：在无网络的沙箱里启动服务并解析一份新 PDF。

```bash
unshare -rn bash -c "ip link set lo up; $MINERU_BIN/mineru server start; sleep 15; $MINERU_BIN/mineru parse 某文件.pdf --pages 1-2 --tier standard -o /tmp/out.md; $MINERU_BIN/mineru server stop"
```

## 2. 目录约定

代码和数据分开放。代码仓库里永远不放文档、配置、术语表、输出。

```
~/doctrans/              代码仓库（可以推到 GitHub）
~/doctrans-data/         数据工作区（不进任何仓库）
  inbox/                 原文 PDF
  configs/               每份文档一个 .toml
  glossary/<文档名>/      术语表 CSV
  work/<文档名>/          输出和缓存
```

`work/<文档名>/` 里的文件：

| 文件 | 内容 | 能否删除 |
|---|---|---|
| `zh.pdf` / `zh.html` | 纯中文版 | 可重新生成 |
| `bi.pdf` / `bi.html` | 原文 + 中文逐段对照版 | 可重新生成 |
| `zh.md` | Markdown 译文 | 可重新生成 |
| `qa/report.md` | 质检报告和抽样页截图 | 可重新生成 |
| `qa/accuracy.md` | 译文准确性检查：数字、否定、漏句等可疑的段落 | 可重新生成 |
| `qa/preflight.md` | 翻译前的结构体检结果 | 可重新生成 |
| `source_*.md` | MinerU 解析结果（缓存） | 删了要重新解析 |
| `translate_cache.jsonl` | 逐段译文（缓存） | **不要删**，删了要重新翻译几小时 |
| `images/`、`figs/` | 图片 | 删了要重新导出 |
| `run.log` | 运行日志 | 可删 |
| 以上中间文件 | — | 交付后可以用 `dt purge <书>` 一次删掉，见第 10 节 |
| `status.json` | 运行状态（阶段、进度、心跳），`dt status` 读它 | 可删 |

## 3. 首次安装（需要联网一次）

**最省事的办法：一键安装脚本**，装的东西和下面 3.1–3.4 一样，每一步都能重复执行：

- macOS / Linux / WSL2：`curl -fsSLO https://github.com/foodsaid/doctrans/releases/latest/download/install.sh && sh install.sh`
- 原生 Windows，在 PowerShell 里：`irm https://github.com/foodsaid/doctrans/releases/latest/download/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File install.ps1`

脚本先检查 uv 和 Pango，缺 Pango 时先问再装：macOS 用 Homebrew，Windows 用 MSYS2。然后从 GitHub Release 下载 doctrans 安装包和锁定清单，按 `SHA256SUMS` 校验，校验不过就停止；依赖按哈希安装，装进独立环境，`dt` 和 `doctrans` 放到 `~/.local/bin`。接着安装已验证版本的 MinerU，下载它的模型前也会先问（约 2 GB）。最后执行 `dt setup`。加 `--yes`（Windows 上是 `-Yes`）就不再逐项询问。脚本不改 shell 配置文件，也不需要管理员权限。

**`dt setup`**：装好依赖之后的本机配置，不联网，可以随时重复执行。它会：

- 建好工作区（`inbox`、`configs`、`glossary/common`、`work`）；
- 没有全机默认配置 `doctrans.toml` 时生成一份（见第 5 节「全机默认配置」），模型名先填模型服务上已有的，列出其余可选的模型；
- 把 MinerU 锁成本地模式、关闭遥测；
- 检查 MinerU 版本和它的模型、排版库、字体、模型服务；
- 列出配置里写死了别的模型、不跟默认走的书；
- 最后列出还差哪几步，每一步都给出要执行的命令。

用代码仓库安装（下面 3.1 的方式）的，装完也可以用 `dt setup` 做 3.2 末尾那几步。


### 3.1 doctrans

```bash
git clone <仓库地址> ~/doctrans && cd ~/doctrans
```

```bash
git config core.hooksPath .githooks
```

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt && uv pip install --python .venv/bin/python --no-deps -e .
```

把命令装到 PATH 上（之后在任何目录都能用 `dt` 和 `doctrans`，且运行的就是仓库里的当前代码）：

```bash
uv tool install --python 3.12 --editable ~/doctrans
```

### 3.2 MinerU（装成独立工具，多个项目可以共用）

```bash
uv tool install --python 3.12 mineru==4.5.6
```

当前已验证版本是 4.5.6（见[依赖清单与升级流程](dependencies.md)）。它有自己的隔离环境，命令出现在 `~/.local/bin`（`mineru`、`mineru-kit` 等），模型和配置在 `~/.mineru`。

锁定本地模式、关闭遥测、下载模型（约 2 GB）：

```bash
$MINERU_BIN/mineru server start
```

```bash
$MINERU_BIN/mineru config set parse_server.local.mode managed
```

```bash
$MINERU_BIN/mineru telemetry disable
```

```bash
$MINERU_BIN/mineru-kit models download --tier standard
```

```bash
$MINERU_BIN/mineru-kit models verify
```

`~/.local/bin` 在 PATH 里时，配置里不用写 `[mineru]`；否则用 `[mineru] bin = "/home/你/.local/bin/mineru"` 写绝对路径（后台任务、定时任务里 PATH 可能不全，写绝对路径最稳）。

### 3.3 Ollama 和翻译模型

从 ollama.com 安装 Ollama（Windows、macOS、Linux 均可；WSL 里可以直接访问 Windows 上的 Ollama）。然后下载模型：

```bash
ollama pull qwen4
```

`qwen4` 是默认模型（`dt setup` 在模型服务上找到它就写进 `doctrans.toml`）。24 GB 以上的显卡也可以换成 27B 级的稠密模型，见下面的实测。

速度主要看模型能不能整个放进显存。放不下时，Ollama 把一部分放到 CPU 上算，GPU 大半时间在等 CPU。27B 模型 Q4 量化后约 17.7 GB，16 GB 显卡放不下。换模型时改工作区里 `doctrans.toml` 的 `[llm] model`，所有书都生效（见第 5 节「全机默认配置」）。

**实测：16 GB 显卡上怎么选**（2026-12）。测试环境：
- 模型服务：RTX 4080 16 GB，i9-13900K，64 GB 内存，Ollama 0.40.22，只开 1 个处理槽。
- doctrans：在另一台 Mac 上运行，通过局域网调用模型。
- 测试文本：一本约 12 万词的英文小说（EPUB，2424 段，283 批），对话很多。

| 模型 | 显存占用 | 生成速度 | 整本翻译 | 回复 JSON | 译文 |
|---|---|---|---|---|---|
| `gemma4:12b` | 全部放下（10.6 GB），GPU 约 90% | 约 120 token/秒 | 37 分钟 | 解析失败 33 次，1 段保留原文 | 很多人名留着英文，引号「」和 “” 混用 |
| `qwen4`（35B-A3B MoE） | 约 1/3 在显存，其余在内存 | 约 30–50 token/秒 | 69 分钟 | 带 JSON Schema 约束时 0 次失败 ¹ | 最自然，人名基本译出 |
| `qwen3.8:27b` | 17.6 GB 中 13.3 GB 在显存，GPU 10%–60% | 约 15 token/秒 | 约 3–3.5 小时（按前 21 批推算） | 前 21 批 0 次失败 | 稳，常用名句能用上通行译法 |
| `qwen3:8b`（Mac M4 16 GB 本机） | 全部放下 | 约 17 token/秒（4 路并行） | 约 80 分钟（最后一批模型陷入重复、一直生成，没跑完） | 失败较多（修复见 #34） | 直译，读起来生硬 |

¹ doctrans 每次请求都带 JSON Schema（`response_format`）约束回复的结构和条数，见 [#35](https://github.com/foodsaid/doctrans/issues/35)。不带约束时，这个模型把原文的弯引号写成未转义的 `"`，JSON 从根本上坏掉：第一章 5 批里 2 批解析失败，1 批回空数组。表里 `gemma4:12b` 的 33 次解析失败也是在不带约束时测的。

模型服务不认 `response_format`、回 400 时，doctrans 改为不带约束重发，日志里提示一次。Ollama（0.5 起）、llama.cpp server、vLLM、LM Studio 都支持它。

另一组实测（2026-12，doctrans 和模型服务在同一台 Windows 机器上，Ollama 开着 MTP 推测解码）：一本 641 页的英文技术书（EPUB，5713 段，要翻 4800 段），`qwen4` 翻译约 61 分钟，生成 55–78 token/秒，0 次解析失败；整本加上解析和排版约 71 分钟。这台机器上服务端开 4 个处理槽（`OLLAMA_NUM_PARALLEL=4`）只快约 14%，每个槽的上下文从 8192 减到 4096；模型能整个放进显存的机器上结果可能不同。

**备选：腾讯的翻译专用模型 HY-MT3 30B-A3B**（Q4_K_M，约 20 GB，16 GB 显存放不下全部）。默认仍建议用 `qwen4`，HY-MT3 只适合参考文献和界面名称都少的书，译整本前先试一章：
- **译文**：五类材料共 168 段的小样本里，质量和 `qwen4` 相近。
- **参考文献**：试译一章科技书时，文献题名只剩中文，没有保留原文题名，读者很难查到原论文；`qwen4` 多数写成「中文 (原文)」。
- **界面名称**：写成「中文 (Original)」不如 `qwen4` 稳，操作手册请用 `qwen4`。
- **速度**：不稳定。显存够用时约 70 token/秒，小样本用时比 `qwen4` 少约一成到一成半；整章试译时显存超载，掉到约 10 token/秒，减少放进显存的层数（Ollama 的 `num_gpu` 设为 36）后约 35 token/秒。
- **模型名**里要带 `hy-mt` 或 `hunyuan-mt`，doctrans 才会换用适合它的提示方式。

结论：
- **只看速度**：选能整个放进显存的模型（16 GB 显卡上是 12B 级）。
- **兼顾质量和速度**：选 MoE 模型。它每个 token 只算约 3B 参数，大半放在内存里也比 27B 快一倍多，但要配合结构化输出。
- **27B 级**：在 16 GB 显卡上会溢出到 CPU，适合 24 GB 以上的显卡。

几条注意：
- **生成速度从哪看**：Ollama 日志里的 `tg =` 就是生成速度。`ollama ps` 的 PROCESSOR 列（或 `/api/ps` 里 `size_vram` 和 `size` 的比值）能看出有多少在 CPU 上。
- **不要同时跑不同模型**：两个任务同时用同一台模型服务、又用不同的模型时，Ollama 要等当前模型空闲才会换。一直有请求的那个模型会把另一个挡住，被挡的请求排到超时。
- **只开 1 个处理槽时请求会排队**：上面的 Ollama 只开了 1 个处理槽，配置里 `parallel = 4` 发出的请求在服务端排队，一个接一个处理。要并行，就在服务端设 `OLLAMA_NUM_PARALLEL`，但每多一路都要多占显存，模型本来就放不下时反而更慢。

### 3.4 字体

- WSL / Windows：自动使用微软雅黑（`msyh.ttc` 和粗体 `msyhbd.ttc`）。
- macOS / Linux：回退到苹方、冬青黑体、Noto Sans CJK 等；也可以在配置 `[render]` 里用 `font_regular`、`font_bold` 指定字体文件。**必须同时给出粗体文件**，否则粗体不显示。
- macOS 需要先 `brew install pango`。

### 3.5 检查

```bash
$DOCTRANS/.venv/bin/doctrans doctor configs/某文档.toml
```

四项都打勾才算装好：MinerU 本地模式（含遥测已关、本地服务只监听本机）、模型服务、字体、提交检查。

其余几行是提示，不影响结果：
- **并发**：模型服务在本机时，读取 Ollama 的 `OLLAMA_NUM_PARALLEL` 和配置的 `parallel` 对照。Ollama 默认只开 1 个处理槽，多出的请求在服务端排队，这是正常的。要不要多开处理槽（`OLLAMA_NUM_PARALLEL`）看显卡和模型，各台机器不一样，建议用同一章试跑对比；每多开一个都要多占显存，Ollama 的总上下文不变时每个槽分到的上下文会变短（见 3.3 的实测）。
- **监听地址**：MinerU 解析端监听在 0.0.0.0 或局域网地址时，局域网里别的机器能提交解析、取回文档，doctrans 会拒绝运行。Linux/WSL 读 `/proc`，macOS 用 `lsof`；原生 Windows 上查不了，会注明。

### 3.6 容器方式（可选，只用于 WSL2 / Linux）

在本机安装之外的第二种运行方式：doctrans 和 MinerU 在一个容器里，Ollama 在另一个容器里，两者所在的网络**没有出口**。即使某个依赖或 MinerU 自己想联网，也发不出去，书稿最多只能到达 Ollama。设计和决策见 [container.md](container.md)。macOS 继续用本机安装（容器里用不到 Apple 显卡）。显卡只分配给 Ollama；MinerU 在 WSL2 上用 CPU 解析（WSL2 里 NVIDIA 没有 Vulkan 驱动，MinerU 的 GPU 加速用不上，见 container.md V3），速度和本机安装一致。

前提：WSL2 / Linux 里装了 Docker Engine 和 NVIDIA Container Toolkit（不用 Docker Desktop），本机已经按 3.2、3.3 节装过 MinerU 模型和 Ollama 模型（容器直接用这些目录，不重复下载）。

1. 停掉宿主机的 ollama 服务（容器里的 Ollama 只读挂载同一个模型目录，两边同时跑会多占一份显存）：

   ```bash
   sudo systemctl disable --now ollama
   ```

2. 准备设置文件，按注释改路径（工作区、`~/.mineru`、Ollama 模型目录、`id -u`/`id -g`）：

   ```bash
   cd $DOCTRANS && cp docker/env.example .env
   ```

3. 构建镜像（需要联网，约十分钟）：

   ```bash
   docker compose build
   ```

4. 检查隔离和环境：

   ```bash
   docker compose up -d ollama && docker compose run --rm --entrypoint python doctrans /opt/check/isolation_check.py --expect-ollama
   ```

   网关方式（`COMPOSE_PROFILES=ollama-gateway`）把第一条里的 `ollama` 换成 `ollama-gateway`。不要在网关方式下 `up -d ollama`：点名启动会绕过 profile，多起一份占显卡的 Ollama。

   ```bash
   docker compose run --rm doctrans doctor
   ```

5. 日常使用（命令和 `dt` 一样，容器里用前台模式）：

   ```bash
   docker compose run --rm doctrans inbox --fg
   ```

   ```bash
   docker compose run --rm doctrans "书名.pdf" --fg
   ```

说明：

- 书的配置不用改：容器里用 `DOCTRANS_LLM_URL` 把模型地址统一指向 `http://ollama:11434`，并用 `DOCTRANS_MINERU_BIN=mineru` 覆盖配置里可能指向宿主机的 `[mineru] bin`。
- 下载新的 Ollama 模型：临时启动宿主机服务 `sudo systemctl start ollama && ollama pull 模型名 && sudo systemctl stop ollama`，再 `docker compose restart ollama`。
- Ollama 在局域网另一台机器上时：`.env` 里改 `COMPOSE_PROFILES=ollama-gateway` 并设 `OLLAMA_UPSTREAM=IP:11434`。网关只转发到这一个地址。网关设了 `restart: unless-stopped`：`up -d ollama-gateway` 一次之后，机器或 Docker 重启时会自动起来；不用了就 `docker compose stop ollama-gateway`。
- `~/.mineru` 必须只有你自己可写（`chmod 700 ~/.mineru`），否则 MinerU 拒绝启动。
- 前台命令把实时输出显示在当前终端，完整日志写入 `work/<书名>/run.log`。可以另开一个 `docker compose run --rm doctrans status` 查看运行中的任务：别的容器里的任务按锁文件心跳判断（每分钟刷新，3 分钟没刷新才算已退出）。要停任务，到运行它的终端按 Ctrl+C，或 `docker stop` 那个容器。
- 完成通知的桌面弹窗在容器里不可用。

### 3.7 原生 Windows（MinerU 解析用上显卡）

WSL 里的 MinerU 只能用 CPU 解析：它在 Linux 上靠 WebGPU / Vulkan 用显卡，而 WSL 里没有 NVIDIA 显卡的这两种驱动（日志里是 `Linux WebGPU device policy selected CPU; no eligible visible GPU`）。有文字层的电子书影响不大；**扫描件、公式和表格多的书**要逐块跑视觉模型，CPU 上很慢。Windows 本机的 MinerU 走 DirectML，能用上独显。

**实测对比**（同一台机器：RTX 4080 16 GB；同一份 70 页的扫描手册，印刷体、双栏，公式和数值表格多，共 1041 个视觉识别块；MinerU 同为 4.4.0，翻译同为 WSL 里的 Ollama）：

| | WSL（MinerU 用 CPU） | Windows 本机（MinerU 用 DirectML） |
|---|---|---|
| MinerU 选的设备 | `selected CPU; no eligible visible GPU` | `mode=gpu, reason=discrete_gpu` |
| 视觉识别前 910 块 | 51 分钟（越往后越慢，大表格约 60 秒一块） | 3 分 50 秒（约 1 块/秒） |
| 全书解析 | 80 分钟后仍未完成，中止 | 约 14 分钟 |
| 解析 + 翻译 + 排版 | 估计 3 小时以上 | 38 分钟 |
| 显卡占用 | 0%（只有翻译时 Ollama 用显卡） | 解析时 100%，显存约 8 GB |

翻译耗时两边一样（都是 WSL 里的 Ollama 走 CUDA），差别全在解析。有文字层的电子书解析本来就快，换不换差别不大；**扫描件、公式和表格多的书才值得换到 Windows 本机跑**。

**有文字层的整本书**（2026-12-14，同一台机器，MinerU 4.4.6 用 DirectML，doctrans 0.12.2）：一本 452 页的英文认证指南（PDF，有文字层，截图和表格多），跳过原书目录和书后索引后解析 441 页、5182 段：

| 阶段 | 耗时 |
|---|---|
| 解析 441 页（显卡） | 13 分 34 秒（约 1.8 秒一页） |
| 翻译 4717 段（`qwen4`，WSL 里的 Ollama） | 50 分钟 |
| 排版（中文版 387 页、对照版 629 页） | 34 秒 |
| 合计（含从索引生成 140 条术语） | 约 66 分钟 |

这本书在 WSL 里用 CPU 只解析了 8 分钟就改到 Windows 本机跑了，没有完整的 CPU 对比数据。整本书的耗时大头是翻译，显卡解析省下的是前面那段等待。

**为什么这样调整：**

- **不在 WSL 里折腾显卡**：MinerU 4.4 在 Linux 上只支持 WebGPU / Vulkan，不支持 CUDA；WSL 里的 WebGPU 只能看到微软的虚拟显卡，也没有把 Vulkan 转到 DirectX 的驱动，硬配也是 CPU。Windows 版 MinerU 自带 DirectML，装好即用。
- **只把解析搬到 Windows，Ollama 不动**：Ollama 在 WSL 里已经用 CUDA，Windows 本机连 `http://localhost:11434` 就能用，配置不用改，两边共用一套模型。
- **MSYS2 装 Pango**：WeasyPrint 排版要 Pango，Windows 上没有，用 MSYS2 装并用 `WEASYPRINT_DLL_DIRECTORIES` 指过去（和 CI 的 Windows 测试同一做法）。
- **固定 MinerU 版本、拷模型**：和 WSL 用同一个版本（两边都按 `requirements-mineru.txt` 锁定安装），解析结果一致；模型直接拷，不用重下 2 GB。
- **强制 MinerU 英文输出**：中文系统上 MinerU 默认输出中文，doctrans 以前会读不出隐私设置而拒绝运行；现在 doctrans 调用时自动设 `MINERU_LANG=en`，不用手动处理（macOS 中文系统同理）。

翻译用的 Ollama 走 CUDA，WSL 里本来就用显卡，不用动；Windows 本机的 doctrans 用 `http://localhost:11434` 就能连到 WSL 里的 Ollama。

以下命令在 Windows 的 CMD 里执行（路径里的用户名换成你的）：

```bat
:: 1. 工具：uv（管 Python 和依赖）、MSYS2（提供排版用的 Pango）
winget install --id astral-sh.uv -e
winget install --id MSYS2.MSYS2 -e
C:\msys64\usr\bin\bash.exe -lc "pacman -Sy --noconfirm --needed mingw-w64-x86_64-pango"

:: 2. MinerU（和 3.2 同一版本，依赖按锁定清单定版本、再按哈希重装），设成本地模式、关遥测
::    requirements-mineru.txt 在 doctrans 仓库根目录，也随 Release 发布
uv tool install --force --python 3.12 -c C:\Users\你\doctrans\requirements-mineru.txt mineru==4.5.6
for /f %d in ('uv tool dir') do uv pip sync --python %d\mineru\Scripts\python.exe --require-hashes --reinstall C:\Users\你\doctrans\requirements-mineru.txt
uv tool update-shell
cd /d %USERPROFILE%\.mineru && mineru server start
mineru config set parse_server.local.mode managed
mineru telemetry disable

:: 3. doctrans（解压发布包或检出代码到 C:\Users\你\doctrans 后）
cd /d C:\Users\你\doctrans
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements.txt
uv pip install --python .venv\Scripts\python.exe --no-deps -e .
```

- MinerU 的模型约 2 GB，第一次解析时自动下载；WSL 里已经下好的话，可以把 `~/.mineru/models` 整个拷到 `%USERPROFILE%\.mineru\models`，省得再下。
- 每次用之前设好环境变量（可以写进一个 `dtenv.cmd`，用 `call dtenv.cmd` 执行）：

  ```bat
  set PATH=%USERPROFILE%\.local\bin;C:\Users\你\doctrans\.venv\Scripts;%PATH%
  set WEASYPRINT_DLL_DIRECTORIES=C:\msys64\mingw64\bin
  set DOCTRANS_HOME=C:\Users\你\doctrans-data
  set PYTHONUTF8=1
  ```

- 确认 MinerU 用上了显卡：解析过一次后，`%USERPROFILE%\.mineru\logs\doclib.log` 里有 `Runtime device selected: backend=onnx, mode=gpu`。
- MSYS2 默认镜像下载慢时，把 `C:\msys64\etc\pacman.d\mirrorlist.mingw` 和 `mirrorlist.msys` 里离你近的镜像挪到最前面。
- `uv` 报 `Missing expected target directory for Python minor version link` 时（`AppData\Roaming` 被重定向的机器上会这样），设 `setx UV_PYTHON_INSTALL_DIR %USERPROFILE%\.uv-python` 和 `setx UV_TOOL_DIR %USERPROFILE%\.uv-tools` 后重开 CMD 再装。
- 原生 Windows 上查不了 MinerU 的监听地址（见 3.5），doctrans 会注明；其余隐私检查照常。
- 数据工作区和 WSL 的分开放。两边各自有翻译缓存；要沿用 WSL 里已经翻好的，把整个 `work/书名` 目录拷过来即可（配置里的路径是相对的）。

## 4. 日常操作：翻译一份新文档

### 4.0 最简用法：一条命令

把 PDF 或 EPUB 放进工作区的 `inbox/`，然后在任意目录执行：

```bash
dt "书名.pdf"
```

第一次用，或者拿不准一本书译出来什么样，先试译：

```bash
dt trial "书名.pdf"
```

它从第一章起译约 20 页（EPUB 和 Word 取差不多的篇幅），在前台运行，通常几分钟。用的是这本书正式的配置和术语表，成品在 `work/书名/trial/`，不影响整本的译文缓存和成品；译整本时这一段会重新翻译，让人名、术语按全书统一。

EPUB 和 Word 用法相同（`dt "书名.epub"`、`dt "手册.docx"`），区别见 4.1、4.2。

`dt` 是 `doctrans` 的简写。文件名带空格时要加引号；找不到时，它会到 `inbox/` 里按名字查找（大小写、多余空格不敏感），写书名的一部分也行。匹配到多本时会列出来让你写得更具体，不会擅自挑一本。

它会自动完成下面第 1–5 步：
- 检查运行环境；
- 生成配置：页码范围、语言、章节词、标题定级、书的主题，界面名称用「中文 (English)」；
- 有书后索引就生成术语表；
- 结构体检、翻译、排版、质检。

整个过程转到后台运行，关掉终端也不会中断，但电脑不能睡眠。配置名和输出目录名就是原文件名：成品在 `work/<原文件名>/zh.pdf`。

### 4.1 EPUB

EPUB 同样交给本机 MinerU 解析（`flash` 档：直接读书里的 XHTML，不用模型，几秒钟完成），解析前的隐私检查和 PDF 一样。和 PDF 的区别：

- **整本翻译主阅读流**，配置里没有 `pages`。OPF spine 中 `linear="no"` 的辅助内容会跳过；如果 spine 里还包含与 OPF nav/NCX 目录链接标题匹配的原书目录页，也会从正文和翻译中排除，PDF 仍保留自动生成的章节目录。其它不要翻译的部分（如版权页、广告）请在翻译后从 `zh.md` 删掉再 `doctrans render`，或者先用 Calibre 等工具编辑 EPUB。MinerU 页标记和 OPF spine 数量不吻合时会停止，不会猜测映射。
- **标题层级用书里原有的**（`headings = "markdown"`）：每个正文文件开头的标题最常用的那一级当作章（h1），更深的依次往下。不靠编号也不靠书签。
- PDF 自动目录只列识别出的章节标题；如果书里没有可识别的章节标题，则退回列 h1，避免把所有小节铺成几十页目录。EPUB 的普通 h1 小节不再强制分页，只有识别出的章节另起一页。
- **开本**：EPUB 没有页面尺寸，默认 6×9 英寸（432×648pt），在 `[render] page_size = [宽, 高]` 改。
- **图片**用书里的原图（MinerU 转成 PNG），按 96dpi 换算尺寸，超过版心时缩到版心宽。有的书正文里放缩略图（常见 400 像素宽），点开才是附属页上的高清图：解析前换成高清图，成品只有高清图，不保留来回跳转的链接，日志里记一行换了多少张。只换同一张图（比例相同、尺寸更大）。以前译过的书要换成高清图：删掉输出目录里的 `source_all.md` 和 `images` 后重跑，译文缓存照用。EPUB 2/3 声明的 JPEG/PNG 封面会放入 PDF，若已在主阅读流中则不会重复插入。
- 书内跳转链接去掉、只留文字；脚注号变成上标，脚注正文以小字留在原位置。
- 不从书后索引生成术语表（EPUB 的索引是链接列表），术语表请手工准备或放在 `glossary/common/`。
- 成品除了 `zh.pdf`、可选的 `bi.pdf` 和 `zh.md`，还有一份**中文 EPUB**（`zh.epub`），在手机和阅读器上读。它按译文重新生成：每章一个文件（第一章之前的内容合成「前言」），带 EPUB 3 目录和老阅读器用的 NCX 目录，原书有单独的封面图时带上；不嵌字体，原书的 CSS、分页和书内链接不保留。原 EPUB 保留在 `inbox/`。
- 结构体检只做和原 PDF 无关的几项（标题截断段落、代码块里的正文、超长表格、重复的单行）。

### 4.2 Word（.docx）

Word 文档的处理方式和 EPUB 基本相同：交给本机 MinerU 用 `flash` 档解析（直接读 DOCX 里的 OOXML，不用模型），解析前同样做隐私检查；整份翻译，配置里没有 `pages`，`headings = "markdown"`。和 EPUB 的区别：

- **标题层级**来自 Word 的标题样式。「标题」（Title）样式通常只出现一次，比章高一级；章取至少出现两次的最高一级标题（一般是「标题 1」）。MinerU 给一级以下标题和整段图注加的粗体会去掉。生成配置时，章节词从「标题 1」样式的段落里认（按样式的内部名判断，和 Word 界面语言无关）。
- **开本**取文档最后一节的页面尺寸（如 A4、Letter）；文档没写时用 6×9 英寸。同样可以在 `[render] page_size` 改。
- **页眉页脚**：MinerU 把页眉页脚的文字追加在正文末尾，和页眉页脚里的段落一字不差的段落会被丢掉。
- **只支持 .docx**，不支持旧的 .doc。直接指定 .doc 时会报错，`dt inbox` 不处理它。
- **WMF/EMF 矢量图**（老文档和 PowerPoint 贴进来的幻灯片图多是这种）：MinerU 转不好（整张空白或缺截图），所以解析前先用 metafile-render 把它们转成 PNG，交给 MinerU 的是换过图的副本（解析完删掉，原文件不动），日志里记一行转了多少张。转不了的、以及其它 MinerU 解不开的内嵌图片会略过并记在 `qa/preflight.md`，不中断翻译。macOS Intel 上没有 metafile-render 的安装包，这类图都会略过。
- 用旧版本解析过、矢量图被略过的文档：删掉输出目录里的 `source_all.md` 和 `images/` 后重跑，会重新解析并补上图片；翻译缓存保留，不用重新翻译。
- 不支持的内容：修订和批注不处理（请先接受或拒绝修订）；文本框、脚注、尾注、公式和 SmartArt 是否保留取决于 MinerU，请看成品核对。
- 编号列表的序号沿用 MinerU 的输出，跨章可能连续编号。
- 生成的是 `zh.pdf`、可选的 `bi.pdf` 和 `zh.md`，不回写 Word。只想改原文件里的文字、保留 Word 版式时，本工具不合适。

翻译 `inbox/` 里所有还没完成的书（按文件名顺序逐本处理；成品比原文、配置、术语表都新的书自动跳过）：

```bash
dt inbox
```

看进度，以及 inbox 里每本书的状态（完成 / 进行中 / 未完成 / 体检未过 / 未开始）：

```bash
dt status
```

正在跑的书会显示阶段和进度（如「翻译 120/480」）。两种异常会直接指出来：

- **可能卡住**：进程还在，但某一阶段很久没有进展（翻译超过 40 分钟没完成一批，解析超过 4 小时）。看日志，必要时 `dt stop` 后重跑，已完成的部分不会丢。
- **进程没有报到**：后台进程每 30 秒报到一次，超过 5 分钟没报到，多半是进程已经退出或电脑睡眠过。

同样的信息写在每本书的 `work/<原文件名>/status.json` 里（阶段、进度、开始时间、最近一次进展、最近一次报到、失败原因），脚本和监控工具可以直接读。

开始前会检查磁盘：输出目录和 `~/.mineru` 所在的盘至少要有「原文大小 × 5 + 1 GB」的空间，不够就不开始（写到一半磁盘满更麻烦）。翻译前会先预热模型，日志里能看到载入用了多久。

**完成通知**：后台任务结束时弹一条桌面通知（Linux 用 notify-send，WSL 和 Windows 弹消息框，macOS 用通知中心），内容只有书的文件名和状态。不想要就设环境变量 `DOCTRANS_NOTIFY=off`。想转发到别处（n8n、企业微信等），设 `DOCTRANS_NOTIFY_CMD`，任务结束时执行这条命令，汇总从标准输入传入，`DOCTRANS_RESULT` 是 `ok` 或 `failed`。doctrans 自己不联网，转发由你的命令完成：

```bash
export DOCTRANS_NOTIFY_CMD='curl -s -X POST --data-binary @- http://192.168.x.x:5678/webhook/doctrans'
```

停止后台任务（已翻译的段落都在缓存里，重新执行同一条命令即可续上）：

```bash
dt stop
```

- 同一时间只跑一个后台任务，因为显卡只有一块。有任务在跑时再执行 `dt`，会提示先等它结束。
- 已有配置指向同一个文件时，`dt` 沿用那份配置和它的缓存，不会另起一份。
- 想调整：改 `configs/<原文件名>.toml` 或术语表，再执行一次同一条 `dt` 命令。只有受影响的部分会重新处理。
- 工作区默认是 `~/doctrans-data`，用环境变量 `DOCTRANS_HOME` 可以改。
- 每本书的共用术语表放 `glossary/common/`，新书自动带上。

下面第 1–6 步是分步的做法，用于精细控制：先核对配置、手写术语、只跑一章等。

以下命令在数据工作区（`~/doctrans-data`）里执行。

### 第 1 步：放文件，起短名（可选）

把 PDF 放进 `inbox/`。用分步命令时，文件名长或带空格，可以建一个短名链接，短名会成为配置名和输出目录名（`dt` 直接用原文件名，不需要这一步）：

```bash
ln -s "很长的原始文件名.pdf" inbox/mybook.pdf
```

### 第 2 步：体检，生成配置草稿

```bash
doctrans inspect inbox/mybook.pdf
```

它会判断语言、页码范围（跳过原目录和索引）、章节词、标题定级方式，写出 `configs/mybook.toml`。**打开配置逐项核对**，重点是 `pages`：

- 原目录页、索引页要去掉（译本会自动生成中文目录）。
- 确认范围覆盖正文；这份文件的配置已存在时，`inspect` 不会覆盖它，需手动更新旧的 `pages`。
- 同名配置指向的是别的文件时，另起名字：同一本书的另一种格式（如 `书名.pdf` 和 `书名.epub`）叫「书名 (epub)」，同格式的不同文件叫「书名 (2)」；输出目录跟着配置名走，成品不会互相覆盖。`dt` 给后一种格式生成配置时，会把前一种格式的术语表目录也加进 `glossaries`（EPUB 和 Word 没法从书后索引生成术语表）。只写书名、不写扩展名而几种格式都匹配时，`dt` 会请你加上扩展名。
- 广告页、空白页去掉。
- 填上 `domain`（书的主题，一句英文，帮助模型选术语）。
- 需要时加上 `[mineru] bin = "..."`（见 3.2）。
- 界面名称怎么处理：`ui_labels`（见第 5 节）。操作手册类文档建议用 `both`。

### 第 3 步：术语表（可选，强烈建议）

有书后索引时，从索引自动生成：

```bash
doctrans glossary configs/mybook.toml 464-476 -o glossary/mybook/index.csv
```

核心术语可以手写一份 `glossary/mybook/manual.csv`（列 `source,target,tgt_lng`，UTF-8 带 BOM）。文件名排序在前的优先。同一领域的书可以共用术语表：在配置的 `glossaries` 里多列一个路径，列在前面的优先，例如把软件官方中文界面的叫法放在 `glossary/<领域>-core/`，列在本书索引术语表之前。

术语匹配时首字母不分大小写（索引词条首字母大写，正文里多为小写），其余部分区分大小写。

**人名、地名自动统一**：分批翻译时，模型每批各译各的，同一个人会出现几种译名（「宾利 / 彬格莱」）。所以开始翻译前，doctrans 先从原文里找出反复出现的专名，一次性请模型译好，写进输出目录的 `names.csv`；之后每批翻译都带上这一批里出现的专名，和术语表一样必须遵守。

- `names.csv` 和术语表同格式，可以手改。下次运行照用这份，不再问模型；删掉它会重新生成。
- 只对还没翻译的段落生效：专名表不计入缓存判断，已有译文不会因此重译。想让已翻过的书也统一，改好 `names.csv` 后删掉 `translate_cache.jsonl` 重跑。
- 术语表里已有的词以术语表为准。德语等名词一律大写的语言靠大小写认不出专名，不做这一步。
- 质检报告的「专名译法偏差」列出译文里没按 `names.csv` 译的名字。

**术语自动统一（英文书）**：没有术语表时，同一个词组也会前后译法不一。所以翻译前，doctrans 从原文里找出反复出现的专业词组（至少 8 段里出现、两三个词的），请模型筛选、定好译法，写进输出目录的 `keyterms.csv`，之后每批翻译都带上命中的词。

- 每个词组换一个例句问两遍，两遍的译法对不上就不采用：定错的译法会用到全书，宁可少定。开始翻译后可以打开看一眼，有错就停下来改，再接着跑。
- 和 `names.csv` 一样可以手改，下次照用；只对还没翻译的段落生效。不想用，就放一个只有表头 `source,target` 的 `keyterms.csv`。
- 术语表、专名表里已有的词以它们为准。已经译了一半以上的书不再生成，免得和已有译文对不上。
- 只做英文书。德语的术语多是一个长复合词，和普通词分不开，容易定错。

**译完后统一术语**：质检报告的「疑似一词多译」列出可能混用的译法。要统一，运行：

```bash
doctrans terms configs/mybook.toml
```

它请模型逐条核对这些词是不是同一个意思（只核对，不翻译，通常不到一分钟），结果写进输出目录的 `terms.csv`（列 `source,target,variants`，几种混用译法用 `|` 隔开），并在 `qa/terms.md` 里列出每处改动。这时成品还没有变。看过以后，不想改的行删掉，想换一种译法就改 `target`，再重新排版：

```bash
doctrans render configs/mybook.toml
```

- 只改原文里确实有这个词组的段落，代码、公式、网址不动。翻译缓存也不动，删掉 `terms.csv` 再排版就恢复原样。
- 默认统一成用得最多的译法；术语表或 `keyterms.csv` 里有的词，以表里的为准。
- 单个的词多半一词多义，只在 `qa/terms.md` 里列出来参考，不会自动改；确实该统一的，自己在 `terms.csv` 里加一行。

**引号**：对话和引文统一用 “…”（嵌套 ‘…’），界面名称、菜单路径用 「…」。模型把整句对话写成「…」、或在中文里用直引号 "…" 的，输出时自动改正，不用重译。

### 第 4 步：先试一章（可选）

每次 `doctrans run` 在解析、切段之后、调用模型之前，会先做一次**结构体检**（几秒钟），结果写到 `qa/preflight.md`：

| 检查 | 级别 | 说明 |
|---|---|---|
| 图注格式没认出来 | stop | 正文里的图注一半以上在 PDF 里定位不到：截图换回原图会全部失效。核对 `figure_word` |
| 没有可翻译的内容 | 总是停下 | 切段结果里没有文字（多半是 `pages` 只选中了封面）。`preflight = "warn"` 和 `--offline` 时也停 |
| 选中的页太少 | stop | PDF 选中的页不到全书的 20%（`[qa] min_pages`），多半是页码范围算错了。EPUB、Word 整本翻译，不查 |
| 标题缺失 | 缺超过一成为 stop，否则 warn | 和 PDF 书签里带编号的小节逐个对照 |
| 章标题对不上 | warn | 书签里的章（至少 3 章时）有的没有成为一级标题，成品目录会缺这些章。换一种 `headings` 再重排 |
| 没认出章 | warn | PDF 没有能用的书签，选中 60 页以上，一级标题却不到 2 个。常见于扫描件，换一种 `headings` 试试 |
| 截图可能保留为表格 | warn | 表格后紧跟图注，但找不到该图注 |
| 标题截断段落 | warn | 标题后紧跟小写开头的段落，多半是页眉被当成了标题 |
| 代码块里像是正文 | warn | 这些块不送模型，会保留原文 |
| 重复的单行 | warn | 没去掉的页眉页脚、水印类版式文字 |

有 stop 级问题时 `run` 直接停下、不调模型（省下几个小时的无效翻译），日志会指向报告。确认无妨时，在配置里设 `[qa] preflight = "warn"` 后重跑。

体检能抓住大部分结构问题，所以试跑一章不再是必须的。第一次处理某个出版社的书时仍建议试一章：把配置里的 `pages` 临时改成一章的范围，并在 `[qa]` 里写 `min_pages = 0`（不然会因为「选中的页太少」停下），运行：

```bash
doctrans run configs/mybook.toml
```

看 `work/mybook/zh.pdf` 和 `qa/report.md`。重点看：目录是否在正文前、各章标题是否与原书对应且没有缩进或重复、正文页眉是否误显示“目录”、列表和代码块是否正常、术语是否符合预期。满意后把 `pages` 改回全书。

### 第 5 步：跑全书

长任务放后台，关掉终端也不会断：

```bash
setsid nohup doctrans run configs/mybook.toml > work/mybook/batch.log 2>&1 < /dev/null &
```

看进度：

```bash
tail -3 work/mybook/batch.log
```

批量跑多份：`doctrans run configs/*.toml`，逐份排队，一份失败不影响其它。

**中断了怎么办**：重新执行同一条命令。解析结果、图片、每一段译文都有缓存，会从断点续上。

**速度参考**（RTX 4080 16 GB，27B 模型）：解析每百页约 5–6 分钟；翻译每千段约 30–35 分钟；排版 1–3 分钟。一本 1000 页的书约 6–7 小时。

**跑的时候电脑不能睡眠**，Ollama 要一直开着。

### 第 6 步：看质检报告

`work/mybook/qa/report.md` 有以下几部分（没有问题的部分不出现）：

| 部分 | 含义 | 怎么处理 |
|---|---|---|
| 残留标记 | 成品里露出了 `####`、`<table>`、`**` 等排版符号，列出页码 | 翻到那几页看。表格单元格里的项目符号、代码里的 `#` 注释属于正常 |
| 疑似漏译 | 英文字母多、中文很少的段落 | 多数是路径、命令、界面名称，属于正常；整段英文正文才是真漏译 |
| 代码块里的正文 | 大半是英文句子的代码块，没有送去翻译 | 多是 MinerU 把提示框或截图文字识别成了代码；整段正文的请反馈 |
| 未译界面名称 | `ui_labels` 为 `translate`/`both` 时，加粗但仍是纯外文的界面名称及次数 | 次数多的可加进术语表；产品名请在术语表里写成原文 = 原文 |
| 术语偏差 | 术语表里的词，译文没按要求翻 | 偏差大时检查术语表是否合适，改好后重跑：命中这些词的段落会自动重译 |
| 抽样页 | 均匀抽 8 页的截图 | 目视检查版式 |

质检主要检查提取出的文字，不会翻译截图、图表或插图中的像素文字；这类图片可能保留英文，应结合 PDF 目视检查。若译文混入模型的规则说明或自我修正，程序会识别常见特征并重试；重试仍失败时会保留原文并在日志中提示。

### 译文准确性检查

`qa/report.md` 查的是没译的段落、术语和排版残留；`qa/accuracy.md` 查的是**读起来通顺、但意思错了**的地方，逐段列出原文、译文和理由。发现问题不会停下，成品照出。

用 `[qa] accuracy` 选做到哪一步：

| 值 | 做什么 | 代价 |
|---|---|---|
| `"rules"`（默认） | 用规则查全书：数字、单位、编号代码、否定词、漏句、写到一半断掉的译文 | 几秒，不用模型；`dt render` 时也查 |
| `"review"` | 再让模型复核可疑段，和带否定、限制、警告的段落（英文书约占一成，德文书两成多）。只挑错，不改译文 | 估计多花翻译时间的一到三成 |
| `"fix"` | 模型也确认有错的段落、和明显断掉的译文，带着原因重译一次（只有规则标出的不动，多半是误报）。新译文重新通过规则和模型两道检查才替换，否则保留旧译文。每处改动的新旧译文都列在报告末尾 | 再多几分钟 |

- **没报出来不等于没有错。** 只丢一个「不」字，规则只能查出约四成；其它段落的主语弄错、因果弄反，要靠 `"review"`，而它也只看可疑的和关键的段落。合同、安全、剂量这类内容请对照原文。
- 报出来的也不都是错，规则标出的大约一半是真错误。
- `"fix"` 换上的译文请翻一遍报告末尾：试跑 14 处里 9 处改对，4 处改前改后意思一样，1 处把原书的生造词译成了另一个生造词。
- 复核默认用翻译的同一个模型。想换一个，写 `review_model = "模型名"`（模型服务里要已经下载）。
- 复核结果存在 `review_cache.jsonl`，重跑不重复查。`"fix"` 换上的译文写进 `translate_cache.jsonl`，旧的那一行还在，删掉新行就恢复。
- 模型回复读不出来的段落列为「没查成」，不算通过。

### 只改版式，不重新翻译

改了字体、样式或代码后，只重排版（1–3 分钟，不调用模型）：

```bash
doctrans render configs/mybook.toml
```

### 重新翻译某几段

译文按"原文段落的哈希"缓存在 `translate_cache.jsonl`，一行一段。想让某段重新翻译：用译文里的几个字找到那一行（`grep -n "译文片段" translate_cache.jsonl`），删掉它，再 `doctrans run`。想整本重新翻译（比如换了模型）：把这个文件改名备份，再运行。

**改了术语表**不用手工删缓存：每行缓存记着这段翻译时命中的术语（字段 `g`）。改了某个词的译法、或新加的词在某段里出现，重跑 `doctrans run` 时只重译这些段落。旧版本写的缓存行没有这个字段，不受影响；想让它们也按新术语表重译，按上面的办法删行。

## 5. 配置文件字段

```toml
input = "../inbox/mybook.pdf"
output = "../work/mybook"
pages = "1,3-4,14-462"        # 逗号分隔多个范围
source_lang = "English"        # 写进提示词
domain = "ERP software"        # 书的主题
ui_labels = "auto"             # 界面名称（按钮、选项卡、字段名），见下
glossaries = ["../glossary/mybook/*.csv"]

[structure]
chapter_words = ["Chapter", "Appendix"]   # 章标题的词；章名直接以编号开头时写 []
figure_word = "Figure"                    # 原文图注词
headings = "numbers"                      # numbers、bookmarks、contents、fonts 或 markdown（EPUB / Word），见下

[llm]
url = "http://localhost:11434/v1/chat/completions"
model = "qwen4"
batch = 8          # 每次请求的段数
parallel = 4       # 并发请求数（Ollama 同时只处理 OLLAMA_NUM_PARALLEL 个，其余排队；排队时间也算进超时）
# allow_remote = false  # 默认只允许本机或私网地址，公网地址会被拒绝；确需公网服务时才设 true
# api_key_env = "DOCTRANS_API_KEY"  # 服务要 API key 时（如前面挡了一层带认证的反向代理）：写环境变量名，key 放在该变量里

[mineru]
bin = "/home/你/.local/bin/mineru"

[render]
bilingual = true   # 是否另出对照版
# page_size = [432, 648]  # 开本（pt）。默认 PDF 取原书开本，Word 取文档页面，EPUB 为 6×9 英寸

[qa]
preflight = "stop" # 翻译前结构体检有严重问题时：stop 停下不调模型；warn 只记录
min_pages = 0.2    # PDF 选中的页不到全书的这个比例时算严重问题；0 不检查
accuracy = "rules" # 译文准确性检查：rules 只用规则；review 加模型复核；fix 再自动重译有错的段落
review_model = ""  # 复核用的模型，空着就用翻译的模型
```

**全机默认配置 `doctrans.toml`**：模型名、模型服务地址、并发、字体这些和机器有关的设置，每本书都一样，不用每本写一遍。写在工作区根目录的 `doctrans.toml`（默认 `~/doctrans-data/doctrans.toml`，Windows 上是 `C:\Users\你\doctrans-data\doctrans.toml`；设了 `DOCTRANS_HOME` 就在那个目录下），`dt setup` 第一次执行时会生成一份：

```toml
[llm]
url = "http://localhost:11434/v1/chat/completions"
model = "qwen4"
# parallel = 1
```

- 只能写 `[llm]`（`url`、`model`、`batch`、`parallel`、`allow_remote`、`api_key_env`）、`[render]`（`bilingual`、`font_regular`、`font_bold`）、`[mineru]`（`bin`）、`[qa]`（`preflight`、`min_pages`、`accuracy`、`review_model`）。写了页码、语言这类每本书的设置，或者字段名拼错，会停下并指出来，不会悄悄不生效。
- 优先级从高到低：环境变量（`DOCTRANS_LLM_URL`、`DOCTRANS_MINERU_BIN`）、这本书的配置、`doctrans.toml`、程序默认值。书的配置里写了哪个字段，只覆盖那一个。
- 自动生成的新书配置不再写 `model`，跟着 `doctrans.toml` 走。0.9.0 及以前生成的配置里写着 `model = "qwen3.8:27b"`，会继续用它；`dt setup` 会把这些书列出来，要跟默认走就删掉那一行。
- Ollama 里不带标签的名字就是 `:latest`：写 `qwen4` 和 `qwen4:latest` 一样。

`ui_labels` 怎么选：

| 取值 | 效果 | 适合 |
|---|---|---|
| `auto` | 由模型决定，外文界面名称多数保留原文 | 只读不操作的书 |
| `translate` | 译成中文：「常规设置」 | 使用中文界面 |
| `both` | 中文后括号带原文：「常规设置 (General Settings)」 | 操作手册；中英文界面都要能对上 |

模型给的译名不一定和软件中文界面的实际叫法一致，所以操作类文档推荐 `both`。改了这个选项后重跑 `doctrans run`：只会重新翻译那些还留着纯外文界面名称的段落，其余段落继续用缓存。

**全书统一**：选 `both` 或 `translate` 时，翻译后还留着纯外文的加粗界面名称和菜单路径，会统一补上译法：先用这本书里已经出现过的，没有的一次性请模型译，存成输出目录的 `labels.csv`（列 `source,target`）。译得不对就改这个文件再重跑 `dt run`，不用重译段落；想保留原文，把 `target` 写成和 `source` 一样。字段名、消息名（如 `ProductDetails`）不译。

`headings` 怎么选（`inspect` 会自动判断，一般不用改）：

- `bookmarks`：PDF 有能用的书签时自动选它，不管章叫什么、怎么编号（「Chapter 3」「3 …」「III.」「Erstes Kapitel」「第3章」都一样）。能用是指除目录、索引、封面外至少 3 条不同的标题，且多数不是「Page 12」或文件名。层级以书签为准，再逐条用编号补：书签不带编号、正文带的，去掉编号再比；书签没收录的「3.1」式标题按编号定级。「Part I」这类部分下面的章和部分同级，另起一页、进页眉。书签里的章一多半在正文里找不到、而正文的章自己连续编号时，改按编号定级，日志里会说明。PDF 没有书签时不能用这个模式。
- `numbers`：没有能用的书签，标题带编号（3.1、3.1.1）。按编号定标题层级。
- `contents`：PDF 没有书签，但有印刷的目录页（每行是编号、标题、页码，如「4.1 Licensing … 12」）。按印刷目录定层级：「4」是章，「4.1」是节，不带编号的条目算章；目录里没列的标题排成最低一级。原目录页的条目会从正文里去掉（成品有生成的中文目录）。找不到印刷目录时退回按编号定级，日志里会说明。`inspect` 在没有书签、前 15 页里有「Contents / Inhalt …」目录页时自动选它。
- `fonts`：书签、编号、印刷目录都没有。按字号定层级：全书字数最多的字号是正文，比正文大一成以上的短行是标题，字号从大到小依次是章、节、小节（最多三级）。各页重复的页眉页脚、只出现一次的字号（封面书名、大号引文）、日期、纯数字的行不算；第一页几乎没有正文时当作封面跳过；「Chapter 1」这类标签和同一页紧跟的章名合成一个章标题。得出的层级只用来给 MinerU 认出的标题定级，不会把正文改成标题。认不出标题字号（全书字号一样）时退回按编号定级，日志里会说明。`inspect` 在没有书签、没有印刷目录、大字号的标题大多不带编号时自动选它。扫描件没有字号信息，用不了这个模式。

不管哪种模式，PDF 每页同一位置重复出现的文字（幻灯片导出的 PDF 侧边的章节导航栏、每页顶上的书名等）都会去掉，不进译文。判断靠位置：同一段文字落在同一位置的页数达到所选页数的四成（至少 5 页）。和这些文字同名的真标题（例如章名页上的大字章名）会保留。
- `markdown`：EPUB 和 Word 用，信文档里原有的标题层级（见 4.1、4.2）。

## 6. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `连不上模型服务` | Ollama 没启动 | 启动 Ollama 后重跑，已翻译的段落都在缓存里 |
| `模型服务返回 404` | 配置里的模型名没下载 | `ollama list` 核对名字，或 `ollama pull` |
| `MinerU 未锁定为本地模式` | 设置被改动 | 按提示执行两条命令。不要绕过这项检查 |
| `Local parse-server is not ready` | MinerU 服务刚启动 | doctrans 会自动等待重试；手动用 MinerU 时等十几秒 |
| 日志里 `解析超过 MinerU 的 1 小时上限` | MinerU 单个任务最多跑 1 小时。64 页还没解析完，多半是显存被别的程序占着，识别模型跑得很慢 | 自动再试一次。还不行就关掉占显存的程序，执行 `mineru server stop` 后重跑，解析好的页不会丢 |
| 日志里 `MinerU 读不了原 PDF…改用 PyMuPDF 重存的副本解析` | 原 PDF 的文件结构不规范（如字典里有重复的键），MinerU 拒绝读 | 正常，自动处理：解析的是重存的副本（输出目录里的 `source_repaired.pdf`，图片导出完自动删掉），页码不变，原文件不动。副本也解析不了时才报错 |
| 日志里 `解析失败…重试`、`格式不符…重试` | 模型偶发输出格式错误 | 正常，自动重试。出现 `翻译失败` 才需要看 |
| 正文混入模型规则说明、自我修正或异常长内容 | 模型把分析写进了译文 | doctrans 会重试且不会缓存这类输出；若日志提示翻译失败，检查该段和模型后重跑 |
| 日志里 `逐段回退` | 一批连续三次失败，改成一段一段翻 | 正常，只是那一批慢一些 |
| 翻译异常慢（一批几分钟） | 模型可能在思考，或显存被别的程序占用 | API 的关闭思考选项并非所有模型都遵守；查看 `run.log`，并检查是否有别的程序占用显卡 |
| 粗体不显示 | 字体缺粗体文件 | 配置 `[render] font_bold` |
| 中文术语表在 Excel 里乱码 | CSV 没带 BOM | 另存为"UTF-8 带 BOM" |
| 标题层级乱 | `headings` 模式不对，或书签不全 | 先看 `qa/preflight.md` 有没有「章标题对不上」；换模式；看 `inspect` 输出的书签条数 |
| 一大片正文变成等宽字体 | 代码围栏没闭合 | 质检报告"残留标记"会报出页码；把那一页的情况反馈给维护者 |
| 工作目录里冒出 `blobs/` 文件夹 | MinerU 服务把解析过的文件副本存在"启动它时的当前目录" | doctrans 会从 `~/.mineru` 启动服务，副本集中在 `~/.mineru/blobs`。手动启动服务时先 `cd ~/.mineru`。散落的 `blobs/` 可以删除 |
| 进程被误杀 | 用了 `pkill -f doctrans` | 它会把当前终端一起杀掉。用 `pgrep -f "doctrans run"` 找到进程号再 `kill` |

## 7. 升级

原则：**一次只升级一个组件，升级前记下版本，升级后做同一套验证，不对就回退。** 所有升级都需要联网。

### 7.1 记下当前版本

```bash
$MINERU_BIN/mineru version; ollama --version; uv pip list --python $DOCTRANS/.venv/bin/python | grep -iE "pymupdf|weasyprint|markdown"
```

### 7.2 升级后的统一验证

```bash
cd $DOCTRANS && .venv/bin/pytest -q
```

```bash
doctrans doctor configs/某文档.toml
```

再拿一份已经跑完的文档做回归：只重排版，对比质检报告里的页数、书签数、漏译数、残留标记数是否和升级前一致。

```bash
doctrans render configs/某文档.toml
```

升级 MinerU 或换翻译模型后，还要试跑一章新内容（第 4 步），因为 `render` 只验证排版，不验证解析和翻译。

### 7.3 升级 doctrans 本身

```bash
cd $DOCTRANS && git pull && uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt && uv pip install --python .venv/bin/python --no-deps -e .
```

回退：`git log --oneline` 找到之前的提交，`git checkout <提交号>`。

### 7.4 升级 MinerU

先记下当前版本，回退时用：

```bash
$MINERU_BIN/mineru version
```

停服务，并安装或升级到已验证版本（用 `uv tool` 安装的）：

```bash
$MINERU_BIN/mineru server stop
```

```bash
cd $DOCTRANS && uv tool install --force --python 3.12 -c requirements-mineru.txt mineru==4.5.6
```

```bash
cd $DOCTRANS && uv pip sync --python "$(uv tool dir)/mineru/bin/python" --require-hashes --reinstall requirements-mineru.txt
```

第一条按仓库里的锁定清单 `requirements-mineru.txt` 定好 MinerU 每个依赖的版本；`uv tool` 不校验其中的哈希，所以第二条按哈希重装一遍，对不上就报错，并删掉清单里没有的包（如 4.4 带进来的 gradio 和有漏洞的 `orjson`）。原生 Windows 上第二条的路径换成 `"$(uv tool dir)\mineru\Scripts\python.exe"`。按[依赖清单与升级流程](dependencies.md)验证新版本后，将命令中的 `4.5.6` 换成已验证版本（锁定清单随之重新生成）。不要用 `uv tool upgrade mineru`：安装时指定了版本号，工具就固定在该版本；升级请明确安装经过验证的版本。

装在普通虚拟环境里的，把第二条换成 `uv pip install --python 虚拟环境/bin/python -U mineru==4.5.6`，并按上面的说明替换成已验证版本。

升级后必须重新确认三件事（新版本可能改默认值或需要新模型）：

```bash
$MINERU_BIN/mineru server start && $MINERU_BIN/mineru config get parse_server.local.mode && $MINERU_BIN/mineru telemetry status
```

```bash
$MINERU_BIN/mineru-kit models verify
```

`verify` 报缺模型时重新下载：`mineru-kit models download --tier standard`。

注意事项：

- MinerU 的命令行在大版本之间变化很大（本流程基于 4.x）。跨大版本升级前先看发布说明；doctrans 用到的命令只有 `server start/status`、`config get`、`telemetry status`、`parse --pages --tier --wait -o`（EPUB 和 Word 不带 `--pages`，`--tier flash`）、`read`。另外，导出图片时直接用 MinerU 内部的读取服务（见 `docs/dependencies.md`），接口变了会自动改用 `read`，只是变慢。
- 新版本的解析结果会和旧的略有不同。已有文档的 `source_*.md` 是缓存，不会自动重新解析；MinerU 自己的文档库也留着旧结果，光删 `source_*.md` 重跑，拿回来的还是旧版本的解析。想用新版本重新解析一本 PDF：删掉它输出目录里的 `source_*.md`、`images/` 和 `formulas.json`，执行一次 `mineru parse 原书.pdf --pages 页码范围 --tier standard --force --wait 86400 -o 输出目录/source_页码范围.md`（页码范围和书的配置里一致），再照常跑 `dt`。`images/` 要一起删：图片按「页号＋块号」命名，块号变了，留着旧图会配错。译文缓存按段落内容匹配，没变的段落不会重新翻译。
- 回退：`uv tool install --force --python 3.12 mineru==旧版本号`。4.5.0 会升级文档库 `~/.mineru/doclib.db` 的结构，实测 4.4.6 仍能读升级后的库。
- 小版本升级（如 4.1 → 4.2）实测：隐私设置保留、模型不用重新下载、解析结构不变，整个过程几分钟。
- 4.5.0 → 4.5.6 实测：隐私设置和模型都不变。EPUB、文字版和扫描 PDF 的正文解析结果相同，扫描公式偶有一两处写法不同，同一版本重跑也会这样；Word、PDF 表格里的 `*`、`_` 多了转义，排版后和原文一致；盖章表格不再丢字。旧文档库照常可用，导出的图片逐字节相同。一定先停掉旧服务再升级：4.5.6 连到旧版本的解析端会报 `Expected docvortex.middle schema version 2.1`，执行 `mineru server stop` 后重跑即可。
- 4.4 → 4.5.0 实测：隐私设置保留；小模型换了一套，要重新下载约 410 MB（`mineru-kit models download --tier standard`），4.4 的那套（`~/.mineru/models/MinerU-4_models_onnx`，约 820 MB）不会自动删除，确定不回退后可以自己删。Word、EPUB 的解析结果逐字节相同；PDF 换了版面模型，标题级别、段落分合、截图和表格的划分都会有变化。已解析过的书（有 `source_*.md`）照常续跑，导出的图片逐字节相同。

### 7.5 升级 Ollama 和翻译模型

- Ollama 程序：用它自己的更新功能或重新安装。模型文件不受影响。模型服务在局域网另一台机器上时，在那台机器上升级；doctrans 这边不用改。已验证版本见[依赖清单](dependencies.md)第 2 节。
- **Apple 芯片上的 Ollama 会把对话存到磁盘**（MLX 运行时的「对话分页」：没用的对话最多留 24 小时，最多占磁盘 10%），存下来的就是送去翻译的书稿原文。不想留副本，在启动 Ollama 前设 `OLLAMA_KV_CACHE_DISK_SIZE=0` 关掉（macOS 上用 `launchctl setenv OLLAMA_KV_CACHE_DISK_SIZE 0`，再重启 Ollama）。说明见 Ollama FAQ 的「How do I control the MLX conversation cache?」。
- 模型：`ollama pull 模型名` 会更新到该名字下的最新版本。
- **换模型或模型更新后，新旧译文的风格和术语可能不一致。** 同一本书不要中途换模型；要换就把 `translate_cache.jsonl` 改名备份后整本重跑。
- 换一个不同的模型：先 `ollama pull`，再改 `doctrans.toml` 的 `[llm] model`（只想给一本书换，就写在这本书的配置里），试跑一章对比质量。

### 7.6 升级 Python 依赖（PyMuPDF、WeasyPrint、Markdown）

```bash
uv pip install --python $DOCTRANS/.venv/bin/python -U pymupdf weasyprint markdown
```

排版依赖升级后版式可能有细微变化（分页、行距），用 7.2 的回归对比页数。回退：安装时指定旧版本号，如 `weasyprint==70.0`。

## 8. 完全离线使用和迁移到另一台机器

装好之后日常使用不需要网络。要把整套环境搬到一台**不能联网**的机器，需要在能联网的机器上准备好这些东西带过去：

| 内容 | 位置 | 大小参考 |
|---|---|---|
| MinerU 模型 | `~/.mineru/models/` 整个目录 | 约 2 GB |
| MinerU 配置 | `~/.mineru/config.yaml` | 很小 |
| Ollama 模型 | Ollama 的模型目录（环境变量 `OLLAMA_MODELS`，默认 `~/.ollama/models`） | 27B 模型约 18 GB |
| Ollama 安装包 | 官网下载 | — |
| doctrans 代码 | `~/doctrans`（不含 `.venv`） | 很小 |
| Python 包 | 见下 | 约 1 GB |
| 中文字体 | 常规体 + 粗体各一个文件 | — |
| 数据工作区 | `~/doctrans-data` | 视文档而定 |

Python 包：虚拟环境不能直接拷贝（里面写死了路径）。在联网机器上把安装包下载到一个目录，带到离线机器上安装。两台机器的操作系统和 Python 版本要一致。

```bash
pip download -d wheels/ mineru pymupdf weasyprint markdown pytest
```

```bash
uv pip install --python .venv/bin/python --no-index --find-links wheels/ -e ".[test]"
```

模型目录拷到相同位置后，用 `mineru-kit models verify` 确认完整，再跑 `doctrans doctor`。

> 说明：上面"离线迁移 Python 包"这两条是 pip / uv 的标准用法，编写本手册时没有在离线机器上完整演练过。第一次做时请预留排查时间。其余命令都在实际环境中执行过。

## 9. 备份什么

| 必须备份 | 原因 |
|---|---|
| `configs/`、`glossary/` | 手工核对过的配置和术语 |
| `work/*/translate_cache.jsonl` | 几小时的翻译成果 |
| 成品 `zh.pdf`、`bi.pdf`、`zh.md` | 最终交付物 |

`source_*.md`、`images/` 可以重新生成（解析需要半小时级别的时间），空间够就一起备份。模型和软件可以重新下载，不必备份，除非要离线迁移。

## 10. 数据安全

- 仓库 `.gitignore` 是白名单：默认忽略一切，只放行代码和文档。
- 提交前检查（`.githooks/pre-commit`）拒绝 PDF、Office 文件、图片、缓存、大文件，以及 `examples/` 以外的配置和术语表。新克隆的仓库要执行一次 `git config core.hooksPath .githooks` 才生效。
- `.git/info/denylist`（不入库）：每行一个敏感词（书名、作者、客户名），提交内容命中就拒绝。匹配不区分大小写，短词会误伤代码，尽量写全名或词组。
- 只翻译你有权使用的文档。带他人水印的副本、来源不明的版权书不要处理。

### 本机留下的副本和清理（dt purge）

处理一本书会在本机留下几份内容副本：

| 位置 | 内容 | 谁会清理 |
|---|---|---|
| `work/<书>/` 的 `source_*.md`、`images/`、`translate_cache.jsonl`、`zh.md`、`*.html` | 原文解析结果、图片、全部译文 | 不会自动清理（续跑和 `dt render` 要用） |
| `work/<书>/zh.pdf`、`bi.pdf`、`qa/` | 成品和质检报告（含摘录） | 不会自动清理 |
| `~/.mineru/blobs/` | MinerU 本地服务为每个解析过的文件存的副本 | MinerU 不清理，会一直累积 |
| `~/.mineru/doclib/temp/read-assets/` | 导出图片时留下的图片副本（1.0.0 起 doctrans 不再往里留） | 同上 |

保留策略（建议）：

- 一本书交付、确认不再改之后：`dt purge "书名.pdf"`，删掉中间文件，只留成品 PDF 和质检报告。之后不能再只重排版。
- 整本书都不要了：`dt purge "书名.pdf" --all`，连输出目录、配置和自动生成的术语表一起删。
- 上面两处 MinerU 的副本每处理完一批书清一次：先 `mineru server stop`，再 `dt purge --mineru`。它只是 MinerU 的副本，删掉不影响 doctrans 的缓存和成品；需要重新解析时 MinerU 会重新读原文。
- 原文 PDF（`inbox/`）和共用术语表 `glossary/common/` 从不删除。

每次删除前都会列出要删的文件和总大小，输入 `yes` 才删；后台任务或 MinerU 服务正在运行时拒绝清理。脚本里用 `--yes` 跳过确认。

### 自动检查（CI）

每次推送到 GitHub，`.github/workflows/ci.yml` 会自动跑两项，结果在仓库的 Actions 页看：

| 检查 | 内容 |
|---|---|
| 防泄露 | `.githooks/check-tree` 扫描所有已入库文件：文档、图片、缓存、大文件、`examples/` 以外的配置和术语表一律拒绝 |
| 测试 | Python 3.11 / 3.12 / 3.13 下跑全部测试，包括用合成 PDF 和模拟模型走完整流程，并对成品做"残留标记"质检 |

另外每周一自动跑一次，依赖出了新版本导致的问题能及早发现。

CI 里**不会也不能**跑真实文档：那需要把文档传到 GitHub 的机器上，而且那里没有显卡。真实文档的质检报告只在本机生成。

可选：把敏感词表放进仓库 Secret（名字 `DENYLIST`，每行一个词），CI 会多做一遍敏感词扫描，日志只显示命中的文件和行号。注意这等于把这些词（书名、作者名等）交给 GitHub 保管，是否这样做由你决定；不设置时这一步自动跳过。

本机手动跑同样的全库检查：

```bash
cd $DOCTRANS && .githooks/check-tree
```

## 11. 已知局限

维护约定：这里只列**当前确实存在**的局限。某条被修复后，先用一份受影响的文档验证，再从这里删掉，并在提交说明里写明。升级 MinerU 后也顺带复查与解析有关的几条。

- **截图里的文字不翻译**，保持原文。
- **页码和原书不对应**；正文里"参见第 N 页"指的是原书页码。
- **表格**：跨页的表格会被拆成两张；截图偶尔被识别成表格（工具会按图注换回原图）。重要的数据表格请对照原文核对。
- **代码块不翻译**，代码里的注释保持原文。
- **标题识别**依赖编号、书签或印刷的目录页（见 `headings`）。三样都没有的 PDF，只能认出带编号的标题，其余需要人工调整。
- **扫描件**会走 OCR，速度慢，识别质量因扫描而异，先抽查。有的扫描件自带一层（多半认错了的）OCR 文字层，`inspect` 看文字层里像词的片段太少时会提示「文字层像是乱码」，这时同样按扫描件对待。原文件结构不规范（老扫描件常见）时会自动修复后再解析，见「常见问题」。
- **公式**：PDF 里的行间公式（单独成行的）换成从原书页面截的图，原样显示，不翻译；行内公式（夹在句子里的，如 F<sub>x</sub>、v<sub>θ</sub>）排成上下标文字，分式写成 a/b。行间公式和 MinerU 的块对不上时保留 LaTeX 原文，日志里会说明。查过的块号记在输出目录的 `formulas.json`，删掉它会重新查。
- 处理 PDF、EPUB 和 Word（.docx）；EPUB 另出一份中文 EPUB，Word 只输出 PDF 和 Markdown。PowerPoint / Excel 应直接改原文件里的文字，本工具不处理。

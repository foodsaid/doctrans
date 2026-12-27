# doctrans

[English](README.md) | **中文**

**把整本外文书，在自己电脑上翻成一本能从头读到尾的中文书。**

PDF、EPUB、Word 进，排好版的中文 PDF 出：带中文目录、多级书签和原书图片，另有逐段对照版和干净的 Markdown。

![原文和成品对照](docs/images/compare.png)

<sub>样例：KiCad《Getting Started in KiCad》（GPL v3+ / CC-BY 3.0+），本机模型翻译，未手工修改。**[下载完整样例成品](https://github.com/foodsaid/doctrans/releases/tag/samples)**：中文 PDF、对照版 PDF、中文 EPUB。</sub>

- **文件不外传**：解析和排版在本机，翻译用本机或局域网里的模型；公网地址默认拒绝。
- **为长书设计**：人名、术语、菜单名全书统一，可以手改；中断后接着翻，已译的段落不重来。
- **知道该看哪里**：翻译前先体检结构，完成后给质检报告，指出疑似漏译和格式问题。译得准不准仍需抽查。

目前只输出简体中文，用命令行操作。德语、英语原文测得最多。

## 快速开始

1. **安装**（不需要管理员权限；缺 uv、Pango 时先问再装，大文件下载前也会先问）：

   Windows，在 PowerShell 里：

   ```powershell
   irm https://github.com/foodsaid/doctrans/releases/latest/download/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File install.ps1
   ```

   macOS（先装 [Homebrew](https://brew.sh)）、Linux、WSL2（先装 [uv](https://docs.astral.sh/uv/getting-started/installation/)）：

   ```bash
   curl -fsSLO https://github.com/foodsaid/doctrans/releases/latest/download/install.sh && sh install.sh
   ```

   脚本会安装 Release 里的安装包（按 `SHA256SUMS` 校验，依赖按哈希安装）和已验证版本的 MinerU，最后执行 `dt setup`。
2. **准备模型**：安装 [Ollama](https://ollama.com)，按显卡挑一个模型（见[怎么选模型](#怎么选模型)），例如 `ollama pull qwen4`。模型名在 `doctrans.toml` 里写一次，所有书都用它。
3. **翻译**：把文件放进 `~/doctrans-data/inbox/`，然后执行

   ```bash
   dt trial "书名.pdf"   # 先试译第一章的开头，几分钟看到成品的样子
   dt "书名.pdf"         # 满意了再译整本
   ```

   译整本时，它会自动生成配置和术语表，然后转到后台运行。成品在 `~/doctrans-data/work/书名/zh.pdf`。

`dt setup` 随时可以重复执行：建好工作区和 `doctrans.toml`，把 MinerU 锁成本地模式、关掉遥测，检查字体和模型服务，还差什么就给出要执行的命令。

## 输出

每份文档一个目录：

| 文件 | 内容 |
|---|---|
| `zh.pdf` | 纯中文版：原书开本（Word 取文档页面，EPUB 默认 6×9 英寸，均可配置）、带页码的中文目录、章/节/小节三级书签、原书图片 |
| `bi.pdf` | 逐段对照版（原文灰色在上，中文在下） |
| `zh.epub` | 只在原文是 EPUB 时生成：中文 EPUB，按章分文件、带目录和原书封面，在手机和阅读器上读 |
| `zh.md` | Markdown 译文，可直接放进知识库 |
| `qa/report.md` | 质检：残留排版标记、疑似漏译、术语和专名偏差、页数和书签，以及抽样页截图 |
| `qa/accuracy.md` | 译文准确性：数字、单位、否定、漏句等可疑的段落；可选模型复核和自动重译 |
| `qa/preflight.md` | 翻译前的结构体检：图注没认出、标题缺失、页眉截断段落、正文被当成代码、没去掉的页眉页脚 |

人名、地名每本书先统一译一遍，全书一致（`names.csv`，可以手改）；英文书里反复出现的术语也先定好译法（`keyterms.csv`）；术语表可以从书后索引自动生成。译完发现一词多译，用 `doctrans terms` 统一，不用重译。

## 平台

| 平台 | 状态 | 说明 |
|---|---|---|
| Windows（本机） | 已实机跑通（一键安装；PDF、EPUB、Word） | MinerU 通过 DirectML 用显卡解析。**扫描件、公式和表格多的书推荐用它**：一份 70 页的扫描手册解析约 14 分钟，CPU 上 80 分钟还没跑完 |
| Linux、WSL2 | 日常在用 | WSL2 里 MinerU 只能用 CPU 解析（WSL2 里没有 NVIDIA 显卡的 Vulkan/WebGPU 驱动），有文字层的电子书影响不大。WSL2 里的 Ollama 照常用 CUDA |
| macOS（Apple Silicon） | CI 测试通过；真机跑通全流程；在全新的 CI 运行机上验证从零安装 | 安装脚本没装上 Pango 时先 `brew install pango`。Intel Mac 会跳过 Word 里的 WMF/EMF 图 |

**容器方式（可选，WSL2 / Linux）**：doctrans + MinerU 和 Ollama 跑在没有出口的 Docker 网络里，书稿最多只能到达 Ollama。见[操作手册 3.6 节](docs/manual.md)。

## 怎么选模型

速度主要看模型能不能整个放进显存。放不下时，Ollama 把一部分放到 CPU 上算，显卡大半时间在等。

实测（RTX 4080 16 GB，一本约 12 万词的英文小说，EPUB，2424 段）：

| 模型 | 显存占用 | 生成速度 | 整本翻译 | 译文 |
|---|---|---|---|---|
| 12B（`gemma4:12b`） | 全部放下（10.6 GB） | 约 120 token/秒 | 37 分钟 | 最快，但很多人名留着英文，回复出错较多 |
| 35B-A3B MoE（`qwen4`） | 约 1/3 在显存 | 约 30–50 token/秒 | 69 分钟 ¹ | 最自然，人名基本译出 |
| 27B（`qwen3.8:27b`） | 17.6 GB 中 13.3 GB 在显存 | 约 15 token/秒 | 约 3–3.5 小时 | 稳，适合 24 GB 显卡 |

技术书（同一张卡，一本 641 页的英文技术书，EPUB，要翻 4800 段）：`qwen4` 翻译约 61 分钟，0 次失败。Ollama 开着 MTP 推测解码时生成约 55–78 token/秒。

8 GB 显卡：`qwen3.5:9b`（9B，Q4，占 5.9 GB 显存）能整个放进去。同一份 48 页手册 EPUB（327 段），它用 3 分钟，`qwen4` 用 5 分半；译文接近，术语准确，标点稍差（人名列表用英文逗号）。这组速度是在 16 GB 卡上测的，真正的 8 GB 卡会慢一些。

¹ doctrans 每次请求都带 JSON Schema（`response_format`，[#35](https://github.com/foodsaid/doctrans/issues/35)）约束回复格式，这个模型需要它。

简单说：默认模型是 `qwen4`，16 GB 显卡用它；8 GB 显卡用 9B 级模型；只看速度就用 12B；27B 级的稠密模型适合 24 GB 以上的显卡。详见手册 3.3。

**在 `~/doctrans-data/doctrans.toml` 里写一次，所有书都用**（`dt setup` 会生成它，并列出模型服务上已有的模型）：

```toml
[llm]
url = "http://localhost:11434/v1/chat/completions"
model = "qwen4"
```

某本书要特殊处理时，仍可以在它自己的配置里覆盖。优先级：环境变量（`DOCTRANS_LLM_URL`、`DOCTRANS_MINERU_BIN`）> 书的配置 > `doctrans.toml` > 程序默认值。`doctrans.toml` 只收和机器有关的设置（`[llm]`、`[render]` 字体、`[mineru] bin`、`[qa]`），写了别的或拼错字段名会报错，不会悄悄不生效。程序会关闭思考模式。

## 使用

```bash
dt trial "书名.pdf"   # 先试译第一章的开头（约 20 页），几分钟看到成品的样子
dt "书名.pdf"         # 翻译一本：到 inbox/ 里找（写书名的一部分也行），后台运行
dt "书名.epub"        # EPUB 用法相同（整本翻译，标题层级沿用书里的）
dt "手册.docx"        # Word 也一样（标题层级按 Word 的标题样式）
dt inbox              # 按顺序翻译 inbox/ 里所有没完成的书
dt status             # 看进度和 inbox/ 里每本书的状态
dt stop               # 停止；已翻译的段落有缓存，重新执行同一条命令即续上
dt render ~/doctrans-data/configs/书名.toml   # 改了 zh.md 或样式后只重排版（不调模型）
dt purge "书名.pdf"   # 交付后删掉中间文件（--all 整本删，--mineru 清 MinerU 的副本）
dt setup              # 检查并配置本机
```

`dt` 是 `doctrans` 的简写。工作区默认 `~/doctrans-data`（环境变量 `DOCTRANS_HOME` 可改）：

```
~/doctrans-data/
  doctrans.toml   本机设置：模型名、模型服务地址
  inbox/          原文 PDF、EPUB 和 Word（.docx）
  configs/        每份文档一个 .toml（自动生成，可以改）
  glossary/       术语表 CSV（glossary/common/ 对所有书生效）
  work/           输出和缓存
```

分步做法（精细控制时用）：

```bash
cd ~/doctrans-data
doctrans inspect inbox/*.pdf                       # 1. 体检，生成 configs/<名>.toml 草稿（已有的配置不覆盖）
doctrans glossary configs/xxx.toml 1035-1052 -o glossary/xxx/index.csv   # 2. 可选：从书后索引生成术语表
doctrans run configs/xxx.toml                      # 3. 先把 pages 改成一章试跑，满意后改回全书
doctrans run configs/*.toml                        # 4. 批量：逐份排队，一份失败不影响其它
```

配置字段见 [`examples/example.toml`](examples/example.toml)；术语表格式见 [`examples/glossary_example.csv`](examples/glossary_example.csv)（列 `source,target,tgt_lng`，UTF-8 带 BOM）。

## 模型服务在另一台机器上

翻译模型不必和 doctrans 在同一台机器。常见做法：在笔记本上解析和排版，翻译请求发给局域网里一台带显卡的机器。在 `doctrans.toml` 里改一行：

```toml
[llm]
url = "http://192.168.x.x:11434/v1/chat/completions"   # 换成那台机器的局域网地址
```

doctrans 只把书稿发往本机或私网地址（`192.168.x.x`、`10.x.x.x`、`172.16–31.x.x`、Tailscale 的 `100.64–127.x.x`、IPv6 的 `fd..`）。填了公网地址会拒绝运行，除非在 `[llm]` 里显式写 `allow_remote = true`。解析始终在本机完成。

Ollama 的接口没有认证：只要连得上，谁都能调用显卡、下载或删除模型。按推荐程度：

1. **SSH 隧道**（推荐，不用改 Ollama 设置）：GPU 机上的 Ollama 保持只监听本机，在跑 doctrans 的机器上执行 `ssh -N -L 11434:localhost:11434 用户@GPU机`，地址仍写 `http://localhost:11434/...`。
2. **Tailscale / WireGuard**：Ollama 只监听组网地址（`OLLAMA_HOST=100.x.y.z`），写这个地址。
3. **局域网直连**：`OLLAMA_HOST=0.0.0.0`，防火墙**只允许跑 doctrans 的那台机器的 IP** 访问 11434。书稿以明文在局域网里传输，只应指向你自己控制的机器。

不要用 cloudflared 之类的隧道把 Ollama 暴露到公网。模型服务要 API key 时（例如前面加了带认证的反向代理），在 `[llm]` 里写 `api_key_env = "DOCTRANS_API_KEY"`，再把 key 放进这个环境变量；key 不写进配置、日志和缓存。

## 和原位替换类工具的区别

BabelDOC / PDFMathTranslate 这类工具保留原版式、原位替换文字。doctrans 走另一条路，重新排版：

- **能从头读到尾的书**：重排的正文、真正的目录、书签、对照版。
- **Markdown 是一等输出**，方便检索和进知识库。
- **术语表取自书后索引**，人名地名全书一个译法，每段都强制使用。
- **翻译前结构体检、每次运行后质检**：版式没认对时，在花几小时调模型之前就停下；质检报告指出该看哪里，不用逐页校对上千页。
- **隐私是硬约束**，由测试守护：MinerU 不是本地模式或没关遥测时解析直接拒绝运行；整个代码库只有一个模块允许联网（发往你配置的模型服务）。

只翻译你有权使用的文档：自己的资料、厂商文档、自己买的书。

## 数据不入库

代码仓库只放代码。原文、配置、术语表、缓存、输出都在上面那个仓库之外的工作区里。三道防线：`.gitignore` 白名单；提交前检查（拒绝文档、图片、缓存、大文件）；可选的本地敏感词表。CI 每次推送都再查一遍。

## 实测过的文档

| 类型 | 语言 | 规模 | 标题怎么识别 |
|---|---|---|---|
| 带编号小节的技术书 | 德语 | 约 1000 页 | 编号 |
| 小节无编号、含大量代码的技术书 | 英语 | 约 350 页 | PDF 书签 |
| 厂商公开的管理员手册 | 英语 | 约 280 页 | 单根书签、章名以编号开头 |
| 开源软件手册的 PDF、EPUB、Word 三种格式 | 英语 | 约 50 页 | 书签 / 书里原有的标题 |
| 扫描的技术手册，双栏，公式和表格多 | 英语 | 70 页 | OCR，行间公式排成截图 |
| 英文小说 | 英语 | 约 12 万词（EPUB） | 书里原有的标题 |

仓库里不含任何文档或译文。想自己复现，可以用厂商公开发布的手册：[`examples/public-admin-guide.toml`](examples/public-admin-guide.toml) 里有下载地址和一份可直接使用的配置。

## 已知局限

- 目前只输出简体中文。
- 截图里的界面文字保持原文；页码与原书不对应。
- PDF 的标题层级靠编号（`3.1`、`3.1.1`）、PDF 书签或印刷的目录页确定；三样都没有时按字号定级（最多三级，请抽查成品目录）。三样都没有的扫描件只能认出带编号的标题。EPUB 和 Word 沿用文档里原有的标题层级。
- 代码块原样保留、不翻译；跨页的表格会变成两个表格。
- 扫描件走 OCR，识别质量因扫描而异，请抽查。PDF 里的行间公式排成原书截图，行内公式排成上下标文字。
- 输入 PDF、EPUB 和 Word（.docx），旧 .doc 先另存为 .docx。成品是 PDF 和 Markdown，EPUB 输入另有一份中文 EPUB；不回写 Word。

## 用代码仓库安装（开发用）

Linux / WSL2 / macOS：

```bash
git clone <本仓库> && cd doctrans
git config core.hooksPath .githooks
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt && uv pip install --python .venv/bin/python --no-deps -e .
uv tool install --python 3.12 --editable .    # 把 dt 和 doctrans 装到 PATH 上
uv tool install --python 3.12 mineru==4.5.6   # 已验证版本的 MinerU，见 docs/dependencies.md
dt setup
```

## 文档

- [操作手册](docs/manual.md)：安装、日常操作、排查、升级、离线迁移。
- [依赖清单与升级流程](docs/dependencies.md)、[安全策略](SECURITY.md)。
- [参与贡献](CONTRIBUTING.md)：三条不可变的原则，哪些代码可以直接改、哪些要先讨论。
- [变更记录](CHANGELOG.md)、[发版流程](docs/releasing.md)、[发布规划](docs/roadmap.md)。

## 许可证

AGPL-3.0（依赖的 PyMuPDF、MinerU 为 AGPL）。自己在本机使用、不分发，不受影响。

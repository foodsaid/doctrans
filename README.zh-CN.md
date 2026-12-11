# doctrans

[English](README.md) | **中文**

本地批量把长篇外文 PDF、EPUB 和 Word 文档（书、手册）翻译成中文，并按原书版式重新排版。MinerU 解析和 WeasyPrint 排版都在本机运行；翻译发送到配置的模型服务。默认只允许本机或私网模型地址，公网地址需在配置中显式设置 `allow_remote = true`；请求不走系统代理。

输出（每份文档一个目录）：

| 文件 | 内容 |
|---|---|
| `zh.pdf` | 纯中文版：原书开本（Word 取文档页面，EPUB 默认 6×9 英寸，均可配置）、带页码的中文目录、章/节/小节三级书签、原书图片 |
| `bi.pdf` | 逐段对照版（原文灰色在上，中文在下） |
| `zh.epub` | 只在原文是 EPUB 时生成：中文 EPUB，按章分文件、带目录和原书封面，在手机和阅读器上读 |
| `zh.md` | Markdown 译文，可直接放进知识库 |
| `qa/report.md` | 质检：残留排版标记、疑似漏译、术语偏差、页数和书签，以及抽样页截图 |
| `qa/preflight.md` | 翻译前的结构体检：图注没认出、标题缺失、页眉截断段落、正文被当成代码、没去掉的页眉页脚 |

## 数据不入库

代码仓库只放通用代码。原文、配置、术语表、缓存、输出都放在**仓库之外的数据工作区**：

```
~/doctrans-data/
  inbox/      原文 PDF、EPUB 和 Word（.docx）
  configs/    每份文档一个 .toml（doctrans inspect 生成草稿）
  glossary/   术语表 CSV
  work/       输出和缓存
```

仓库自带三道防线：

1. `.gitignore` 白名单：默认忽略一切，只放行代码目录。
2. 提交前检查（`.githooks/pre-commit`）：拒绝 PDF、Office 文档、图片、缓存、超过 300KB 的文件，以及 `examples/` 以外的配置和术语表。
3. `.git/info/denylist`（不入库）：每行一个敏感字符串（书名、作者、客户名等），提交内容命中就拒绝。

另外，MinerU 未锁定为本地模式或未关闭遥测时，解析步骤会直接拒绝运行。

## 安装（Linux / WSL2 / macOS）

```bash
git clone <本仓库> && cd doctrans
git config core.hooksPath .githooks
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt && uv pip install --python .venv/bin/python --no-deps -e .
uv tool install --python 3.12 --editable .    # 把 dt 和 doctrans 装到 PATH 上
```

- **MinerU 4.x** 装成独立工具，当前已验证版本为 4.4.0：`uv tool install --python 3.12 mineru==4.4.0`（其他版本先按[依赖升级流程](docs/dependencies.md)验证），然后锁定本地模式：
  `mineru config set parse_server.local.mode managed`、`mineru telemetry disable`、`mineru-kit models download --tier standard`。
  `~/.local/bin` 不在 PATH 时，在配置里用 `[mineru] bin` 写绝对路径。
- **模型服务**：Ollama（Windows/macOS/Linux 均可），推荐 27B 级模型。程序会关闭思考模式。
- **字体**：WSL/Windows 自动用微软雅黑（按文件声明，粗体用 `msyhbd.ttc`）；macOS/Linux 回退到苹方、Noto Sans CJK 等字体族名，也可在配置里指定字体文件。
- macOS 需先 `brew install pango`（WeasyPrint 依赖）。
- 平台状态：Linux 和 WSL2 是日常使用的环境。macOS 和原生 Windows 上测试在 CI 中通过，真机上的完整流程正在验证。Windows 推荐用 WSL2。

检查环境：`doctrans doctor configs/xxx.toml`

**容器方式（可选，WSL2 / Linux）**：doctrans + MinerU 和 Ollama 跑在没有出口的 Docker 网络里，书稿最多只能到达 Ollama。Compose 中的 Ollama 镜像固定为 `0.40.21`，复用宿主机已有的模型文件。设置和操作见[操作手册 3.6 节](docs/manual.md)。

### 模型服务在另一台机器上

翻译模型不必和 doctrans 在同一台机器。常见做法：在笔记本或小主机上解析和排版，翻译请求发给局域网里一台带显卡的机器。在配置里改一行：

```toml
[llm]
url = "http://192.168.x.x:11434/v1/chat/completions"   # 换成那台机器的局域网地址
```

doctrans 只把书稿发往本机或私网地址（`192.168.x.x`、`10.x.x.x`、`172.16–31.x.x`、Tailscale 的 `100.64–127.x.x`、IPv6 的 `fd..`），也不走系统代理（`HTTP_PROXY` 等）。填了公网地址会拒绝运行；确需使用公网服务时，在 `[llm]` 里显式写 `allow_remote = true`。解析（MinerU）始终在运行 doctrans 的这台机器上本地完成。

Ollama 的接口没有认证：只要连得上，谁都能调用显卡、下载或删除模型。按推荐程度：

1. **SSH 隧道**（推荐，不用改 Ollama 设置）：GPU 机上的 Ollama 保持只监听本机，在跑 doctrans 的机器上执行 `ssh -N -L 11434:localhost:11434 用户@GPU机`，配置里的地址仍写 `http://localhost:11434/...`。传输加密，有认证。
2. **Tailscale / WireGuard**：Ollama 只监听组网地址（`OLLAMA_HOST=100.x.y.z`），配置里写这个地址。
3. **局域网直连**：`OLLAMA_HOST=0.0.0.0`，防火墙规则**只允许跑 doctrans 的那台机器的 IP** 访问 11434，不要对整个网络开放。文档内容会以明文在局域网里传输，只应指向你自己控制的机器。

不要用 cloudflared 之类的隧道把 Ollama 暴露到公网。

模型服务要求 API key 时（例如前面加了一层带认证的反向代理），在 `[llm]` 里写 `api_key_env = "DOCTRANS_API_KEY"`，再把 key 放进这个环境变量。key 只从环境变量读取，以 `Authorization: Bearer` 发送，不写进配置、日志和缓存。

## 使用

把 PDF、EPUB 或 Word（.docx）放进工作区的 `inbox/`，然后在任意目录：

```bash
dt "书名.pdf"     # 翻译一本：到 inbox/ 里找（写书名的一部分也行），自动生成配置和术语表，后台运行
dt "书名.epub"    # EPUB 用法相同（整本翻译，标题层级沿用书里的）
dt "手册.docx"    # Word 也一样（标题层级按 Word 的标题样式）
dt inbox          # 按顺序翻译 inbox/ 里所有没完成的书
dt status         # 看进度和 inbox/ 里每本书的状态
dt stop           # 停止；已翻译的段落有缓存，重新执行同一条命令即续上
dt purge "书名.pdf"   # 交付后删掉中间文件（--all 整本删，--mineru 清 MinerU 的副本）
```

`dt` 是 `doctrans` 的简写。成品在 `work/<原文件名>/zh.pdf`。工作区默认 `~/doctrans-data`（环境变量 `DOCTRANS_HOME` 可改）。

分步做法（精细控制时用）：

```bash
cd ~/doctrans-data
doctrans inspect inbox/*.pdf                       # 1. 体检，生成 configs/<名>.toml 草稿
#    核对建议页码范围：能识别「1: Introduction」等编号书签；确认正文页完整，原目录和识别到的索引页已跳过
#    同一份文件的配置不会覆盖；同名的另一种格式另起名字（如「书名 (epub)」）；检查 domain、章节词
doctrans glossary configs/xxx.toml 1035-1052 -o glossary/xxx/index.csv   # 2. 可选：从书后索引生成术语表
#    另建 glossary/xxx/manual.csv 写核心术语（文件名排序在前的优先）
doctrans run configs/xxx.toml                      # 3. 先把 pages 改成一章试跑，满意后改回全书
doctrans run configs/*.toml                        # 4. 批量：逐份排队，一份失败不影响其它
doctrans render configs/xxx.toml                   # 改了样式后只重排版（约 1–2 分钟，不调模型）
```

长任务放后台：`setsid nohup doctrans run configs/*.toml > batch.log 2>&1 &`。中断后重跑同一命令即可续上（解析结果、图片、逐段译文都有缓存）。

配置字段见 [`examples/example.toml`](examples/example.toml)；术语表格式见 [`examples/glossary_example.csv`](examples/glossary_example.csv)（列 `source,target,tgt_lng`，UTF-8 带 BOM）。

文档：

- [操作手册](docs/manual.md)：安装、日常操作、排查、升级、离线迁移。
- [依赖清单与升级流程](docs/dependencies.md)：依赖了什么、锁定在哪个版本、出安全问题怎么当天修。
- [参与贡献](CONTRIBUTING.md)：三条不可变的原则，哪些代码可以直接改、哪些要先讨论。
- [变更记录](CHANGELOG.md)（每个版本改了什么、新增了什么、依赖和安全变化）、[发版流程](docs/releasing.md)。
- [安全策略](SECURITY.md)、[发布规划](docs/roadmap.md)。

## 实测过的文档

| 类型 | 语言 | 页数 | 标题怎么识别 |
|---|---|---|---|
| 带编号小节的技术书 | 德语 | 约 1000 | 编号 |
| 小节无编号、含大量代码的技术书 | 英语 | 约 350 | PDF 书签 |
| 厂商公开的管理员手册 | 英语 | 约 280 | 单根书签、章名以编号开头 |

仓库里不含任何文档或译文。想自己复现，可以用厂商公开发布的手册，例如 SAP 在帮助门户公开的 Business One 管理员指南：[`examples/public-admin-guide.toml`](examples/public-admin-guide.toml) 里有下载地址和一份可直接使用的配置。

## 已知局限

- 目前只输出简体中文。
- 截图里的界面文字保持原文；页码与原书不对应。
- PDF 的标题层级靠编号（`3.1`、`3.1.1`）、PDF 书签或印刷的目录页确定；三样都没有的 PDF 只能认出带编号的标题。EPUB 和 Word 沿用文档里原有的标题层级。
- 代码块原样保留、不翻译；表格识别偶有缺漏，数据表格请对照原文。
- 扫描件走 OCR，已用一份公开的老讲义验证，但识别质量因扫描而异，请抽查。PDF 里的行间公式排成原书截图（不翻译、不重排），行内公式排成上下标文字。双栏排版未验证。
- 处理 PDF、EPUB 和 Word（.docx）（EPUB 和 Word 整份翻译、标题按原有层级，见[手册 4.1、4.2](docs/manual.md)；成品是 PDF 和 Markdown，EPUB 另有一份中文 EPUB；不回写 Word；旧 .doc 先另存为 .docx）。PPTX/XLSX 应直接改原文件中的文字（python-pptx、openpyxl），计划另做。

## 规模参考

约 1000 页的书（RTX 4080 16GB，27B 模型）：解析约半小时，翻译约 6 小时，排版约 1.5 分钟。

## 许可证

AGPL-3.0（依赖的 PyMuPDF、MinerU 为 AGPL）。

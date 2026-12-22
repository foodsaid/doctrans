# 依赖清单与升级流程

本文件单独列出项目依赖的所有外部软件，以及正常升级和紧急安全升级的做法。

## 1. Python 依赖（随 doctrans 安装）

直接依赖有四个，声明在 `pyproject.toml`：

| 包 | 用途 | 允许范围 | 已验证版本 | 许可证 |
|---|---|---|---|---|
| PyMuPDF | 读 PDF：书签、原图、封面、成品质检 | `>=1.28.2,<2` | 1.28.2 | AGPL-3.0 |
| WeasyPrint | HTML → PDF 排版 | `>=70,<71` | 70.0 | BSD-3 |
| Markdown | Markdown → HTML | `>=3.11.4` | 3.11.4 | BSD-3 |
| metafile-render | Word 里的 WMF/EMF 矢量图 → PNG（MinerU 内部转这类图有缺陷，见 `doctrans/metafile.py`）；macOS Intel 没有安装包，不装 | `>=0.4.2,<0.5` | 0.4.2 | MIT |

开发依赖：pytest（测试）、ruff（静态检查）。

**锁定清单**：`requirements.txt`（运行）和 `requirements-dev.txt`（运行 + 开发）把上面四个包连同它们的间接依赖全部钉死到具体版本。CI 用锁定清单安装，所以"测试通过"指的就是这一组版本。两个文件由工具生成，不要手改：

```bash
uv pip compile pyproject.toml --universal --python-version 3.11 -o requirements.txt --no-header --generate-hashes
```

```bash
uv pip compile pyproject.toml --extra test --universal --python-version 3.11 -o requirements-dev.txt --no-header --generate-hashes
```

锁定清单里每个包都带下载文件的 SHA256。安装时加 `--require-hashes`（CI、发布流程和 README 里的安装命令都这样做）：下载到的文件和生成清单时的不一致（镜像被篡改、同版本号被替换）就拒绝安装。Dependabot 升级时会一并更新哈希。

PyMuPDF 2.x 是大改版（多出一批重依赖），尚未验证，所以上限设为 `<2`。WeasyPrint 几乎每次发版都升大版本、常有破坏性变化，同样设上限 `<71`；下限 70 是因为排版只读本地文件的防护用到了 70 起才有的 `URLFetcher` 类。验证步骤见第 4 节，通过后再放开。

## 2. 外部工具（不随 doctrans 安装，各自独立升级）

| 工具 | 用途 | 已验证版本 | doctrans 用到的接口 |
|---|---|---|---|
| MinerU | 本地解析 PDF、EPUB 和 Word | 4.1.3、4.2.2、4.3.0、4.4.0、4.4.4、4.4.6 | `server start/status`、`config get`、`telemetry status`、`parse --pages --tier --wait -o`（EPUB 和 Word 不带 `--pages`，`--tier flash`）、`read`；内部接口 `ContentReadService.read_locator`（`doctrans/mineru_reader.py`，用 MinerU 自己的 Python 运行，导出图片用；升级 MinerU 后核对，接口变了会退回逐块执行 `read`，结果相同但慢十几倍） |
| Ollama | 本地运行翻译模型（容器方式用镜像 `ollama/ollama:0.40.23`，按 digest 钉死） | 0.40.21、0.40.22 | OpenAI 兼容接口 `/v1/chat/completions`，参数 `reasoning_effort: "none"` |
| 翻译模型 | 翻译 | qwen4（默认）、qwen3.8:27b、gemma4:12b | 能按要求输出 JSON 数组即可 |
| 系统库 Pango | WeasyPrint 的排版引擎 | 发行版自带 | — |
| 中文字体 | 排版 | 微软雅黑 / Noto Sans CJK / 苹方 | 常规体 + 粗体 |

推荐把 MinerU 装成独立工具，方便多个项目共用，并固定到已验证版本。当前已验证版本为 4.4.6。

MinerU 的全部依赖锁在仓库根目录的 `requirements-mineru.txt` 里（三个平台通用，每个包带哈希，随 Release 发布，一键安装脚本按它装）。`uv tool install` 不校验约束文件里的哈希，所以分两步：先按锁定清单定好每个包的版本装上，再按哈希重装一遍，对不上就报错：

```bash
uv tool install --force --python 3.12 -c requirements-mineru.txt mineru==4.4.6
```

```bash
uv pip sync --python "$(uv tool dir)/mineru/bin/python" --require-hashes --reinstall requirements-mineru.txt
```

原生 Windows 上第二条的路径是 `"$(uv tool dir)\mineru\Scripts\python.exe"`。在仓库目录外执行时，把 `requirements-mineru.txt` 换成它的完整路径（或从 Release 下载）。

升级时按[操作手册第 7.4 节](manual.md)验证候选版本；确认通过后更新上表，重新生成锁定清单（把 `4.4.6` 换成新版本号），再按上面两条命令安装：

```bash
echo "mineru==4.4.6" | uv pip compile - --universal --python-version 3.12 --generate-hashes --no-header --no-emit-package orjson -o requirements-mineru.txt
```

两份锁定清单都去掉了 `orjson`（`--no-emit-package orjson`）：3.13.0 及以前都受已公开漏洞影响（PYSEC-2026-4403～4406），还没有修复版本。只有 gradio（MinerU 的网页界面 `mineru-webui`）要求它，doctrans 不用网页界面；2026-12-15 在没有它的环境里断网解析公版 PDF、EPUB、Word，结果逐字节相同。所以按哈希重装要用 `uv pip sync`（它会删掉清单里没有的包）。出了修复版本，就去掉 `--no-emit-package orjson`（CI 的 `mineru-audit` 里也有一处）重新生成。

不要在常规安装流程中使用未固定版本的 `mineru` 或 `@latest`。

### 2.1 容器方式的依赖

容器方式（[container.md](container.md)）把同样的东西钉死在镜像里：

- 基础镜像 `python:3.12-slim-bookworm`、`ollama/ollama`、`alpine/socat` 都按 digest 钉死在 `Dockerfile` 和 `compose.yaml` 里，Dependabot 每周检查（Ollama 只自动跟修订版）。
- doctrans 的依赖用 `requirements.txt`；MinerU 用单独的锁定清单 `docker/requirements-mineru.txt`，都带哈希、`--require-hashes` 安装。MinerU 换已验证版本时重新生成（把 `4.4.6` 换成新版本号）：

```bash
echo "mineru==4.4.6" | uv pip compile - --python-version 3.12 --python-platform x86_64-unknown-linux-gnu --generate-hashes --no-header --no-emit-package orjson -o docker/requirements-mineru.txt
```

测试会检查这份清单里的 MinerU 版本和本节的已验证版本一致。

## 3. 自动监控

| 机制 | 做什么 | 频率 |
|---|---|---|
| Dependabot 安全更新 | 依赖出现已知漏洞时自动开修复 PR | 漏洞公布后 |
| Dependabot 版本更新 | Python 依赖和 GitHub Actions 有新版本时开 PR（同类合并成一个） | 每周 |
| CI `audit` 任务 | 用 pip-audit 按锁定清单查已知漏洞 | 每次推送 + 每周 |
| CI `latest-deps` 任务 | 不用锁定清单、装最新版跑测试，提前发现即将到来的不兼容 | 每周 |
| CI `mineru-audit` 任务 | 按本文件第 2 节的已验证版本解析 MinerU 的全部依赖，连同本机安装用的 `requirements-mineru.txt` 和容器用的 `docker/requirements-mineru.txt`，用 pip-audit 查已知漏洞（不作门禁，失败时评估是否升级 MinerU） | 每周 |
| CI `Container` 工作流 | 构建镜像，确认排版和 MinerU 可用、doctrans 容器连不上公网只连得上 Ollama | 改了容器相关文件时 + 每周 |

本机实际安装的 MinerU 工具环境（可能和 CI 解析的不完全相同，比如安装时间不同）用下面两条命令检查。只把包名和版本号发给漏洞数据库，不涉及任何文档：

```bash
uv pip freeze --python "$(uv tool dir)/mineru/bin/python" > /tmp/mineru-env.txt
```

```bash
uvx pip-audit@2.10.1 -r /tmp/mineru-env.txt --no-deps --disable-pip
```

MinerU 依赖里的漏洞多数不影响 doctrans 的用法（本地服务只监听本机，见 `doctrans doctor`），但仍按第 5 节评估：有修复版本时，按操作手册第 7.4 节验证新的 MinerU 版本后升级。

## 4. 正常升级（每月或按需）

1. 重新生成两个锁定清单（第 1 节的两条命令）。
2. `uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt`，跑 `pytest -q` 和 `ruff check`。
3. 拿一份已翻译完的文档做回归：`doctrans render`，对比质检报告里的页数、书签数、残留标记数。排版依赖升级后页数可能有 ±1% 的变化，属正常。
4. 更新本文件的"已验证版本"，提 PR。

升级 MinerU、Ollama、模型的步骤见操作手册第 7 节。

## 5. 紧急安全升级

目标：从发现到修复版本合入，当天完成。

1. **确认影响**：看 Dependabot 告警或 `uvx pip-audit -r requirements.txt` 的输出，确认是哪个包、哪个修复版本。
2. **只升这一个包**（不顺带升别的，缩小变更面）：

   ```bash
   uv pip compile pyproject.toml --universal --python-version 3.11 -o requirements.txt --no-header --generate-hashes --upgrade-package 包名
   ```

   ```bash
   uv pip compile pyproject.toml --extra test --universal --python-version 3.11 -o requirements-dev.txt --no-header --generate-hashes --upgrade-package 包名
   ```

3. 本地跑测试，提 PR，标题以 `security:` 开头。CI 全绿即可合并，不必等例行评审排期。
4. 在 `CHANGELOG.md` 的「安全」下写明受影响的包、版本和修复版本，升修订号，打标签（如 `v0.2.1`）。发布流程按 [releasing.md](releasing.md) 自动生成 Release。
5. 修复版本和 `pyproject.toml` 的允许范围冲突时（比如修复只在新的大版本里）：先放开范围、跑回归；回归不过就在 Release 说明里写明受影响的功能和临时规避办法。

**还没有修复版本时**：先查清漏洞的触发条件和我们用没用到。用不到的，在 CI 的 `pip-audit` 命令里只豁免这一个编号（`--ignore-vuln`），理由记在下表；出了修复版本就升级并撤掉豁免。

| 豁免的漏洞 | 包 | 为什么不受影响 | 何时撤掉 |
|---|---|---|---|
| CVE-2026-137940（2026-12-22 公布，中危） | Pillow ≤13.0.0 | 只有用 `ImageMath` 对特制图片做整数除法或取模才会崩溃；doctrans、MinerU 4.4.6 和它们的依赖里没有代码调用 `ImageMath` | Pillow 出修复版本：升级三份运行清单和开发清单，删掉 `ci.yml` 里的 `--ignore-vuln` |

**这个项目的实际暴露面很小**：它只在本机处理使用者自己选的文件，不监听端口，唯一的网络访问是发往本机模型服务的请求。最值得关注的是"打开恶意 PDF 触发解析库漏洞"这一类，对应 PyMuPDF 和 MinerU。

## 6. 许可证

doctrans 以 AGPL-3.0 发布，原因是 PyMuPDF 和 MinerU 都是 AGPL。新增依赖前先确认许可证与 AGPL-3.0 兼容。

# 发版流程

每个版本都有一份发版说明，回答四个问题：改了什么、新增了什么、依赖升级了什么、安全防护加了什么。说明的来源是仓库根目录的 [CHANGELOG.md](../CHANGELOG.md)。

## 1. 平时：每次改动都写变更记录

改代码、依赖或发布流程时，在 `CHANGELOG.md` 的 `## [未发布]` 下按分类补一条，和改动放在同一次提交或同一个 PR 里：

| 分类 | 写什么 |
|---|---|
| 新增 | 新功能、新命令、新的配置字段 |
| 修改 | 已有行为的变化 |
| 修复 | 缺陷修复 |
| 依赖 | 允许范围或锁定版本的变化，以及原因 |
| 安全 | 隐私和防泄露防护的增强、漏洞修复 |
| 升级须知 | 配置要不要改、翻译缓存是否会部分失效、需要重跑什么 |

写给使用者看：说清楚行为变化和影响，不写实现细节。本仓库公开，只描述文档的结构，不写真实文档的书名、原文和人名。

CI 的「变更记录检查」会拦下改了 `doctrans/`、`scripts/`、`pyproject.toml`、`requirements*.txt` 或 `.github/workflows/`，却没有更新 `CHANGELOG.md` 的提交。例外：

- Dependabot 的依赖升级：发布时从锁定清单自动对比，列进发版说明。如果升级值得说明（比如修了漏洞），在发版前补进「依赖」或「安全」。
- 提交说明里写 `[skip changelog]`：只用于对使用者没有影响的改动，如注释、错别字。

## 2. 发版

1. **定版本号**（[语义化版本](https://semver.org/lang/zh-CN/)）。1.0 之前：
   - 有新增功能或行为变化：升次版本号，如 0.2.0 → 0.3.0。
   - 只有修复（含安全修复）：升修订号，如 0.2.0 → 0.2.1。
2. **整理变更记录**：
   - 把 `## [未发布]` 下的内容移到新标题 `## [0.3.0] - 年-月-日` 下，上方留一个空的 `## [未发布]`。
   - 补上自上一版本以来 Dependabot 升级中值得说明的内容。
   - 写「升级须知」：切段规则变了会让部分段落重译，要写明影响范围。
3. **改版本号**：`pyproject.toml` 的 `version`。
4. **本地检查**：

   ```bash
   .venv/bin/pytest -q && uvx ruff check doctrans tests scripts
   ```

   预览发版说明（先打本地标签，看完删掉）：

   ```bash
   git tag v0.3.0 && .venv/bin/python scripts/release_notes.py v0.3.0; git tag -d v0.3.0
   ```

5. **提交并推送**到 main，等 CI 全绿。
6. **打标签并推送**：

   ```bash
   git tag -a v0.3.0 -m "doctrans v0.3.0"
   ```

   ```bash
   git push origin v0.3.0
   ```

7. 发布流程（`.github/workflows/release.yml`）自动完成以下步骤，任一步失败就不会发布：
   1. 跑完整门禁：防泄露、静态检查、漏洞审计、Linux 三个 Python 版本和 Windows 测试。macOS 测试同时单独跑，**不阻塞发布**：GitHub 托管的 macOS 运行机常因容量不足排不上。它的结果在这次发布的运行页面里可见；失败了就在下一个修订版修复。日常的 macOS 覆盖来自 PR 和每周定时检查。
   2. 核对标签版本与 `pyproject.toml` 一致。
   3. 生成发版说明：CHANGELOG 的本版本章节，加上自动生成的「锁定依赖的版本变化」表（对比上一个版本标签的 `requirements.txt` 和 `requirements-dev.txt`）、提交列表和完整对比链接。CHANGELOG 里没有本版本章节就中止。
   4. 构建安装包，检查其中没有数据文件。
   5. 创建 GitHub Release，附上安装包和 `requirements.txt`。

## 3. 安全修复版本

流程同上，只是要快：按 [dependencies.md](dependencies.md) 第 5 节修复，CHANGELOG 的「安全」写明受影响的包、版本和修复版本，然后升修订号发版。不必等其他改动凑齐。

## 4. 发错了怎么办

- Release 说明写错了：在 GitHub 上直接编辑 Release，并同步改 `CHANGELOG.md`。
- 版本内容有问题：不要删除或移动已推送的标签（别人可能已经装了）。修复后发下一个修订号。

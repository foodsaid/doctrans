# 加固进度（v0.4.0 与第二轮，第二轮随 v0.5.0 发布）

2026-12-03 的安全与可用性评估之后的加固工作。决策：

- HTML 处理：自己写白名单，不加依赖。
- 模型地址：默认只允许本机和私网地址（项目为离线服务），公网地址需在配置里显式 `allow_remote = true`。
- 先做代码层加固（方案 A + D），随后做容器化与网络隔离（方案 B）。
- 全部在一个分支 `hardening`、一个 PR 里完成；未完成的项留在本文件，合并后另开分支继续。

状态：`[x]` 完成，`[ ]` 待办，`[-]` 决定不做（写明原因）。

## 第 1 批：排版与模型请求

- [x] 排版只读取本地图片和字体：自定义 url_fetcher，拒绝 http/https、工作目录外的 file:、附件
- [x] Markdown 转 HTML 前按白名单处理原始 HTML（只放行流水线自己生成的标签和属性）
- [x] HTML 标题转义
- [x] 模型请求不走系统代理，只允许 http/https，不跟随重定向
- [x] 模型地址默认只允许本机/私网（`[llm] allow_remote`）
- [x] 守护测试：渲染恶意载荷时没有任何网络连接、PDF 无附件、HTML 无脚本；端到端测试里除模型地址外禁止联网

## 第 2 批：长任务可用性

- [x] 缓存行写坏时跳过并告警，不再卡死整本书
- [x] 超时、连接中断、429/5xx 指数退避重试，持续失败才停下
- [x] 外部命令（MinerU）加超时
- [x] 一批失败时先写入已完成批次的结果
- [x] 每个输出目录一个运行锁；后台任务用锁代替状态文件判断
- [x] `dt stop` 校验进程身份后再终止，前台模式不杀进程组

## 第 3 批：防泄露钩子、CI、杂项

- [x] 提交钩子：大小写不敏感，改为镜像 .gitignore 白名单
- [x] DENYLIST 缺失时 CI 打印警告
- [x] doctor 检查 hooksPath 的值、提示代理环境变量
- [x] MinerU 隐私检查改为精确解析
- [x] Actions 钉 SHA、最小权限、只传需要的 secret
- [x] ruff / pip-audit 版本固定
- [x] 锁定清单去掉本机路径注释；dependencies.md 版本范围与 pyproject 一致；WeasyPrint 加上限
- [x] env_check 对非 JSON 回复不崩溃；run.log 句柄关闭
- [x] 质检报告：译文里出现、原文里没有的 URL / HTML 标签
- [x] 文档：局域网模型服务的安全部署（SSH 隧道、Tailscale、防火墙限制来源）

## 第二轮（issue #9）

- [x] 方案 B：docker compose（internal 网络、非 root、只读根文件系统、cap_drop）。已实施并在本机验证（WSL2 + RTX 4080；MinerU 在 WSL2 上用 CPU），见 [container.md](container.md) 第 7 节
- [x] 锁定清单带哈希、安装时 `--require-hashes`
- [x] 发布产物来源证明（actions/attest，attest-build-provenance 的后继）与 SHA256SUMS；发布任务放进需人工批准的 environment（批准人要在仓库设置里配，见 releasing.md 第 5 节）
- [x] gitleaks 密钥扫描（CI 扫全部历史；本机装了 gitleaks 时提交钩子也扫）
- [x] 对 MinerU 工具环境跑 pip-audit（CI 每周按已验证版本解析后审计，不作门禁；本机命令见 dependencies.md 第 3 节）
- [x] `dt purge`；文档说明 ~/.mineru/blobs 的保留策略（操作手册第 10 节）
- [x] 可用性：心跳与卡死检测、磁盘预检、模型预热、完成通知、status.json
- [x] 可选 API key（`api_key_env`）
- [x] MinerU 本地服务监听地址检查（4.3.0 实测：主服务走 Unix 套接字、TCP 关闭，解析端监听 127.0.0.1:16580；可把这一项加进隐私检查）
- [x] 文档按已验证版本安装 MinerU（当前为 4.5.6），并与 `docs/dependencies.md` 的验证流程挂钩
- [x] doctor 提示 Ollama 的 `OLLAMA_NUM_PARALLEL` 与配置 `parallel` 的匹配（只能对本机 Ollama 做）

### 第二轮留给维护者的事

- [x] 仓库设置里给 `release` environment 配 Required reviewers 和 `v*` 标签规则（[releasing.md](releasing.md) 第 5 节）。
- [ ] gitleaks 的作者已宣布只做安全修复、转向 Betterleaks。目前 gitleaks 仍可用；Betterleaks 成熟后再评估是否换。
- [x] 方案 B 实施后的本机验证（[container.md](container.md) 第 7 节）。


## 第三轮（2026-12-14 盘查）

重点看第二轮之后新加的代码：EPUB / Word 输入（外来的 zip 和 XML）、EPUB 输出、安装脚本、完成通知、`dt purge`、后台任务。

- [x] 完成通知里的 PowerShell 命令注入：文件名里的弯引号 `’` 在 PowerShell 里也算单引号，以前只转义了 `'`。本机实测文件名 `Guide’; Write-Output INJECTED; #.pdf` 会执行其中的命令（Windows 和 WSL 都会）。现在四种单引号都转义
- [x] 模型请求连上后再核对对方的真实地址：解析时是私网、连接时 DNS 给了公网地址（DNS 重绑定、解析结果中途变化）也断开，不发送内容
- [x] `dt purge` 不删不像输出目录的地方：配置的 output 是家目录、工作区或其子目录 inbox/work 等、原文在输出目录里、目录里没有 doctrans 生成的文件时停下
- [x] 安装脚本：curl 只走 HTTPS（`--proto '=https' --tlsv1.2`），SHA256SUMS 里必须有安装包和锁定清单两行，缺一行时停下（以前只校验到一个也算通过）
- [x] Windows 后台任务不再弹终端窗口（`CREATE_NO_WINDOW` 代替 `DETACHED_PROCESS`），见变更记录
- [x] 文档：Apple 芯片上 Ollama 0.40.22 起把对话（即书稿原文）分页存到磁盘，说明怎么关
- [x] 已核对、无需改动：XML 解析拦得住实体膨胀和外部实体（Python 自带 expat 2.9.0）；zip 成员按声明大小设上限，不解压到磁盘；EPUB 输出经同一套 HTML 白名单；图片导出的文件名只留字母数字
- [x] 工作区和 `~/.mineru` 收紧到 700：`dt setup` 发现同组或其他账户有权限时改掉（只改这两个目录本身，里面的文件别人进不来就读不到），`doctor` 发现时提示。Windows 靠 ACL，不处理
- [x] 一键安装脚本校验来源证明：装了 gh 并已登录时，用 `gh attestation verify --signer-workflow …/release.yml` 校验下载的每个文件确实由本仓库的发布流程构建，失败就停；没有 gh 时跳过并说明，`DOCTRANS_REQUIRE_ATTESTATION=1` 时停下
- [x] 本机装 MinerU 也按锁定清单：仓库根目录的 `requirements-mineru.txt`（三平台通用、带哈希）随 Release 发布并进来源证明。`uv tool install` 不校验约束文件里的哈希（实测），所以先 `-c` 定版本装上，再 `uv pip sync --require-hashes --reinstall` 按哈希重装，对不上就停。CI 每周对它跑 pip-audit
- [x] `orjson` 3.13.0 有 4 个已公开漏洞（PYSEC-2026-4403～4406，经 gradio 进来），PyPI 上还没有修复版本：两份 MinerU 锁定清单都去掉了它，doctrans 用到的功能不需要它。MinerU 4.5.0 起基础包不再依赖 gradio，清单里自然没有它了（见 dependencies.md 第 2 节）
